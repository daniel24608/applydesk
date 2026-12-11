"""SQLite persistence."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  full_name TEXT, email TEXT, phone TEXT, location TEXT, links TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS preferences (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  target_titles TEXT, seniority TEXT, locations TEXT, remote_pref TEXT,
  dealbreakers TEXT, avoid_words TEXT, min_salary INTEGER, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS master_resumes (
  id INTEGER PRIMARY KEY, filename TEXT, file_path TEXT, sha256 TEXT, text TEXT,
  structure TEXT, layout_notes TEXT, uploaded_at TEXT, is_current INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS experiences (
  id INTEGER PRIMARY KEY, master_resume_id INTEGER, section TEXT, kind TEXT,
  title TEXT, org TEXT, location TEXT, start_date TEXT, end_date TEXT,
  start_ym TEXT, end_ym TEXT, header_raw TEXT, position INTEGER,
  status TEXT DEFAULT 'pending', created_at TEXT, confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS facts (
  id INTEGER PRIMARY KEY,
  experience_id INTEGER REFERENCES experiences(id) ON DELETE SET NULL,
  text TEXT NOT NULL, category TEXT, group_label TEXT, source TEXT, source_ref TEXT,
  supersedes_id INTEGER REFERENCES facts(id),
  status TEXT DEFAULT 'pending', position INTEGER, created_at TEXT, confirmed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_facts_exp ON facts(experience_id);
CREATE TABLE IF NOT EXISTS answer_bank (
  key TEXT PRIMARY KEY, question TEXT, answer TEXT, confirmed INTEGER DEFAULT 0, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS term_equivalences (
  id INTEGER PRIMARY KEY, my_term TEXT, employer_term TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS job_sources (
  id INTEGER PRIMARY KEY, kind TEXT, identifier TEXT, label TEXT, enabled INTEGER DEFAULT 1,
  last_run_at TEXT, last_result TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, source TEXT, source_ref TEXT, url TEXT, canonical_url TEXT,
  apply_url TEXT, company TEXT, title TEXT, location TEXT, remote_type TEXT,
  employment_type TEXT, salary_text TEXT, description TEXT, desc_hash TEXT, dedupe_key TEXT,
  possible_duplicate_of INTEGER, parsed TEXT, fit TEXT, fit_score REAL, dealbreaker_hits TEXT,
  status TEXT DEFAULT 'new', imported_at TEXT, updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_canon ON jobs(canonical_url) WHERE canonical_url IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_jobs_hash ON jobs(desc_hash);
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(id),
  status TEXT DEFAULT 'draft', destination_kind TEXT DEFAULT 'url', destination TEXT,
  email_subject TEXT, email_body TEXT,
  resume_format TEXT DEFAULT 'pdf', include_cover_letter INTEGER DEFAULT 0,
  cover_letter_required INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT, submitted_at TEXT
);
CREATE TABLE IF NOT EXISTS resume_versions (
  id INTEGER PRIMARY KEY, application_id INTEGER REFERENCES applications(id),
  version INTEGER, content TEXT, changes TEXT, origin TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS ats_results (
  id INTEGER PRIMARY KEY, application_id INTEGER, resume_version_id INTEGER, mode TEXT,
  provider TEXT, score REAL, threshold REAL, passed INTEGER, flags TEXT, detail TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY, application_id INTEGER, fact_id INTEGER, kind TEXT, prompt TEXT,
  context TEXT, answer TEXT, status TEXT DEFAULT 'open', created_fact_id INTEGER,
  created_at TEXT, answered_at TEXT
);
CREATE TABLE IF NOT EXISTS ai_suggestions (
  id INTEGER PRIMARY KEY, application_id INTEGER, bullet_key TEXT, combine_keys TEXT, fact_ids TEXT,
  original TEXT, suggestion TEXT, rationale TEXT, problems TEXT, source TEXT,
  status TEXT DEFAULT 'pending', created_at TEXT, decided_at TEXT
);
CREATE TABLE IF NOT EXISTS cover_letters (
  id INTEGER PRIMARY KEY, application_id INTEGER, version INTEGER, text TEXT, origin TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS screening_answers (
  id INTEGER PRIMARY KEY, application_id INTEGER, position INTEGER, question TEXT, category TEXT,
  answer TEXT, status TEXT, note TEXT, include INTEGER DEFAULT 1, sources TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY, kind TEXT, application_id INTEGER, message_id INTEGER,
  packet_hash TEXT, snapshot TEXT, files_dir TEXT, approved_at TEXT,
  invalidated_at TEXT, invalidated_reason TEXT
);
CREATE TABLE IF NOT EXISTS submissions (
  id INTEGER PRIMARY KEY, application_id INTEGER, approval_id INTEGER, idempotency_key TEXT,
  method TEXT, status TEXT, started_at TEXT, finished_at TEXT, confirmation_ref TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, application_id INTEGER, kind TEXT, text TEXT, due_date TEXT,
  done INTEGER DEFAULT 0, created_at TEXT
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, application_id INTEGER, to_addr TEXT, subject TEXT, body TEXT,
  status TEXT DEFAULT 'draft', created_at TEXT, updated_at TEXT, sent_at TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS sandbox_received (
  id INTEGER PRIMARY KEY, idempotency_key TEXT UNIQUE, application_id INTEGER, payload_hash TEXT, received_at TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def jdump(v) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=False)


def jload(v, default=None):
    if v is None or v == "":
        return default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


class DB:
    def __init__(self, path):
        self.conn = sqlite3.connect(str(path), isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self._depth = 0

    def init_schema(self):
        self.conn.executescript(SCHEMA)
        # Lightweight migrations for databases created by earlier versions.
        for table in ("facts", "experiences"):
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if "retired_by" not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN retired_by INTEGER")
            if "retired_from" not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN retired_from TEXT")
        for table, col in (("profile", "bank_hidden_links TEXT"), ("applications", "portfolio_link TEXT")):
            if col.split()[0] not in {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
        self.run("INSERT OR IGNORE INTO profile (id) VALUES (1)")
        self.run("INSERT OR IGNORE INTO preferences (id, remote_pref) VALUES (1, 'any')")

    def all(self, sql, *p):
        return [dict(r) for r in self.conn.execute(sql, p).fetchall()]

    def one(self, sql, *p):
        r = self.conn.execute(sql, p).fetchone()
        return dict(r) if r else None

    def val(self, sql, *p):
        r = self.conn.execute(sql, p).fetchone()
        return r[0] if r else None

    def run(self, sql, *p):
        return self.conn.execute(sql, p).lastrowid

    @contextmanager
    def tx(self):
        if self._depth:
            self._depth += 1
            try:
                yield self
            finally:
                self._depth -= 1
            return
        self.conn.execute("BEGIN IMMEDIATE")
        self._depth = 1
        try:
            yield self
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        finally:
            self._depth = 0

    def close(self):
        self.conn.close()
