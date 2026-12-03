"""The whole manual path through the web interface, with fictional data, checking that no
resume text or answers reach the logs."""
from __future__ import annotations

import io
import logging
import re
import zipfile

from applydesk import create_app

from conftest import SAMPLE

SECRET_ANSWER = "Expecting roughly 105k base, flexible for the right team"
RESUME_SNIPPET = "invoice reconciliation"


def _id(resp):
    return int(resp.headers["Location"].rstrip("/").split("/")[-1].split("#")[0])


def test_manual_path_end_to_end(cfg, caplog):
    caplog.set_level(logging.DEBUG)
    app = create_app(cfg)
    c = app.test_client()

    # 1. Import resume
    with open(SAMPLE / "fictional_resume.docx", "rb") as f:
        r = c.post("/profile/resume", data={"resume": (f, "fictional_resume.docx")}, content_type="multipart/form-data")
    assert r.status_code == 302
    page = c.get("/profile").data.decode()
    assert "waiting for your review" in c.get("/profile", follow_redirects=True).data.decode() or "pending" in page
    # 2. Confirm facts and set preferences + reusable answers
    c.post("/facts/confirm-all", data={})
    c.post("/preferences", data={"target_titles": "Senior Data Analyst", "seniority": "senior", "locations": "Detroit, MI",
                                 "remote_pref": "hybrid", "dealbreakers": "", "avoid_words": "synergy"})
    c.post("/profile/answers", data={"ans-work_authorization": "Yes", "ans-sponsorship": "No",
                                     "ans-onsite": "Yes", "ans-salary_expectation": SECRET_ANSWER})
    # 3. Paste a job description
    r = c.post("/jobs/paste", data={"description": (SAMPLE / "fictional_job_senior_data_analyst.txt").read_text(),
                                    "url": "https://careers.example.com/northwind/senior-data-analyst"})
    jid = _id(r)
    page = c.get(f"/jobs/{jid}").data.decode()
    assert "Job-fit assessment" in page and "Strongest matches" in page and "Material gaps" in page
    # 4. Start application → tailored resume, answers, cover letter
    aid = _id(c.post(f"/jobs/{jid}/apply"))
    page = c.get(f"/applications/{aid}").data.decode()
    for s in ("Original posting", "Tailored resume", "Changes from your master resume", "Checklist and approval", "Screening answers"):
        assert s in page
    # 5. Run ATS (no benchmark) → unverified
    c.post(f"/applications/{aid}/ats")
    page = c.get(f"/applications/{aid}").data.decode()
    assert "Unverified" in page and "no benchmark connected" in page
    # 6. Approve is blocked while the cover letter has a placeholder
    page = c.get(f"/applications/{aid}/approve").data.decode()
    assert "Can't approve yet" in page
    letter = re.search(r'<textarea name="text" class="tall">(.*?)</textarea>', c.get(f"/applications/{aid}").data.decode(), re.S).group(1)
    import html
    letter = html.unescape(letter)
    letter = re.sub(r"\[\[ADD:[^\]]*\]\]", "I want to keep building operations analytics in logistics.", letter)
    c.post(f"/applications/{aid}/cover", data={"action": "save", "text": letter})
    # 7. Approve exactly what is shown
    page = c.get(f"/applications/{aid}/approve").data.decode()
    assert "Can't approve yet" not in page, page[:3000]
    h = re.search(r'name="hash" value="([0-9a-f]{64})"', page).group(1)
    assert "Northwind Parcel" in page and "_Senior_Data_Analyst_" in page and SECRET_ANSWER in page
    r = c.post(f"/applications/{aid}/approve", data={"hash": h})  # missing confirmation tick
    assert "Tick the confirmation box" in c.get(f"/applications/{aid}/approve").data.decode()
    c.post(f"/applications/{aid}/approve", data={"hash": h, "confirm_reviewed": "1"})
    page = c.get(f"/applications/{aid}").data.decode()
    assert "Approved packet" in page and "Open official application" in page
    # 8. Export the approved packet
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/applications/{aid}/packet.zip").data))
    assert any(re.search(r"_Senior_Data_Analyst_\d{4}\.pdf$", n) for n in z.namelist()) and "manifest.json" in z.namelist()
    assert '"status": "APPROVED"' in z.read("manifest.json").decode()
    # 9. Submit manually → not submitted until confirmed
    c.post(f"/applications/{aid}/submit", data={"method": "manual"})
    page = c.get(f"/applications/{aid}").data.decode()
    assert "awaiting user" in page
    sid = int(re.search(r"/submissions/(\d+)", page).group(1))
    c.post(f"/applications/{aid}/submissions/{sid}", data={"action": "received", "ref": "NW-0001"})
    page = c.get("/applications").data.decode()
    assert ">submitted<" in page
    # A second attempt is refused
    c.post(f"/applications/{aid}/submit", data={"method": "manual"})
    assert "Further submissions to this posting are blocked" in c.get(f"/applications/{aid}").data.decode()
    # 10. Track
    c.post(f"/applications/{aid}/track", data={"action": "status", "status": "interviewing", "note": "Phone screen"})
    c.post(f"/applications/{aid}/track", data={"action": "note", "kind": "follow_up", "text": "Send thank-you note", "due_date": "2026-12-01"})
    assert "Get Claude prompt" in c.get("/").data.decode()
    assert "Send thank-you note" in c.get("/workspace").data.decode()

    # Logs never carry resume text or answers
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert RESUME_SNIPPET not in logged.lower()
    assert SECRET_ANSWER not in logged
    assert "Jordan" not in logged


def test_csrf_enforced_when_not_testing(cfg):
    cfg.testing = False
    app = create_app(cfg)
    c = app.test_client()
    assert c.post("/preferences", data={"target_titles": "x"}).status_code == 400
