"""Shared fixtures. All data is fictional (see scripts/make_sample_data.py)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from applydesk.config import Config  # noqa: E402
from applydesk.db import DB  # noqa: E402
from applydesk import jobs as J, profile as P  # noqa: E402

SAMPLE = ROOT / "sample_data"


@pytest.fixture(scope="session", autouse=True)
def sample_data():
    if not (SAMPLE / "fictional_resume.docx").exists():
        subprocess.check_call([sys.executable, str(ROOT / "scripts" / "make_sample_data.py")])
    return SAMPLE


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for k in ("APPLYDESK_BENCHMARK_CMD", "ANTHROPIC_API_KEY", "SMTP_HOST", "APPLYDESK_ENABLE_SANDBOX"):
        monkeypatch.delenv(k, raising=False)
    c = Config(data_dir=tmp_path / "data", env_file=str(tmp_path / "none.env"), testing=True, enable_sandbox=True)
    c.ensure_dirs()
    return c


@pytest.fixture
def db(cfg):
    d = DB(cfg.db_path)
    d.init_schema()
    yield d
    d.close()


def import_resume(db, cfg):
    return P.import_master_resume(db, cfg.files_dir, SAMPLE / "fictional_resume.docx", "fictional_resume.docx")


def confirm_everything(db, except_containing: str | None = None):
    for e in db.all("SELECT id FROM experiences"):
        P.confirm_experience(db, e["id"])
    for f in db.all("SELECT id, text FROM facts WHERE status = 'pending'"):
        if except_containing and except_containing in f["text"]:
            continue
        P.confirm_fact(db, f["id"])


def add_senior_job(db, url="https://careers.example.com/northwind/senior-data-analyst"):
    jid, created, _ = J.add_job(db, title="", company="", description=(SAMPLE / "fictional_job_senior_data_analyst.txt").read_text(), url=url)
    return jid


@pytest.fixture
def ready(db, cfg):
    """Profile imported and confirmed (except one fact), preferences set, one job imported."""
    import_resume(db, cfg)
    confirm_everything(db, except_containing="pricing team")
    P.save_preferences(db, "Senior Data Analyst", "senior", "Detroit, MI", "hybrid", "commission only")
    P.save_profile(db, full_name="Jordan Avery Quill", email="jordan.quill@example.com", phone="(555) 010-4477",
                   location="Lakeview, MI", links="linkedin.com/in/jordan-quill-example")
    jid = add_senior_job(db)
    return {"job_id": jid}


def resolve_application(db, cfg, app_id):
    """Fill in everything a user must supply so the packet can be approved."""
    from applydesk import drafting as D, workflow as W
    for a in D.answers_for(db, app_id):
        W.set_answer(db, app_id, a["id"], {"work_authorization": "Yes", "sponsorship": "No", "salary_expectation": "$105,000",
                                           "onsite": "Yes, two days a week works for me"}.get(a["category"], "Yes"), True)
    cl = D.current_cover_letter(db, app_id)
    if cl:
        W.set_cover_letter(db, app_id, text=cl["text"].replace(
            "[[ADD: one or two sentences, in your own words, on why this role and Northwind Parcel interest you]]",
            "I want to keep building operations analytics in logistics."))
