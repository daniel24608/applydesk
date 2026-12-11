"""Web routes. Thin layer over the service modules."""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for)

from . import airewrite as AI
from . import ats as ATS
from . import drafting as D
from . import final_resume as F
from . import jobs as J
from . import linkpolicy as LP
from . import llm as L
from . import packet as K
from . import profile as P
from . import submit as S
from . import textailor as TX
from . import texresume as TR
from . import workflow as W
from .db import jdump, jload, now
from .jd import parse_jd
from .tailor import claims_report, current_version, iter_bullets, rubric_report

bp = Blueprint("main", __name__)
log = logging.getLogger("applydesk.web")


def db():
    return current_app.get_db()


def cfg():
    return current_app.config["APPLYDESK"]


def form_bool(name: str) -> bool:
    return request.form.get(name) in ("on", "1", "true", "yes")


def back(default: str):
    return redirect(request.form.get("next") or default)


def refresh_fit():
    """Fit depends on confirmed facts and saved answers; re-rank whenever they change."""
    J.rescore_all(db())


@bp.app_context_processor
def inject():
    try:
        pc = P.pending_counts(db())
    except Exception:
        pc = {"facts": 0, "experiences": 0}
    return {"pending_counts": pc, "jload": jload, "app_cfg": cfg()}


@bp.app_template_filter("dt")
def fmt_dt(v):
    if not v:
        return ""
    return v.replace("T", " ")[:16] + " UTC"


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@bp.route("/")
def dashboard():
    d = db()
    recent = d.all("SELECT a.id, j.title, j.company FROM applications a JOIN jobs j ON j.id=a.job_id "
                   "ORDER BY a.updated_at DESC, a.id DESC LIMIT 10")
    return render_template("tailoring.html", master=P.current_master(d), recent=recent)


@bp.get("/tailoring/<int:aid>")
def tailoring(aid):
    d = db()
    job = d.one("SELECT j.* FROM jobs j JOIN applications a ON j.id=a.job_id WHERE a.id=?", aid) or abort(404)
    master = P.current_master(d)
    tex = bool(TX.master_tex(master))
    try:
        prompt = TX.build_prompt(d, cfg(), aid) if tex else AI.build_prompt(d, aid)
    except (TX.TailorTexError, AI.RewriteError) as exc:
        prompt = ""
        flash(str(exc), "warn")
    return render_template("tailoring.html", aid=aid, job=job, prompt=prompt, tex=tex, master=master,
                           claude_code=AI.claude_code_status(cfg()), llm_on=bool(cfg().anthropic_api_key))


@bp.get("/workspace")
def workspace():
    d = db()
    S.recover_stale(d)
    master = P.current_master(d)
    prefs = P.get_preferences(d)
    setup = [
        {"label": "Upload your master resume", "done": bool(master), "url": url_for("main.profile")},
        {"label": "Review and confirm your facts", "done": bool(d.val("SELECT COUNT(*) FROM facts WHERE status='confirmed'")) and not P.pending_counts(d)["experiences"],
         "url": url_for("main.profile")},
        {"label": "Set job preferences", "done": bool(prefs["target_titles"]), "url": url_for("main.preferences")},
        {"label": "Save reusable screening answers", "done": bool(d.val("SELECT COUNT(*) FROM answer_bank WHERE confirmed=1")), "url": url_for("main.answers")},
        {"label": "Import a job", "done": bool(d.val("SELECT COUNT(*) FROM jobs")), "url": url_for("main.jobs")},
    ]
    counts = {r["status"]: r["n"] for r in d.all("SELECT status, COUNT(*) AS n FROM applications GROUP BY status")}
    top_jobs = [j for j in J.list_jobs(d) if not j["app_id"]][:5]
    attention = d.all("SELECT a.*, j.title, j.company FROM applications a JOIN jobs j ON j.id = a.job_id "
                      "WHERE a.status IN ('submitting','submission_unknown','approved','in_review') ORDER BY a.updated_at DESC LIMIT 10")
    due = d.all("SELECT e.*, j.title, j.company FROM events e JOIN applications a ON a.id = e.application_id JOIN jobs j ON j.id = a.job_id "
                "WHERE e.due_date IS NOT NULL AND e.done = 0 ORDER BY e.due_date LIMIT 10")
    return render_template("dashboard.html", setup=setup, counts=counts, top_jobs=top_jobs, attention=attention, due=due)


# ---------------------------------------------------------------------------
# Profile & facts
# ---------------------------------------------------------------------------

@bp.route("/profile")
def profile():
    d = db()
    master = P.current_master(d)
    exps = d.all("SELECT * FROM experiences WHERE status NOT IN ('rejected', 'retired') ORDER BY position, id")
    for e in exps:
        e["warnings"] = P.parse_warnings(e)
    facts = d.all("SELECT * FROM facts WHERE status NOT IN ('rejected', 'retired') ORDER BY position, id")
    by_exp: dict = {}
    loose: dict = {}
    superseded = {f["supersedes_id"] for f in facts if f["supersedes_id"] and f["status"] == "confirmed"}
    for f in facts:
        f["superseded"] = f["id"] in superseded
        if f["experience_id"]:
            by_exp.setdefault(f["experience_id"], []).append(f)
        else:
            loose.setdefault(f["category"] or "other", []).append(f)
    revisions = [f for f in facts if f["supersedes_id"] and f["status"] == "pending"]
    retired = P.retired_by_upload(d, master["id"]) if master else 0
    counts = {"pending": sum(1 for f in facts if f["status"] == "pending") + sum(1 for e in exps if e["status"] == "pending"),
              "all": len(facts) + len(exps)}
    return render_template("profile.html", prof=P.get_profile(d), master=master, exps=exps, by_exp=by_exp, loose=loose,
                           revisions=revisions, fact_by_id={f["id"]: f for f in facts}, retired=retired, counts=counts)


@bp.post("/profile/contact")
def profile_contact():
    P.save_profile(db(), **{k: request.form.get(k, "") for k in ("full_name", "email", "phone", "location", "links",
                                                                 "bank_hidden_links")})
    flash("Contact details saved.", "ok")
    return redirect(url_for("main.profile"))


@bp.post("/profile/resume")
def profile_resume():
    f = request.files.get("resume")
    if not f or not f.filename:
        flash("Choose a resume file to upload.", "error")
        return redirect(url_for("main.profile"))
    suffix = Path(f.filename).suffix.lower()
    if suffix not in (".tex", ".docx", ".pdf", ".txt", ".md"):
        flash("Upload a .tex, .docx, .pdf, .txt or .md file.", "error")
        return redirect(url_for("main.profile"))
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / ("upload" + suffix)
        f.save(p)
        from .resume_parser import PDFReadError
        try:
            mode = "add" if request.form.get("mode") == "add" else "replace"
            res = P.import_master_resume(db(), cfg().files_dir, p, f.filename, mode=mode,
                                         keep_manual=request.form.get("drop_manual") != "1")
        except PDFReadError as e:
            log.warning("resume import failed: every PDF reader errored")
            flash("Your PDF couldn't be read because the PDF libraries on this computer failed — the file itself is "
                  "probably fine. In the ApplyDesk folder run:  pip install -r requirements.txt  (in the same Python "
                  "environment you start ApplyDesk with), then upload again. For details run:  "
                  "python scripts/diagnose_pdf.py your_resume.pdf.  Errors: " + str(e), "error")
            return redirect(url_for("main.profile"))
        except TR.TexParseError as e:
            flash(f"Couldn't read that LaTeX file: {e} Upload a PDF of it instead, or use Jake's resume template macros.", "error")
            return redirect(url_for("main.profile"))
        except P.EmptyResumeError as e:
            for n in e.notes:
                flash(n, "warn")
            flash("Nothing could be read from that file, so your existing profile was left unchanged.", "error")
            return redirect(url_for("main.profile"))
        except Exception as e:
            log.warning("resume import failed: %s", e.__class__.__name__)
            flash(f"Couldn't read that resume ({e.__class__.__name__}). Try a DOCX or plain-text version.", "error")
            return redirect(url_for("main.profile"))
    refresh_fit()
    if suffix == ".tex":
        flash(f"Imported your LaTeX master: {res['experiences_created']} new entr(ies) and {res['facts_created']} new bullet(s) and "
              "alternate wordings, confirmed because you wrote them as your source of truth. Tailored resumes will use your "
              "own template and fit on one page.", "ok")
        for n in res["layout_notes"]:
            flash(n, "warn")
        return redirect(url_for("main.profile"))
    msg = (f"Imported. {res['facts_created']} new fact(s) and {res['experiences_created']} new entr(ies) are waiting for your review"
           + (f"; {res['facts_linked']} matched items you already had kept their status." if res["facts_linked"] else "."))
    if res["experiences_updated"]:
        msg += f" {res['experiences_updated']} entr(ies) had new dates or location and are back to pending for a quick check."
    gone = res["facts_retired"] + res["experiences_retired"]
    if gone:
        msg += f" Removed {gone} item(s) from your previous resume that aren't in this one — you can restore them below."
    flash(msg, "ok")
    for n in res["layout_notes"]:
        flash(n, "warn")
    return redirect(url_for("main.profile"))


@bp.get("/profile/resume/original")
def profile_resume_original():
    m = P.current_master(db())
    if not m:
        abort(404)
    path = Path(m["file_path"])
    if not path.exists():  # a database copied from another computer keeps that computer's folder; the file moved with it
        path = cfg().files_dir / "master" / path.name
    if not path.exists():
        abort(404)
    return send_file(path, as_attachment=True, download_name=m["filename"])


@bp.post("/profile/restore/<int:mid>")
def profile_restore(mid):
    n = P.restore_retired(db(), mid)
    refresh_fit()
    flash(f"Restored {n} item(s) from your previous resume.", "ok")
    return redirect(url_for("main.profile"))


@bp.post("/profile/bulk")
def profile_bulk():
    d = db()
    fids = [int(x) for x in request.form.getlist("fact_ids") if x.isdigit()]
    eids = [int(x) for x in request.form.getlist("exp_ids") if x.isdigit()]
    action = request.form.get("action")
    if not fids and not eids:
        flash("Select at least one item first.", "warn")
        return redirect(url_for("main.profile"))
    if action == "remove":
        P.remove_items(d, fids, eids)
        flash(f"Removed {len(fids)} fact(s) and {len(eids)} entr(ies)" + (" with their facts." if eids else "."), "ok")
    elif action == "confirm":
        for e in eids:
            P.confirm_experience(d, e)
        for f in fids:
            P.confirm_fact(d, f)
        flash(f"Confirmed {len(fids) + len(eids)} item(s).", "ok")
    refresh_fit()
    return redirect(url_for("main.profile"))


@bp.post("/profile/clear")
def profile_clear():
    scope = "all" if request.form.get("scope") == "all" else "pending"
    n = P.clear_profile(db(), scope)
    refresh_fit()
    flash(f"Removed {n} item(s)." + (" Contact details, preferences and saved screening answers were kept." if scope == "all" else ""), "ok")
    return redirect(url_for("main.profile"))


@bp.post("/facts/<int:fid>/<action>")
def fact_action(fid, action):
    d = db()
    if action == "confirm":
        P.confirm_fact(d, fid)
    elif action == "reject":
        P.reject_fact(d, fid)
    elif action == "edit":
        P.edit_fact(d, fid, request.form.get("text", ""))
        flash("Fact updated — confirm the new wording when it's right.", "ok")
    elif action == "confirm_edit":
        P.edit_fact(d, fid, request.form.get("text", ""))
        P.confirm_fact(d, fid)
    else:
        abort(404)
    refresh_fit()
    return back(url_for("main.profile") + f"#fact-{fid}")


@bp.post("/facts/new")
def fact_new():
    text = request.form.get("text", "").strip()
    if text:
        exp = request.form.get("experience_id")
        fid = P.add_fact(db(), text, request.form.get("category") or ("accomplishment" if exp else "skill"),
                         int(exp) if exp else None, source="user", status="pending",
                         group_label=request.form.get("group_label") or None)
        flash("Fact added as pending. Confirm it when you've checked it.", "ok")
        return back(url_for("main.profile") + f"#fact-{fid}")
    return back(url_for("main.profile"))


@bp.post("/facts/confirm-all")
def facts_confirm_all():
    d = db()
    scope = request.form.get("experience_id")
    if scope:
        d.run("UPDATE facts SET status='confirmed', confirmed_at=? WHERE status='pending' AND experience_id=? AND supersedes_id IS NULL", now(), int(scope))
        P.confirm_experience(d, int(scope))
    else:
        d.run("UPDATE facts SET status='confirmed', confirmed_at=? WHERE status='pending' AND supersedes_id IS NULL AND source='resume_import'", now())
        d.run("UPDATE experiences SET status='confirmed', confirmed_at=? WHERE status='pending'", now())
    refresh_fit()
    flash("Confirmed. Revisions proposed from your answers still need individual review.", "ok")
    return back(url_for("main.profile"))


@bp.post("/experiences/<int:eid>/<action>")
def experience_action(eid, action):
    d = db()
    if action == "confirm":
        P.confirm_experience(d, eid)
    elif action == "edit":
        P.update_experience(d, eid, **{k: request.form.get(k) for k in ("title", "org", "location", "start_date", "end_date")})
        if form_bool("confirm"):
            P.confirm_experience(d, eid)
    elif action == "reject":
        P.reject_experience(d, eid)
    elif action == "merge_up":
        try:
            eid = P.merge_into_previous(d, eid)
            flash("Merged into the entry above. The joined bullet is back to pending — check its wording.", "ok")
        except ValueError as e:
            flash(str(e), "warn")
    else:
        abort(404)
    refresh_fit()
    return back(url_for("main.profile") + f"#exp-{eid}")


@bp.route("/profile/answers", methods=["GET", "POST"])
def answers():
    d = db()
    if request.method == "POST":
        for key in request.form:
            if key.startswith("ans-"):
                k = key[4:]
                P.save_answer(d, k, request.form[key])
        if request.form.get("new_key") and request.form.get("new_answer"):
            P.save_answer(d, request.form["new_key"].strip().lower().replace(" ", "_"), request.form["new_answer"],
                          request.form.get("new_question") or request.form["new_key"])
        if request.form.get("eq_mine") and request.form.get("eq_theirs"):
            d.run("INSERT INTO term_equivalences (my_term, employer_term, created_at) VALUES (?,?,?)",
                  request.form["eq_mine"].strip(), request.form["eq_theirs"].strip(), now())
        for key in request.form:
            if key.startswith("eqdel-"):
                d.run("DELETE FROM term_equivalences WHERE id = ?", int(key[6:]))
        refresh_fit()
        flash("Saved.", "ok")
        return redirect(url_for("main.answers"))
    return render_template("answers.html", bank=P.answer_bank(d), eqs=d.all("SELECT * FROM term_equivalences ORDER BY id"))


@bp.route("/preferences", methods=["GET", "POST"])
def preferences():
    d = db()
    if request.method == "POST":
        f = request.form
        P.save_preferences(d, f.get("target_titles"), f.get("seniority"), f.get("locations"), f.get("remote_pref"),
                           f.get("dealbreakers"), f.get("avoid_words"), f.get("min_salary"))
        n = J.rescore_all(d)
        flash(f"Preferences saved. Re-ranked {n} job(s).", "ok")
        return redirect(url_for("main.preferences"))
    return render_template("preferences.html", prefs=P.get_preferences(d))


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

@bp.route("/jobs")
def jobs():
    d = db()
    show = request.args.get("show") == "all"
    return render_template("jobs.html", jobs=J.list_jobs(d, include_archived=show), show_all=show,
                           sources=d.all("SELECT * FROM job_sources ORDER BY id"), feeds=J.FEEDS,
                           prefill_url=request.args.get("url", ""))


@bp.post("/jobs/paste")
def jobs_paste():
    f = request.form
    simple = f.get("workflow") == "tailoring"
    if simple and not P.current_master(db()):
        flash("Upload your master resume first.", "warn")
        return redirect(url_for("main.dashboard"))
    try:
        jid, created, msg = J.add_job(db(), title=f.get("title", ""), company=f.get("company", ""), description=f.get("description", ""),
                                      url=f.get("url") or None, location=f.get("location", ""))
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("main.dashboard" if simple else "main.jobs"))
    if simple:
        supplied_title = f.get("title", "").strip()
        saved = db().one("SELECT title FROM jobs WHERE id=?", jid)
        if supplied_title and saved["title"].lower().strip(" :") in {"responsibilities", "qualifications", "requirements", "untitled role", "about the role"}:
            db().run("UPDATE jobs SET title=? WHERE id=?", supplied_title, jid)
            J.reparse_job(db(), jid)
        aid = W.create_application(db(), cfg(), jid)
        return redirect(url_for("main.tailoring", aid=aid))
    flash(msg, "ok" if created else "warn")
    return redirect(url_for("main.job", jid=jid))


@bp.post("/jobs/url")
def jobs_url():
    url = request.form.get("url", "").strip()
    try:
        jid, created, msg = J.import_url(db(), url, cfg().http_timeout)
    except (J.ImportError_, ValueError) as e:
        flash(f"{e}", "warn")
        return redirect(url_for("main.jobs", url=url) + "#paste")
    flash(msg, "ok" if created else "warn")
    return redirect(url_for("main.job", jid=jid))


@bp.post("/jobs/sources")
def jobs_sources():
    d = db()
    f = request.form
    if f.get("delete"):
        d.run("DELETE FROM job_sources WHERE id = ?", int(f["delete"]))
    elif f.get("kind") in J.FEEDS and f.get("identifier", "").strip():
        d.run("INSERT INTO job_sources (kind, identifier, label, enabled) VALUES (?,?,?,1)",
              f["kind"], f["identifier"].strip(), f.get("label", "").strip() or f["identifier"].strip())
        flash("Source added.", "ok")
    return redirect(url_for("main.jobs") + "#feeds")


@bp.post("/jobs/sources/run")
def jobs_sources_run():
    d = db()
    prefs = P.get_preferences(d)
    msgs = []
    for s in d.all("SELECT * FROM job_sources WHERE enabled = 1"):
        r = J.run_source(d, s, prefs["target_titles"], cfg().http_timeout)
        msgs.append(f"{s['label']}: " + (f"{r['created']} new, {r['duplicates']} duplicate, {r['skipped']} not matching titles" if r["ok"] else r["error"]))
    flash(" · ".join(msgs) or "No sources configured.", "ok")
    return redirect(url_for("main.jobs"))


@bp.route("/jobs/<int:jid>")
def job(jid):
    d = db()
    j = d.one("SELECT * FROM jobs WHERE id = ?", jid) or abort(404)
    app = d.one("SELECT * FROM applications WHERE job_id = ?", jid)
    return render_template("job.html", job=j, parsed=jload(j["parsed"], {}), fit=jload(j["fit"], {}) or {}, app=app)


@bp.post("/jobs/<int:jid>/<action>")
def job_action(jid, action):
    d = db()
    if action == "rescore":
        J.score_job(d, jid)
        flash("Fit re-assessed with your current profile.", "ok")
    elif action == "edit":
        f = request.form
        d.run("UPDATE jobs SET title=?, company=?, location=?, apply_url=?, updated_at=? WHERE id=?",
              f.get("title", ""), f.get("company", ""), f.get("location", ""), f.get("apply_url") or None, now(), jid)
        J.reparse_job(d, jid)
        flash("Job details updated.", "ok")
    elif action == "archive":
        d.run("UPDATE jobs SET status = 'archived' WHERE id = ?", jid)
        flash("Archived.", "ok")
        return redirect(url_for("main.jobs"))
    elif action == "unarchive":
        d.run("UPDATE jobs SET status = 'new' WHERE id = ?", jid)
    elif action == "apply":
        aid = W.create_application(d, cfg(), jid)
        return redirect(url_for("main.application", aid=aid))
    else:
        abort(404)
    return redirect(url_for("main.job", jid=jid))


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------

@bp.route("/applications")
def applications():
    d = db()
    S.recover_stale(d)
    rows = d.all("SELECT a.*, j.title, j.company, j.fit_score, (SELECT MAX(version) FROM resume_versions r WHERE r.application_id = a.id) AS rv, "
                 "(SELECT MAX(due_date) FROM events e WHERE e.application_id = a.id AND e.done = 0 AND e.due_date IS NOT NULL) AS next_due "
                 "FROM applications a JOIN jobs j ON j.id = a.job_id ORDER BY a.updated_at DESC")
    return render_template("applications.html", apps=rows)


def _ai_ctx(d, aid: int) -> dict:
    try:
        prompt, prompt_error = AI.build_prompt(d, aid), ""
    except AI.RewriteError as e:
        prompt, prompt_error = "", str(e)
    return {"pending": AI.pending(d, aid), "claude_code": AI.claude_code_status(cfg()), "prompt": prompt, "prompt_error": prompt_error}


def _tex_ctx(d, aid: int, ver, parsed, job=None) -> dict:
    """Context for the tailored-PDF card: AI tailoring, polish, keyword coverage and render status."""
    master = P.current_master(d)
    tex = TX.master_tex(master)
    out = {"is_tex": bool(tex), "claude_code": AI.claude_code_status(cfg()), "engine": TR.engine_name(cfg().latex_cmd),
           "prompt": "", "polish_prompt": None, "keywords": None, "content_tex": bool(ver and ver["content"].get("tex"))}
    if tex:
        try:
            out["prompt"] = TX.build_prompt(d, cfg(), aid)
        except TX.TailorTexError as e:
            out["prompt_error"] = str(e)
        if ver and ver["content"].get("tex"):
            out["polish_prompt"] = TX.polish_prompt(ver["content"], tex)
    if ver:
        out["keywords"] = TX.keyword_report(ver["content"], parsed, tex)
        out["ready"] = TX.readiness(ver["content"], job or {}, parsed, tex)
    return out


def _app_ctx(aid: int) -> dict:
    d = db()
    S.recover_stale(d)
    app = d.one("SELECT * FROM applications WHERE id = ?", aid) or abort(404)
    job = d.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    parsed = jload(job["parsed"], {})
    fit = jload(job["fit"], {}) or {}
    ver = current_version(d, aid)
    ats = ATS.latest_result(d, aid)
    final_resume, _ = F.prepared(cfg(), app, ver) if ver else (None, None)
    manifest = K.current_packet(d, cfg(), aid)
    state = K.approval_state(d, cfg(), aid, manifest)
    pres = K.presentation_for(d, cfg(), aid)
    fact_rows = {f["id"]: f for f in d.all("SELECT id, text, status FROM facts")}
    return {
        "app": d.one("SELECT * FROM applications WHERE id = ?", aid), "job": job, "parsed": parsed, "fit": fit, "ver": ver,
        "versions": d.all("SELECT id, version, origin, created_at FROM resume_versions WHERE application_id = ? ORDER BY version DESC", aid),
        "ats": ats, "final_resume": final_resume, "claims": claims_report(d, ver["content"]) if ver else None,
        "rubric": rubric_report(d, aid, ver["content"], parsed, ats, pres) if ver else [], "presentation": pres,
        "questions": d.all("SELECT q.*, f.text AS fact_text, nf.text AS new_text, nf.status AS new_status FROM questions q "
                           "LEFT JOIN facts f ON f.id = q.fact_id LEFT JOIN facts nf ON nf.id = q.created_fact_id "
                           "WHERE q.application_id = ? ORDER BY q.status = 'dismissed', q.id", aid),
        "cover": D.current_cover_letter(d, aid), "answers": D.answers_for(d, aid),
        "checklist": K.checklist(d, cfg(), aid, manifest), "manifest": manifest, "approval": state,
        "submissions": S.for_app(d, aid), "methods": S.available_methods(cfg(), app),
        "events": d.all("SELECT * FROM events WHERE application_id = ? ORDER BY id DESC", aid),
        "messages": _messages(d, aid),
        "facts": fact_rows, "llm_on": bool(cfg().anthropic_api_key), "ai": _ai_ctx(d, aid), "statuses": W.TRACKING_STATUSES,
        "tx": _tex_ctx(d, aid, ver, parsed, job), "links": LP.decision(d, aid),
        "cl_numbers": D.cover_letter_numbers_check(d, D.current_cover_letter(d, aid)["text"]) if D.current_cover_letter(d, aid) else [],
    }


def _messages(d, aid):
    rows = d.all("SELECT * FROM messages WHERE application_id = ? ORDER BY id DESC", aid)
    for m in rows:
        S.message_approval(d, m["id"])  # invalidates if changed
        m.update(d.one("SELECT status, detail FROM messages WHERE id = ?", m["id"]))
        m["hash_for_approval"] = S.message_hash(m)
    return rows


@bp.route("/applications/<int:aid>")
def application(aid):
    return render_template("application.html", **_app_ctx(aid))


@bp.get("/applications/<int:aid>/final-resume/<int:vid>")
def app_final_resume(aid, vid):
    d = db()
    app = d.one("SELECT * FROM applications WHERE id = ?", aid) or abort(404)
    version = current_version(d, aid)
    if not version or version["id"] != vid:
        abort(404)
    report, path = F.prepared(cfg(), app, version)
    if not path:
        abort(404)
    if request.args.get("dl") == "1":
        response = send_file(path, as_attachment=True, download_name=path.name)
    else:
        job = d.one("SELECT title, company FROM jobs WHERE id = ?", app["job_id"])
        response = current_app.make_response(render_template("final_resume.html", app=app, job=job, ver=version,
            final_resume=report, start_download=request.args.get("download") == "1"))
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/applications/<int:aid>/resume")
def app_resume(aid):
    d = db()
    action = request.form.get("action", "save")
    if action == "regenerate":
        W.retailor(d, cfg(), aid)
        flash("Regenerated from your current confirmed facts.", "ok")
    elif action == "fit":
        raw = (request.form.get("page_target") or "").strip()
        target = int(raw) if raw.isdigit() and 1 <= int(raw) <= 5 else None
        W.edit_resume(d, aid, request.form.to_dict())  # keep unsaved edits, then fit
        if W.fit_resume(d, aid, target):
            flash("Refitted to the page limit as a new version. Any prior approval was cleared. See “Changes” for what was left out.", "ok")
        else:
            flash("Already fits; nothing changed.", "ok")
    else:
        before = d.val("SELECT MAX(id) FROM resume_versions WHERE application_id = ?", aid)
        vid = W.edit_resume(d, aid, request.form.to_dict())
        flash("Saved as a new version. Any prior approval was cleared." if vid != before else "No changes.", "ok")
    return redirect(url_for("main.application", aid=aid) + "#resume")


@bp.post("/applications/<int:aid>/portfolio-link")
def app_portfolio_link(aid):
    choice = request.form.get("choice", "auto")
    if choice not in LP.CHOICES:
        abort(400)
    vid = LP.set_choice(db(), aid, choice)
    flash("Saved as a new resume version. Any prior approval was cleared." if vid else "Saved.", "ok")
    return redirect(url_for("main.application", aid=aid) + "#resume")


@bp.get("/applications/<int:aid>/resume.pdf")
def app_resume_pdf(aid):
    """The current resume version as a PDF, inline for the preview (or as a download with ?dl=1)."""
    from .render import resume_pdf
    d = db()
    ver = current_version(d, aid) or abort(404)
    app = d.one("SELECT * FROM applications WHERE id = ?", aid)
    job = d.one("SELECT title FROM jobs WHERE id = ?", app["job_id"])
    out = K.app_dir(cfg(), aid) / "preview-pdf"
    out.mkdir(parents=True, exist_ok=True)
    _, checked = F.prepared(cfg(), app, ver)
    p = checked if checked and checked.suffix == ".pdf" else resume_pdf(ver["content"], out / f"resume-v{ver['version']}.pdf")
    download = TX.resume_filename(ver["content"].get("contact", {}).get("name") or "", job.get("title") or "")
    r = send_file(p, mimetype="application/pdf", as_attachment=request.args.get("dl") == "1", download_name=download,
                  max_age=0)
    r.headers["Cache-Control"] = "no-store"
    return r


@bp.get("/applications/<int:aid>/resume-page-<int:page>.png")
def app_resume_png(aid, page):
    """One page of the current resume PDF as an image, so the preview shows in every browser."""
    import io
    from .render import resume_pdf
    d = db()
    ver = current_version(d, aid) or abort(404)
    out = K.app_dir(cfg(), aid) / "preview-pdf"
    out.mkdir(parents=True, exist_ok=True)
    app = d.one("SELECT * FROM applications WHERE id = ?", aid)
    report, checked = F.prepared(cfg(), app, ver)
    checked_pdf = checked and checked.suffix == ".pdf"
    pdf = checked if checked_pdf else resume_pdf(ver["content"], out / f"resume-v{ver['version']}.pdf")
    cache_id = report["sha256"] if checked_pdf else f"v{ver['version']}"
    png = out / f"resume-{cache_id}-p{page}.png"
    if not png.exists() or png.stat().st_mtime < pdf.stat().st_mtime:
        try:
            import pypdfium2 as pdfium
            doc = pdfium.PdfDocument(str(pdf))
            if not 1 <= page <= len(doc):
                abort(404)
            doc[page - 1].render(scale=2).to_pil().save(png)
            doc.close()
        except ImportError:
            abort(404)
    r = send_file(io.BytesIO(png.read_bytes()), mimetype="image/png", max_age=0)
    r.headers["Cache-Control"] = "no-store"
    return r


@bp.get("/applications/<int:aid>/resume.tex")
def app_resume_tex(aid):
    """LaTeX source of the current version (compiles the same in Overleaf or any TeX install)."""
    import io
    ver = current_version(db(), aid) or abort(404)
    if not ver["content"].get("tex"):
        abort(404)
    data = TR.content_to_tex(ver["content"]).encode("utf-8")
    return send_file(io.BytesIO(data), mimetype="application/x-tex", as_attachment=True,
                     download_name=f"resume-v{ver['version']}.tex")


@bp.post("/applications/<int:aid>/tailor")
def app_tailor(aid):
    """AI tailoring of a LaTeX master: Claude Code, the API, or a pasted reply. Also polish and no-AI rebuild."""
    d = db()
    action = request.form.get("action", "")
    try:
        if action in ("claude_code", "api", "paste"):
            if action == "claude_code":
                res = TX.tailor_with_claude_code(d, cfg(), aid)
            elif action == "api":
                res = TX.tailor_with_api(d, cfg(), aid)
            else:
                res = TX.ingest_reply(d, cfg(), aid, request.form.get("reply", ""), "paste")
            W.invalidate(d, aid, "Resume tailored with AI.")
            msg = f"Tailored with Claude as a new version: {res['bullets']} bullet(s) selected, then fitted to the page."
            if res.get("flagged"):
                msg += f" {res['flagged']} AI bullet(s) were flagged by the fact check and kept; review them below."
            if res["rejected"]:
                msg += f" {res['rejected']} other suggestion(s) couldn't be used (see below)."
            flash(msg, "ok")
            if action == "paste" or request.form.get("workflow") == "tailoring":
                return finish_resume(aid, res["version_id"])
        elif action in ("polish_claude", "polish_paste"):
            vid = (TX.repolish_version(d, cfg(), aid, ask=TX.claude_code_asker(cfg())) if action == "polish_claude"
                   else TX.repolish_version(d, cfg(), aid, reply=request.form.get("reply", "")))
            if vid:
                W.invalidate(d, aid, "Resume polished.")
                flash("Polished the flagged bullets and refitted the page as a new version.", "ok")
            else:
                flash("No polished wording passed the checks; nothing changed.", "warn")
        elif action == "apply_title":
            vid = TX.apply_title_suggestion(d, cfg(), aid, int(request.form.get("idx", "-1")))
            if vid:
                W.invalidate(d, aid, "Job title changed.")
                flash("Title changed on this resume only (your master is unchanged) and the page refitted.", "ok")
        elif action == "rebuild":
            W.retailor(d, cfg(), aid)
            flash("Rebuilt without AI from your master's primary bullets, ranked by relevance to this posting.", "ok")
    except (TX.TailorTexError, TR.TexCompileError) as e:
        flash(str(e), "error")
        if request.form.get("workflow") == "tailoring":
            return redirect(url_for("main.tailoring", aid=aid))
    return redirect(url_for("main.application", aid=aid) + "#tailor")


def finish_resume(aid: int, version_id: int):
    d = db()
    version = current_version(d, aid)
    if not version or version["id"] != version_id:
        flash("The resume changed during export. Open the current version to download it.", "warn")
        return redirect(url_for("main.application", aid=aid) + "#resume", code=303)
    app = d.one("SELECT * FROM applications WHERE id = ?", aid)
    job = d.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    report = F.prepare(d, cfg(), app, job, version)
    download = None if report["issues"] else 1
    return redirect(url_for("main.app_final_resume", aid=aid, vid=version_id, download=download), code=303)


@bp.post("/applications/<int:aid>/bullet-to-fact")
def app_bullet_to_fact(aid):
    """Save an edited bullet as a confirmed fact (linked as a revision of its source fact)."""
    d = db()
    ver = current_version(d, aid)
    key = request.form["key"]
    for si, ei, bi, s, e, b in iter_bullets(ver["content"]):
        if f"b-{si}-{ei}-{bi}" == key:
            src = d.one("SELECT * FROM facts WHERE id = ?", b["fact_ids"][0]) if b["fact_ids"] else None
            fid = P.add_fact(d, b["text"], (src or {}).get("category") or "accomplishment", e["experience_id"], source="user_edit",
                             supersedes_id=src["id"] if src else None, status="pending")
            flash("Added as a pending revision in your profile. Review and confirm it below.", "ok")
            return redirect(url_for("main.application", aid=aid) + "#questions")
    abort(404)


@bp.post("/applications/<int:aid>/ats")
def app_ats(aid):
    r = ATS.run_ats(db(), cfg(), aid, K.app_dir(cfg(), aid))
    if r["mode"] == "benchmark":
        flash(f"Benchmark: score {r['score']:.0f} vs threshold {r['threshold']:.0f} — {r['status_label']}.", "ok" if r["passed"] else "warn")
    else:
        flash("Manual ATS assessment done. No benchmark connected, so passing status is unverified.", "warn")
    return redirect(url_for("main.application", aid=aid) + "#ats")


@bp.post("/applications/<int:aid>/questions/<int:qid>")
def app_question(aid, qid):
    d = db()
    action = request.form.get("action")
    if action == "answer":
        fid = W.answer_question(d, aid, qid, request.form.get("answer", ""))
        flash("Drafted a revised fact from your answer. Edit it if needed, then confirm." if fid else "Enter an answer first.", "ok" if fid else "warn")
    elif action == "dismiss":
        d.run("UPDATE questions SET status = 'dismissed' WHERE id = ? AND application_id = ?", qid, aid)
    elif action == "confirm_revision":
        q = d.one("SELECT * FROM questions WHERE id = ?", qid)
        W.confirm_revision(d, aid, q["created_fact_id"], request.form.get("text"))
        refresh_fit()
        flash("Revision confirmed and applied to this resume.", "ok")
    elif action == "reject_revision":
        q = d.one("SELECT * FROM questions WHERE id = ?", qid)
        P.reject_fact(d, q["created_fact_id"])
        d.run("UPDATE questions SET status = 'open', answer = NULL, created_fact_id = NULL WHERE id = ?", qid)
    return redirect(url_for("main.application", aid=aid) + "#questions")


@bp.post("/applications/<int:aid>/revision/<int:fid>")
def app_revision(aid, fid):
    d = db()
    if request.form.get("action") == "confirm":
        W.confirm_revision(d, aid, fid, request.form.get("text"))
        flash("Revision confirmed and applied.", "ok")
    else:
        P.reject_fact(d, fid)
    return redirect(url_for("main.application", aid=aid) + "#questions")


@bp.post("/applications/<int:aid>/suggest")
def app_suggest(aid):
    d = db()
    ver = current_version(d, aid)
    job = d.one("SELECT * FROM jobs WHERE id = (SELECT job_id FROM applications WHERE id = ?)", aid)
    parsed = jload(job["parsed"], {})
    reqs = [r["text"] for r in parsed.get("essential", [])]
    key = request.form["key"]
    for si, ei, bi, s, e, b in iter_bullets(ver["content"]):
        if f"b-{si}-{ei}-{bi}" == key:
            facts = [d.val("SELECT text FROM facts WHERE id = ?", f) for f in b["fact_ids"]]
            try:
                res = L.suggest_bullet(cfg(), b["text"], [f for f in facts if f], reqs)
            except L.LLMUnavailable as ex:
                flash(str(ex), "error")
                break
            if res["ok"]:
                flash(f"Suggestion (paste into the bullet if you agree): {res['suggestion']}", "suggest")
            else:
                flash("The suggestion was discarded because it " + "; ".join(res["problems"]) + ".", "warn")
            break
    return redirect(url_for("main.application", aid=aid) + "#resume")


@bp.post("/applications/<int:aid>/ai")
def app_ai(aid):
    """AI bullet rewrites through Claude Code (your subscription) or a reply pasted from Cowork/claude.ai."""
    d = db()
    action = request.form.get("action", "")
    try:
        if action in ("paste_final", "claude_final"):
            # claude_final: Claude Code writes the reply itself, then the same checked build as a pasted reply.
            reply, source = ((AI.run_claude_code(cfg(), AI.build_prompt(d, aid)), "claude_code") if action == "claude_final"
                             else (request.form.get("reply", ""), "paste"))
            res = AI.ingest_reply(d, aid, reply, source, require_sourced_numbers=True)
            ids = [r["id"] for r in AI.pending(d, aid) if r["ok"] and not r["problems"]]
            vid = W.accept_ai_rewrites(d, aid, ids)
            if vid:
                vid = W.fit_resume(d, aid) or vid
            else:
                vid = (current_version(d, aid) or abort(404))["id"]
            if res["flagged"]:
                flash(f"Kept the original wording for {res['flagged']} suggestion(s) that need review.", "warn")
            return finish_resume(aid, vid)
        elif action in ("claude_code", "paste"):
            res = (AI.rewrite_with_claude_code(d, cfg(), aid) if action == "claude_code"
                   else AI.ingest_reply(d, aid, request.form.get("reply", ""), "paste"))
            if not res["total"]:
                flash("Claude suggested no changes to your bullets.", "ok")
            else:
                flash(f"{res['total']} suggestion(s): {res['ok']} passed the fact checks"
                      + (f", {res['flagged']} flagged (reasons shown; tick them to apply anyway)." if res["flagged"] else ".")
                      + " Nothing changes until you accept.", "ok")
        elif action in ("accept", "accept_all"):
            ids = ([r["id"] for r in AI.pending(d, aid) if r["ok"] and not r["problems"]] if action == "accept_all"
                   else [int(x) for x in request.form.getlist("sid") if x.isdigit()])
            if W.accept_ai_rewrites(d, aid, ids):
                flash("Accepted as a new resume version. Any prior approval was cleared.", "ok")
            else:
                flash("Nothing to accept. Select suggestions that passed the checks.", "warn")
        elif action == "dismiss":
            ids = [int(x) for x in request.form.getlist("sid") if x.isdigit()]
            AI.dismiss(d, aid, ids or None)
            flash("Dismissed.", "ok")
    except AI.RewriteError as e:
        flash(str(e), "error")
        if request.form.get("workflow") == "tailoring":
            return redirect(url_for("main.tailoring", aid=aid))
    return redirect(url_for("main.application", aid=aid) + "#ai")


@bp.post("/applications/<int:aid>/cover")
def app_cover(aid):
    d = db()
    action = request.form.get("action", "save")
    if action == "toggle":
        W.set_cover_letter(d, aid, include=form_bool("include"))
    elif action == "regenerate":
        W.set_cover_letter(d, aid, regenerate=True)
    elif action == "llm":
        app = d.one("SELECT * FROM applications WHERE id = ?", aid)
        job = d.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
        facts = [f["text"] for f in P.confirmed_facts(d) if f["category"] not in ("skill",)]
        try:
            res = L.draft_letter(cfg(), job["company"], job["title"], P.get_profile(d).get("full_name") or "",
                                 facts, [r["text"] for r in jload(job["parsed"], {}).get("essential", [])])
            if res["ok"]:
                W.set_cover_letter(d, aid, text=res["text"])
                flash("LLM draft saved. Review every sentence.", "ok")
            else:
                flash("LLM draft discarded because it " + "; ".join(res["problems"]) + ".", "warn")
        except L.LLMUnavailable as e:
            flash(str(e), "error")
    else:
        W.set_cover_letter(d, aid, text=request.form.get("text", ""))
        flash("Cover letter saved.", "ok")
    return redirect(url_for("main.application", aid=aid) + "#cover")


@bp.post("/applications/<int:aid>/answers")
def app_answers(aid):
    d = db()
    f = request.form
    if f.get("action") == "add":
        n = W.add_screening_questions(d, aid, f.get("questions", ""))
        flash(f"Added {n} question(s). Unresolved ones stay pending until you answer them.", "ok")
    elif f.get("action", "").startswith("remove-"):
        W.remove_answer(d, aid, int(f["action"][7:]))
    else:
        for a in D.answers_for(d, aid):
            if f"ans-{a['id']}" in f:
                W.set_answer(d, aid, a["id"], f.get(f"ans-{a['id']}", ""), form_bool(f"inc-{a['id']}"))
        flash("Answers saved.", "ok")
    return redirect(url_for("main.application", aid=aid) + "#answers")


@bp.post("/applications/<int:aid>/destination")
def app_destination(aid):
    f = request.form
    W.set_destination(db(), aid, f.get("kind", "url"), f.get("destination", ""), f.get("email_subject", ""),
                      f.get("email_body", ""), f.get("resume_format"))
    flash("Saved.", "ok")
    return redirect(url_for("main.application", aid=aid) + "#destination")


@bp.route("/applications/<int:aid>/approve", methods=["GET", "POST"])
def app_approve(aid):
    d = db()
    if request.method == "POST":
        if not form_bool("confirm_reviewed"):
            flash("Tick the confirmation box to approve.", "error")
            return redirect(url_for("main.app_approve", aid=aid))
        try:
            K.approve(d, cfg(), aid, request.form.get("hash", ""))
            flash("Approved. You can now submit this exact packet.", "ok")
            return redirect(url_for("main.application", aid=aid) + "#submit")
        except K.ApprovalError as e:
            flash(str(e), "error")
            return redirect(url_for("main.app_approve", aid=aid))
    ctx = _app_ctx(aid)
    ctx["blockers"] = [i for i in ctx["checklist"] if i["blocking"] and not i["ok"]]
    return render_template("approve.html", **ctx)


@bp.post("/applications/<int:aid>/submit")
def app_submit(aid):
    d = db()
    method = request.form.get("method", "manual")
    try:
        s = S.start(d, cfg(), aid, method, request.form.get("sandbox_mode", "confirm"))
    except S.SubmitError as e:
        flash(str(e), "error")
        return redirect(url_for("main.application", aid=aid) + "#submit")
    msg = {"awaiting_user": "Complete the application in the employer's flow, then confirm it here.",
           "confirmed": "Submitted — receipt confirmed.", "unknown": "Outcome unclear. Verify before retrying — no retry has been made.",
           "failed": "Not submitted: " + (s["detail"] or "")}[s["status"]]
    flash(msg, "ok" if s["status"] in ("confirmed", "awaiting_user") else "warn")
    return redirect(url_for("main.application", aid=aid) + "#submit")


@bp.post("/applications/<int:aid>/submissions/<int:sid>")
def app_submission(aid, sid):
    d = db()
    action = request.form.get("action")
    try:
        if action == "received":
            S.confirm_received(d, sid, request.form.get("ref", ""))
            flash("Marked submitted.", "ok")
        elif action == "not_received":
            S.mark_not_received(d, sid)
            flash("Recorded as not received. You can submit again with the same approval.", "ok")
        elif action == "check":
            s = S.check_with_integration(d, cfg(), sid)
            flash(f"Status check: {s['status'].replace('_', ' ')}.", "ok")
    except S.SubmitError as e:
        flash(str(e), "error")
    return redirect(url_for("main.application", aid=aid) + "#submit")


@bp.get("/applications/<int:aid>/packet.zip")
def app_packet(aid):
    p, approved = K.export_zip(db(), cfg(), aid)
    return send_file(p, as_attachment=True, download_name=p.name)


@bp.get("/applications/<int:aid>/file/<which>")
def app_file(aid, which):
    """Download a single attachment: from the valid approval if any, else the current draft."""
    d = db()
    st = K.approval_state(d, cfg(), aid)
    if st["valid"]:
        m, src = st["approval"]["snapshot"], Path(st["approval"]["files_dir"])
    else:
        m, src = K.current_packet(d, cfg(), aid), K.app_dir(cfg(), aid) / "preview"
    for a in m["attachments"]:
        if a["kind"] == which:
            return send_file(src / a["name"], as_attachment=True, download_name=a["name"])
    abort(404)


@bp.post("/applications/<int:aid>/track")
def app_track(aid):
    d = db()
    f = request.form
    try:
        if f.get("action") == "status":
            W.set_tracking_status(d, aid, f.get("status", ""), f.get("note", ""))
        elif f.get("action") == "note":
            if f.get("text", "").strip():
                K.log_event(d, aid, f.get("kind", "note"), f["text"].strip(), f.get("due_date") or None)
        elif f.get("action") == "done":
            d.run("UPDATE events SET done = 1 WHERE id = ? AND application_id = ?", int(f["event_id"]), aid)
        elif f.get("action") == "abandon":
            W.withdraw_draft(d, aid)
        elif f.get("action") == "reopen":
            W.reopen(d, aid)
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("main.application", aid=aid) + "#tracking")


@bp.post("/applications/<int:aid>/messages")
def app_messages(aid):
    d = db()
    f = request.form
    action = f.get("action")
    try:
        if action == "save":
            S.save_message(d, aid, f.get("to_addr", ""), f.get("subject", ""), f.get("body", ""), int(f["mid"]) if f.get("mid") else None)
            flash("Message saved as a draft. Approve it before sending.", "ok")
        elif action == "approve":
            S.approve_message(d, int(f["mid"]), f.get("hash", ""))
            flash("Message approved.", "ok")
        elif action == "send":
            m = S.send_message(d, cfg(), int(f["mid"]))
            flash(f"Message status: {m['status']}.", "ok" if m["status"] == "sent" else "warn")
        elif action == "mark_sent":
            S.mark_message(d, int(f["mid"]), True)
        elif action == "mark_not_sent":
            S.mark_message(d, int(f["mid"]), False)
    except S.SubmitError as e:
        flash(str(e), "error")
    return redirect(url_for("main.application", aid=aid) + "#messages")


@bp.route("/settings")
def settings():
    c = cfg()
    integrations = [
        {"name": "Resume import (DOCX, PDF, TXT)", "state": "local", "detail": "Works offline."},
        {"name": "Pasted job descriptions", "state": "local", "detail": "Works offline."},
        {"name": "Fit assessment, tailoring, manual ATS assessment, exports", "state": "local", "detail": "Works offline."},
        {"name": "Job links", "state": "network", "detail": "Fetches public posting pages (schema.org JobPosting or page text). Pages behind logins or rendered by JavaScript fall back to manual paste."},
        {"name": "Job feeds: Greenhouse, Lever, Ashby public boards", "state": "network", "detail": "Public APIs, no credentials. Add company boards on the Jobs page."},
        {"name": "ATS benchmark", "state": "connected" if c.benchmark_cmd else "not configured",
         "detail": (f"{c.benchmark_name} via APPLYDESK_BENCHMARK_CMD." if c.benchmark_cmd else "Set APPLYDESK_BENCHMARK_CMD to a command that speaks the JSON protocol in the README. Until then, ATS status is reported as unverified.")},
        {"name": "AI rewrites with your Claude subscription", "state": "connected" if AI.claude_code_status(c)["available"] else "copy-paste",
         "detail": ("Claude Code found (" + AI.claude_code_status(c)["detail"] + "). Copy-paste via Cowork / claude.ai also works."
                    if AI.claude_code_status(c)["available"] else
                    "Copy-paste via Cowork / claude.ai works now. For one-click rewrites, install Claude Code and log in with your Claude account.")},
        {"name": "LLM drafting (Anthropic API)", "state": "connected" if c.anthropic_api_key else "not configured",
         "detail": (f"Model {c.anthropic_model}. Suggestions are grounding-checked against your facts." if c.anthropic_api_key else "Optional. Set ANTHROPIC_API_KEY in .env.")},
        {"name": "Email (SMTP)", "state": "connected" if c.smtp_host else "not configured",
         "detail": "Sends approved follow-ups and email-based applications." if c.smtp_host else "Optional. Without it, ApplyDesk opens your mail app and you mark messages sent."},
        {"name": "Employer application portals (Workday, Greenhouse, Lever, etc.)", "state": "manual",
         "detail": "Opens the official application. You complete logins, verification and attestations; then confirm receipt here."},
        {"name": "Local sandbox employer", "state": "connected" if c.enable_sandbox else "off",
         "detail": "Testing only (APPLYDESK_ENABLE_SANDBOX=1). Simulates confirm, timeout and rejection."},
    ]
    return render_template("settings.html", integrations=integrations, data_dir=str(c.data_dir))
