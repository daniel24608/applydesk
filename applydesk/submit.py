"""Submission state machine with duplicate prevention.

States of a submission attempt:
  awaiting_user  manual path: you submit in the employer's flow, then confirm here
  in_flight      an integration call is in progress
  confirmed      receipt confirmed by the employer/integration or by you
  unknown        timed out / unclear — must be verified before any retry
  not_received   verified as not received — a retry is allowed
  failed         definitively rejected by the integration — a retry is allowed
  cancelled      you abandoned a manual attempt — a retry is allowed

An application is marked submitted only when an attempt is confirmed.
"""
from __future__ import annotations

import hashlib
import logging
import smtplib
import socket
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from .db import DB, jdump, now
from .packet import FINAL_STATUSES, approval_state, duplicate_submission, log_event, verify_approved_files

log = logging.getLogger("applydesk.submit")
BLOCKING_STATES = ("awaiting_user", "in_flight", "unknown", "confirmed")


class SubmitError(Exception):
    pass


class SubmitResult:
    def __init__(self, status: str, ref: str = "", detail: str = ""):
        assert status in ("confirmed", "failed", "unknown", "awaiting_user")
        self.status, self.ref, self.detail = status, ref, detail


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------

class SandboxAdapter:
    """A local fake employer endpoint for exercising the flow. It dedupes by idempotency key.
    Modes: confirm | timeout_after_receipt | timeout_before_receipt | reject."""
    name = "sandbox"
    label = "Local sandbox (testing only)"
    can_check = True

    def __init__(self, db: DB, mode: str = "confirm"):
        self.db, self.mode = db, mode

    def submit(self, approval: dict, key: str) -> SubmitResult:
        prev = self.db.one("SELECT * FROM sandbox_received WHERE idempotency_key = ?", key)
        if prev:
            return SubmitResult("confirmed", f"SBX-{prev['id']}", "Already received (deduplicated by idempotency key).")
        if self.mode == "reject":
            return SubmitResult("failed", "", "Sandbox rejected the submission.")
        if self.mode == "timeout_before_receipt":
            raise TimeoutError("sandbox timeout")
        rid = self.db.run("INSERT INTO sandbox_received (idempotency_key, application_id, payload_hash, received_at) VALUES (?,?,?,?)",
                          key, approval["application_id"], approval["packet_hash"], now())
        if self.mode == "timeout_after_receipt":
            raise TimeoutError("sandbox timeout")
        return SubmitResult("confirmed", f"SBX-{rid}", "Sandbox confirmed receipt.")

    def check_status(self, key: str) -> str:
        return "received" if self.db.one("SELECT 1 FROM sandbox_received WHERE idempotency_key = ?", key) else "not_received"


class EmailAdapter:
    """Sends the approved packet by email via your SMTP server. A successful send means your mail
    server accepted it — not that the employer received it — so you still confirm receipt."""
    name = "email"
    label = "Email via your SMTP server"
    can_check = False

    def __init__(self, cfg):
        self.cfg = cfg

    def submit(self, approval: dict, key: str) -> SubmitResult:
        snap = approval["snapshot"]
        dest = snap["destination"]
        msg = EmailMessage()
        msg["From"] = self.cfg.smtp_from
        msg["To"] = dest["value"]
        msg["Subject"] = dest.get("subject") or f"Application: {snap['role']}"
        msg["Message-ID"] = f"<{key}.{hashlib.sha1(key.encode()).hexdigest()[:8]}@applydesk.local>"
        msg.set_content(dest.get("body") or "")
        for a in snap["attachments"]:
            p = Path(approval["files_dir"]) / a["name"]
            sub = "pdf" if p.suffix == ".pdf" else "vnd.openxmlformats-officedocument.wordprocessingml.document"
            msg.add_attachment(p.read_bytes(), maintype="application", subtype=sub, filename=a["name"])
        send_email(self.cfg, msg)
        return SubmitResult("awaiting_user", msg["Message-ID"],
                            "Your mail server accepted the email. Confirm here once you're satisfied it was received (no bounce, or an acknowledgement).")


def send_email(cfg, msg: EmailMessage) -> None:
    if not cfg.smtp_host:
        raise SubmitError("SMTP isn't configured.")
    with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=cfg.smtp_timeout) as s:
        if cfg.smtp_starttls:
            s.starttls()
        if cfg.smtp_user:
            s.login(cfg.smtp_user, cfg.smtp_password or "")
        s.send_message(msg)


def available_methods(cfg, app: dict) -> list[dict]:
    kind = app["destination_kind"] or "url"
    out = []
    if kind == "url":
        out.append({"key": "manual", "label": "Open the official application and submit it yourself", "connected": False})
    if kind == "email":
        if cfg.smtp_host:
            out.append({"key": "email", "label": EmailAdapter.label, "connected": True})
        out.append({"key": "manual", "label": "Send it yourself from your mail app", "connected": False})
    if kind == "sandbox" and cfg.enable_sandbox:
        out.append({"key": "sandbox", "label": SandboxAdapter.label, "connected": True})
    return out


def adapter_for(db: DB, cfg, method: str, sandbox_mode: str = "confirm"):
    if method == "sandbox" and cfg.enable_sandbox:
        return SandboxAdapter(db, sandbox_mode)
    if method == "email" and cfg.smtp_host:
        return EmailAdapter(cfg)
    raise SubmitError(f"Submission method '{method}' isn't available.")


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------

def recover_stale(db: DB, minutes: int = 10) -> None:
    """An in-flight attempt left over from a crash becomes 'unknown' so it gets verified."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).replace(microsecond=0).isoformat()
    for s in db.all("SELECT * FROM submissions WHERE status = 'in_flight' AND started_at < ?", cutoff):
        db.run("UPDATE submissions SET status = 'unknown', detail = ? WHERE id = ?", "Interrupted — outcome unknown. Verify before retrying.", s["id"])
        db.run("UPDATE applications SET status = 'submission_unknown' WHERE id = ?", s["application_id"])


def guard(db: DB, cfg, app_id: int) -> dict:
    """Raise SubmitError unless a new attempt is allowed. Returns the valid approval."""
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    if app["status"] in FINAL_STATUSES:
        raise SubmitError("This application is already submitted.")
    if app["status"] == "abandoned":
        raise SubmitError("This application was set aside. Reopen it first.")
    blocking = db.one(f"SELECT * FROM submissions WHERE application_id = ? AND status IN ({','.join('?' * len(BLOCKING_STATES))}) ORDER BY id DESC LIMIT 1",
                      app_id, *BLOCKING_STATES)
    if blocking:
        if blocking["status"] == "confirmed":
            raise SubmitError("Already submitted (receipt confirmed).")
        raise SubmitError(f"A previous attempt is '{blocking['status'].replace('_', ' ')}'. Verify its outcome before trying again.")
    dup = duplicate_submission(db, app_id)
    if dup:
        raise SubmitError(dup)
    st = approval_state(db, cfg, app_id)
    if not st["valid"]:
        raise SubmitError("Explicit approval of the current packet is required. " + st["reason"])
    bad = verify_approved_files(st["approval"])
    if bad:
        raise SubmitError("Approved files changed on disk: " + ", ".join(bad) + ". Approve again.")
    return st["approval"]


def start(db: DB, cfg, app_id: int, method: str, sandbox_mode: str = "confirm") -> dict:
    with db.tx():
        approval = guard(db, cfg, app_id)
        key = f"app{app_id}-approval{approval['id']}"
        status = "awaiting_user" if method == "manual" else "in_flight"
        sid = db.run("INSERT INTO submissions (application_id, approval_id, idempotency_key, method, status, started_at) VALUES (?,?,?,?,?,?)",
                     app_id, approval["id"], key, method, status, now())
        db.run("UPDATE applications SET status = 'submitting', updated_at = ? WHERE id = ?", now(), app_id)
    log_event(db, app_id, "submission", f"Submission attempt #{sid} started via {method}.")
    if method == "manual":
        return get(db, sid)
    try:
        res = adapter_for(db, cfg, method, sandbox_mode).submit(approval, key)
    except (TimeoutError, socket.timeout, smtplib.SMTPServerDisconnected, ConnectionError) as e:
        res = SubmitResult("unknown", "", f"No definite response ({e.__class__.__name__}). Verify before retrying.")
    except smtplib.SMTPRecipientsRefused:
        res = SubmitResult("failed", "", "The mail server refused the recipient address.")
    except SubmitError as e:
        res = SubmitResult("failed", "", str(e))
    except Exception as e:  # unexpected: treat as unknown, never auto-retry
        log.warning("submission error app=%s type=%s", app_id, e.__class__.__name__)
        res = SubmitResult("unknown", "", f"Unexpected error ({e.__class__.__name__}). Verify before retrying.")
    _finish(db, sid, res)
    return get(db, sid)


def _finish(db: DB, sid: int, res: SubmitResult) -> None:
    s = db.one("SELECT * FROM submissions WHERE id = ?", sid)
    db.run("UPDATE submissions SET status = ?, finished_at = ?, confirmation_ref = ?, detail = ? WHERE id = ?",
           res.status, now() if res.status in ("confirmed", "failed") else None, res.ref, res.detail, sid)
    app_status = {"confirmed": "submitted", "unknown": "submission_unknown", "failed": "approved", "awaiting_user": "submitting"}[res.status]
    db.run("UPDATE applications SET status = ?, submitted_at = CASE WHEN ? = 'submitted' THEN ? ELSE submitted_at END, updated_at = ? WHERE id = ?",
           app_status, app_status, now(), now(), s["application_id"])
    log_event(db, s["application_id"], "submission", f"Attempt #{sid}: {res.status.replace('_', ' ')}. {res.detail}")


def confirm_received(db: DB, sid: int, ref: str = "", how: str = "you") -> dict:
    s = get(db, sid)
    if s["status"] not in ("awaiting_user", "unknown"):
        raise SubmitError(f"Attempt is '{s['status']}', nothing to confirm.")
    _finish(db, sid, SubmitResult("confirmed", ref or s["confirmation_ref"] or "", f"Receipt confirmed by {how}."))
    return get(db, sid)


def mark_not_received(db: DB, sid: int, how: str = "you") -> dict:
    s = get(db, sid)
    if s["status"] not in ("awaiting_user", "unknown"):
        raise SubmitError(f"Attempt is '{s['status']}'.")
    new = "cancelled" if s["status"] == "awaiting_user" else "not_received"
    db.run("UPDATE submissions SET status = ?, finished_at = ?, detail = ? WHERE id = ?", new, now(),
           f"Verified as not received by {how}." if new == "not_received" else "You indicated it wasn't submitted.", sid)
    db.run("UPDATE applications SET status = 'approved', updated_at = ? WHERE id = ?", now(), s["application_id"])
    log_event(db, s["application_id"], "submission", f"Attempt #{sid}: {new.replace('_', ' ')}.")
    return get(db, sid)


def check_with_integration(db: DB, cfg, sid: int) -> dict:
    s = get(db, sid)
    if s["status"] != "unknown":
        return s
    try:
        ad = adapter_for(db, cfg, s["method"])
    except SubmitError:
        return s
    if not getattr(ad, "can_check", False):
        return s
    st = ad.check_status(s["idempotency_key"])
    if st == "received":
        return confirm_received(db, sid, how=f"{ad.label} status check")
    if st == "not_received":
        return mark_not_received(db, sid, how=f"{ad.label} status check")
    return s


def get(db: DB, sid: int) -> dict:
    return db.one("SELECT * FROM submissions WHERE id = ?", sid)


def for_app(db: DB, app_id: int) -> list[dict]:
    return db.all("SELECT * FROM submissions WHERE application_id = ? ORDER BY id DESC", app_id)


# ---------------------------------------------------------------------------
# Outbound messages (follow-ups etc.) — same approval rule
# ---------------------------------------------------------------------------

def message_hash(m: dict) -> str:
    return hashlib.sha256(jdump({"to": m["to_addr"].strip(), "subject": m["subject"], "body": m["body"]}).encode()).hexdigest()


def message_approval(db: DB, mid: int) -> dict | None:
    m = db.one("SELECT * FROM messages WHERE id = ?", mid)
    a = db.one("SELECT * FROM approvals WHERE kind = 'message' AND message_id = ? AND invalidated_at IS NULL ORDER BY id DESC LIMIT 1", mid)
    if a and a["packet_hash"] != message_hash(m):
        db.run("UPDATE approvals SET invalidated_at = ?, invalidated_reason = ? WHERE id = ?", now(), "Message changed after approval.", a["id"])
        db.run("UPDATE messages SET status = 'draft' WHERE id = ? AND status = 'approved'", mid)
        return None
    return a


def save_message(db: DB, app_id: int, to_addr: str, subject: str, body: str, mid: int | None = None) -> int:
    if mid:
        m = db.one("SELECT * FROM messages WHERE id = ?", mid)
        if m["status"] in ("sent", "sending", "unknown"):
            raise SubmitError("This message was already sent or its outcome is pending verification; create a new one.")
        db.run("UPDATE messages SET to_addr = ?, subject = ?, body = ?, status = 'draft', updated_at = ? WHERE id = ?",
               to_addr.strip(), subject.strip(), body.strip(), now(), mid)
        db.run("UPDATE approvals SET invalidated_at = ?, invalidated_reason = ? WHERE kind = 'message' AND message_id = ? AND invalidated_at IS NULL",
               now(), "Message edited.", mid)
        return mid
    return db.run("INSERT INTO messages (application_id, to_addr, subject, body, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                  app_id, to_addr.strip(), subject.strip(), body.strip(), "draft", now(), now())


def approve_message(db: DB, mid: int, shown_hash: str) -> None:
    m = db.one("SELECT * FROM messages WHERE id = ?", mid)
    if m["status"] not in ("draft", "approved"):
        raise SubmitError("Only drafts can be approved.")
    if message_hash(m) != shown_hash:
        raise SubmitError("The message changed since you reviewed it. Review it again.")
    db.run("UPDATE approvals SET invalidated_at = ?, invalidated_reason = ? WHERE kind = 'message' AND message_id = ? AND invalidated_at IS NULL",
           now(), "Superseded.", mid)
    db.run("INSERT INTO approvals (kind, application_id, message_id, packet_hash, snapshot, approved_at) VALUES (?,?,?,?,?,?)",
           "message", m["application_id"], mid, shown_hash, jdump({"to": m["to_addr"], "subject": m["subject"]}), now())
    db.run("UPDATE messages SET status = 'approved', updated_at = ? WHERE id = ?", now(), mid)
    log_event(db, m["application_id"], "message", f"Approved message to {m['to_addr']}: {m['subject']}")


def send_message(db: DB, cfg, mid: int) -> dict:
    m = db.one("SELECT * FROM messages WHERE id = ?", mid)
    if m["status"] in ("sent", "unknown", "sending"):
        raise SubmitError("Already sent or awaiting verification.")
    if not message_approval(db, mid):
        raise SubmitError("Approve this exact message first.")
    if not cfg.smtp_host:
        raise SubmitError("SMTP isn't configured — use 'Open in mail app' and then mark it sent.")
    db.run("UPDATE messages SET status = 'sending', updated_at = ? WHERE id = ?", now(), mid)
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg.smtp_from, m["to_addr"], m["subject"]
    msg.set_content(m["body"])
    try:
        send_email(cfg, msg)
        db.run("UPDATE messages SET status = 'sent', sent_at = ?, detail = ? WHERE id = ?", now(), "Accepted by your mail server.", mid)
    except (TimeoutError, socket.timeout, smtplib.SMTPServerDisconnected, ConnectionError) as e:
        db.run("UPDATE messages SET status = 'unknown', detail = ? WHERE id = ?", f"No definite response ({e.__class__.__name__}). Check your Sent folder.", mid)
    except Exception as e:
        db.run("UPDATE messages SET status = 'approved', detail = ? WHERE id = ?", f"Not sent ({e.__class__.__name__}).", mid)
    log_event(db, m["application_id"], "message", f"Message #{mid}: {db.val('SELECT status FROM messages WHERE id = ?', mid)}")
    return db.one("SELECT * FROM messages WHERE id = ?", mid)


def mark_message(db: DB, mid: int, sent: bool) -> None:
    m = db.one("SELECT * FROM messages WHERE id = ?", mid)
    if sent:
        if m["status"] not in ("approved", "unknown"):
            raise SubmitError("Approve the message before marking it sent.")
        if m["status"] == "approved" and not message_approval(db, mid):
            raise SubmitError("Approve this exact message first.")
        db.run("UPDATE messages SET status = 'sent', sent_at = ?, detail = ? WHERE id = ?", now(), "Marked sent by you.", mid)
    else:
        db.run("UPDATE messages SET status = 'approved', detail = ? WHERE id = ? AND status = 'unknown'", "Verified not sent.", mid)
    log_event(db, m["application_id"], "message", f"Message #{mid} marked {'sent' if sent else 'not sent'}.")
