"""Load the fictional sample data into a demo data directory so you can click through the app.

    python scripts/seed_demo.py            # uses ./demo-data
    APPLYDESK_DATA_DIR=./demo-data python run.py

Nothing here is real: the person, employers and numbers are invented.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from applydesk.config import Config  # noqa: E402
from applydesk.db import DB  # noqa: E402
from applydesk import jobs as J, profile as P  # noqa: E402


def main():
    data_dir = Path(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("APPLYDESK_DATA_DIR", ROOT / "demo-data"))
    sample = ROOT / "sample_data"
    if not (sample / "fictional_resume.docx").exists():
        import subprocess
        subprocess.check_call([sys.executable, str(ROOT / "scripts" / "make_sample_data.py")])
    cfg = Config(data_dir=data_dir)
    cfg.ensure_dirs()
    db = DB(cfg.db_path)
    db.init_schema()
    if db.val("SELECT COUNT(*) FROM master_resumes"):
        print(f"{data_dir} already has data; nothing to do.")
        return
    P.import_master_resume(db, cfg.files_dir, sample / "fictional_resume.docx", "fictional_resume.docx")
    P.save_preferences(db, "Senior Data Analyst\nData Analyst", "senior\nmid", "Detroit, MI\nLakeview, MI", "hybrid", "commission only")
    J.add_job(db, title="", company="", description=(sample / "fictional_job_senior_data_analyst.txt").read_text(),
              url="https://careers.example.com/northwind/senior-data-analyst")
    J.add_job(db, title="", company="", description=(sample / "fictional_job_ml_engineer.txt").read_text(),
              url="https://careers.example.com/halcyon/ml-engineer")
    print(f"Demo data loaded into {data_dir}. Facts are pending — review and confirm them on the Profile page.")
    print(f"Start with:  APPLYDESK_DATA_DIR={data_dir} python run.py")


if __name__ == "__main__":
    main()
