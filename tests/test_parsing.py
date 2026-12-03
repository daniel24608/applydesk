"""Resume parsing across layouts: right-aligned dates/locations, wrapped bullets and lines,
tab-separated DOCX headers, pasted text. All fictional."""
from __future__ import annotations

from pathlib import Path

import pytest

from applydesk import profile as P
from applydesk import workflow as W
from applydesk.resume_parser import merge_wrapped, parse_resume, split_location, _lines_from_text
from applydesk.tailor import current_version, iter_bullets

from conftest import SAMPLE, confirm_everything


def entries(parsed, kind):
    return [e for s in parsed.sections if s["kind"] == kind for e in s.get("entries", [])]


def test_pdf_with_right_aligned_dates_and_wrapped_lines():
    r = parse_resume(SAMPLE / "fictional_resume_cs.pdf")
    edu = entries(r, "education")
    assert len(edu) == 1, [e["title"] for e in edu]          # the wrapped "Algorithms" is not its own entry
    e = edu[0]
    assert (e["title"], e["org"], e["location"]) == ("Bachelor of Science in Computer Science", "Lakeshore State University", "Ann Arbor, MI")
    assert (e["start_date"], e["end_date"]) == ("Aug 2023", "May 2027")
    assert "GPA: 3.83/4.0" in e["bullets"]
    assert any(b.endswith("Data Structures & Algorithms") for b in e["bullets"])

    exp = entries(r, "experience")
    assert [(x["title"], x["org"], x["location"]) for x in exp] == [
        ("Software Engineering Intern", "Northbeam Search", "Seattle, WA"),
        ("Student Software Developer", "Campus Dining Tech Lab", "Ann Arbor, MI")]
    assert exp[0]["bullets"] == [
        "Designed and launched 3 BigQuery INFORMATION_SCHEMA views for SQL queries across 100+ reservation groups and 20+ organizations.",
        "Engineered C++ RPC handlers and Java record readers to stream 1,000+ reservation records/sec from Cloud Spanner into the analytics pipeline."]
    assert len(exp[1]["bullets"]) == 2 and exp[1]["bullets"][0].endswith("from 3 hours to 20 minutes.")
    proj = entries(r, "projects")[0]
    assert proj["title"] == "Trailmix" and proj["bullets"][0] == "Technologies: Python, Flask, PostgreSQL"
    skills = [g for s in r.sections for g in s.get("skills", [])]
    assert skills[1]["items"][-1] == "Eclipse" and len(skills) == 2   # wrapped skills line rejoined
    assert "(cid:" not in r.text


PASTED = """Riley Morgan Chen
riley.chen@example.com | 555-010-2233

EXPERIENCE
Northbeam Search                                            May 2026 – Aug 2026
Software Engineering Intern                                 Seattle, WA
• Designed and launched 3 BigQuery views for SQL queries across 100+
reservation groups and 20+ organizations.
• Built an alerting job in Go that pages on-call when ingestion lags by more than
10 minutes, used by 3 teams.

EDUCATION
Lakeshore State University, Ann Arbor, MI
Bachelor of Science in Computer Science, GPA: 3.83/4.0 Aug 2023 – May 2027
Relevant Coursework: Distributed Systems, Computer Networks, Data Structures &
Algorithms
"""


def test_pasted_text_with_wrapped_lines(tmp_path):
    p = tmp_path / "r.txt"
    p.write_text(PASTED)
    r = parse_resume(p)
    exp = entries(r, "experience")
    assert len(exp) == 1
    assert (exp[0]["title"], exp[0]["org"], exp[0]["location"]) == ("Software Engineering Intern", "Northbeam Search", "Seattle, WA")
    assert exp[0]["bullets"][0].endswith("100+ reservation groups and 20+ organizations.")
    assert exp[0]["bullets"][1].endswith("more than 10 minutes, used by 3 teams.")
    edu = entries(r, "education")
    assert len(edu) == 1 and edu[0]["org"] == "Lakeshore State University" and edu[0]["location"] == "Ann Arbor, MI"
    assert edu[0]["bullets"][-1].endswith("Data Structures & Algorithms")


def test_docx_tab_separated_headers(tmp_path):
    import docx
    d = docx.Document()
    d.add_paragraph("Riley Morgan Chen")
    d.add_paragraph("riley.chen@example.com")
    d.add_heading("Experience", level=2)
    d.add_paragraph("Northbeam Search\tMay 2026 – Aug 2026")
    d.add_paragraph("Software Engineering Intern\tSeattle, WA")
    b = d.add_paragraph("Designed and launched 3 BigQuery views for SQL queries across 100+\nreservation groups.", style="List Bullet")
    d.add_heading("Education", level=2)
    d.add_paragraph("University of Michigan\tAnn Arbor, MI")
    d.add_paragraph("B.S. Computer Science, GPA: 3.9/4.0\tAug 2023 – May 2027")
    path = tmp_path / "r.docx"
    d.save(path)
    r = parse_resume(path)
    e = entries(r, "experience")[0]
    assert (e["title"], e["org"], e["location"], e["start_date"]) == ("Software Engineering Intern", "Northbeam Search", "Seattle, WA", "May 2026")
    assert e["bullets"] == ["Designed and launched 3 BigQuery views for SQL queries across 100+ reservation groups."]
    ed = entries(r, "education")[0]
    assert (ed["title"], ed["org"], ed["location"]) == ("B.S. Computer Science", "University of Michigan", "Ann Arbor, MI")
    assert ed["bullets"] == ["GPA: 3.9/4.0"]


@pytest.mark.parametrize("text,expected", [
    ("Software Engineering Intern Seattle, WA", ("Software Engineering Intern", "Seattle, WA")),
    ("University of Michigan Ann Arbor, MI", ("University of Michigan", "Ann Arbor, MI")),
    ("Acme Corp New York, NY", ("Acme Corp", "New York, NY")),
    ("Data Analyst Salt Lake City, UT", ("Data Analyst", "Salt Lake City, UT")),
    ("Backend Engineer Remote", ("Backend Engineer", "Remote")),
    ("Remote Sensing Lab", ("Remote Sensing Lab", "")),
    ("Data Analyst", ("Data Analyst", "")),
])
def test_split_location(text, expected):
    assert split_location(text) == expected


def test_sentences_are_not_merged_across_entries():
    lines = merge_wrapped(_lines_from_text(
        "• Mentored 4 new developers\nAcme Corp | Jun 2020 – May 2022\n• Shipped the billing service.\nBeta Labs\nData Engineer | 2019"))
    texts = [l.text for l in lines]
    assert texts == ["Mentored 4 new developers", "Acme Corp | Jun 2020 – May 2022", "Shipped the billing service.", "Beta Labs",
                     "Data Engineer | 2019"]


def test_merge_into_entry_above_repairs_a_split(db, cfg, tmp_path):
    # Without position info, a wrapped line that starts with a capital and follows a bullet without
    # punctuation can still be split off. The one-click merge repairs it.
    p = tmp_path / "r.txt"
    p.write_text("Riley Morgan Chen\nriley.chen@example.com\n\nEXPERIENCE\nSoftware Engineering Intern | Northbeam Search | May 2026 – Aug 2026\n"
                 "• Designed launch dashboards with Marketing\nOperations Partners for the Q3 launch\n• Wrote the runbook for ingestion alerts\n")
    P.import_master_resume(db, cfg.files_dir, p, "r.txt")
    exps = db.all("SELECT * FROM experiences WHERE status = 'pending' ORDER BY position, id")
    assert len(exps) == 2 and P.parse_warnings(exps[1])            # the stray entry is flagged
    target = P.merge_into_previous(db, exps[1]["id"])
    assert target == exps[0]["id"]
    facts = [f["text"] for f in db.all("SELECT text FROM facts WHERE experience_id = ? AND status != 'rejected' ORDER BY position, id", target)]
    assert facts == ["Designed launch dashboards with Marketing Operations Partners for the Q3 launch", "Wrote the runbook for ingestion alerts"]
    assert db.val("SELECT COUNT(*) FROM experiences WHERE status != 'rejected'") == 1
    # The tailored resume follows the repaired structure
    confirm_everything(db)
    from conftest import add_senior_job
    app_id = W.create_application(db, cfg, add_senior_job(db))
    bs = [b["text"] for *_, b in iter_bullets(current_version(db, app_id)["content"])]
    assert "Designed launch dashboards with Marketing Operations Partners for the Q3 launch" in bs
    assert current_version(db, app_id)["content"]["excluded_unconfirmed"] == 0


def test_pdf_profile_flows_into_an_application(db, cfg):
    P.import_master_resume(db, cfg.files_dir, SAMPLE / "fictional_resume_cs.pdf", "fictional_resume_cs.pdf")
    confirm_everything(db)
    for e in db.all("SELECT * FROM experiences"):
        assert P.parse_warnings(e) == [], (e["title"], P.parse_warnings(e))
    from conftest import add_senior_job
    app_id = W.create_application(db, cfg, add_senior_job(db))
    content = current_version(db, app_id)["content"]
    titles = [e["title"] for s in content["sections"] for e in s.get("entries", []) or []]
    assert titles == ["Bachelor of Science in Computer Science", "Software Engineering Intern", "Student Software Developer", "Trailmix"]


# ---------------------------------------------------------------------------
# PDF reader failures never wipe the profile; fallbacks; header conventions
# ---------------------------------------------------------------------------

def _boom(*a, **k):
    raise ImportError("simulated broken PDF library")


def test_broken_pdf_libraries_report_real_error_and_keep_profile(db, cfg, monkeypatch):
    from applydesk import resume_parser as R
    from conftest import import_resume
    import_resume(db, cfg)
    confirm_everything(db)
    before = db.val("SELECT COUNT(*) FROM facts WHERE status = 'confirmed'")
    monkeypatch.setattr(R, "_pdf_layout_lines", _boom)
    monkeypatch.setattr(R, "_PLAIN_EXTRACTORS", [(n, _boom) for n, _ in R._PLAIN_EXTRACTORS])
    with pytest.raises(R.PDFReadError, match="simulated broken PDF library"):
        P.import_master_resume(db, cfg.files_dir, SAMPLE / "fictional_resume_cs.pdf", "cs.pdf")
    assert db.val("SELECT COUNT(*) FROM facts WHERE status = 'confirmed'") == before


def test_upload_page_explains_library_failure(cfg, monkeypatch):
    from applydesk import create_app, resume_parser as R
    monkeypatch.setattr(R, "_pdf_layout_lines", _boom)
    monkeypatch.setattr(R, "_PLAIN_EXTRACTORS", [(n, _boom) for n, _ in R._PLAIN_EXTRACTORS])
    c = create_app(cfg).test_client()
    with open(SAMPLE / "fictional_resume_cs.pdf", "rb") as f:
        page = c.post("/profile/resume", data={"resume": (f, "cs.pdf")}, content_type="multipart/form-data",
                      follow_redirects=True).data.decode()
    assert "the file itself is" in page and "pip install -r requirements.txt" in page and "scanned" not in page


def test_image_only_pdf_is_reported_and_profile_untouched(db, cfg, tmp_path):
    from reportlab.pdfgen import canvas
    from conftest import import_resume
    import_resume(db, cfg)
    n = db.val("SELECT COUNT(*) FROM facts WHERE status != 'retired'")
    blank = tmp_path / "scan.pdf"
    c = canvas.Canvas(str(blank))
    c.rect(50, 50, 200, 200, fill=1)
    c.save()
    with pytest.raises(P.EmptyResumeError) as e:
        P.import_master_resume(db, cfg.files_dir, blank, "scan.pdf")
    assert any("scanned" in x for x in e.value.notes)
    assert db.val("SELECT COUNT(*) FROM facts WHERE status != 'retired'") == n


def test_plain_text_fallback_when_layout_reader_fails(monkeypatch):
    from applydesk import resume_parser as R
    monkeypatch.setattr(R, "_pdf_layout_lines", _boom)
    r = parse_resume(SAMPLE / "fictional_resume_cs.pdf")
    assert any("fallback" in n for n in r.layout_notes)
    assert entries(r, "experience") and entries(r, "education")


CONVENTIONS = """Sam Rivera
sam.rivera@example.com

Education
Lakeshore State University | Ann Arbor, MI
B.S. Data Science | Expected May 2027

Experience
Fictional Paper Co., Ltd. | Jun 2026 – Aug 2026
Machine Learning Engineer Intern | Remote
• Cut invoice entry time by ~70% across 300+ documents/day.

Research Experience
Independent Research – Interpretability-Guided Weight Editing | In Progress
Independent Researcher | Ann Arbor, MI
• Comparing three weight-editing methods on a small open model.

Projects
DelayAgent – RAG Travel Claim Navigator | Python, FastAPI, FAISS
• Achieved 80% claim-label accuracy across 20 evaluation scenarios.
Travel Replanner (5-Person Team) | Jac
• Own the feasibility module.

Activities
Member, Fictional Student AI Lab (FSAIL)
Member, Fictional Data Science Team (FDST)
"""


def test_common_header_conventions(tmp_path):
    p = tmp_path / "r.txt"
    p.write_text(CONVENTIONS)
    r = parse_resume(p)
    edu = entries(r, "education")[0]
    assert (edu["title"], edu["org"], edu["start_date"], edu["end_date"]) == ("B.S. Data Science", "Lakeshore State University", "", "Expected May 2027")
    heads = [s["heading"] for s in r.sections]
    assert "Research Experience" in heads                       # kept as its own section
    exp = entries(r, "experience")
    assert (exp[0]["title"], exp[0]["org"], exp[0]["location"]) == ("Machine Learning Engineer Intern", "Fictional Paper Co., Ltd.", "Remote")
    assert (exp[1]["title"], exp[1]["org"], exp[1]["end_date"]) == ("Independent Researcher", "Independent Research – Interpretability-Guided Weight Editing", "In Progress")
    proj = entries(r, "projects")
    assert proj[0]["title"] == "DelayAgent – RAG Travel Claim Navigator" and proj[0]["bullets"][0] == "Technologies: Python, FastAPI, FAISS"
    assert proj[1]["bullets"][0] == "Technologies: Jac"
    acts = entries(r, "leadership")
    assert [(a["title"], a["org"]) for a in acts] == [("Member", "Fictional Student AI Lab (FSAIL)"), ("Member", "Fictional Data Science Team (FDST)")]
    for e, kind in [(edu, "education"), (exp[0], "position"), (exp[1], "position"), (acts[0], "leadership"), (proj[1], "project")]:
        assert P.parse_warnings(dict(e, kind=kind)) == [], (e["title"], P.parse_warnings(dict(e, kind=kind)))
    assert exp[0]["bullets"][0].startswith("Cut invoice entry time by ~70%")


def test_font_change_spacing_artifacts_are_tidied():
    from applydesk.resume_parser import tidy
    assert tidy("served via FastAPI on AWS .") == "served via FastAPI on AWS."
    assert tidy("( PaddleOCR + fine-tuned LayoutLM ) from") == "(PaddleOCR + fine-tuned LayoutLM) from"
    assert tidy("by ∼ 70% across") == "by ~70% across"
    assert tidy("Relevant Coursework:Data Structures") == "Relevant Coursework: Data Structures"
    assert tidy("errors below 2% , well under") == "errors below 2%, well under"


# ---------------------------------------------------------------------------
# Compatibility with older pdfplumber versions
# ---------------------------------------------------------------------------

def _sample_chars():
    import pdfplumber
    with pdfplumber.open(str(SAMPLE / "fictional_resume_cs.pdf")) as pdf:
        return [dict(c) for c in pdf.pages[0].chars], float(pdf.pages[0].width)


def test_old_pdfplumber_decimal_coordinates_give_same_lines():
    from decimal import Decimal
    from applydesk.resume_parser import lines_from_chars
    chars, width = _sample_chars()
    modern, _ = lines_from_chars(chars, width)
    old_style = [{k: (Decimal(str(v)) if isinstance(v, float) else v) for k, v in c.items()} for c in chars]
    legacy, _ = lines_from_chars(old_style, width)
    assert [(l.text, l.bullet) for l in legacy] == [(l.text, l.bullet) for l in modern]


def test_chars_without_font_details_still_parse():
    from applydesk.resume_parser import lines_from_chars
    chars, width = _sample_chars()
    bare = [{k: c[k] for k in ("text", "x0", "x1", "top", "bottom")} for c in chars]
    lines, _ = lines_from_chars(bare, width)
    texts = [l.text for l in lines]
    assert "Software Engineering Intern | Seattle, WA" in texts
    assert any(t.endswith("reservation groups and 20+ organizations.") for t in [l.text for l in merge_wrapped(lines)])


def test_previous_extraction_is_first_fallback(monkeypatch):
    from applydesk import resume_parser as R
    monkeypatch.setattr(R, "_pdf_layout_lines", _boom)
    notes = []
    lines = R._lines_from_pdf(SAMPLE / "fictional_resume_cs.pdf", notes)
    assert lines and "pdfplumber text" in notes[0]


def test_extraction_requires_the_entire_line(tmp_path):
    from applydesk.render import extraction_check

    prefix = "Implemented an analytics dashboard with extensive documentation and reusable procedures for the support team"
    exported = tmp_path / "resume.txt"
    exported.write_text(prefix)
    assert not extraction_check(exported, [prefix + " using PostgreSQL"])["ok"]
