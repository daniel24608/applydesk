"""Configuration. Secrets come from environment variables or a local .env file that is
git-ignored. Nothing here is ever written to logs."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


class Config:
    def __init__(self, data_dir: str | os.PathLike | None = None, env_file: str | None = None, **overrides):
        load_env_file(Path(env_file) if env_file else ROOT / ".env")
        env = os.environ
        self.data_dir = Path(data_dir or env.get("APPLYDESK_DATA_DIR") or ROOT / "data").resolve()
        self.db_path = self.data_dir / "applydesk.db"
        self.files_dir = self.data_dir / "files"
        self.host = env.get("APPLYDESK_HOST", "127.0.0.1")
        self.port = int(env.get("APPLYDESK_PORT", "5055"))
        # Hosting ApplyDesk on the internet: one password protects every page. Unset = no login (your own computer).
        self.password = env.get("APPLYDESK_PASSWORD", "") or None
        # The login cookie is sent over HTTPS only. Set APPLYDESK_INSECURE_COOKIE=1 to try the login over plain http.
        self.cookie_secure = env.get("APPLYDESK_INSECURE_COOKIE", "0") != "1"

        # ATS benchmark integration: a command that reads JSON on stdin and writes JSON on stdout.
        self.benchmark_cmd = env.get("APPLYDESK_BENCHMARK_CMD", "").strip() or None
        self.benchmark_name = env.get("APPLYDESK_BENCHMARK_NAME", "Configured benchmark")
        self.benchmark_max_iterations = int(env.get("APPLYDESK_BENCHMARK_MAX_ITER", "3"))
        self.benchmark_timeout = int(env.get("APPLYDESK_BENCHMARK_TIMEOUT", "90"))

        # Optional LLM drafting (Anthropic API). Off unless a key is present.
        self.anthropic_api_key = env.get("ANTHROPIC_API_KEY", "").strip() or None
        self.anthropic_model = env.get("APPLYDESK_LLM_MODEL", "claude-sonnet-5-5")
        # Claude Code CLI used for AI rewrites with your Claude subscription (no API key needed).
        self.claude_cmd = env.get("APPLYDESK_CLAUDE_CMD", "claude -p --output-format json").strip()
        self.claude_timeout = int(env.get("APPLYDESK_CLAUDE_TIMEOUT", "300"))

        # Optional SMTP for approved outbound email (follow-ups, email-based applications).
        self.smtp_host = env.get("SMTP_HOST", "").strip() or None
        self.smtp_port = int(env.get("SMTP_PORT", "587"))
        self.smtp_user = env.get("SMTP_USER", "").strip() or None
        self.smtp_password = env.get("SMTP_PASSWORD", "") or None
        self.smtp_from = env.get("SMTP_FROM", "").strip() or self.smtp_user
        self.smtp_starttls = env.get("SMTP_STARTTLS", "1") != "0"
        self.smtp_timeout = int(env.get("SMTP_TIMEOUT", "30"))

        # Local sandbox employer endpoint, for exercising the submission flow. Testing only.
        self.enable_sandbox = env.get("APPLYDESK_ENABLE_SANDBOX", "0") == "1"

        self.http_timeout = int(env.get("APPLYDESK_HTTP_TIMEOUT", "15"))
        self.max_bullets_per_entry = int(env.get("APPLYDESK_MAX_BULLETS", "6"))
        # Tailored resumes are fitted to this many pages (1 by default). "master" uses your master's page count.
        raw_pages = env.get("APPLYDESK_PAGE_TARGET", "1").strip().lower()
        self.page_target = None if raw_pages == "master" else max(1, int(raw_pages)) if raw_pages.isdigit() else 1
        # LaTeX command for .tex masters; empty = first of pdflatex, tectonic, xelatex, lualatex on PATH.
        self.latex_cmd = env.get("APPLYDESK_LATEX_CMD", "").strip() or None
        self.testing = False
        for k, v in overrides.items():
            setattr(self, k, v)

    @property
    def is_local(self) -> bool:
        return self.host in ("127.0.0.1", "localhost", "::1")

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.files_dir.mkdir(parents=True, exist_ok=True)

    def secret_key(self) -> str:
        p = self.data_dir / ".secret_key"
        if not p.exists():
            p.write_text(secrets.token_hex(32))
            try:
                p.chmod(0o600)
            except OSError:
                pass
        return p.read_text().strip()
