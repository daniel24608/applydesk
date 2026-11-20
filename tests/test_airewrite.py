"""AI bullet rewrites via Claude Code or a pasted Cowork/claude.ai reply. Every suggestion is checked
against the linked confirmed facts before it can be accepted. All data is fictional; no real Claude calls."""
from __future__ import annotations

import json
import logging
import subprocess

import pytest

from applydesk import airewrite as AI
from applydesk import packet as K
from applydesk import profile as P
from applydesk import workflow as W
from applydesk.tailor import claims_report, current_version

from conftest import resolve_application

RECON = "b-1-0-2"   # Automated invoice reconciliation with Python and Postgres, cutting monthly close from 6 days to 2 days
DASH = "b-1-0-1"    # Built a Tableau dashboard suite tracking on-time delivery for 14 regional depots, ...
KPI = "b-1-0-3"     # Managed the weekly KPI reporting process ... (fact: "Responsible for managing ...")
POS = "b-1-1-0"     # Analyzed point-of-sale data in Excel and SQL ... across 40 stores
PRESENT = "b-1-1-1"  # Presented monthly category performance findings to store managers
PANTRY = "b-3-0-0"  # Coordinated a volunteer team of 12 and maintained the pantry's annual budget in Excel


def reply(*rows):
    return json.dumps({"rewrites": [dict({"combine_with": [], "why": "", "question": ""}, **r) for r in rows]})


@pytest.fixture
def app_id(db, cfg, ready):
    return W.create_application(db, cfg, ready["job_id"])


def by_key(db, app_id):
    return {r["bullet_key"]: r for r in AI.pending(db, app_id)}


def test_prompt_has_only_confirmed_facts_and_rules(db, app_id):
    P.save_preferences(db, "Senior Data Analyst", "senior", "", "any", "", avoid_words="synergy")
    prompt = AI.build_prompt(db, app_id)
    assert f"[{RECON}] current: Automated invoice reconciliation" in prompt
    assert "fact: Responsible for managing the weekly KPI reporting process" in prompt  # the source fact, not just the bullet
    assert "pricing team" not in prompt  # unconfirmed fact is never sent
    assert "synergy" in prompt and "Use ONLY the facts" in prompt
    assert "Required qualifications:" in prompt and "ENTRY: " in prompt


def test_parse_reply_tolerates_fences_and_chatter():
    body = reply({"bullet_id": RECON, "text": "x"})
    assert AI.parse_reply("Here you go:\n```json\n" + body + "\n```\nHope this helps")[0]["bullet_id"] == RECON
    with pytest.raises(AI.RewriteError, match="JSON"):
        AI.parse_reply("Sorry, I can't do that.")
    with pytest.raises(AI.RewriteError, match="valid JSON"):
        AI.parse_reply('{"rewrites": [ {"bullet_id": ]}')
    with pytest.raises(AI.RewriteError, match="empty"):
        AI.parse_reply("   ")


def test_checks_reject_ungrounded_rewrites(db, app_id):
    P.save_preferences(db, "Senior Data Analyst", "senior", "", "any", "", avoid_words="synergy")
    res = AI.ingest_reply(db, app_id, reply(
        {"bullet_id": RECON, "text": "Automated invoice reconciliation in Python and Postgres, cutting monthly close by 67% (6 to 2 days)"},
        {"bullet_id": DASH, "text": "Built Tableau and Power BI dashboards tracking on-time delivery for 14 regional depots"},
        {"bullet_id": POS, "text": "Led analysis of point-of-sale data in Excel and SQL to find slow-moving inventory across 40 stores"},
        {"bullet_id": PRESENT, "text": "Presented monthly category performance findings to store managers, creating synergy"},
    ), "paste")
    assert res == {"total": 4, "ok": 0, "discarded": 4}
    p = {k: " ".join(r["problems"]) for k, r in by_key(db, app_id).items()}
    assert "67" in p[RECON]
    assert "power bi" in p[DASH].lower()
    assert "leadership" in p[POS] and "led" in p[POS]
    assert "synergy" in p[PRESENT]
    assert not AI.accept(db, app_id, [r["id"] for r in AI.pending(db, app_id)])  # nothing failing can be applied


def test_team_attribution_kept():
    facts = ["Built a churn model with a 4-person team of student analysts in Python"]
    assert "team attribution" in " ".join(AI.check_rewrite("Built a churn model in Python", facts, [], "projects"))
    assert not AI.check_rewrite("Built a churn model in Python with a 4-person team", facts, [], "projects")
    # A team named as the audience isn't team credit.
    assert not AI.check_rewrite("Ran weekly KPI reporting for operations leadership",
                                ["Ran weekly KPI reporting for the operations leadership team"], [], "experience")


def test_soft_skill_wording_allowed_but_tools_are_not():
    facts = ["Worked with the pricing team to analyze fuel surcharges in Excel"]
    assert not AI.check_rewrite("Analyzed fuel surcharges in Excel in collaboration with the pricing team", facts, [], "experience")
    probs = " ".join(AI.check_rewrite("Analyzed fuel surcharges in Excel and Tableau, collaborating with the pricing team", facts, [], "experience"))
    assert "tableau" in probs.lower() and "collaboration" not in probs.lower()


def test_leadership_kept_only_when_facts_say_it(db, app_id):
    AI.ingest_reply(db, app_id, reply(
        {"bullet_id": KPI, "text": "Managed weekly KPI reporting for the operations leadership team"},  # fact says "managing"
        {"bullet_id": "b-1-0-0", "text": "Mentored two junior analysts in SQL and dashboard design"},
        {"bullet_id": PANTRY, "text": "Coordinated 12 volunteers and kept the pantry's annual budget in Excel"},
    ), "paste")
    assert all(r["ok"] for r in AI.pending(db, app_id))


def test_combine_only_within_one_entry(db, app_id):
    AI.ingest_reply(db, app_id, reply(
        {"bullet_id": DASH, "combine_with": [POS], "text": "Built a Tableau dashboard suite for 14 regional depots"},
    ), "paste")
    r = by_key(db, app_id)[DASH]
    assert not r["ok"] and "same entry" in " ".join(r["problems"])


def test_accept_applies_new_version_and_clears_approval(db, cfg, app_id):
    resolve_application(db, cfg, app_id)
    K.approve(db, cfg, app_id, K.current_packet(db, cfg, app_id)["hash"])
    assert K.approval_state(db, cfg, app_id)["valid"]
    AI.ingest_reply(db, app_id, reply(
        {"bullet_id": RECON, "combine_with": [KPI],
         "text": "Automated invoice reconciliation in Python and Postgres, cutting monthly close from 6 days to 2 days, and managed weekly KPI reporting for operations leadership",
         "why": "Merged two process-ownership bullets.", "question": "How many invoices a month did the reconciliation cover?"},
    ), "paste")
    before = current_version(db, app_id)
    r = by_key(db, app_id)[RECON]
    assert r["ok"], r["problems"]
    vid = W.accept_ai_rewrites(db, app_id, [r["id"]])
    assert vid and not K.approval_state(db, cfg, app_id)["valid"]
    v = current_version(db, app_id)
    assert v["version"] == before["version"] + 1
    entry = v["content"]["sections"][1]["entries"][0]
    rec, kpi = entry["bullets"][2], entry["bullets"][3]
    assert rec["text"].startswith("Automated invoice reconciliation in Python") and rec["ai_rewrite"]
    assert set(kpi["fact_ids"]) <= set(rec["fact_ids"])  # combined bullet's fact is linked to the merged one
    assert kpi["include"] is False and kpi["merged_into"] == RECON
    assert not claims_report(db, v["content"])["issues"]
    assert any(c["type"] == "ai_rewrite" for c in v["changes"])
    # Master facts untouched.
    assert db.one("SELECT text FROM facts WHERE id = ?", rec["fact_ids"][0])["text"].startswith("Automated invoice reconciliation with")
    # The question became a focused question; the suggestion is no longer pending.
    assert db.one("SELECT * FROM questions WHERE application_id = ? AND kind = 'ai'", app_id)["prompt"].startswith("How many invoices")
    assert not AI.pending(db, app_id)


def test_suggestion_goes_stale_when_bullet_changes(db, app_id):
    AI.ingest_reply(db, app_id, reply({"bullet_id": PRESENT, "text": "Presented monthly category findings to store managers"}), "paste")
    form = {f"b-1-1-1-text": "Presented monthly category performance findings to store managers each month", "b-1-1-1-inc": "on"}
    W.edit_resume(db, app_id, form)
    r = by_key(db, app_id)[PRESENT]
    assert r["stale"] and not r["ok"]
    assert not AI.accept(db, app_id, [r["id"]])


def test_new_batch_supersedes_old_and_dismiss(db, app_id):
    AI.ingest_reply(db, app_id, reply({"bullet_id": PRESENT, "text": "Presented monthly category findings to store managers"}), "paste")
    AI.ingest_reply(db, app_id, reply({"bullet_id": PRESENT, "text": "Presented category performance findings to store managers monthly"}), "paste")
    assert len(AI.pending(db, app_id)) == 1
    AI.dismiss(db, app_id)
    assert not AI.pending(db, app_id)


def test_claude_code_runner(db, cfg, app_id, monkeypatch):
    monkeypatch.setattr(AI.shutil, "which", lambda name: "/usr/local/bin/claude")
    seen = {}

    def runner(argv, input, cwd, timeout, **kw):
        seen.update(argv=argv, input=input, cwd=cwd)
        out = json.dumps({"type": "result", "is_error": False,
                          "result": reply({"bullet_id": PRESENT, "text": "Presented monthly category findings to store managers"})})
        return subprocess.CompletedProcess(argv, 0, out, "")

    res = AI.rewrite_with_claude_code(db, cfg, app_id, runner=runner)
    assert res["ok"] == 1
    assert seen["argv"][:2] == ["/usr/local/bin/claude", "-p"] and "--output-format" in seen["argv"]
    assert f"[{PRESENT}]" in seen["input"]  # prompt goes over stdin, not the command line
    assert "applydesk" not in seen["cwd"]  # runs in an empty temp folder
    assert by_key(db, app_id)[PRESENT]["source"] == "claude_code"


def test_claude_code_errors_are_visible(db, cfg, app_id, monkeypatch):
    monkeypatch.setattr(AI.shutil, "which", lambda name: None)
    assert not AI.claude_code_status(cfg)["available"]
    with pytest.raises(AI.RewriteError, match="not found"):
        AI.rewrite_with_claude_code(db, cfg, app_id)
    monkeypatch.setattr(AI.shutil, "which", lambda name: "/usr/local/bin/claude")
    fail = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "Invalid API key · Please run /login")
    with pytest.raises(AI.RewriteError, match="Please run /login"):
        AI.rewrite_with_claude_code(db, cfg, app_id, runner=fail)

    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)
    with pytest.raises(AI.RewriteError, match="didn't answer"):
        AI.rewrite_with_claude_code(db, cfg, app_id, runner=slow)
    err = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, json.dumps({"is_error": True, "result": "usage limit reached"}), "")
    with pytest.raises(AI.RewriteError, match="usage limit"):
        AI.rewrite_with_claude_code(db, cfg, app_id, runner=err)
    assert not AI.pending(db, app_id)  # failures never touch suggestions


def test_paste_flow_over_http_and_no_text_in_logs(cfg, caplog, tmp_path):
    from applydesk import create_app
    from conftest import SAMPLE
    caplog.set_level(logging.DEBUG)
    c = create_app(cfg).test_client()
    with open(SAMPLE / "fictional_resume.docx", "rb") as f:
        c.post("/profile/resume", data={"resume": (f, "fictional_resume.docx")}, content_type="multipart/form-data")
    c.post("/facts/confirm-all", data={})
    r = c.post("/jobs/paste", data={"description": (SAMPLE / "fictional_job_senior_data_analyst.txt").read_text(),
                                    "url": "https://careers.example.com/northwind/senior-data-analyst"})
    jid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    aid = int(c.post(f"/jobs/{jid}/apply").headers["Location"].split("/")[-1].split("#")[0])
    page = c.get(f"/applications/{aid}").data.decode()
    assert "AI rewrites" in page and "Copy prompt" in page and "Check reply" in page
    assert 'href="#ai"' in page and "ApplyDesk 1.3.1" in page  # reachable from the top menu; version visible
    good = "Presented monthly category findings to store managers"
    page = c.post(f"/applications/{aid}/ai", data={"action": "paste", "reply": reply({"bullet_id": PRESENT, "text": good})},
                  follow_redirects=True).data.decode()
    assert "1 passed the fact checks" in page and good in page
    page = c.post(f"/applications/{aid}/ai", data={"action": "accept_all"}, follow_redirects=True).data.decode()
    assert "Accepted as a new resume version" in page and "AI rewrite (accepted)" in page
    page = c.post(f"/applications/{aid}/ai", data={"action": "paste", "reply": "not json"}, follow_redirects=True).data.decode()
    assert "Couldn" in page
    assert good not in caplog.text and "store managers" not in caplog.text


def test_pdf_libraries_never_log_document_text(cfg, tmp_path, caplog):
    """pdfminer logs raw page text at DEBUG; the app pins those loggers to WARNING."""
    from applydesk import create_app
    from applydesk.render import extract_text, resume_pdf
    create_app(cfg)
    caplog.set_level(logging.DEBUG)
    content = {"contact": {"name": "Robin Example", "email": "robin@example.com"},
               "sections": [{"heading": "Experience", "kind": "experience", "entries": [
                   {"title": "Analyst", "org": "Example Co", "bullets": [
                       {"text": "Reconciled fictional ledger entries for the rowing club", "fact_ids": [], "include": True}]}]}]}
    extract_text(resume_pdf(content, tmp_path / "r.pdf"))
    assert "rowing club" not in caplog.text.lower()


def test_application_without_resume_version_shows_reason_and_retry(db, cfg, ready, monkeypatch):
    """Regression: if tailoring failed when the application was started, the page crashed (UndefinedError)."""
    from applydesk import create_app, tailor as T
    from applydesk import workflow as Wf

    def boom(*a, **k):
        raise ValueError("simulated failure")
    monkeypatch.setattr(Wf, "tailor", boom)
    app_id = W.create_application(db, cfg, ready["job_id"])  # application kept, failure recorded
    assert current_version(db, app_id) is None
    ev = db.one("SELECT text FROM events WHERE application_id = ? AND kind = 'tailor_failed'", app_id)
    assert ev and ev["text"].startswith("ValueError")
    monkeypatch.undo()
    c = create_app(cfg).test_client()
    page = c.get(f"/applications/{app_id}").data.decode()
    assert "No tailored resume has been generated" in page and "ValueError" in page and "Generate tailored resume" in page
    page = c.post(f"/applications/{app_id}/resume", data={"action": "regenerate"}, follow_redirects=True).data.decode()
    assert "Tailored resume — v1" in page


def test_page_fit_failure_keeps_the_resume(db, cfg, ready, monkeypatch):
    from applydesk import tailor as T

    def boom(*a, **k):
        raise OSError("simulated")
    monkeypatch.setattr(T, "fit_to_pages", boom)
    app_id = W.create_application(db, cfg, ready["job_id"])
    v = current_version(db, app_id)
    assert v and any(c["type"] == "fit_error" for c in v["changes"])


def test_error_page_names_code_location(cfg, monkeypatch):
    from applydesk import create_app, web
    monkeypatch.setattr(web, "_app_ctx", lambda aid: (_ for _ in ()).throw(KeyError("x")))
    page = create_app(cfg).test_client().get("/applications/1").data.decode()
    assert "KeyError" in page and "web.py, line" in page


def test_dark_mode_toggle_and_theme_tokens(cfg):
    from applydesk import create_app
    from conftest import ROOT
    page = create_app(cfg).test_client().get("/").data.decode()
    assert 'id="theme-toggle"' in page and "applydesk-theme" in page
    css = (ROOT / "applydesk" / "static" / "style.css").read_text()
    assert ':root[data-theme="dark"]' in css and '(prefers-color-scheme: dark)' in css and ':root:not([data-theme="light"])' in css


def test_missing_reportlab_degrades_cleanly(db, cfg, ready, monkeypatch):
    """Regression: without reportlab installed, regenerating the resume crashed the page (ModuleNotFoundError)."""
    import importlib.util
    from applydesk import create_app
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "reportlab" else real(name, *a))
    app_id = W.create_application(db, cfg, ready["job_id"])
    v = current_version(db, app_id)
    assert v, "tailoring must not be lost when page fitting can't run"
    fit = [c for c in v["changes"] if c["type"] == "fit_error"]
    assert fit and "reportlab" in fit[0]["reason"]
    c = create_app(cfg).test_client()
    page = c.get(f"/applications/{app_id}").data.decode()
    assert "Missing Python package: reportlab" in page and "pip install -r requirements.txt" in page
    assert "Attachment files can be created" in page
    resolve_application(db, cfg, app_id)
    with pytest.raises(K.ApprovalError, match="Attachment files"):
        K.approve(db, cfg, app_id, K.current_packet(db, cfg, app_id)["hash"])
    # Word format still works without reportlab and can be approved.
    W.set_destination(db, app_id, "url", "https://careers.example.com/northwind/senior-data-analyst", resume_format="docx")
    K.approve(db, cfg, app_id, K.current_packet(db, cfg, app_id)["hash"])
    assert K.approval_state(db, cfg, app_id)["valid"]
