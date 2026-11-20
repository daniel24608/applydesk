"""Page-length fitting: the tailored resume matches the master's page count by leaving out the least
relevant content, never rewriting it, and every cut can be undone. All data is fictional."""
from __future__ import annotations

import json

from applydesk import packet as K
from applydesk import workflow as W
from applydesk.pagefit import cut_plan, fit_to_pages, master_page_target
from applydesk.render import BODY_PT, MIN_MARGIN_IN, layout_of, pdf_pages, resume_lines, resume_pdf, sha256_file
from applydesk.tailor import claims_report, current_version, iter_bullets

from conftest import SAMPLE, resolve_application

FILLER = ("Built and maintained reporting workflows in Python and SQL for the fictional Lakeside Rowing Club, "
          "documenting each step so other volunteers could run them")


def _entry(title, org, n, rel, kind="experience"):
    return {"experience_id": None, "kind": kind, "title": title, "org": org, "location": "Springfield",
            "start_date": "Jan 2024", "end_date": "May 2024",
            "bullets": [{"text": f"{FILLER} (item {title} {i}).", "fact_ids": [], "include": True,
                         "relevance": rel(i), "notes": [], "competencies": []} for i in range(n)]}


def long_content(n_projects=8, bullets=5):
    """About three pages at the standard layout."""
    return {
        "contact": {"name": "Robin Example", "email": "robin@example.com"},
        "sections": [
            {"heading": "Education", "kind": "education",
             "entries": [_entry("B.S. Data Science", "Fictional State University", 2, lambda i: 0, "education")]},
            {"heading": "Experience", "kind": "experience",
             "entries": [_entry(f"Analyst {j}", "Example Co", bullets, lambda i: 2.0 if i == 0 else 0.0) for j in range(3)]},
            {"heading": "Projects", "kind": "projects",
             "entries": [_entry(f"Project {j}", "", bullets, lambda i, j=j: 1.0 if j == 0 else 0.0, "projects")
                         for j in range(n_projects)]},
        ],
    }


def pages(content, tmp_path, name="r.pdf"):
    return pdf_pages(resume_pdf(content, tmp_path / name))


def test_fit_reaches_target_with_irrelevant_cuts_only(tmp_path):
    c = long_content()
    assert pages(c, tmp_path) >= 3
    out, changes = fit_to_pages(c, 2, "test")
    pf = out["page_fit"]
    assert pf["ok"] and pf["pages"] <= 2 == pf["target"]
    assert pages(out, tmp_path, "out.pdf") <= 2
    assert pf["layout"] == "standard"  # no squeezing needed when irrelevant content can go
    cuts = [ch for ch in changes if ch["type"] == "fit_cut"]
    assert len(cuts) == pf["cuts"] > 0
    # Only zero-relevance content was left out, and every relevant bullet is still in.
    for si, ei, bi, s, e, b in iter_bullets(out):
        if b.get("relevance"):
            assert b["include"] and e.get("include", True)
    # Education untouched; each experience entry keeps a bullet; every section keeps an entry.
    edu = out["sections"][0]["entries"][0]
    assert all(b["include"] for b in edu["bullets"])
    for e in out["sections"][1]["entries"]:
        assert any(b["include"] for b in e["bullets"])
    assert any(e.get("include", True) for e in out["sections"][2]["entries"])
    # Text is never rewritten.
    orig = [b["text"] for *_, b in iter_bullets(c)]
    assert [b["text"] for *_, b in iter_bullets(out)] == orig
    # The input is not modified.
    assert c.get("page_fit") is None and all(b["include"] for *_, b in iter_bullets(c))


def test_fewest_cuts_used(tmp_path):
    out, _ = fit_to_pages(long_content(), 2, "test")
    k = out["page_fit"]["cuts"]
    # One fewer cut would not fit: undo the last cut and check it overflows.
    plan = cut_plan(json.loads(json.dumps({**long_content(), "page_fit": {"target": 2}})))
    from applydesk.pagefit import apply_cuts
    fewer = json.loads(json.dumps(long_content()))
    fewer["page_fit"] = {"target": 2}
    apply_cuts(fewer, plan[:k - 1])
    assert pages(fewer, tmp_path) > 2


def test_projects_cut_before_experience_and_entry_dropped_last(tmp_path):
    plan = cut_plan(long_content(n_projects=2, bullets=3))
    kinds = [(a["action"], a["si"]) for a in plan]
    first_exp = next(i for i, (_, si) in enumerate(kinds) if si == 1)
    # All zero-relevance project bullets go before any experience bullet with the same relevance.
    assert all(si == 2 for _, si in kinds[:first_exp])
    # An entry is dropped only once it is down to one bullet, and never the last entry in a section.
    drops = [a for a in plan if a["action"] == "drop_entry"]
    assert len(drops) == 1 and drops[0]["si"] == 2
    assert not any(a["si"] == 0 for a in plan)  # education never cut


def test_compact_layout_only_when_relevant_content_would_be_cut(tmp_path):
    c = long_content(n_projects=1, bullets=5)
    for *_, b in iter_bullets(c):
        b["relevance"] = 1.0  # everything relevant: nothing can go for free
    assert pages(c, tmp_path) == 2
    out, changes = fit_to_pages(c, 1, "test")
    assert out["page_fit"]["ok"] and out["page_fit"]["layout"] == "compact"
    assert any(ch["type"] == "fit_layout" for ch in changes)
    lay = layout_of(out)
    assert lay["side_in"] >= MIN_MARGIN_IN and lay["top_in"] >= MIN_MARGIN_IN
    assert pages(out, tmp_path, "o.pdf") == 1


def test_compact_never_used_when_irrelevant_cuts_suffice(tmp_path):
    out, changes = fit_to_pages(long_content(), 1, "test")
    assert out["page_fit"]["layout"] == "standard"
    assert not any(ch["type"] == "fit_layout" for ch in changes)


def test_layout_is_clamped_to_readability_bounds():
    lay = layout_of({"layout": {"side_in": 0.1, "top_in": 0.2, "space": 0.1}})
    assert lay["side_in"] == MIN_MARGIN_IN == lay["top_in"] and lay["space"] == 0.5
    assert 10 <= BODY_PT <= 11


def test_impossible_target_is_reported_not_forced(tmp_path):
    c = long_content(n_projects=1, bullets=3)
    edu = c["sections"][0]["entries"][0]
    edu["bullets"] = [dict(edu["bullets"][0], text=f"{FILLER} (coursework {i}).") for i in range(30)]
    out, changes = fit_to_pages(c, 1, "test")
    pf = out["page_fit"]
    assert not pf["ok"] and pf["pages"] > 1
    assert any(ch["type"] == "fit_incomplete" for ch in changes)
    # Education and one bullet per job always survive.
    assert all(b["include"] for b in out["sections"][0]["entries"][0]["bullets"])
    for e in out["sections"][1]["entries"]:
        assert any(b["include"] for b in e["bullets"])


def test_dropped_entry_is_out_of_exports_and_claims(tmp_path):
    c = long_content()
    out, _ = fit_to_pages(c, 1, "test")  # tight target forces whole project entries out
    dropped = [e for e in out["sections"][2]["entries"] if e.get("include") is False]
    assert dropped
    lines = "\n".join(resume_lines(out))
    for e in dropped:
        assert f"{e['title']} " not in lines and f"{e['title']} |" not in lines
    assert any(b["include"] for b in dropped[0]["bullets"])  # restoring the entry brings back its last bullet


def test_fitted_export_is_deterministic(tmp_path):
    out, _ = fit_to_pages(long_content(), 2, "test")
    a = sha256_file(resume_pdf(out, tmp_path / "a.pdf"))
    b = sha256_file(resume_pdf(out, tmp_path / "b.pdf"))
    assert a == b


def test_master_page_target(tmp_path):
    n, src = master_page_target({"file_path": str(SAMPLE / "fictional_resume_cs.pdf")})
    assert n >= 1 and "PDF" in src
    n, src = master_page_target({"file_path": str(tmp_path / "missing.txt")})
    assert n == 2 and "default" in src
    bad = tmp_path / "broken.pdf"
    bad.write_bytes(b"not a pdf")
    assert master_page_target({"file_path": str(bad)})[0] == 2


def _long_master(tmp_path):
    lines = ["Robin Example", "robin@example.com | (555) 010-0000 | Springfield", "", "EXPERIENCE"]
    for j in range(3):
        lines += [f"Data Analyst, Example Co {j}", f"Springfield | Jan 202{j} – Dec 202{j}"]
        lines += [f"- Analyzed SQL and Python reporting data for team {j} item {i}, documenting dashboards in Tableau "
                  "for operations managers each week" for i in range(6)] + [""]
    lines.append("PROJECTS")
    for j in range(8):
        lines += [f"Rowing Club Tracker {j}", "Jan 2024 – May 2024"]
        lines += [f"- Built a volunteer schedule tracker for the fictional rowing club, version {j} part {i}, "
                  "with photos and newsletters" for i in range(5)] + [""]
    lines += ["EDUCATION", "B.S. Data Science, Fictional State University", "Springfield | Expected May 2027", "- GPA: 3.8/4.0", "",
              "SKILLS", "Python, SQL, Tableau, Excel"]
    p = tmp_path / "long_resume.txt"
    p.write_text("\n".join(lines))
    return p


def _form(content, restore_entry=None):
    """The editor form as submitted unchanged, optionally re-checking one entry."""
    form = {}
    for si, s in enumerate(content["sections"]):
        for ei, e in enumerate(s.get("entries") or []):
            form[f"e-{si}-{ei}-shown"] = "1"
            if e.get("include", True) or (si, ei) == restore_entry:
                form[f"e-{si}-{ei}-inc"] = "on"
            for bi, b in enumerate(e["bullets"]):
                form[f"b-{si}-{ei}-{bi}-text"] = b["text"]
                if b["include"]:
                    form[f"b-{si}-{ei}-{bi}-inc"] = "on"
    return form


def test_tailor_fits_long_master_and_restore_invalidates_approval(db, cfg, tmp_path):
    from applydesk import profile as P
    from conftest import add_senior_job, confirm_everything
    P.import_master_resume(db, cfg.files_dir, _long_master(tmp_path), "long_resume.txt")
    confirm_everything(db)
    P.save_profile(db, full_name="Robin Example", email="robin@example.com")
    app_id = W.create_application(db, cfg, add_senior_job(db))
    v = current_version(db, app_id)
    content = v["content"]
    pf = content["page_fit"]
    assert pf["start_pages"] > 2 and pf["pages"] <= 2 and pf["ok"] and pf["cuts"] > 0
    cuts = [c for c in v["changes"] if c["type"] == "fit_cut"]
    assert len(cuts) == pf["cuts"] and all(c["reason"] for c in cuts)
    assert pages(content, tmp_path) <= 2
    assert not any(e.get("include") is False for s in content["sections"] for e in s.get("entries") or [])  # bullets go first
    W.fit_resume(db, app_id, 1)  # a tighter limit set by the user drops whole project entries
    content = current_version(db, app_id)["content"]
    assert content["page_fit"]["source"] == "set by you"
    # Bullets of a dropped entry don't count as claims in the packet.
    dropped = [(si, ei) for si, s in enumerate(content["sections"]) for ei, e in enumerate(s.get("entries") or [])
               if e.get("include") is False]
    assert dropped
    total_on = sum(1 for si, ei, bi, s, e, b in iter_bullets(content) if b["include"] and e.get("include", True))
    assert claims_report(db, content)["total"] >= total_on
    assert claims_report(db, content)["total"] < total_on + sum(
        len(content["sections"][si]["entries"][ei]["bullets"]) for si, ei in dropped)

    resolve_application(db, cfg, app_id)
    m = K.current_packet(db, cfg, app_id)
    K.approve(db, cfg, app_id, m["hash"])
    assert K.approval_state(db, cfg, app_id)["valid"]
    # Unchanged form: no new version, approval stands.
    W.edit_resume(db, app_id, _form(content))
    assert K.approval_state(db, cfg, app_id)["valid"]
    # Re-checking a dropped entry restores it, clears approval and marks the fit stale.
    W.edit_resume(db, app_id, _form(content, restore_entry=dropped[0]))
    assert not K.approval_state(db, cfg, app_id)["valid"]
    new = current_version(db, app_id)["content"]
    si, ei = dropped[0]
    assert new["sections"][si]["entries"][ei]["include"] is True
    assert new["page_fit"]["stale"]
    # Refitting is a new version and stays within the target.
    assert W.fit_resume(db, app_id) is not None
    refit = current_version(db, app_id)["content"]["page_fit"]
    assert refit["target"] == 1 and not refit["stale"]


def test_refit_starts_clean_and_respects_your_choices(db, cfg, tmp_path):
    from applydesk import profile as P
    from conftest import add_senior_job, confirm_everything
    P.import_master_resume(db, cfg.files_dir, _long_master(tmp_path), "long_resume.txt")
    confirm_everything(db)
    app_id = W.create_application(db, cfg, add_senior_job(db))
    two = current_version(db, app_id)
    n2 = two["content"]["page_fit"]["cuts"]
    W.fit_resume(db, app_id, 1)
    one = current_version(db, app_id)
    assert one["content"]["page_fit"]["cuts"] > n2
    # Old cut records are replaced, not stacked.
    assert sum(1 for c in one["changes"] if c["type"] == "fit_cut") == one["content"]["page_fit"]["cuts"]
    # Raising the limit again brings the content back.
    W.fit_resume(db, app_id, 2)
    back = current_version(db, app_id)
    assert back["content"]["page_fit"]["cuts"] == n2
    assert sum(1 for c in back["changes"] if c["type"] == "fit_cut") == n2
    # A bullet you re-check is never cut by a later refit; one you uncheck stays out.
    content = back["content"]
    cut = next((si, ei, bi) for si, ei, bi, s, e, b in iter_bullets(content) if b.get("fit_cut"))
    on = next((si, ei, bi) for si, ei, bi, s, e, b in iter_bullets(content)
              if b["include"] and s["kind"] == "experience" and bi > 0)
    form = _form(content)
    form[f"b-{cut[0]}-{cut[1]}-{cut[2]}-inc"] = "on"
    form.pop(f"b-{on[0]}-{on[1]}-{on[2]}-inc")
    W.edit_resume(db, app_id, form)
    W.fit_resume(db, app_id, 1)
    final = current_version(db, app_id)["content"]
    sec = final["sections"]
    assert sec[cut[0]]["entries"][cut[1]]["bullets"][cut[2]]["include"] is True
    assert sec[on[0]]["entries"][on[1]]["bullets"][on[2]]["include"] is False


def test_fit_button_over_http(cfg, tmp_path):
    from applydesk import create_app
    app = create_app(cfg)
    c = app.test_client()
    with open(_long_master(tmp_path), "rb") as f:
        c.post("/profile/resume", data={"resume": (f, "long_resume.txt")}, content_type="multipart/form-data")
    c.post("/facts/confirm-all", data={})
    r = c.post("/jobs/paste", data={"description": (SAMPLE / "fictional_job_senior_data_analyst.txt").read_text(),
                                    "url": "https://careers.example.com/northwind/senior-data-analyst"})
    jid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    aid = int(c.post(f"/jobs/{jid}/apply").headers["Location"].split("/")[-1].split("#")[0])
    page = c.get(f"/applications/{aid}").data.decode()
    assert "Length:" in page and "target 2" in page and "Fit to page limit" in page and "include entry" in page
    r = c.post(f"/applications/{aid}/resume", data={"action": "fit", "page_target": "1"}, follow_redirects=True)
    page = r.data.decode()
    assert "target 1" in page and "set by you" in page and "left out to fit page limit" in page


def test_docx_export_with_section_after_skills(tmp_path):
    """Regression: a section after Technical Skills (e.g. Activities) crashed the DOCX export."""
    from applydesk.render import presentation_check, resume_docx
    c = long_content(n_projects=1, bullets=2)
    c["sections"].append({"heading": "Technical Skills", "kind": "skills",
                          "skills": [{"label": "Languages", "items": [{"text": "Python", "fact_ids": []}]}]})
    c["sections"].append({"heading": "Activities", "kind": "leadership",
                          "entries": [_entry("Member", "Fictional Data Club", 1, lambda i: 0, "leadership")]})
    for layout in ("standard", "compact"):
        c["layout"] = {"name": layout}
        resume_docx(c, tmp_path / f"r-{layout}.docx")
    pdf = resume_pdf(c, tmp_path / "r.pdf")
    assert presentation_check(c, pdf, tmp_path / "r-compact.docx")["checks"]
