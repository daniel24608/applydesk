"""Re-uploading a resume replaces the previous one; bulk removal and clearing. Fictional data."""
from __future__ import annotations

import sqlite3

from applydesk import create_app
from applydesk import profile as P
from applydesk.db import DB
from applydesk.fit import build_features

from conftest import SAMPLE, confirm_everything, import_resume

# A later version of the fictional resume: the Maple & Finch job is gone, one bullet reworded,
# a new job added, skills changed.
RESUME_V2 = """Jordan Avery Quill
Lakeview, MI | jordan.quill@example.com | (555) 010-4477

SUMMARY
Data analyst with five years of experience turning operational data into decisions for logistics and retail teams.

EXPERIENCE
Senior Analyst | Harborline Freight Co. | Detroit, MI | Mar 2025 - Present
- Led a pricing analytics workstream covering 3 business units
Data Analyst | Fernbrook Logistics Inc. | Lakeview, MI | Jun 2021 - Feb 2025
- Built a Tableau dashboard suite tracking on-time delivery for 14 regional depots, used in weekly operations reviews
- Automated invoice reconciliation with Python and Postgres, cutting monthly close from 6 days to 1.5 days
- Mentored two junior analysts on SQL and dashboard design

EDUCATION
B.S. Statistics | Western Lakes University | 2019

SKILLS
Languages: Python, SQL
Tools: Tableau, dbt
"""


def write_v2(tmp_path):
    p = tmp_path / "resume_v2.txt"
    p.write_text(RESUME_V2)
    return p


def visible(db, table):
    return db.all(f"SELECT * FROM {table} WHERE status NOT IN ('rejected','retired')")


def setup_confirmed(db, cfg):
    import_resume(db, cfg)
    confirm_everything(db)
    fern = db.one("SELECT id FROM experiences WHERE org LIKE 'Fernbrook%'")["id"]
    maple = db.one("SELECT id FROM experiences WHERE org LIKE 'Maple%'")["id"]
    keep = P.add_fact(db, "Ran weekly data-quality checks on 3 source systems", "accomplishment", fern, status="confirmed")
    drop = P.add_fact(db, "Trained 5 store managers on the sales dashboard", "accomplishment", maple, status="confirmed")
    return fern, maple, keep, drop


def test_replace_removes_previous_entries_and_keeps_confirmations(db, cfg, tmp_path):
    fern, maple, keep_manual, drop_manual = setup_confirmed(db, cfg)
    res = P.import_master_resume(db, cfg.files_dir, write_v2(tmp_path), "resume_v2.txt")
    assert res["mode"] == "replace" and res["experiences_retired"] >= 3   # Maple, project, leadership
    # The removed job and everything under it is gone from the profile and from fit
    assert db.one("SELECT status FROM experiences WHERE id = ?", maple)["status"] == "retired"
    assert db.one("SELECT status FROM facts WHERE id = ?", drop_manual)["status"] == "retired"
    texts = {f.text for f in build_features(db)[0]}
    assert not any("point-of-sale" in t or "Maple" in t for t in texts)
    # Unchanged items keep their confirmation; the reworded bullet is new and pending
    fern_facts = {f["text"]: f["status"] for f in visible(db, "facts") if f["experience_id"] == fern}
    assert fern_facts["Mentored two junior analysts on SQL and dashboard design"] == "confirmed"
    assert fern_facts["Automated invoice reconciliation with Python and Postgres, cutting monthly close from 6 days to 1.5 days"] == "pending"
    assert "Automated invoice reconciliation with Python and Postgres, cutting monthly close from 6 days to 2 days" not in fern_facts
    assert fern_facts["Ran weekly data-quality checks on 3 source systems"] == "confirmed"   # hand-added, entry still present
    # The entry's end date changed in the new resume → updated and back to pending for a re-check
    e = db.one("SELECT * FROM experiences WHERE id = ?", fern)
    assert e["end_date"] == "Feb 2025" and e["status"] == "pending" and res["experiences_updated"] == 1
    assert "Responsible for managing the weekly KPI reporting process for the operations leadership team" not in fern_facts
    # Only genuinely new things need review
    pending = [f["text"] for f in visible(db, "facts") if f["status"] == "pending"]
    assert sorted(pending) == sorted([
        "Led a pricing analytics workstream covering 3 business units",
        "Automated invoice reconciliation with Python and Postgres, cutting monthly close from 6 days to 1.5 days",
        "dbt"])
    skills = {f["text"] for f in visible(db, "facts") if f["category"] == "skill"}
    assert skills == {"Python", "SQL", "Tableau", "dbt"}


def test_restore_undoes_a_replace(db, cfg, tmp_path):
    fern, maple, keep_manual, drop_manual = setup_confirmed(db, cfg)
    res = P.import_master_resume(db, cfg.files_dir, write_v2(tmp_path), "resume_v2.txt")
    n = P.restore_retired(db, res["master_resume_id"])
    assert n == res["facts_retired"] + res["experiences_retired"]
    assert db.one("SELECT status FROM experiences WHERE id = ?", maple)["status"] == "confirmed"
    assert db.one("SELECT status FROM facts WHERE id = ?", drop_manual)["status"] == "confirmed"


def test_reuploading_old_version_brings_back_confirmed_items(db, cfg, tmp_path):
    setup_confirmed(db, cfg)
    P.import_master_resume(db, cfg.files_dir, write_v2(tmp_path), "resume_v2.txt")
    res = import_resume(db, cfg)  # the original again, replace mode
    assert res["facts_created"] == 0
    maple = db.one("SELECT * FROM experiences WHERE org LIKE 'Maple%'")
    assert maple["status"] == "confirmed"
    assert db.val("SELECT COUNT(*) FROM facts WHERE status = 'pending' AND source = 'resume_import'") == 0


def test_add_mode_keeps_everything(db, cfg, tmp_path):
    setup_confirmed(db, cfg)
    before = len(visible(db, "experiences"))
    res = P.import_master_resume(db, cfg.files_dir, write_v2(tmp_path), "resume_v2.txt", mode="add")
    assert res["facts_retired"] == 0 and res["experiences_retired"] == 0
    assert len(visible(db, "experiences")) == before + 1


def test_drop_manual_option(db, cfg, tmp_path):
    fern, maple, keep_manual, drop_manual = setup_confirmed(db, cfg)
    P.import_master_resume(db, cfg.files_dir, write_v2(tmp_path), "resume_v2.txt", keep_manual=False)
    assert db.one("SELECT status FROM facts WHERE id = ?", keep_manual)["status"] == "retired"


def test_bulk_remove_entry_cascades_and_clear(db, cfg):
    import_resume(db, cfg)
    maple = db.one("SELECT id FROM experiences WHERE org LIKE 'Maple%'")["id"]
    P.remove_items(db, experience_ids=[maple])
    assert db.val("SELECT COUNT(*) FROM facts WHERE experience_id = ? AND status != 'rejected'", maple) == 0
    assert P.pending_counts(db)["facts"] == db.val("SELECT COUNT(*) FROM facts WHERE status = 'pending'")
    # Clear pending leaves confirmed items alone
    one = db.one("SELECT id FROM facts WHERE status = 'pending' LIMIT 1")["id"]
    P.confirm_fact(db, one)
    P.clear_profile(db, "pending")
    assert P.pending_counts(db) == {"facts": 0, "experiences": 0}
    assert db.one("SELECT status FROM facts WHERE id = ?", one)["status"] == "confirmed"
    P.clear_profile(db, "all")
    assert visible(db, "facts") == [] and visible(db, "experiences") == []
    # After clearing, an upload starts fresh
    res = import_resume(db, cfg)
    assert res["facts_created"] > 10


def test_profile_page_bulk_and_upload_modes_over_http(cfg, tmp_path):
    app = create_app(cfg)
    c = app.test_client()
    with open(SAMPLE / "fictional_resume.docx", "rb") as f:
        c.post("/profile/resume", data={"resume": (f, "fictional_resume.docx")}, content_type="multipart/form-data")
    c.post("/facts/confirm-all", data={})
    with open(write_v2(tmp_path), "rb") as f:
        r = c.post("/profile/resume", data={"resume": (f, "resume_v2.txt"), "mode": "replace"},
                   content_type="multipart/form-data", follow_redirects=True)
    page = r.data.decode()
    assert "Removed" in page and "Restore them" in page
    assert "point-of-sale" not in page and "Harborline Freight" in page
    d = DB(cfg.db_path)
    ids = [str(f["id"]) for f in d.all("SELECT id FROM facts WHERE status = 'pending'")]
    c.post("/profile/bulk", data={"fact_ids": ids, "action": "remove"})
    assert d.val("SELECT COUNT(*) FROM facts WHERE status = 'pending'") == 0
    mid = d.val("SELECT id FROM master_resumes WHERE is_current = 1")
    c.post(f"/profile/restore/{mid}")
    assert "point-of-sale" in c.get("/profile").data.decode()
    c.post("/profile/clear", data={"scope": "all"})
    page = c.get("/profile").data.decode()
    assert "Fernbrook" not in page.split("Experience, projects")[1]
    d.close()


def test_existing_database_is_upgraded(cfg):
    # A database from the previous version has no retired_* columns.
    con = sqlite3.connect(cfg.db_path)
    from applydesk.db import SCHEMA
    con.executescript(SCHEMA)
    for t in ("facts", "experiences"):
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({t})")}
        for col in ("retired_by", "retired_from"):
            if col in cols:
                con.execute(f"ALTER TABLE {t} DROP COLUMN {col}")
    con.commit()
    con.close()
    d = DB(cfg.db_path)
    d.init_schema()
    assert "retired_by" in {r[1] for r in d.conn.execute("PRAGMA table_info(facts)")}
    d.close()
