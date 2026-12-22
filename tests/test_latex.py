"""LaTeX master resumes: parsing, grounding checks on AI plans, one-page fitting, preview routes.
All data is fictional (sample_data/fictional_resume.tex)."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from conftest import SAMPLE

from applydesk import texresume as TR
from applydesk import textailor as TX
from applydesk import workflow as W
from applydesk.render import pdf_pages
from applydesk.tailor import current_version

HAS_LATEX = TR.find_engine() is not None
needs_latex = pytest.mark.skipif(not HAS_LATEX, reason="no LaTeX engine installed")
TEX = SAMPLE / "fictional_resume.tex"

JOB = """Backend Software Engineer, New Grad
Northwind Freight — Chicago, IL

What you'll do
- Build backend services in Python and C++
- Design data pipelines and write SQL against PostgreSQL
- Debug multithreading and performance problems

Requirements
- B.S. in Computer Science
- Experience with Python, SQL and Docker
- Familiarity with Linux and Git
"""


def model():
    return TR.parse_tex(TEX.read_text())


def entry(m, title):
    return next(e for s in m["sections"] for e in s.get("entries", []) if e["title"].startswith(title) or e["org"].startswith(title))


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def test_parse_entries_alternates_blocked_and_notes():
    m = model()
    assert [s["heading"] for s in m["sections"]] == ["Education", "Experience", "Projects", "Technical Skills", "Activities"]
    assert [s["kind"] for s in m["sections"]] == ["education", "experience", "projects", "skills", "leadership"]
    assert "Backend roles" in m["notes"] and "\\documentclass" in m["preamble"] and "Robin Example" in m["header"]
    assert m["contact"]["email"] == "robin@example.com"
    job = entry(m, "Example Logistics")
    assert job["title"] == "Software Engineer Intern" and job["location"] == "Remote"
    assert (job["start_date"], job["end_date"]) == ("Jun 2026", "Aug 2026")
    assert job["bullets"][0]["text"].startswith("Cut invoice reconciliation time by 40% across 2,000+ shipments/week")
    assert "40%" in job["bullets"][0]["bold"] and "Python" in job["bullets"][0]["bold"]
    labels = {a["label"]: a["text"] for a in job["alternates"]}
    assert labels["Backend variant"].startswith("Cut invoice reconciliation time by 40%")
    assert any(a["text"].startswith("Built a ledger service") for a in job["alternates"])
    assert any("55%" in b for b in job["blocked"]) and job["blocked_numbers"] == ["55"]
    desk = entry(m, "Campus Library")
    assert [o["title"] for o in desk["heading_options"]] == ["Help Desk Assistant", "IT Assistant"]
    queue = entry(m, "Queue Simulator")
    assert queue["stack"] == "C++17, Multithreading, GoogleTest"
    assert queue["heading_options"][0]["title"] == "Message Queue Simulator in C++"
    rec = entry(m, "Recipe Recommender")
    assert not rec["alternates"] and any("25%" in b for b in rec["blocked"])  # TARGET drafts are never offered
    assert not rec["heading_options"]  # a stack listed under blocked drafts is ignored
    skills = m["sections"][3]["groups"]
    assert skills[0] == {"label": "Languages", "items": ["Python", "C++", "SQL", "Java"]}
    assert m["sections"][4]["lines"] == ["Member, Fictional State Robotics Club", "Volunteer, Springfield Code Night"]


def test_plain_and_latex_round_trip():
    text, bold = TR.tex_to_plain(r"Cut time by \textbf{$\sim$70\%} on \textbf{300+ docs/day} (A \& B) -- vs.\ ``old''")
    assert text == 'Cut time by ~70% on 300+ docs/day (A & B) – vs. "old"' and bold == ["~70%", "300+ docs/day"]
    tex = TR.plain_to_tex(text, bold)
    assert r"\textbf{\textasciitilde{}70\%}" in tex and r"\textbf{300+ docs/day}" in tex and r"A \& B" in tex and "``old''" in tex
    assert TR.tex_to_plain(tex) == (text, bold)
    assert TR.plain_to_tex("50% of #1 users_x $5 {a}") == r"50\% of \#1 users\_x \$5 \{a\}"


def test_unsupported_template_is_refused():
    with pytest.raises(TR.TexParseError):
        TR.parse_tex("\\documentclass{article}\n\\begin{document}\nHello\n\\end{document}\n")


# ---------------------------------------------------------------------------
# Plan validation (the fact checks on AI output)
# ---------------------------------------------------------------------------

def ai_reply(**over):
    m = model()
    job, queue, bike = entry(m, "Example Logistics"), entry(m, "Queue Simulator"), entry(m, "Bike Share")
    edu = entry(m, "Fictional State")
    data = {
        "summary": "Backend angle.",
        "entries": [
            {"id": edu["id"], "bullets": [{"sources": [edu["bullets"][0]["id"]], "text": edu["bullets"][0]["text"], "rank": 1}]},
            {"id": job["id"], "bullets": [
                {"sources": [job["bullets"][0]["id"], job["alternates"][0]["id"]],
                 "text": "Cut invoice reconciliation time by **40%** across **2,000+ shipments/week** by owning a Python ledger service on PostgreSQL and Docker.",
                 "rank": 2, "why": "backend variant"},
                {"sources": [job["bullets"][1]["id"]], "text": "Wrote **85 unit tests** that cut bugs by **55%**", "rank": 5},
            ]},
            {"id": queue["id"], "heading": "Message Queue Simulator in C++", "bullets": [
                {"sources": [queue["bullets"][0]["id"]], "text": "Reached **1.2M messages/sec** by replacing a mutex queue with a lock-free ring buffer in **C++17**", "rank": 3},
                {"sources": [queue["bullets"][1]["id"]], "text": "Verified correctness with **24 GoogleTest cases** using Kubernetes", "rank": 4},
            ]},
            {"id": bike["id"], "heading": "Made-Up Title", "bullets": [
                {"sources": [bike["bullets"][0]["id"]], "text": "Led a team that modeled **1.5M trips** in SQL", "rank": 6},
                {"sources": [bike["bullets"][1]["id"]], "text": bike["bullets"][1]["text"], "rank": 7},
            ]},
        ],
        "skills": [{"label": "Languages", "items": ["Python", "C++", "SQL", "Rust"]},
                   {"label": "Tools", "items": ["Docker", "PostgreSQL", "Linux", "Git"]}],
        "coursework": ["Operating Systems", "Database Systems", "Underwater Basket Weaving"],
        "activities": {m["sections"][4]["id"]: ["Volunteer, Springfield Code Night"]},
        "notes_for_candidate": ["Add CI/CD if you used it."],
        "questions": ["Which AWS services did the ledger use?"],
    }
    data.update(over)
    return json.dumps(data)


def test_validate_plan_keeps_and_flags_ungrounded_wording():
    m = model()
    plan = TX.validate_plan(m, TX.parse_reply("Here you go:\n```json\n" + ai_reply() + "\n```"), [])
    by = {pe["id"]: pe for pe in plan["entries"]}
    job, queue, bike = entry(m, "Example Logistics"), entry(m, "Queue Simulator"), entry(m, "Bike Share")
    good = by[job["id"]]["bullets"][0]
    assert not good["problems"] and good["text"].endswith("Docker") and good["bold"] == ["40%", "2,000+ shipments/week"]
    raw = json.loads(ai_reply())
    retired = by[job["id"]]["bullets"][1]  # 55% only appears in a RETIRED comment
    assert retired["text"] == TX.split_bold(raw["entries"][1]["bullets"][1]["text"])[0]  # AI wording kept...
    assert any("55" in p for p in retired["problems"])  # ...and flagged
    k8s = by[queue["id"]]["bullets"][1]
    assert "Kubernetes" in k8s["text"] and any("kubernetes" in p.lower() for p in k8s["problems"])
    led = by[bike["id"]]["bullets"][0]
    assert any("leadership" in p for p in led["problems"])
    assert {f["where"] for f in plan["flagged"]} >= {TX._entry_label(job), TX._entry_label(queue), TX._entry_label(bike)}
    assert by[queue["id"]]["heading"]["title"] == "Message Queue Simulator in C++"
    assert by[bike["id"]]["heading"] is None  # a free-form project title must keep the project's name
    assert plan["skills"][0]["items"] == ["Python", "C++", "SQL"]  # Rust isn't in the master
    assert plan["coursework"] == ["Operating Systems", "Database Systems"]
    assert {r["where"] for r in plan["rejected"]} >= {"Skills", "Bike Share Analytics"}


def test_bullet_rules_flag_weak_and_long():
    codes = lambda t, **k: {n["code"] for n in TX.bullet_rules(t, "experience", ["synergy"], **k)}
    assert "weak_opener" in codes("Helped the team with reports for 3 managers")
    assert "first_person" in codes("Built my own dashboard for 3 teams")
    assert "filler" in codes("Successfully built a tool for 3 teams")
    assert "too_long" in codes("Built " + "a very long clause " * 20)
    assert "no_action_verb" not in codes("Held errors below 2% by routing fields to review")
    assert "no_action_verb" not in codes("Comparing three editing methods on 2 models", ongoing=True)


# ---------------------------------------------------------------------------
# End to end: import, tailor, fit one page, preview
# ---------------------------------------------------------------------------

def start(cfg, tex_source=None):
    import io
    from applydesk import create_app
    app = create_app(cfg)
    c = app.test_client()
    with (io.BytesIO(tex_source.encode()) if tex_source else open(TEX, "rb")) as f:
        r = c.post("/profile/resume", data={"resume": (f, "master.tex")}, content_type="multipart/form-data", follow_redirects=True)
    assert "Imported your LaTeX master" in r.data.decode()
    r = c.post("/jobs/paste", data={"description": JOB, "url": "https://careers.example.com/northwind/backend"})
    jid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    aid = int(c.post(f"/jobs/{jid}/apply").headers["Location"].split("/")[-1].split("#")[0])
    return app, c, aid


@pytest.mark.parametrize("fmt", ["pdf", "docx"])
def test_final_claude_download_matches_the_checked_attachment(cfg, monkeypatch, fmt):
    from pathlib import Path
    from applydesk import ats, packet
    from applydesk.render import extract_text

    app, client, aid = start(cfg)
    cfg.benchmark_cmd = "fixture-benchmark"
    captured = []

    def benchmark(command, payload, timeout):
        checked_path = Path(payload["resume_file"])
        assert checked_path.suffix == f".{fmt}"
        assert payload["resume_text"] == extract_text(checked_path)
        assert "Docker" in payload["resume_text"]
        assert "EDUCATION" in {section.upper() for section in payload["sections"]}
        captured.append(checked_path.read_bytes())
        return {"score": 85, "threshold": 80, "passed": True, "flags": []}

    monkeypatch.setattr(ats, "run_benchmark_command", benchmark)
    with app.app_context():
        d = app.get_db()
        d.run("UPDATE applications SET resume_format = ? WHERE id = ?", fmt, aid)

    reply = json.loads(ai_reply())
    reply["entries"] = reply["entries"][:1]
    response = client.post(f"/applications/{aid}/tailor", data={"action": "paste", "reply": json.dumps(reply)})
    assert response.status_code == 303
    result = response.headers["Location"].split("?")[0]
    assert "data-final-download" in client.get(response.headers["Location"]).data.decode()
    downloaded = client.get(result + "?dl=1")
    assert downloaded.status_code == 200 and "attachment" in downloaded.headers["Content-Disposition"]
    assert captured == [downloaded.data]

    with app.app_context():
        d = app.get_db()
        assert any(change["type"] == "required_evidence" for change in current_version(d, aid)["changes"])
        manifest = packet.current_packet(d, cfg, aid)
        attached = next(a for a in manifest["attachments"] if a["kind"] == "resume")
        assert (packet.app_dir(cfg, aid) / "preview" / attached["name"]).read_bytes() == downloaded.data
        d.run("UPDATE applications SET resume_format = ? WHERE id = ?", "docx" if fmt == "pdf" else "pdf", aid)
    assert client.get(result + "?dl=1").status_code == 404


@needs_latex
def test_tex_master_import_tailor_and_preview(cfg):
    app, c, aid = start(cfg)
    with app.app_context():
        d = app.get_db()
        assert not d.all("SELECT id FROM facts WHERE status = 'pending'")  # a LaTeX master is confirmed on import
        assert d.val("SELECT COUNT(*) FROM facts WHERE category = 'alternate wording'") >= 3
        ver = current_version(d, aid)
    content = ver["content"]
    assert content["tex"] and content["page_fit"]["pages"] == 1 and content["page_fit"]["target"] == 1
    assert content["ai"]["source"] == "heuristic"
    page = c.get(f"/applications/{aid}").data.decode()
    assert "Tailored resume PDF" in page and "Tailor with Claude Code" in page and "pdf-page" in page
    png = c.get(f"/applications/{aid}/resume-page-1.png")
    assert png.status_code == 200 and png.data[:8] == b"\x89PNG\r\n\x1a\n"
    assert c.get(f"/applications/{aid}/resume-page-2.png").status_code == 404
    assert "Compiled with" in page and "Posting keywords" in page
    assert "All lines extracted in reading order." in page  # ATS parsers read the LaTeX PDF in order
    pdf = c.get(f"/applications/{aid}/resume.pdf")
    assert pdf.status_code == 200 and pdf.mimetype == "application/pdf" and pdf.data[:4] == b"%PDF"
    assert "attachment" not in pdf.headers.get("Content-Disposition", "")
    assert "attachment" in c.get(f"/applications/{aid}/resume.pdf?dl=1").headers["Content-Disposition"]
    tex = c.get(f"/applications/{aid}/resume.tex").data.decode()
    assert tex.startswith("\\documentclass") and "\\resumeSubheading" in tex and "Backend roles" not in tex  # notes stay private
    assert "\\section{Projects}" in tex and "\\textbf{40\\%}" in tex


def test_ai_paste_builds_checked_one_page_version(cfg):
    app, c, aid = start(cfg)
    page = c.get(f"/applications/{aid}").data.decode()
    assert "Reply with ONLY one JSON object" in page and "AUTHOR&#39;S NOTES" in page and "DO NOT USE" in page
    r = c.post(f"/applications/{aid}/tailor", data={"action": "paste", "reply": ai_reply()}, follow_redirects=True)
    body = r.data.decode()
    assert r.status_code == 200 and "Tailored with Claude" in body and "couldn&#39;t be used" in body
    assert "ApplyDesk recovered the expected text" in body and "data-final-download" in body
    with app.app_context():
        ver = current_version(app.get_db(), aid)
    content = ver["content"]
    assert ver["origin"] == "AI tailor (paste)" and content["page_fit"]["pages"] == 1
    secs = {s["heading"]: s for s in content["sections"]}
    texts = [b["text"] for e in secs["Experience"]["entries"] for b in e["bullets"] if b["include"]]
    assert any("owning a Python ledger service" in t for t in texts)
    assert not any("55%" in t for t in texts)
    assert any("55%" in item["text"] and item.get("reverted_to") for item in content["ai"]["rejected"])
    projects = [e for e in secs["Projects"]["entries"] if e["include"]]
    assert projects[0]["title"] == "Message Queue Simulator in C++"
    assert not next(e for e in secs["Projects"]["entries"] if e["title"] == "Recipe Recommender")["include"]
    assert [i["text"] for i in secs["Technical Skills"]["skills"][0]["items"]] == ["Python", "C++", "SQL"]
    assert [ln["include"] for ln in secs["Activities"]["lines"]] == [False, True]
    edu = secs["Education"]["entries"][0]["bullets"][0]
    assert edu["text"] == "Relevant Coursework: Operating Systems, Database Systems"
    assert any(c_["type"] == "ai_rewrite" for c_ in ver["changes"])
    tex = TR.content_to_tex(content)
    assert "Message Queue Simulator in C++" in tex and "Recipe Recommender" not in tex
    # Editing a bullet keeps its bold phrases and the page fit is re-checked on demand.
    form = {}
    for si, s in enumerate(content["sections"]):
        for ei, e in enumerate(s.get("entries") or []):
            for bi, b in enumerate(e["bullets"]):
                form[f"b-{si}-{ei}-{bi}-text"] = b["text"]
                if b["include"]:
                    form[f"b-{si}-{ei}-{bi}-inc"] = "on"
    with app.app_context():
        d = app.get_db()
        W.edit_resume(d, aid, form)
        assert W.fit_resume(d, aid) is None or current_version(d, aid)["content"]["page_fit"]["pages"] == 1


@needs_latex
def test_claude_code_tailor_runs_plan_then_polish(db, cfg, monkeypatch):
    from applydesk import airewrite as AI, jobs as J, profile as P
    TR.configure(None, cfg.data_dir / "texcache")
    P.import_master_resume(db, cfg.files_dir, TEX, "master.tex")
    jid, _, _ = J.add_job(db, title="Backend Software Engineer", company="Northwind Freight", description=JOB,
                          url="https://careers.example.com/northwind/backend2")
    aid = W.create_application(db, cfg, jid)
    real_which = shutil.which
    monkeypatch.setattr(AI.shutil, "which", lambda name, *a, **k: "/usr/local/bin/claude" if name == "claude" else real_which(name, *a, **k))
    prompts = []

    def runner(argv, input, cwd, timeout, **kw):
        prompts.append(input)
        result = ai_reply() if len(prompts) == 1 else json.dumps({"bullets": []})
        return subprocess.CompletedProcess(argv, 0, json.dumps({"type": "result", "is_error": False, "result": result}), "")

    res = TX.tailor_with_claude_code(db, cfg, aid, runner=runner)
    assert res["bullets"] >= 5 and res["rejected"] + res["flagged"] >= 3
    assert "TRUTHFULNESS" in prompts[0] and "Northwind Freight" in prompts[0]
    ver = current_version(db, aid)
    assert ver["origin"] == "AI tailor (claude_code)" and ver["content"]["page_fit"]["pages"] == 1
    assert db.one("SELECT id FROM questions WHERE application_id = ? AND prompt LIKE 'Which AWS%'", aid)


@needs_latex
def test_fit_trims_to_one_page_and_compile_is_deterministic(tmp_path):
    TR.configure(None, None)
    m = model()
    # Pad the projects so the full resume needs two pages.
    proj = next(s for s in m["sections"] if s["kind"] == "projects")
    for e in proj["entries"]:
        for i in range(10):
            e["bullets"].append({"id": f"{e['id']}B{len(e['bullets'])}", "latex": "", "bold": [],
                                 "text": f"Documented design decision {i} for {e['title']} in a written review shared with classmates and instructors"})
    plan = TX.heuristic_plan(m, {"terms": {}, "essential": [], "preferred": [], "responsibilities": []})
    content, _ = TX.plan_to_content(m, plan, m["contact"], [], None)
    for s_ in content["sections"]:  # lift the per-entry caps so the padded resume needs two pages
        for e in s_.get("entries") or []:
            for b in e["bullets"]:
                if b.pop("capped", False):
                    b["include"] = True
    out, changes = TX.fit_tex(content, 1)
    assert out["page_fit"]["start_pages"] >= 2 and out["page_fit"]["pages"] == 1 and out["page_fit"]["ok"]
    assert out["page_fit"]["fill"] > 0.7 and any(c_["type"] == "fit_cut" for c_ in changes)
    a = TR.compile_tex(TR.content_to_tex(out))
    b = TR.compile_tex(TR.content_to_tex(out))
    assert a == b  # identical bytes, so approval hashes stay stable
    p = tmp_path / "r.pdf"
    p.write_bytes(a)
    assert pdf_pages(p) == 1
    measured = TR.pdf_measure(p)
    assert len(measured["bullets"]) == len(TX.shown_bullets(out)) and not measured["overflow"]


def test_approximate_preview_without_latex(tmp_path):
    TR.configure("definitely-not-a-latex-engine", None)
    try:
        m = model()
        plan = TX.heuristic_plan(m, {"terms": {}, "essential": [], "preferred": [], "responsibilities": []})
        content, _ = TX.plan_to_content(m, plan, m["contact"], [], None)
        from applydesk.render import resume_pdf
        p = resume_pdf(content, tmp_path / "approx.pdf")
        assert pdf_pages(p) >= 1 and TR.last_render()["approximate"]
        from applydesk.render import extract_text
        text = extract_text(p)
        assert "Example Logistics Inc." in text
        assert "(cid:" not in text and "\u2022" in text  # bullets read as "•", not "(cid:127)"
    finally:
        TR.configure(None, None)


def test_bullets_extract_as_unicode_with_builtin_fonts(tmp_path, monkeypatch):
    """With no TrueType serif font found, the preview uses built-in Times; bullets must still extract."""
    TR.configure("definitely-not-a-latex-engine", None)
    monkeypatch.setattr(TR, "_serif_fonts", lambda: ["Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic"])
    try:
        m = model()
        plan = TX.heuristic_plan(m, {"terms": {}, "essential": [], "preferred": [], "responsibilities": []})
        content, _ = TX.plan_to_content(m, plan, m["contact"], [], None)
        from applydesk.render import extract_text, resume_pdf
        text = extract_text(resume_pdf(content, tmp_path / "approx.pdf"))
        assert "(cid:" not in text and "\u2022" in text
    finally:
        TR.configure(None, None)


# ---------------------------------------------------------------------------
# ATS rules from the resume-advice review: title, acronyms, frequency, file name, estimates
# ---------------------------------------------------------------------------

def test_core_title_and_file_name():
    assert TX.core_title("Software Engineer, New Grad (2027)") == "Software Engineer"
    assert TX.core_title("Machine Learning Engineer - Inference") == "Machine Learning Engineer"
    assert TX.core_title("Software Engineer Intern") == "Software Engineer Intern"
    assert TX.resume_filename("Robin Example", "Backend Software Engineer, New Grad", "pdf", 2026) == \
        "Robin_Example_Backend_Software_Engineer_2026.pdf"


def test_estimated_numbers_and_changed_numbers_are_flagged_not_refused():
    m = model()
    job, queue = entry(m, "Example Logistics"), entry(m, "Queue Simulator")
    raw = json.loads(ai_reply())
    raw["entries"][1]["bullets"][1]["text"] = "Wrote **85 unit tests** covering **12 ledger edge cases** for the ledger service"
    raw["entries"][2]["bullets"][0]["text"] = "Reached **2.4M messages/sec** by replacing a mutex queue with a lock-free ring buffer in **C++17**"
    raw["title_suggestions"] = [{"id": job["id"], "title": "Backend Software Engineer Intern", "why": "matches the posting"}]
    raw["headline"] = "Backend Software Engineer | Python · C++ · Rust"
    plan = TX.validate_plan(m, raw, [], "Backend Software Engineer, New Grad")
    by = {pe["id"]: pe for pe in plan["entries"]}
    est = by[job["id"]]["bullets"][1]
    assert not est["problems"] and est["estimated"] == ["12"]  # new number kept, marked for you to defend
    changed = by[queue["id"]]["bullets"][0]
    assert "2.4M" in changed["text"] and any("1.2M became 2.4M" in p for p in changed["problems"])
    assert plan["title_suggestions"][0]["title"] == "Backend Software Engineer Intern"
    assert "headline" not in plan  # no line is ever added under the name, even if the reply offers one


@needs_latex
def test_no_headline_acronyms_readiness_and_title_suggestion(cfg):
    app, c, aid = start(cfg)
    with app.app_context():
        ver = current_version(app.get_db(), aid)
    content = ver["content"]
    # The header stays as the template has it: no headline line under the name.
    assert "headline" not in content
    tex = TR.content_to_tex(content)
    assert "Backend Software Engineer $|$" not in tex and "\\hypersetup{pdftitle=" in tex
    page = c.get(f"/applications/{aid}").data.decode()
    assert "ATS &amp; recruiter checklist" in page and "Posting&#39;s exact job title on the page" in page
    assert "What an ATS reads from this PDF" in page and "Robin_Example_Backend_Software_Engineer_" in page
    dl = c.get(f"/applications/{aid}/resume.pdf?dl=1").headers["Content-Disposition"]
    assert "Robin_Example_Backend_Software_Engineer_" in dl
    # A title suggestion from Claude is applied only when you click it.
    raw = json.loads(ai_reply())
    job = entry(model(), "Example Logistics")
    raw["title_suggestions"] = [{"id": job["id"], "title": "Backend Software Engineer Intern", "why": "matches the posting"}]
    c.post(f"/applications/{aid}/tailor", data={"action": "paste", "reply": json.dumps(raw)})
    with app.app_context():
        content = current_version(app.get_db(), aid)["content"]
    exp = next(s for s in content["sections"] if s["heading"] == "Experience")["entries"][0]
    assert exp["title"] == "Software Engineer Intern" and content["ai"]["title_suggestions"]
    r = c.post(f"/applications/{aid}/tailor", data={"action": "apply_title", "idx": "0"}, follow_redirects=True)
    assert "Title changed on this resume only" in r.data.decode()
    with app.app_context():
        v = current_version(app.get_db(), aid)
    exp = next(s for s in v["content"]["sections"] if s["heading"] == "Experience")["entries"][0]
    assert exp["title"] == "Backend Software Engineer Intern" and v["origin"] == "title change"
    assert "Backend Software Engineer Intern" in TR.content_to_tex(v["content"])


def test_acronym_pairs_and_skill_expansion():
    posting = "Deploy services on Amazon Web Services and build machine learning (ML) features."
    content = {"sections": [{"heading": "Technical Skills", "kind": "skills",
                             "skills": [{"label": "Tools", "items": [{"text": "AWS", "fact_ids": []}, {"text": "Docker", "fact_ids": []}]}]}],
               "contact": {}}
    ch = TX.expand_skill_acronyms(content, posting)
    assert content["sections"][0]["skills"][0]["items"][0]["text"] == "Amazon Web Services (AWS)" and ch
    pairs = TX.acronym_pairs(posting, "Built ML models; Amazon Web Services (AWS)")
    assert {p["acronym"]: p["ok"] for p in pairs} == {"AWS": True, "ML": False}


def test_no_false_positives_on_reordered_figures_and_versioned_stack():
    src = ["Cut backdoor attack success rate from 93% to 10% and restored clean accuracy from 52% to 95% by applying pruning"]
    assert TX.changed_numbers("Restored clean accuracy from 52% to 95% and cut attack success from 93% to 10%", src) == []
    assert TX.grounding("Raised throughput with a custom C++ benchmark", ["Raised throughput with a custom benchmark"],
                        "Limit Order Book C++17, Multithreading", []) == []


def test_implied_terms_allow_accurate_mirroring():
    src = ["Cut entry time by owning a Python extraction pipeline from PyTorch training to a production FastAPI service"]
    assert TX.grounding("Built a Python data pipeline and REST API for machine learning inference", src, "", []) == []
    assert TX.grounding("Built a Kubernetes data pipeline", src, "", [])  # still refuses tools the sources don't show


def test_models_and_tasks_imply_their_field():
    src = ["Reached 83% mean accuracy across 690K+ gameplay snapshots by training a YOLOv4 model on custom-annotated "
           "League of Legends footage to classify enemy unit formations live"]
    bullet = ("Trained a YOLOv4 computer vision model to 83% mean accuracy across 690K+ annotated gameplay snapshots, "
              "classifying enemy unit formations from live frames")
    assert TX.grounding(bullet, src, "", []) == []
    assert TX.grounding("Built a deep learning and machine learning pipeline", src, "", []) == []
    assert TX.grounding("Applied natural language processing to chat logs", src, "", [])  # a vision project isn't NLP
    nlp = ["Fine-tuned BERT with Hugging Face to tag support tickets"]
    assert TX.grounding("Built a natural language processing model", nlp, "", []) == []
    assert TX.grounding("Built a computer vision model", nlp, "", [])
    assert TX.grounding("Used computer vision to grade answers", ["Wrote a React quiz app"], "", [])


def test_everyday_tools_are_skills_only():
    content = {"contact": {}, "sections": [
        {"heading": "Technical Skills", "kind": "skills", "skills": [{"label": "Tools", "items": [
            {"text": "Git", "fact_ids": []}, {"text": "Linux", "fact_ids": []}, {"text": "Docker", "fact_ids": []}]}]}]}
    parsed = {"terms": {"git": "Git", "linux": "Linux", "docker": "Docker"}, "essential_terms": ["git", "linux", "docker"]}
    kr = TX.keyword_report(content, parsed, None)
    assert kr["covered"] == 3  # listed in Skills, so they count as covered
    assert [t["canon"] for t in kr["top_terms"]] == ["docker"]  # but only Docker needs to show up in a bullet too
    assert "Git, Linux, Bash, Jira" in TX.RULES


@pytest.mark.parametrize(("title", "responsibility", "evidence"), [
    ("Streaming Infrastructure Engineer", "Diagnose latency and concurrent processing bottlenecks.", "mutex queue"),
    ("Product Analytics Scientist", "Analyze demand and recommend product decisions.", "weekend demand peaks"),
    ("Software Test Automation Engineer", "Design automated tests and use randomized stress runs to find regressions.",
     "randomized stress run"),
    ("Software Engineer, Early Career", "Join a small team to ship features and debug issues.", "randomized stress run"),
    ("Associate, Technology", "Join a small team to solve problems and learn on the job.", "randomized stress run"),
])
def test_final_pdf_recovers_role_evidence_omitted_by_claude(cfg, tmp_path, title, responsibility, evidence):
    from applydesk import jobs
    from applydesk.render import extract_text

    app, client, aid = start(cfg)
    with app.app_context():
        db = app.get_db()
        job_id = db.val("SELECT job_id FROM applications WHERE id = ?", aid)
        db.run("UPDATE jobs SET title=?, description=? WHERE id=?", title,
               f"{title}\nResponsibilities\n- {responsibility}", job_id)
        jobs.reparse_job(db, job_id)
    reply = json.loads(ai_reply())
    reply["entries"] = reply["entries"][:1]  # the proposed draft omitted all work and projects
    response = client.post(f"/applications/{aid}/tailor", data={"action": "paste", "reply": json.dumps(reply)})
    assert response.status_code == 303 and response.headers["Location"].endswith("?download=1")
    result = client.get(response.headers["Location"].split("?")[0] + "?dl=1")
    assert result.status_code == 200 and "attachment" in result.headers["Content-Disposition"]
    path = tmp_path / "download.pdf"
    path.write_bytes(result.data)
    assert pdf_pages(path) == 1
    text = " ".join(extract_text(path).lower().split())
    assert evidence in text
    if title == "Software Test Automation Engineer":
        projects = text.split("projects", 1)[1]
        assert "mutex queue" not in projects or projects.index(evidence) < projects.index("mutex queue")
    if title == "Software Engineer, Early Career":
        assert text.index("cut invoice reconciliation") < text.index(evidence)


def test_final_pdf_never_repeats_a_result_claude_reworded(cfg, tmp_path):
    from applydesk import jobs
    from applydesk.render import extract_text

    app, client, aid = start(cfg)
    with app.app_context():
        db = app.get_db()
        job_id = db.val("SELECT job_id FROM applications WHERE id = ?", aid)
        db.run("UPDATE jobs SET title=?, description=? WHERE id=?", "Software Engineer, Early Career",
               "Software Engineer, Early Career\nResponsibilities\n- Join a small team to ship features and debug issues.", job_id)
        jobs.reparse_job(db, job_id)
    m = model()
    job = entry(m, "Example Logistics")
    variant = job["alternates"][0]  # the same 40% result as the first primary bullet, worded differently
    reply = json.loads(ai_reply())
    reply["entries"] = reply["entries"][:1] + [{"id": job["id"], "bullets": [
        {"sources": [variant["id"]], "text": variant["text"], "rank": 2}]}]
    response = client.post(f"/applications/{aid}/tailor", data={"action": "paste", "reply": json.dumps(reply)})
    assert response.status_code == 303
    result = client.get(response.headers["Location"].split("?")[0] + "?dl=1")
    assert result.status_code == 200
    path = tmp_path / "download.pdf"
    path.write_bytes(result.data)
    text = " ".join(extract_text(path).lower().split())
    assert text.count("cut invoice reconciliation time") == 1
    assert "end to end" in text  # the wording Claude chose is the one kept
    assert "randomized stress run" in text  # distinct evidence is still recovered


def test_claude_order_is_kept_unless_evidence_is_clearly_stronger():
    a, b, c = ({"text": t, "include": True, "rank": r} for t, r in (("a", 2), ("b", 1), ("c", 3)))
    entry = {"bullets": [c, b, a]}
    draft = {id(a): 0, id(b): 1}  # Claude put a before b; c was restored locally
    TX._order_entry(entry, draft, {id(a): 4.0, id(b): 6.0, id(c): 5.0})
    # b is stronger than a but not by the margin, so Claude's a-before-b stands; c slots in by strength
    assert [x["text"] for x in entry["bullets"]] == ["c", "a", "b"]
    TX._order_entry(entry, draft, {id(a): 4.0, id(b): 4.0 + TX.REORDER_MARGIN, id(c): 1.0})
    assert [x["text"] for x in entry["bullets"]] == ["b", "a", "c"]


def test_restored_evidence_must_clearly_outrank_a_bullet_claude_chose():
    chosen = {"required_evidence": True, "rank": 5}
    assert TX.keep_priority({"required_evidence": True, "rank": 2, "restored": True}) > TX.keep_priority(chosen)
    assert TX.keep_priority({"required_evidence": True, "rank": 2, "restored": True}) < TX.keep_priority({**chosen, "rank": 15})
    assert TX.keep_priority(chosen) < TX.keep_priority({"rank": 1})  # required evidence always outlasts the rest


def _paste_primary_bullets(client, aid, titles=("Example Logistics", "Queue Simulator", "Bike Share")):
    m = model()
    reply = json.loads(ai_reply())
    rank = 1
    entries = reply["entries"][:1]
    for title in titles:
        e = entry(m, title)
        bullets = []
        for b in e["bullets"]:
            rank += 1
            bullets.append({"sources": [b["id"]], "text": b["text"], "rank": rank})
        entries.append({"id": e["id"], "bullets": bullets})
    reply["entries"] = entries
    return client.post(f"/applications/{aid}/tailor", data={"action": "paste", "reply": json.dumps(reply)})


def test_unconfirmed_bullet_is_cut_before_confirmed_evidence(cfg):
    from applydesk import profile
    from applydesk.tailor import current_version

    app, client, aid = start(cfg)
    with app.app_context():
        db = app.get_db()
        tex = TX.master_tex(profile.current_master(db))
        job = next(e for _, e in TX.iter_entries(tex) if "Example Logistics" in (e.get("org") or "") + e["title"])
        pending = job["bullets"][0]  # Claude ranks this one first
        db.run("UPDATE facts SET status = 'pending' WHERE id = ?", pending["fact_id"])
    assert _paste_primary_bullets(client, aid).status_code == 303
    with app.app_context():
        content = current_version(app.get_db(), aid)["content"]
    shown = [b for s in content["sections"] if s["kind"] in TX.EVIDENCE_SECTIONS for e in s.get("entries", [])
             if e["include"] for b in e["bullets"] if b["include"] or b.get("fit_cut")]
    unverified = next(b for b in shown if b["fact_ids"] == [pending["fact_id"]])
    assert len(shown) > 1 and all(b["relevance"] > unverified["relevance"] for b in shown if b is not unverified)


@pytest.mark.parametrize("fmt", ["pdf", "docx"])
def test_export_reports_every_bullet_it_leaves_out(cfg, tmp_path, fmt):
    from applydesk import final_resume
    from applydesk.render import extract_text
    from applydesk.tailor import current_version

    app, client, aid = start(cfg)
    with app.app_context():
        app.get_db().run("UPDATE applications SET resume_format = ? WHERE id = ?", fmt, aid)
    response = _paste_primary_bullets(client, aid)
    result = client.get(response.headers["Location"].split("?")[0] + "?dl=1")
    path = tmp_path / f"download.{fmt}"
    path.write_bytes(result.data)
    text = " ".join(extract_text(path).split())
    with app.app_context():
        db = app.get_db()
        version = current_version(db, aid)
        report, _ = final_resume.prepared(cfg, db.one("SELECT * FROM applications WHERE id = ?", aid), version)
    omitted = {item["text"] for item in report["fit_omitted"]}
    saved = [text_ for _, text_ in final_resume._shown(version["content"])]
    assert saved and omitted <= set(saved)
    for bullet in saved:
        assert (bullet.rstrip(".")[:40] in text) == (bullet not in omitted)


def test_complete_claude_draft_keeps_claude_ranks_and_restores_nothing():
    def bullet(i, text, rank, include=True):
        return {"text": text, "include": include, "rank": rank, "fact_ids": [i], "flags": [], "estimated": [], "relevance": 0}

    # Claude ranked the plain bullets first and the keyword-heavy, measured ones last.
    plain = [bullet(i, f"Wrote internal notes for release {i}.", i + 1) for i in range(8)]
    loud = [bullet(10 + i, f"Deployed a production service that cut latency from {90 + i}% to {10 + i}% and traced stalls.", 9 + i)
            for i in range(TX.FULL_DRAFT_BULLETS - 8)]
    left_out = bullet(99, "Deployed a production pipeline that cut cost from 80% to 20% and traced a root cause.", 9999, include=False)
    content = {"sections": [
        {"kind": "experience", "heading": "Experience", "entries": [{"title": "Intern", "include": True, "bullets": plain[:4] + loud}]},
        {"kind": "projects", "heading": "Projects", "entries": [{"title": "P", "include": True, "bullets": plain[4:] + [left_out]}]}]}
    job = {"title": "Software Engineer", "description": "Ship features."}
    confirmed = {b["fact_ids"][0] for b in plain + loud + [left_out]}
    drafted = sorted(plain + loud, key=lambda b: b["rank"])
    assert TX.rank_role_evidence(content, {}, job, confirmed, trust_draft=True) == []
    assert [b["rank"] for b in drafted] == list(range(1, len(drafted) + 1))  # Claude's order, untouched
    assert not left_out["include"] and left_out["rank"] > len(drafted)
    assert all(a["relevance"] > b["relevance"] for a, b in zip(drafted, drafted[1:]))  # and that is the cut order
    assert [b["text"] for b in content["sections"][0]["entries"][0]["bullets"]] == [b["text"] for b in plain[:4] + loud]
    # A thin draft leaves room, so the same strong bullet is offered.
    for b in plain[2:] + loud[1:]:
        b["include"], b["rank"] = False, 9999
    TX.rank_role_evidence(content, {}, job, confirmed, trust_draft=True)
    assert left_out["include"]


def test_fact_check_accepts_what_the_entry_shows_anywhere_and_fields_its_methods_prove():
    tex = model()
    known = TX.entry_terms(entry(tex, "Example Logistics"))
    # A term the entry shows in any bullet or alternate wording is the candidate's to claim in all its bullets...
    assert TX.grounding("Built a service with Docker", ["Built a service"], "", [], known) == []
    # ...but a tool only another entry shows is questioned.
    assert TX.grounding("Built a service with Flask", ["Built a service"], "", [], known)
    assert "kubernetes" not in known
    assert TX.grounding("Deployed the service on Kubernetes", ["Built a service"], "", [], known)
    # Statistical methods prove statistics without the word appearing.
    src = ["Estimated a +0.75 pp effect with propensity weighting, matching and fixed effects; compared models with a paired bootstrap"]
    assert TX.grounding("Applied statistics for causal inference with propensity weighting", src, "", []) == []
    assert TX.grounding("Applied statistics to a React quiz app", ["Wrote a React quiz app"], "", [])


def test_complete_claude_draft_is_not_held_to_the_usual_bullets_per_entry():
    def bullet(i, rank, include=True, capped=False):
        b = {"text": f"Shipped release {i}.", "include": include, "rank": rank, "fact_ids": [i], "flags": [], "estimated": [], "relevance": 0}
        if capped:
            b["capped"] = True
        return b

    def content(extra):
        big = [bullet(i, i + 1) for i in range(3)] + [bullet(20 + i, 4 + i, include=False, capped=True) for i in range(4)]
        return {"sections": [{"kind": "projects", "heading": "Projects", "entries": [
            {"title": "Big", "include": True, "bullets": big},
            {"title": "Rest", "include": True, "bullets": [bullet(40 + i, 8 + i) for i in range(extra)]}]}]}

    full, thin = content(TX.FULL_DRAFT_BULLETS), content(2)
    TX._lift_entry_caps(full)
    TX._lift_entry_caps(thin)
    shown = [b for b in full["sections"][0]["entries"][0]["bullets"] if b["include"]]
    assert [b["rank"] for b in shown] == [1, 2, 3, 4, 5] == list(range(1, TX.FULL_DRAFT_ENTRY_CAP + 1))  # by rank, to the ceiling
    assert sum(b["include"] for b in thin["sections"][0]["entries"][0]["bullets"]) == 3  # a thin draft keeps the usual limit


def test_activity_counts_are_not_outcomes_and_judgment_is_recognized():
    import re

    def outcome_figure(text):
        return bool(re.search(TX.MEASURED_FIGURE, re.sub(TX.ACTIVITY_COUNT, " ", text.casefold())))

    assert not outcome_figure("Ran 37 unit tests and observed no ThreadSanitizer race reports")
    assert not outcome_figure("Guarded every run with 18 automated data-quality checks and a 122-test suite")
    assert not outcome_figure("Bounded usage with 4 stopping conditions across 43K+ Riot API calls")
    assert outcome_figure("Raised matching throughput from 8.5M to 14M messages/sec")
    assert outcome_figure("Reached 94% field-level accuracy across 800+ documents")
    assert outcome_figure("Achieved 83-91% core-logic test coverage across 36 offline tests")  # the coverage, not the count
    for text in ("traced multi-millisecond stalls to hash-map rehashing", "trading some throughput for accuracy",
                 "80% of flagged players lapsed, compared with 33% overall", "a flag rate tuned to the cost of a false accusation"):
        assert re.search(TX.DEPTH_CUES, text), text
    assert not re.search(TX.DEPTH_CUES, "fine-tuned layoutlm with pytorch and hugging face")
    for phrase in ("Depth beats breadth", "Show judgment, not just output", "Outcome or activity count",
                   "A project left with a single bullet after that cut is dropped whole"):
        assert phrase in TX.RULES


def test_skills_nothing_on_the_page_uses_are_reported():
    content = {"contact": {}, "sections": [
        {"heading": "Projects", "kind": "projects", "entries": [
            {"title": "Order Book", "stack": "C++17, ThreadSanitizer", "include": True, "bullets": [
                {"text": "Deployed the matching service with Docker", "include": True},
                {"text": "Built a lock-free ring buffer", "include": False}]}]},
        {"heading": "Technical Skills", "kind": "skills", "skills": [
            {"label": "Languages", "items": [{"text": "Go"}]},
            {"label": "Systems", "items": [{"text": "Docker"}, {"text": "Lock-Free Concurrency"}, {"text": "Kubernetes"},
                                           {"text": "ThreadSanitizer"}, {"text": "Git"}]}]}]}
    assert TX.unbacked_skills(content, {"terms": {"kubernetes": "Kubernetes"}}) == ["Lock-Free Concurrency"]


def test_three_graders_are_requested_read_and_kept_with_the_version():
    for phrase in ("three graders", '"ATS screen"', '"Recruiter skim"', '"Hiring engineer"', "Revise at most twice", '"grades"'):
        assert phrase in TX.RULES
    raw = {"grades": [{"grader": "ATS screen", "score": 9, "reasoning": "Title and terms present.", "weakest": "No CI/CD."},
                      {"grader": "Recruiter skim", "score": "7.5", "reasoning": "Impact is clear."},
                      {"grader": "Hiring engineer", "score": 14, "reasoning": "Deep."}, "junk", {"grader": "x", "score": "n/a"}],
           "revisions": "1"}
    review = TX.read_grades(raw)
    assert [(g["grader"], g["score"]) for g in review["grades"]] == [("ATS screen", 9), ("Recruiter skim", 7.5), ("Hiring engineer", 10)]
    assert review["revisions"] == 1 and review["grades"][0]["weakest"] == "No CI/CD."
    assert TX.read_grades({}) is None  # an older reply without grades still works
    import json
    m = model()
    data = json.loads(ai_reply())
    assert TX.validate_plan(m, data, [])["review"] is None
    data.update(raw)
    plan = TX.validate_plan(m, data, [])
    content, _ = TX.plan_to_content(m, plan, {}, [], None)
    assert content["ai"]["review"]["grades"][2]["score"] == 10


def test_tagged_titles_known_acronyms_and_unbacked_skills_need_no_hand_editing():
    assert TX.core_title("#Engineer, Full-Stack Platform Development") == "Engineer"
    assert TX.resume_filename("Robin Example", "#Engineer, Full-Stack Platform Development", "pdf", 2026) == "Robin_Example_Engineer_2026.pdf"
    assert TX.resume_filename("Robin Example", "C++ Developer", "pdf", 2026) == "Robin_Example_C++_Developer_2026.pdf"
    assert TX.acronym_pairs("We build AI applications and APIs on AWS", "Built AI tools on AWS") == [
        {"acronym": "AWS", "full": "Amazon Web Services", "ok": False, "missing": "Amazon Web Services"}]
    assert "Never expand acronyms every reader knows" in TX.RULES
    content = {"contact": {}, "sections": [
        {"heading": "Projects", "kind": "projects", "entries": [
            {"title": "Order Book", "stack": "C++17", "include": True, "bullets": [
                {"text": "Deployed the matching service with Docker", "include": True},
                {"text": "Ran the suite under ThreadSanitizer", "include": False}]}]},
        {"heading": "Technical Skills", "kind": "skills", "skills": [
            {"label": "Languages", "items": [{"text": "Go", "fact_ids": []}]},
            {"label": "Tools", "items": [{"text": "Docker", "fact_ids": [1]}, {"text": "ThreadSanitizer", "fact_ids": [2]},
                                         {"text": "Kubernetes", "fact_ids": [3]}, {"text": "Git", "fact_ids": [4]}]},
            {"label": "Other", "items": [{"text": "Perforce", "fact_ids": [5]}]}]}]}
    changes = TX.drop_unbacked_skills(content, {"terms": {"kubernetes": "Kubernetes"}})
    assert sorted(c["before"] for c in changes) == ["Perforce", "ThreadSanitizer"]
    groups = content["sections"][1]["skills"]
    assert [(g["label"], [i["text"] for i in g["items"]]) for g in groups] == [("Languages", ["Go"]), ("Tools", ["Docker", "Kubernetes", "Git"])]


def test_skills_the_posting_asks_for_by_kind_or_phrase_are_kept():
    """A posting that asks for "AI-assisted development tools" or "object-oriented design principles" keeps the
    master's matching Skills items even though no bullet shows them."""
    def page():
        return {"contact": {}, "sections": [
            {"heading": "Projects", "kind": "projects", "entries": [
                {"title": "Order Book", "stack": "C++17", "include": True, "bullets": [{"text": "Deployed with Docker", "include": True}]}]},
            {"heading": "Technical Skills", "kind": "skills", "skills": [
                {"label": "Systems", "items": [{"text": "Object-Oriented Design", "fact_ids": []}, {"text": "Causal Inference", "fact_ids": []}]},
                {"label": "Tools & AI Workflow", "items": [{"text": "Docker", "fact_ids": []}, {"text": "Claude Code", "fact_ids": []},
                                                           {"text": "Cursor", "fact_ids": []}, {"text": "Codex", "fact_ids": []}]}]}]}
    asks = {"terms": {}, "essential": [
        {"text": "Experience with data structure implementation, basic algorithm development, and/or object-oriented design principles"},
        {"text": "Experience using AI-assisted development tools in academic or professional settings"}]}
    content = page()
    assert [c["before"] for c in TX.drop_unbacked_skills(content, asks)] == ["Causal Inference"]
    assert [i["text"] for i in content["sections"][1]["skills"][1]["items"]] == ["Docker", "Claude Code", "Cursor", "Codex"]
    silent = {"terms": {}, "essential": [{"text": "Experience with Docker and curiosity about new tools"}]}
    assert sorted(c["before"] for c in TX.drop_unbacked_skills(page(), silent)) == [
        "Causal Inference", "Claude Code", "Codex", "Cursor", "Object-Oriented Design"]
    assert "AI-assisted development tools" in TX.RULES


LINKED = TEX.read_text().replace(
    r"{\textbf{Queue Simulator} $|$ \emph{C++17, Multithreading, GoogleTest}}{}",
    r"{\textbf{Queue Simulator} $|$ \emph{C++17, Multithreading, GoogleTest}}"
    r"{\href{https://github.com/example/queue-sim}{\underline{GitHub}} $|$ \href{https://example.github.io/queue-sim/}{\underline{Demo}}}")


def test_project_links_are_links_not_dates():
    assert LINKED != TEX.read_text()
    e = next(e for s in TR.parse_tex(LINKED)["sections"] for e in s.get("entries", []) or [] if e["title"] == "Queue Simulator")
    assert e["links"] == [{"url": "https://github.com/example/queue-sim", "label": "GitHub"},
                          {"url": "https://example.github.io/queue-sim/", "label": "Demo"}]
    assert e["dates"] == "" and e["end_date"] == "" and e["stack"] == "C++17, Multithreading, GoogleTest"
    plain = next(e for s in model()["sections"] for e in s.get("entries", []) or [] if e["title"] == "Queue Simulator")
    assert "links" not in plain


@needs_latex
def test_project_links_reach_the_tailored_pdf(cfg):
    """Repo and demo links in the master's project heading stay clickable in the tailored PDF, even when the
    heading is rewritten, and don't break the reading-order check."""
    app, c, aid = start(cfg, LINKED)
    with app.app_context():
        content = current_version(app.get_db(), aid)["content"]
    proj = next(e for s in content["sections"] for e in s.get("entries", []) or [] if e["tex"]["name"] == "Queue Simulator")
    assert proj["include"] and [l["label"] for l in proj["tex"]["links"]] == ["GitHub", "Demo"]
    assert "All lines extracted in reading order." in c.get(f"/applications/{aid}").data.decode()
    assert r"\href{https://github.com/example/queue-sim}" in c.get(f"/applications/{aid}/resume.tex").data.decode()
    import io
    from pypdf import PdfReader
    page = PdfReader(io.BytesIO(c.get(f"/applications/{aid}/resume.pdf").data)).pages[0]
    uris = {a.get_object().get("/A", {}).get("/URI") for a in page.get("/Annots") or []}
    assert {"https://github.com/example/queue-sim", "https://example.github.io/queue-sim/"} <= uris
    retitled = dict(proj, title="Queue Simulator – Concurrent Job Scheduler")
    assert r"\href{https://example.github.io/queue-sim/}" in TR._entry_tex(retitled)
    assert "GitHub" in TX.RULES and "one craft" in TX.RULES
    assert "lead each role or project with its strongest accomplishment" in TX.RULES  # per entry, not craft-first


def test_false_alarms_no_longer_push_real_evidence_off_the_page():
    """Two fact-check flags that sent a tests-and-CI/CD bullet to the bottom of the ranking, where the page fit cut it."""
    src = ["Wrote automated regression tests that ran in GitHub Actions on every push, with a passing run triggering "
           "deployment to EC2. Released to staff only after a parallel run alongside manual entry."]
    rewrite = "Set up CI/CD in which regression tests ran in GitHub Actions on every push and gated deployment to EC2"
    assert TX.grounding(rewrite, src, "", [], frozenset({"ci/cd"})) == []  # "alongside manual entry" is not a team
    teamed = ["Built the service alongside two engineers on the platform team."]
    assert "drops the team attribution in the sources" in TX.grounding("Built the service", teamed, "", [])
    ops = ["Tracked processing time and time saved, logging hallucinated extractions."]
    assert TX.grounding("Monitored operations by tracking processing time and time saved", ops, "", []) == []
    assert "takes its full 4 bullets" in TX.RULES and 'Write "about 70%"' in TX.RULES


def test_tilde_prints_as_a_plain_tilde():
    master = {"latex": r"Cut entry time by \textbf{$\sim$70\%} across \textbf{$\sim$300 documents/week}",
              "text": "Cut entry time by ~70% across ~300 documents/week", "orig_text": "Cut entry time by ~70% across ~300 documents/week"}
    out = TR._bullet_tex(master)
    assert r"$\sim$" not in out and out.count(r"\textasciitilde{}") == 2
    assert r"$\sim$" not in TR._bullet_tex({"text": "Cut entry time by ~70%", "bold": []})
