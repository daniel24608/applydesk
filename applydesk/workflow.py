"""High-level operations that tie the modules together. Every operation that changes what would
be submitted invalidates any existing approval."""
from __future__ import annotations

import logging

from .db import DB, jload, now
from .drafting import (add_questions, current_cover_letter, default_questions, draft_cover_letter, save_cover_letter,
                       update_answer)
from .jobs import score_job
from .packet import invalidate, log_event
from .profile import add_fact, confirm_fact
from .tailor import apply_fact_revisions, edit_version, propose_revision, refit_version, tailor

APP_STATUSES = ["abandoned", "in_review", "approved", "submitting", "submission_unknown", "submitted", "interviewing", "offer",
                "rejected", "withdrawn", "closed"]
TRACKING_STATUSES = ["submitted", "interviewing", "offer", "rejected", "withdrawn", "closed"]


def describe_error(e: Exception) -> str:
    """Error type and code location for the screen; never resume text."""
    from . import code_location
    loc = code_location(e)
    where = f" (in {loc})" if loc else ""
    from .tailor import TailorError
    msg = str(e) if isinstance(e, TailorError) else e.__class__.__name__
    return msg + where


def create_application(db: DB, cfg, job_id: int) -> int:
    existing = db.one("SELECT id FROM applications WHERE job_id = ?", job_id)
    if existing:
        return existing["id"]
    job = db.one("SELECT * FROM jobs WHERE id = ?", job_id)
    parsed = jload(job["parsed"], {})
    fit = jload(job["fit"], {}) or score_job(db, job_id)
    with db.tx():
        app_id = db.run(
            "INSERT INTO applications (job_id, status, destination_kind, destination, include_cover_letter, cover_letter_required, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)", job_id, "in_review", "url", job["apply_url"] or job["url"] or "",
            1 if parsed.get("cover_letter_required") else 0, 1 if parsed.get("cover_letter_required") else 0, now(), now())
        db.run("UPDATE jobs SET status = 'applying' WHERE id = ?", job_id)
        log_event(db, app_id, "created", f"Application started for {job['title']} at {job['company']}.")
    try:
        tailor(db, app_id, cfg.max_bullets_per_entry)
    except Exception as e:  # keep the application; the review screen shows why and offers to retry
        log_event(db, app_id, "tailor_failed", describe_error(e))
        logging.getLogger("applydesk.workflow").error("Tailoring failed for application %s: %s", app_id, e.__class__.__name__)
    add_questions(db, app_id, default_questions(parsed))
    if parsed.get("cover_letter_required"):
        save_cover_letter(db, app_id, draft_cover_letter(db, app_id, fit), "generated")
    return app_id


def retailor(db: DB, cfg, app_id: int) -> int:
    vid = tailor(db, app_id, cfg.max_bullets_per_entry, origin="regenerated")
    invalidate(db, app_id, "Resume regenerated.")
    return vid


def fit_resume(db: DB, app_id: int, target: int | None = None) -> int | None:
    vid = refit_version(db, app_id, target)
    if vid:
        invalidate(db, app_id, "Resume refitted to the page limit.")
    return vid


def accept_ai_rewrites(db: DB, app_id: int, ids: list[int]) -> int | None:
    from .airewrite import accept
    vid = accept(db, app_id, ids)
    if vid:
        invalidate(db, app_id, "AI rewrites accepted.")
    return vid


def edit_resume(db: DB, app_id: int, form: dict) -> int:
    before = db.val("SELECT MAX(id) FROM resume_versions WHERE application_id = ?", app_id)
    vid = edit_version(db, app_id, form)
    if vid != before:
        invalidate(db, app_id, "Resume edited.")
    return vid


def answer_question(db: DB, app_id: int, qid: int, answer: str) -> int | None:
    """Turn a focused answer into a *pending* revised fact for the user to review and confirm."""
    q = db.one("SELECT * FROM questions WHERE id = ? AND application_id = ?", qid, app_id)
    if not q or not answer.strip():
        return None
    orig = db.one("SELECT * FROM facts WHERE id = ?", q["fact_id"])
    proposal = propose_revision(orig["text"], answer, q["kind"])
    fid = add_fact(db, proposal, orig["category"], orig["experience_id"], source="answer", supersedes_id=orig["id"],
                   status="pending", source_ref=f"question:{qid}")
    db.run("UPDATE questions SET answer = ?, status = 'answered', created_fact_id = ?, answered_at = ? WHERE id = ?",
           answer.strip(), fid, now(), qid)
    return fid


def confirm_revision(db: DB, app_id: int, fact_id: int, text: str | None = None) -> None:
    if text is not None:
        db.run("UPDATE facts SET text = ? WHERE id = ?", text.strip(), fact_id)
    confirm_fact(db, fact_id)
    if apply_fact_revisions(db, app_id):
        invalidate(db, app_id, "Resume updated with a newly confirmed fact.")


def set_cover_letter(db: DB, app_id: int, text: str | None = None, include: bool | None = None, regenerate: bool = False) -> None:
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    changed = False
    if include is not None and bool(include) != bool(app["include_cover_letter"]):
        db.run("UPDATE applications SET include_cover_letter = ? WHERE id = ?", 1 if include else 0, app_id)
        changed = True
    cur = current_cover_letter(db, app_id)
    if regenerate or (include and not cur):
        job = db.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
        save_cover_letter(db, app_id, draft_cover_letter(db, app_id, jload(job["fit"], {}) or {}), "generated")
        changed = True
    elif text is not None and (not cur or text.replace("\r\n", "\n").strip() != cur["text"]):
        save_cover_letter(db, app_id, text, "edited")
        changed = True
    if changed:
        invalidate(db, app_id, "Cover letter changed.")


def set_answer(db: DB, app_id: int, ans_id: int, answer: str, include: bool) -> None:
    cur = db.one("SELECT * FROM screening_answers WHERE id = ? AND application_id = ?", ans_id, app_id)
    if not cur:
        return
    if (cur["answer"] or "") != (answer or "").strip() or bool(cur["include"]) != bool(include):
        update_answer(db, ans_id, answer, include)
        invalidate(db, app_id, "Screening answer changed.")


def add_screening_questions(db: DB, app_id: int, text: str) -> int:
    n = add_questions(db, app_id, [l for l in (text or "").splitlines() if l.strip()])
    if n:
        invalidate(db, app_id, "Screening questions added.")
    return n


def remove_answer(db: DB, app_id: int, ans_id: int) -> None:
    db.run("DELETE FROM screening_answers WHERE id = ? AND application_id = ?", ans_id, app_id)
    invalidate(db, app_id, "Screening question removed.")


def set_destination(db: DB, app_id: int, kind: str, value: str, subject: str = "", body: str = "", resume_format: str | None = None) -> None:
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    fmt = resume_format if resume_format in ("pdf", "docx") else app["resume_format"]
    new = (kind or "url", (value or "").strip(), (subject or "").strip(), (body or "").replace("\r\n", "\n").strip(), fmt)
    old = (app["destination_kind"], app["destination"] or "", app["email_subject"] or "", app["email_body"] or "", app["resume_format"])
    if new != old:
        db.run("UPDATE applications SET destination_kind = ?, destination = ?, email_subject = ?, email_body = ?, resume_format = ?, updated_at = ? WHERE id = ?",
               *new, now(), app_id)
        invalidate(db, app_id, "Destination or attachment format changed.")


def set_tracking_status(db: DB, app_id: int, status: str, note: str = "") -> None:
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    if status not in TRACKING_STATUSES or status == "submitted":
        raise ValueError("Use the submission flow to mark an application submitted.")
    if app["status"] not in TRACKING_STATUSES:
        raise ValueError("Tracking statuses apply after submission is confirmed.")
    db.run("UPDATE applications SET status = ?, updated_at = ? WHERE id = ?", status, now(), app_id)
    log_event(db, app_id, "status", f"Status → {status}" + (f": {note}" if note else ""))


def withdraw_draft(db: DB, app_id: int) -> None:
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    if app["status"] in ("submitting", "submission_unknown"):
        raise ValueError("Resolve the pending submission first.")
    invalidate(db, app_id, "Application set aside.")
    db.run("UPDATE applications SET status = 'abandoned', updated_at = ? WHERE id = ?", now(), app_id)
    log_event(db, app_id, "status", "Set aside without submitting.")


def reopen(db: DB, app_id: int) -> None:
    db.run("UPDATE applications SET status = 'in_review', updated_at = ? WHERE id = ? AND status = 'abandoned'", now(), app_id)
    log_event(db, app_id, "status", "Reopened.")
