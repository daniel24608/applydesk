"""Leaving a portfolio link off bank and finance applications."""
from __future__ import annotations

import io

from conftest import SAMPLE, confirm_everything, import_resume

from applydesk import jobs as J
from applydesk import linkpolicy as LP
from applydesk import profile as P
from applydesk import workflow as W
from applydesk.tailor import current_version

PORTFOLIO = r"\href{https://portfolio.example}{portfolio.example}"

BANK_JOB = """Data Analyst, Consumer Banking
First Example Bank — Charlotte, NC

What you'll do
- Build SQL reports on deposit and lending data for our retail banking teams
- Automate dashboards in Python

Requirements
- B.S. in Computer Science, Statistics or a related field
- Experience with Python and SQL

First Example Bank, N.A. Member FDIC. Equal Housing Lender.
"""

TECH_JOB = """Backend Software Engineer, New Grad
Northwind Freight — Chicago, IL

What you'll do
- Build backend services in Python and C++
- Design data pipelines and write SQL against PostgreSQL

Requirements
- B.S. in Computer Science
- Experience with Python, SQL and Docker
"""


# ---------------------------------------------------------------------------
# Spotting bank and finance jobs
# ---------------------------------------------------------------------------

def test_bank_employers_and_banking_roles_are_spotted():
    assert LP.bank_signals({"company": "Capital One", "title": "Software Engineer", "description": "Build services."})
    assert LP.bank_signals({"company": "JPMorgan Chase & Co.", "title": "SWE Intern", "description": ""})
    assert LP.bank_signals({"company": "Acme Analytics", "title": "Data Analyst, Consumer Banking", "description": ""})
    assert LP.bank_signals({"company": "Example Co", "title": "Data Engineer",
                            "description": "We are a bank holding company. Member FDIC."})


def test_tech_jobs_and_a_passing_mention_of_banks_are_not():
    assert not LP.bank_signals({"company": "Northwind Freight", "title": "Backend Engineer", "description": TECH_JOB})
    assert not LP.bank_signals({"company": "Google", "title": "Software Engineer",
                                "description": "Payments infrastructure used by merchants and partner banks worldwide."})
    assert not LP.bank_signals({"company": "", "title": "", "description": ""})


# ---------------------------------------------------------------------------
# Taking the link out of a LaTeX header
# ---------------------------------------------------------------------------

def test_link_at_end_of_line_takes_the_separator_before_it():
    header = "  Ann Arbor, MI $|$ U.S. Citizen $|$ " + PORTFOLIO + "\n\\end{center}\n"
    out, removed = LP.remove_from_header(header, ["portfolio.example"])
    assert out == "  Ann Arbor, MI $|$ U.S. Citizen\n\\end{center}\n" and removed == [PORTFOLIO]


def test_link_at_start_of_line_takes_the_separator_after_it():
    header = "  \\\\\n  " + PORTFOLIO + " $|$ Ann Arbor, MI\n"
    out, _ = LP.remove_from_header(header, ["https://www.portfolio.example/"])
    assert out == "  \\\\\n  Ann Arbor, MI\n"


def test_link_in_the_middle_keeps_its_neighbours_apart():
    header = "a@b.example $|$\n  " + PORTFOLIO + " $|$\n  \\href{https://github.com/x}{github.com/x} \\\\\n"
    out, _ = LP.remove_from_header(header, ["PORTFOLIO.example"])
    assert "portfolio" not in out and out == "a@b.example $|$\n  \\href{https://github.com/x}{github.com/x} \\\\\n"


def test_wrapped_link_alone_on_its_line_leaves_no_empty_line():
    header = "Name \\\\ \\underline{" + PORTFOLIO + "} \\\\ City\n"
    out, _ = LP.remove_from_header(header, ["portfolio.example"])
    assert out == "Name \\\\ City\n"


def test_other_links_are_untouched():
    header = "\\href{https://github.com/x}{github.com/x} $|$ \\href{https://portfolio.example.org}{portfolio.example.org}"
    assert LP.remove_from_header(header, ["portfolio.example"]) == (header, [])


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------

def _tex_master():
    src = (SAMPLE / "fictional_resume.tex").read_text()
    return src.replace("  Springfield, IL\n", "  Springfield, IL $|$ " + PORTFOLIO + "\n", 1)


def _start(cfg):
    from applydesk import create_app
    app = create_app(cfg)
    c = app.test_client()
    r = c.post("/profile/resume", data={"resume": (io.BytesIO(_tex_master().encode()), "master.tex")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Imported your LaTeX master" in r.data.decode()
    c.post("/profile/contact", data={"full_name": "Robin Example", "email": "robin@example.com",
                                     "links": "github.com/robin-example\nportfolio.example",
                                     "bank_hidden_links": "portfolio.example"})
    return app, c


def _apply(c, description, url):
    r = c.post("/jobs/paste", data={"description": description, "url": url})
    jid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    return int(c.post(f"/jobs/{jid}/apply").headers["Location"].split("/")[-1].split("#")[0])


def test_bank_application_leaves_the_link_off_and_can_put_it_back(cfg):
    app, c = _start(cfg)
    assert "Leave these links off bank and finance applications" in c.get("/profile").data.decode()
    bank = _apply(c, BANK_JOB, "https://careers.example.com/first-example-bank/data-analyst")
    tech = _apply(c, TECH_JOB, "https://careers.example.com/northwind/backend")

    assert "portfolio.example" not in c.get(f"/applications/{bank}/resume.tex").data.decode()
    assert PORTFOLIO in c.get(f"/applications/{tech}/resume.tex").data.decode()
    page = c.get(f"/applications/{bank}").data.decode()
    assert "left off this resume" in page and "Include it anyway" in page and "link omitted" in page
    assert "Leave it off" in c.get(f"/applications/{tech}").data.decode()

    c.post(f"/applications/{bank}/portfolio-link", data={"choice": "include"})
    assert PORTFOLIO in c.get(f"/applications/{bank}/resume.tex").data.decode()
    with app.app_context():
        ver = current_version(app.get_db(), bank)
    assert ver["origin"] == "portfolio link" and not any(ch["type"] == "link_omitted" for ch in ver["changes"])
    assert "portfolio.example" in ver["content"]["contact"]["links"]

    c.post(f"/applications/{bank}/portfolio-link", data={"choice": "auto"})
    assert "portfolio.example" not in c.get(f"/applications/{bank}/resume.tex").data.decode()

    c.post(f"/applications/{tech}/portfolio-link", data={"choice": "omit"})
    tex = c.get(f"/applications/{tech}/resume.tex").data.decode()
    assert "portfolio.example" not in tex and "Springfield, IL\n" in tex
    assert c.post(f"/applications/{tech}/portfolio-link", data={"choice": "bogus"}).status_code == 400


def test_word_master_filters_the_contact_line(cfg, db):
    import_resume(db, cfg)
    confirm_everything(db)
    P.save_profile(db, full_name="Robin Example", email="robin@example.com", links="github.com/robin\nportfolio.example",
                   bank_hidden_links="portfolio.example")
    jid, _, _ = J.add_job(db, title="Data Analyst", company="Example Bancorp", description=BANK_JOB,
                          url="https://careers.example.com/bancorp/analyst")
    aid = W.create_application(db, cfg, jid)
    content = current_version(db, aid)["content"]
    assert content["contact"]["links"] == ["github.com/robin"]
    LP.set_choice(db, aid, "include")
    assert current_version(db, aid)["content"]["contact"]["links"] == ["github.com/robin", "portfolio.example"]


def test_nothing_changes_without_hidden_links(cfg, db):
    import_resume(db, cfg)
    confirm_everything(db)
    P.save_profile(db, full_name="Robin Example", email="robin@example.com", links="portfolio.example")
    jid, _, _ = J.add_job(db, title="Data Analyst", company="Example Bancorp", description=BANK_JOB,
                          url="https://careers.example.com/bancorp/analyst2")
    aid = W.create_application(db, cfg, jid)
    assert current_version(db, aid)["content"]["contact"]["links"] == ["portfolio.example"]
    assert not LP.decision(db, aid)["omit"]
