"""Application packet: exact files + responses, readiness checklist, approvals.

An approval records a SHA-256 hash over the company, role, destination, every attachment's bytes
and every response. Approval is valid only while the current packet hashes to the same value, so
any edit — even one made outside the normal edit routes — requires fresh approval."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from .db import DB, jdump, jload, now
from .drafting import PLACEHOLDER_RE, answers_for, current_cover_letter
from .profile import get_profile
from .render import ExportUnavailable, presentation_check, resume_docx, resume_lines, resume_pdf, resume_txt, sha256_file, text_docx, text_pdf
from .tailor import claims_report, current_version

FINAL_STATUSES = ("submitted", "interviewing", "offer", "rejected", "withdrawn", "closed")


def safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s or "").strip("_")[:40] or "x"


def app_dir(cfg, app_id: int) -> Path:
    p = cfg.files_dir / "applications" / str(app_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def build_packet(db: DB, cfg, app_id: int, out_dir: Path) -> dict:
    """Render the packet into out_dir and return its manifest (including the hash)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    job = db.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    ver = current_version(db, app_id)
    prof = get_profile(db)
    base = f"{safe(prof.get('full_name') or 'Candidate')}_{safe(job['company'])}"
    attachments = []
    fmt = app["resume_format"] if app["resume_format"] in ("pdf", "docx") else "pdf"
    if ver:
        rp = out_dir / f"{base}_Resume.{fmt}"
        try:
            (resume_pdf if fmt == "pdf" else resume_docx)(ver["content"], rp)
            attachments.append({"name": rp.name, "kind": "resume", "sha256": sha256_file(rp), "size": rp.stat().st_size})
        except ExportUnavailable as e:  # shown as a blocking checklist item; approval is impossible
            attachments.append({"name": rp.name, "kind": "resume", "sha256": "unavailable", "size": 0, "error": str(e)})
    cl = current_cover_letter(db, app_id)
    if app["include_cover_letter"] and cl:
        paras = [p for p in cl["text"].split("\n\n") if p.strip()]
        cp = out_dir / f"{base}_Cover_Letter.{fmt}"
        try:
            (text_pdf if fmt == "pdf" else text_docx)(f"Cover letter - {job['company']}", paras, cp)
            attachments.append({"name": cp.name, "kind": "cover_letter", "sha256": sha256_file(cp), "size": cp.stat().st_size})
        except ExportUnavailable as e:
            attachments.append({"name": cp.name, "kind": "cover_letter", "sha256": "unavailable", "size": 0, "error": str(e)})
    answers = [a for a in answers_for(db, app_id) if a["include"]]
    responses = [{"question": a["question"], "answer": a["answer"], "status": a["status"]} for a in answers]
    dest = {"kind": app["destination_kind"] or "url", "value": (app["destination"] or "").strip()}
    if dest["kind"] == "email":
        dest["subject"] = app["email_subject"] or ""
        dest["body"] = app["email_body"] or ""
    core = {
        "application_id": app_id, "company": job["company"], "role": job["title"], "destination": dest,
        "attachments": [{k: a[k] for k in ("name", "kind", "sha256")} for a in attachments],
        "responses": [{"question": r["question"], "answer": r["answer"]} for r in responses],
    }
    h = hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {**core, "attachments": attachments, "responses": responses, "hash": h,
            "resume_version_id": ver["id"] if ver else None, "resume_version": ver["version"] if ver else None,
            "cover_letter_version": cl["version"] if (cl and app["include_cover_letter"]) else None,
            "posting_url": job["url"], "apply_url": job["apply_url"] or job["url"]}


def current_packet(db: DB, cfg, app_id: int) -> dict:
    d = app_dir(cfg, app_id) / "preview"
    if d.exists():
        shutil.rmtree(d)
    return build_packet(db, cfg, app_id, d)


def checklist(db: DB, cfg, app_id: int, manifest: dict | None = None) -> list[dict]:
    """Items with ok/blocking flags. Approval requires every blocking item to be ok."""
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    job = db.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    ver = current_version(db, app_id)
    prof = get_profile(db)
    items = []

    def add(label, ok, blocking=True, detail="", anchor=""):
        items.append({"label": label, "ok": bool(ok), "blocking": blocking, "detail": detail, "anchor": anchor})

    add("Tailored resume generated", ver is not None, anchor="resume")
    if manifest is None:
        manifest = current_packet(db, cfg, app_id)
    broken = [x for x in (manifest or {}).get("attachments", []) if x.get("error")]
    add("Attachment files can be created", not broken, detail=broken[0]["error"] if broken else "", anchor="destination")
    add("Name and email in your profile", prof.get("full_name") and prof.get("email"), detail="Profile → Contact", anchor="resume")
    if ver:
        cr = claims_report(db, ver["content"])
        add("Every resume claim links to a confirmed fact", not cr["blocking"],
            detail=f"{len(cr['blocking'])} item(s) link to facts that are no longer confirmed" if cr["blocking"] else f"{cr['linked']}/{cr['total']} items linked", anchor="resume")
        warn = [i for i in cr["issues"] if i["severity"] == "warn"]
        add("Edited claims match your facts", not warn, blocking=False,
            detail=f"{len(warn)} item(s) have numbers or wording not found in linked facts" if warn else "", anchor="resume")
        exc = ver["content"].get("excluded_unconfirmed", 0)
        add("Unconfirmed facts left out", exc == 0, blocking=False,
            detail=f"{exc} item(s) from your master resume excluded until you confirm them in Profile" if exc else "", anchor="changes")
    from .ats import latest_result
    ats = latest_result(db, app_id)
    if ats is None:
        add("ATS check run", False, blocking=False, detail="Run the ATS check", anchor="ats")
    else:
        lab = ats["status_label"] + (" (resume changed since — re-run)" if ats["stale"] else "")
        add("ATS check run", not ats["stale"], blocking=False, detail=lab, anchor="ats")
    openq = db.val("SELECT COUNT(*) FROM questions WHERE application_id = ? AND status = 'open'", app_id)
    add("Questions to strengthen bullets answered or dismissed", openq == 0, blocking=False,
        detail=f"{openq} open — optional, but stronger bullets need verified details" if openq else "", anchor="questions")
    cl = current_cover_letter(db, app_id)
    if app["cover_letter_required"] and not app["include_cover_letter"]:
        add("Cover letter included (posting asks for one)", False, detail="Turn on the cover letter", anchor="cover")
    if app["include_cover_letter"]:
        add("Cover letter written", cl is not None, anchor="cover")
        if cl:
            ph = PLACEHOLDER_RE.findall(cl["text"])
            add("Cover letter has no [[ADD]] placeholders", not ph, detail=f"{len(ph)} placeholder(s) to complete" if ph else "", anchor="cover")
    answers = [a for a in answers_for(db, app_id) if a["include"]]
    pend = [a for a in answers if a["status"] == "pending" or not (a["answer"] or "").strip()]
    ph = [a for a in answers if a["has_placeholder"]]
    add("Screening answers complete", not pend,
        detail=(f"{len(pend)} unresolved: " + "; ".join(a["question"][:60] for a in pend[:3])) if pend else f"{len(answers)} answer(s)", anchor="answers")
    add("Screening answers have no [[ADD]] placeholders", not ph, detail=f"{len(ph)} to complete" if ph else "", anchor="answers")
    dest_ok, dest_detail = destination_ok(app)
    add("Application destination set", dest_ok, detail=dest_detail, anchor="destination")
    fit = jload(job["fit"], {}) or {}
    if fit.get("blockers") or fit.get("dealbreakers"):
        add("No eligibility conflicts or deal-breakers", False, blocking=False,
            detail="; ".join((fit.get("blockers") or []) + [f"Deal-breaker: {d}" for d in fit.get("dealbreakers") or []]), anchor="fit")
    dup = duplicate_submission(db, app_id)
    add("Not already submitted to this posting", dup is None, detail=dup or "", anchor="submit")
    return items


def destination_ok(app: dict) -> tuple[bool, str]:
    kind = app["destination_kind"] or "url"
    val = (app["destination"] or "").strip()
    if kind == "email":
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", val):
            return False, "Enter the employer's application email address"
        if not (app["email_subject"] or "").strip() or not (app["email_body"] or "").strip():
            return False, "Add an email subject and body"
        return True, f"Email to {val}"
    if kind == "sandbox":
        return True, "Local sandbox (testing only)"
    if not re.match(r"^https?://", val, re.I):
        return False, "Enter the official application URL"
    return True, val


def duplicate_submission(db: DB, app_id: int) -> str | None:
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    job = db.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    if app["status"] in FINAL_STATUSES:
        return "This application is already marked submitted."
    rows = db.all(
        "SELECT a.id, j.title, j.company FROM applications a JOIN jobs j ON j.id = a.job_id "
        "WHERE a.id != ? AND a.status IN ('submitted','interviewing','offer','rejected','withdrawn','closed') "
        "AND ((j.canonical_url IS NOT NULL AND j.canonical_url = ?) OR j.desc_hash = ?)",
        app_id, job["canonical_url"], job["desc_hash"])
    if rows:
        return f"Application #{rows[0]['id']} to the same posting was already submitted."
    return None


# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------

class ApprovalError(Exception):
    pass


def active_approval(db: DB, app_id: int) -> dict | None:
    a = db.one("SELECT * FROM approvals WHERE kind = 'application' AND application_id = ? AND invalidated_at IS NULL ORDER BY id DESC LIMIT 1", app_id)
    if a:
        a["snapshot"] = jload(a["snapshot"], {})
    return a


def approval_state(db: DB, cfg, app_id: int, manifest: dict | None = None) -> dict:
    a = active_approval(db, app_id)
    if not a:
        return {"valid": False, "approval": None, "reason": "Not approved yet."}
    m = manifest or current_packet(db, cfg, app_id)
    if m["hash"] != a["packet_hash"]:
        invalidate(db, app_id, "Packet changed after approval (detected by hash check).")
        return {"valid": False, "approval": None, "reason": "The packet changed after approval. Review and approve again."}
    return {"valid": True, "approval": a, "reason": ""}


def approve(db: DB, cfg, app_id: int, shown_hash: str) -> dict:
    blockers = [i for i in checklist(db, cfg, app_id) if i["blocking"] and not i["ok"]]
    if blockers:
        raise ApprovalError("Resolve these before approving: " + "; ".join(b["label"] for b in blockers))
    staging = Path(tempfile.mkdtemp(dir=app_dir(cfg, app_id)))
    try:
        m = build_packet(db, cfg, app_id, staging)
        if m["hash"] != shown_hash:
            raise ApprovalError("The packet changed since you opened the approval screen. Review it again.")
        with db.tx():
            invalidate(db, app_id, "Superseded by a new approval.", record=False)
            aid = db.run("INSERT INTO approvals (kind, application_id, packet_hash, snapshot, approved_at) VALUES (?,?,?,?,?)",
                         "application", app_id, m["hash"], jdump(m), now())
            final = app_dir(cfg, app_id) / f"approved_{aid}"
            if final.exists():
                shutil.rmtree(final)
            shutil.move(str(staging), str(final))
            db.run("UPDATE approvals SET files_dir = ? WHERE id = ?", str(final), aid)
            db.run("UPDATE applications SET status = 'approved', updated_at = ? WHERE id = ?", now(), app_id)
            log_event(db, app_id, "approval", f"Approved packet {m['hash'][:12]} ({len(m['attachments'])} attachment(s), {len(m['responses'])} response(s)).")
        return active_approval(db, app_id)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def invalidate(db: DB, app_id: int, reason: str, record: bool = True) -> bool:
    n = db.conn.execute("UPDATE approvals SET invalidated_at = ?, invalidated_reason = ? WHERE kind = 'application' AND application_id = ? "
                        "AND invalidated_at IS NULL", (now(), reason, app_id)).rowcount
    if n:
        db.run("UPDATE applications SET status = 'in_review', updated_at = ? WHERE id = ? AND status = 'approved'", now(), app_id)
        if record:
            log_event(db, app_id, "approval_invalidated", reason)
    return bool(n)


def verify_approved_files(approval: dict) -> list[str]:
    """Return names of approved attachments whose bytes no longer match the approval."""
    bad = []
    d = Path(approval["files_dir"] or "")
    for a in approval["snapshot"].get("attachments", []):
        p = d / a["name"]
        if not p.exists() or sha256_file(p) != a["sha256"]:
            bad.append(a["name"])
    return bad


def log_event(db: DB, app_id: int, kind: str, text: str, due_date: str | None = None) -> int:
    return db.run("INSERT INTO events (application_id, kind, text, due_date, created_at) VALUES (?,?,?,?,?)",
                  app_id, kind, text, due_date, now())


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def answers_markdown(job: dict, responses: list[dict]) -> str:
    out = [f"# Screening answers — {job['title']} at {job['company']}", ""]
    for r in responses:
        out += [f"**{r['question']}**", "", r["answer"] or "_(unresolved)_", ""]
    return "\n".join(out)


def export_zip(db: DB, cfg, app_id: int, use_approved: bool = True) -> tuple[Path, bool]:
    """Zip the approved packet if there is a valid approval, else the current draft (clearly labeled)."""
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    job = db.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    state = approval_state(db, cfg, app_id) if use_approved else {"valid": False}
    if state["valid"]:
        m = state["approval"]["snapshot"]
        src = Path(state["approval"]["files_dir"])
        label = "APPROVED"
    else:
        m = current_packet(db, cfg, app_id)
        src = app_dir(cfg, app_id) / "preview"
        label = "DRAFT_NOT_APPROVED"
    ver = current_version(db, app_id)
    out = app_dir(cfg, app_id) / f"packet_{safe(job['company'])}_{label}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for a in m["attachments"]:
            if not a.get("error"):
                z.write(src / a["name"], a["name"])
        z.writestr("screening_answers.md", answers_markdown(job, m["responses"]))
        if ver:
            z.writestr("resume_plain_text.txt", resume_txt(ver["content"]))
        z.writestr("original_posting.txt", f"{job['title']} — {job['company']}\n{job.get('url') or ''}\n\n{job['description']}")
        z.writestr("manifest.json", json.dumps({**m, "status": label}, indent=2, ensure_ascii=False))
    return out, state["valid"]


def presentation_for(db: DB, cfg, app_id: int) -> dict | None:
    ver = current_version(db, app_id)
    if not ver:
        return None
    problems = []
    with tempfile.TemporaryDirectory(dir=app_dir(cfg, app_id)) as td:
        pdf = dx = None
        try:
            pdf = resume_pdf(ver["content"], Path(td) / "r.pdf")
        except ExportUnavailable as e:
            problems.append({"label": "PDF export", "ok": False, "detail": str(e)})
        try:
            dx = resume_docx(ver["content"], Path(td) / "r.docx")
        except ExportUnavailable as e:
            problems.append({"label": "Word (DOCX) export", "ok": False, "detail": str(e)})
        try:
            res = presentation_check(ver["content"], pdf, dx)
        except ExportUnavailable as e:  # e.g. pypdf missing for the page count
            res = presentation_check(ver["content"], None, dx)
            problems.append({"label": "Length", "ok": False, "detail": str(e)})
        res["checks"] = problems + res["checks"]
        return res
