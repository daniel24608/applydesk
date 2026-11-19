"""End-to-end verification with fictional data.

Covers the four required guarantees:
  1. missing facts stay unresolved
  2. an unavailable benchmark stays unverified
  3. edits invalidate prior approval
  4. uncertain submission results never trigger a duplicate submission
plus the rest of the manual path.
"""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

from applydesk import ats as ATS
from applydesk import drafting as D
from applydesk import jobs as J
from applydesk import packet as K
from applydesk import profile as P
from applydesk import submit as S
from applydesk import workflow as W
from applydesk.render import extraction_check, resume_docx, resume_lines, resume_pdf, sha256_file
from applydesk.tailor import current_version, iter_bullets

from conftest import ROOT, SAMPLE, add_senior_job, confirm_everything, import_resume, resolve_application


def bullets(db, app_id):
    return [b for *_, b in iter_bullets(current_version(db, app_id)["content"])]


# ---------------------------------------------------------------------------
# Profile and facts
# ---------------------------------------------------------------------------

def test_import_keeps_master_untouched_and_facts_pending(db, cfg):
    res = import_resume(db, cfg)
    m = P.current_master(db)
    assert Path(m["file_path"]).read_bytes() == (SAMPLE / "fictional_resume.docx").read_bytes()
    assert res["facts_created"] > 10
    assert db.val("SELECT COUNT(*) FROM facts WHERE status != 'pending'") == 0
    assert P.confirmed_facts(db) == []
    # Re-import links to existing facts instead of duplicating
    confirm_everything(db)
    res2 = import_resume(db, cfg)
    assert res2["facts_created"] == 0 and res2["facts_linked"] == res["facts_created"]


def test_unconfirmed_and_missing_facts_stay_unresolved(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    texts = [b["text"] for b in bullets(db, app_id)]
    assert not any("pricing team" in t for t in texts), "pending fact must not be used"
    v = current_version(db, app_id)
    assert v["content"]["excluded_unconfirmed"] == 1
    # A bullet without a number gets a focused question; nothing is invented.
    q = db.one("SELECT * FROM questions WHERE application_id = ? AND kind = 'metric' AND status = 'open' LIMIT 1", app_id)
    assert q is not None
    target = db.one("SELECT text FROM facts WHERE id = ?", q["fact_id"])["text"]
    # Answering produces a *pending* revision; resume unchanged until confirmed.
    fid = W.answer_question(db, app_id, q["id"], "used by 4 regional managers each week")
    assert db.one("SELECT status FROM facts WHERE id = ?", fid)["status"] == "pending"
    assert not any("4 regional managers" in b["text"] for b in bullets(db, app_id))
    # Fit questions keep work authorization unresolved (no saved answer).
    fit = json.loads(db.one("SELECT fit FROM jobs WHERE id = ?", ready["job_id"])["fit"])
    assert any("Work Authorization" in qq for qq in fit["questions"])
    assert {e["status"] for e in fit["eligibility"] if e["key"] == "work_authorization"} == {"unresolved"}
    # Confirming applies it to the resume.
    W.confirm_revision(db, app_id, fid)
    assert any("4 regional managers" in b["text"] for b in bullets(db, app_id))
    assert not any(b["text"] == target for b in bullets(db, app_id) if b["include"])


def test_resume_claims_link_to_facts_and_titles_preserved(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    content = current_version(db, app_id)["content"]
    for si, ei, bi, s, e, b in iter_bullets(content):
        assert b["fact_ids"], b
        for f in b["fact_ids"]:
            assert db.one("SELECT status FROM facts WHERE id = ?", f)["status"] == "confirmed"
    titles = {e["title"] for s in content["sections"] for e in s.get("entries", []) or []}
    assert {"Data Analyst", "Junior Analyst", "Treasurer"} <= titles
    # Rubric rewrites are meaning-preserving and recorded
    ch = current_version(db, app_id)["changes"]
    assert any(c["type"] == "action_verb" and c["after"].startswith("Managed the weekly KPI") for c in ch)
    assert any(c["type"] == "concision" and "in order to" not in c["after"] for c in ch)


def test_user_edit_with_unverified_number_is_flagged(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    form = {}
    for si, ei, bi, s, e, b in iter_bullets(current_version(db, app_id)["content"]):
        key = f"b-{si}-{ei}-{bi}"
        form[key + "-text"] = b["text"] + (" for 300 users" if (si, ei, bi) == (1, 0, 0) else "")
        if b["include"]:
            form[key + "-inc"] = "on"
    W.edit_resume(db, app_id, form)
    from applydesk.tailor import claims_report
    cr = claims_report(db, current_version(db, app_id)["content"])
    assert any("300" in i["message"] for i in cr["issues"])


# ---------------------------------------------------------------------------
# Fit vs ATS, benchmark
# ---------------------------------------------------------------------------

def test_fit_ranks_and_is_distinct_from_ats(db, cfg, ready):
    jid2, _, _ = J.add_job(db, title="", company="", description=(SAMPLE / "fictional_job_ml_engineer.txt").read_text())
    ranked = J.list_jobs(db)
    assert ranked[0]["id"] == ready["job_id"] and ranked[0]["fit_score"] > ranked[1]["fit_score"]
    fit = json.loads(ranked[0]["fit"])
    assert fit["strongest"] and "score" in fit and "threshold" not in fit
    app_id = W.create_application(db, cfg, ready["job_id"])
    r = ATS.run_ats(db, cfg, app_id, K.app_dir(cfg, app_id))
    assert r["mode"] == "manual"
    # Deal-breakers rank a job last
    J.add_job(db, title="Senior Data Analyst", company="Fictional Co", description="Senior Data Analyst role. Pay is commission only. " * 3)
    assert J.list_jobs(db)[-1]["fit_obj"]["dealbreakers"] == ["commission only"]


def test_unavailable_benchmark_stays_unverified(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    r = ATS.run_ats(db, cfg, app_id, K.app_dir(cfg, app_id))
    assert r["passed"] is None and r["threshold"] is None and r["status_label"] == "Unverified"
    # Configured but broken benchmark also stays unverified
    cfg.benchmark_cmd = "definitely-not-a-real-benchmark-binary"
    r = ATS.run_ats(db, cfg, app_id, K.app_dir(cfg, app_id))
    assert r["passed"] is None and r["status_label"] == "Unverified" and r["detail"]["benchmark_error"]
    rub = {x["criterion"]: x for x in __import__("applydesk.tailor", fromlist=["x"]).rubric_report(
        db, app_id, current_version(db, app_id)["content"], {}, r, None)}
    assert rub["ATS match"]["status"] == "unverified"


BENCH = """
import json, re, sys
d = json.load(sys.stdin)
wanted = ["PostgreSQL", "dbt", "SQL"]
have = [k for k in wanted if re.search(r"(?<![A-Za-z])" + re.escape(k) + r"(?![A-Za-z])", d["resume_text"])]
flags = [{"code": "missing_keyword", "keyword": k, "message": k + " missing"} for k in wanted if k not in have]
score = round(100 * len(have) / len(wanted), 1)
print(json.dumps({"score": score, "threshold": 60, "flags": flags}))
"""


def test_benchmark_revise_and_retest_only_accurate_changes(db, cfg, ready, tmp_path):
    app_id = W.create_application(db, cfg, ready["job_id"])
    script = tmp_path / "bench.py"
    script.write_text(BENCH)
    cfg.benchmark_cmd = f"{sys.executable} {script}"
    cfg.benchmark_name = "Test benchmark"
    r = ATS.run_ats(db, cfg, app_id, K.app_dir(cfg, app_id))
    assert r["mode"] == "benchmark" and r["threshold"] == 60.0
    its = r["detail"]["iterations"]
    assert [i["score"] for i in its] == [33.3, 66.7], its      # revised once, then re-tested
    assert r["passed"] == 1 and r["status_label"] == "Passed"
    text = "\n".join(resume_lines(current_version(db, app_id)["content"]))
    assert "PostgreSQL" in text            # same tool as the confirmed 'Postgres' → employer's wording
    assert "dbt" not in text               # unsupported keyword is never added
    assert [f["keyword"] for f in r["flags"]] == ["dbt"]   # reported as a remaining flag
    assert current_version(db, app_id)["origin"] == "benchmark revision 1"


def test_example_benchmark_tool_speaks_protocol(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    cfg.benchmark_cmd = f"{sys.executable} {ROOT / 'tools' / 'example_benchmark.py'}"
    r = ATS.run_ats(db, cfg, app_id, K.app_dir(cfg, app_id))
    assert r["mode"] == "benchmark" and r["threshold"] == 75.0 and r["passed"] in (0, 1)


# ---------------------------------------------------------------------------
# Screening answers
# ---------------------------------------------------------------------------

def test_sensitive_answers_pending_until_supplied(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    W.add_screening_questions(db, app_id, (SAMPLE / "fictional_screening_questions.txt").read_text())
    by_cat = {a["category"]: a for a in D.answers_for(db, app_id)}
    for cat in ("work_authorization", "sponsorship", "salary_expectation", "legal_attestation", "motivation"):
        assert by_cat[cat]["status"] == "pending" and by_cat[cat]["answer"] == "", cat
    assert by_cat["example"]["status"] == "drafted" and "[[ADD" in by_cat["example"]["answer"]
    assert by_cat["years_experience"]["status"] == "drafted"
    # Saved answers fill sensitive questions, but never attestations.
    P.save_answer(db, "work_authorization", "Yes")
    P.save_answer(db, "availability", "Two weeks after an offer")
    app2 = W.create_application(db, cfg, add_senior_job(db, url="https://careers.example.com/other"))  # duplicate desc → same job
    assert app2 == app_id
    jid2, _, _ = J.add_job(db, title="Analyst", company="Other Fictional", description="Analyst role. Must be authorized to work in the US. " * 4)
    a3 = W.create_application(db, cfg, jid2)
    W.add_screening_questions(db, a3, "Are you legally authorized to work in the US?\nWhen can you start?\nI certify my answers are true.")
    c3 = {a["category"]: a for a in D.answers_for(db, a3)}
    assert c3["work_authorization"]["answer"] == "Yes" and c3["availability"]["answer"].startswith("Two weeks")
    assert c3["legal_attestation"]["status"] == "pending"


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------

def _approve(db, cfg, app_id):
    m = K.current_packet(db, cfg, app_id)
    return K.approve(db, cfg, app_id, m["hash"])


def test_approval_blocked_until_resolved(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    with pytest.raises(K.ApprovalError) as e:
        _approve(db, cfg, app_id)
    assert "Screening answers complete" in str(e.value) and "placeholders" in str(e.value)
    resolve_application(db, cfg, app_id)
    a = _approve(db, cfg, app_id)
    assert a and K.approval_state(db, cfg, app_id)["valid"]
    snap = a["snapshot"]
    assert snap["company"] == "Northwind Parcel" and snap["role"] == "Senior Data Analyst"
    assert {x["kind"] for x in snap["attachments"]} == {"resume", "cover_letter"}


def test_stale_view_cannot_be_approved(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    resolve_application(db, cfg, app_id)
    shown = K.current_packet(db, cfg, app_id)["hash"]
    a = D.answers_for(db, app_id)[0]
    W.set_answer(db, app_id, a["id"], "Yes — authorized", True)
    with pytest.raises(K.ApprovalError, match="changed since"):
        K.approve(db, cfg, app_id, shown)


@pytest.mark.parametrize("edit", ["bullet", "answer", "cover", "format", "destination", "exclude_bullet", "direct_db"])
def test_edits_invalidate_prior_approval(db, cfg, ready, edit):
    app_id = W.create_application(db, cfg, ready["job_id"])
    resolve_application(db, cfg, app_id)
    _approve(db, cfg, app_id)
    assert K.approval_state(db, cfg, app_id)["valid"]
    if edit in ("bullet", "exclude_bullet"):
        form = {}
        for si, ei, bi, s, e, b in iter_bullets(current_version(db, app_id)["content"]):
            k = f"b-{si}-{ei}-{bi}"
            form[k + "-text"] = b["text"] + (" weekly" if edit == "bullet" and (si, ei, bi) == (1, 0, 1) else "")
            if b["include"] and not (edit == "exclude_bullet" and (si, ei, bi) == (1, 0, 0)):
                form[k + "-inc"] = "on"
        W.edit_resume(db, app_id, form)
    elif edit == "answer":
        a = D.answers_for(db, app_id)[0]
        W.set_answer(db, app_id, a["id"], a["answer"] + ".", True)
    elif edit == "cover":
        W.set_cover_letter(db, app_id, text=D.current_cover_letter(db, app_id)["text"] + "\nP.S.")
    elif edit == "format":
        W.set_destination(db, app_id, "url", "https://careers.example.com/northwind/senior-data-analyst", resume_format="docx")
    elif edit == "destination":
        W.set_destination(db, app_id, "url", "https://careers.example.com/somewhere-else")
    elif edit == "direct_db":  # change made outside the edit routes is still caught by the hash
        db.run("UPDATE screening_answers SET answer = 'No' WHERE application_id = ? AND category = 'work_authorization'", app_id)
    st = K.approval_state(db, cfg, app_id)
    assert not st["valid"]
    assert db.one("SELECT status FROM applications WHERE id = ?", app_id)["status"] == "in_review"
    with pytest.raises(S.SubmitError, match="approval"):
        S.start(db, cfg, app_id, "manual")


# ---------------------------------------------------------------------------
# Submission
# ---------------------------------------------------------------------------

def test_manual_submission_requires_confirmation_and_blocks_duplicates(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    resolve_application(db, cfg, app_id)
    _approve(db, cfg, app_id)
    s = S.start(db, cfg, app_id, "manual")
    assert s["status"] == "awaiting_user"
    assert db.one("SELECT status FROM applications WHERE id = ?", app_id)["status"] == "submitting"
    with pytest.raises(S.SubmitError, match="Verify"):
        S.start(db, cfg, app_id, "manual")
    S.confirm_received(db, s["id"], "NW-12345")
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    assert app["status"] == "submitted" and app["submitted_at"]
    with pytest.raises(S.SubmitError):
        S.start(db, cfg, app_id, "manual")
    # A re-posted duplicate of the same posting can't be submitted again.
    with pytest.raises(ValueError):
        W.set_tracking_status(db, app_id, "submitted")
    W.set_tracking_status(db, app_id, "interviewing", "Phone screen booked")
    assert db.one("SELECT status FROM applications WHERE id = ?", app_id)["status"] == "interviewing"


def test_timeout_after_receipt_never_resubmits(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    resolve_application(db, cfg, app_id)
    W.set_destination(db, app_id, "sandbox", "")
    _approve(db, cfg, app_id)
    s = S.start(db, cfg, app_id, "sandbox", "timeout_after_receipt")
    assert s["status"] == "unknown"
    assert db.one("SELECT status FROM applications WHERE id = ?", app_id)["status"] == "submission_unknown"
    with pytest.raises(S.SubmitError, match="Verify its outcome"):
        S.start(db, cfg, app_id, "sandbox", "confirm")
    s = S.check_with_integration(db, cfg, s["id"])
    assert s["status"] == "confirmed"
    assert db.val("SELECT COUNT(*) FROM sandbox_received") == 1
    assert db.one("SELECT status FROM applications WHERE id = ?", app_id)["status"] == "submitted"


def test_timeout_before_receipt_allows_verified_retry_once(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    resolve_application(db, cfg, app_id)
    W.set_destination(db, app_id, "sandbox", "")
    _approve(db, cfg, app_id)
    s1 = S.start(db, cfg, app_id, "sandbox", "timeout_before_receipt")
    assert s1["status"] == "unknown"
    s1 = S.check_with_integration(db, cfg, s1["id"])
    assert s1["status"] == "not_received"
    s2 = S.start(db, cfg, app_id, "sandbox", "confirm")
    assert s2["status"] == "confirmed" and s2["idempotency_key"] == s1["idempotency_key"]
    assert db.val("SELECT COUNT(*) FROM sandbox_received") == 1


def test_interrupted_submission_becomes_unknown(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    resolve_application(db, cfg, app_id)
    _approve(db, cfg, app_id)
    aid = K.active_approval(db, app_id)["id"]
    db.run("INSERT INTO submissions (application_id, approval_id, idempotency_key, method, status, started_at) "
           "VALUES (?,?,?,?,?,?)", app_id, aid, "k", "sandbox", "in_flight", "2000-01-01T00:00:00+00:00")
    S.recover_stale(db)
    assert db.val("SELECT status FROM submissions WHERE idempotency_key = 'k'") == "unknown"
    with pytest.raises(S.SubmitError):
        S.start(db, cfg, app_id, "manual")


def test_duplicate_postings_deduped_and_blocked(db, cfg, ready):
    jid_again, created, _ = J.add_job(db, title="", company="", description="different text " * 10,
                                      url="https://careers.example.com/northwind/senior-data-analyst/?utm_source=feed")
    assert not created and jid_again == ready["job_id"]
    # Same posting text under a new URL (re-post) → deduped by content
    jid3, created3, _ = J.add_job(db, title="", company="", description=(SAMPLE / "fictional_job_senior_data_analyst.txt").read_text(),
                                  url="https://other-board.example.com/x/9")
    assert not created3 and jid3 == ready["job_id"]


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def test_export_packet_matches_approved_bytes(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    resolve_application(db, cfg, app_id)
    a = _approve(db, cfg, app_id)
    z, approved = K.export_zip(db, cfg, app_id)
    assert approved
    with zipfile.ZipFile(z) as zf:
        names = set(zf.namelist())
        for att in a["snapshot"]["attachments"]:
            import hashlib
            assert hashlib.sha256(zf.read(att["name"])).hexdigest() == att["sha256"]
        assert {"screening_answers.md", "manifest.json", "original_posting.txt", "resume_plain_text.txt"} <= names
        assert "unresolved" not in zf.read("screening_answers.md").decode()


def test_exports_are_deterministic_and_extract_in_order(db, cfg, ready, tmp_path):
    app_id = W.create_application(db, cfg, ready["job_id"])
    content = current_version(db, app_id)["content"]
    p1, p2 = resume_pdf(content, tmp_path / "a.pdf"), resume_pdf(content, tmp_path / "b.pdf")
    d1, d2 = resume_docx(content, tmp_path / "a.docx"), resume_docx(content, tmp_path / "b.docx")
    assert sha256_file(p1) == sha256_file(p2) and sha256_file(d1) == sha256_file(d2)
    for p in (p1, d1):
        ex = extraction_check(p, resume_lines(content))
        assert ex["ok"], ex
    pres = K.presentation_for(db, cfg, app_id)
    assert all(c["ok"] for c in pres["checks"] if c["label"] != "Contact details in body"), pres


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------

def test_outbound_message_requires_fresh_approval(db, cfg, ready):
    app_id = W.create_application(db, cfg, ready["job_id"])
    mid = S.save_message(db, app_id, "recruiting@example.com", "Following up", "Hello — following up on my application.")
    with pytest.raises(S.SubmitError):
        S.mark_message(db, mid, True)
    m = db.one("SELECT * FROM messages WHERE id = ?", mid)
    S.approve_message(db, mid, S.message_hash(m))
    S.save_message(db, app_id, "recruiting@example.com", "Following up", "Hello — edited.", mid)
    assert S.message_approval(db, mid) is None
    with pytest.raises(S.SubmitError):
        S.send_message(db, cfg, mid)
    m = db.one("SELECT * FROM messages WHERE id = ?", mid)
    S.approve_message(db, mid, S.message_hash(m))
    S.mark_message(db, mid, True)
    assert db.val("SELECT status FROM messages WHERE id = ?", mid) == "sent"
    with pytest.raises(S.SubmitError):
        S.save_message(db, app_id, "x@example.com", "x", "x", mid)


# ---------------------------------------------------------------------------
# Imports and optional integrations (no network)
# ---------------------------------------------------------------------------

def test_jsonld_posting_parsing_and_inaccessible_url(monkeypatch):
    html = """<html><head><script type="application/ld+json">{"@context":"https://schema.org","@type":"JobPosting",
      "title":"Data Analyst","hiringOrganization":{"@type":"Organization","name":"Fictional Freight"},
      "jobLocation":{"@type":"Place","address":{"addressLocality":"Detroit","addressRegion":"MI"}},
      "description":"<p>We need <strong>SQL</strong>.</p><ul><li>Python</li><li>Tableau dashboards</li></ul>"}</script></head><body></body></html>"""
    info = J.parse_posting_html(html, "https://x.example.com/1")
    assert info["title"] == "Data Analyst" and info["company"] == "Fictional Freight" and info["location"] == "Detroit, MI"
    assert "- Python" in info["description"]

    class R:
        status_code = 403
        text = ""
        url = "https://x"
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: R())
    with pytest.raises(J.ImportError_, match="Paste the description manually"):
        J.fetch_url("https://blocked.example.com/job")


def test_feed_parsing_and_title_filter(db):
    data = {"jobs": [{"id": 1, "title": "Senior Data Analyst", "absolute_url": "https://boards.example.com/fic/jobs/1",
                      "location": {"name": "Remote"}, "content": "&lt;p&gt;Requirements&lt;/p&gt;&lt;ul&gt;&lt;li&gt;SQL and Python for analytics work&lt;/li&gt;&lt;/ul&gt;" * 3},
                     {"id": 2, "title": "Office Manager", "absolute_url": "https://boards.example.com/fic/jobs/2",
                      "location": {"name": "NYC"}, "content": "&lt;p&gt;Run the office day to day, every day.&lt;/p&gt;" * 3}]}
    db.run("INSERT INTO job_sources (kind, identifier, label) VALUES ('greenhouse','fic','Fictional Co')")
    src = db.one("SELECT * FROM job_sources")
    res = J.run_source(db, src, ["Data Analyst"], fetcher=lambda u: data)
    assert res == {"ok": True, "created": 1, "duplicates": 0, "skipped": 1}
    res = J.run_source(db, src, ["Data Analyst"], fetcher=lambda u: data)
    assert res["duplicates"] == 1 and res["created"] == 0


def test_llm_suggestions_are_grounding_checked(cfg):
    from applydesk import llm as L
    cfg.anthropic_api_key = "test-key-not-real"
    facts = ["Automated invoice reconciliation with Python and Postgres, cutting monthly close from 6 days to 2 days"]
    fake = lambda url, headers, body: {"content": [{"type": "text", "text": "Automated reconciliation in Python, cutting close by 75% and saving $40,000"}]}
    r = L.suggest_bullet(cfg, facts[0], facts, ["SQL"], transport=fake)
    assert not r["ok"] and any("75" in p for p in r["problems"])
    good = lambda url, headers, body: {"content": [{"type": "text", "text": "Automated invoice reconciliation in Python and Postgres, cutting monthly close from 6 days to 2 days"}]}
    assert L.suggest_bullet(cfg, facts[0], facts, ["SQL"], transport=good)["ok"]


def test_secrets_and_data_are_gitignored():
    gi = (ROOT / ".gitignore").read_text()
    for pat in (".env", "data/", "demo-data/"):
        assert pat in gi
