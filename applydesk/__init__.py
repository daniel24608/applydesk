"""ApplyDesk — a local-first, semi-automated job application assistant."""
from __future__ import annotations

import logging
import re
import secrets
import traceback

from flask import Flask, abort, g, render_template, request, session

from .config import Config
from .db import DB

__version__ = "1.0.0"


class RedactingFilter(logging.Filter):
    """Belt-and-braces: logs never carry query strings or long free text."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if "?" in msg and ("GET " in msg or "POST " in msg):
            msg = re.sub(r"\?[^ \"]*", "?[redacted]", msg)
        if len(msg) > 300:
            msg = msg[:300] + " …[truncated]"
        record.msg, record.args = msg, ()
        return True


def configure_logging() -> None:
    root = logging.getLogger()
    if not any(isinstance(f, RedactingFilter) for h in root.handlers for f in h.filters):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handler.addFilter(RedactingFilter())
        root.addHandler(handler)
        root.setLevel(logging.INFO)
    for name in ("werkzeug",):
        lg = logging.getLogger(name)
        lg.addFilter(RedactingFilter())
    # PDF and font libraries log raw document text at DEBUG level; never let resume text reach the logs.
    for name in ("pdfminer", "pdfplumber", "pypdf", "pypdfium2", "fontTools", "PIL", "reportlab", "docx"):
        logging.getLogger(name).setLevel(logging.WARNING)


LOCAL_NAMES = {"127.0.0.1", "localhost", "[::1]"}
PROXY_HEADERS = ("Cf-Ray", "Cf-Connecting-Ip", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-Ip", "Forwarded")


def _this_computer_only() -> None:
    """There is no login, so only a browser on this computer is served. A request for another address, or one a
    tunnel or proxy passed on, came from somewhere else and gets nothing."""
    if re.sub(r":\d+$", "", request.host).lower() not in LOCAL_NAMES or any(h in request.headers for h in PROXY_HEADERS):
        abort(403, "ApplyDesk only answers to the computer it runs on.")


def create_app(config: Config | None = None) -> Flask:
    cfg = config or Config()
    cfg.ensure_dirs()
    configure_logging()
    from .texresume import configure as configure_latex
    configure_latex(cfg.latex_cmd, cfg.data_dir / "texcache")
    app = Flask(__name__)
    app.config["APPLYDESK"] = cfg
    app.config["SECRET_KEY"] = cfg.secret_key()
    app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024
    app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
    app.config["TESTING"] = cfg.testing

    db = DB(cfg.db_path)
    db.init_schema()
    db.close()

    def get_db() -> DB:
        if "db" not in g:
            g.db = DB(cfg.db_path)
        return g.db

    app.get_db = get_db

    @app.teardown_appcontext
    def _close(exc):
        d = g.pop("db", None)
        if d is not None:
            d.close()

    def csrf_token() -> str:
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_urlsafe(32)
        return session["_csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token
    app.before_request(_this_computer_only)

    @app.before_request
    def _csrf():
        if request.method == "POST" and not cfg.testing:
            tok = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
            if not tok or not secrets.compare_digest(tok, session.get("_csrf", "")):
                abort(400, "Your session expired. Reload the page and try again.")

    @app.errorhandler(Exception)
    def _err(e):
        from werkzeug.exceptions import HTTPException
        if isinstance(e, HTTPException):
            return e
        # Log the type and code location only — never values that may contain resume text.
        tb = "".join(traceback.format_tb(e.__traceback__)[-3:])
        logging.getLogger("applydesk").error("Unhandled %s on %s %s\n%s", e.__class__.__name__, request.method, request.path, tb)
        return render_template("error.html", error=e.__class__.__name__), 500

    from .web import bp
    app.register_blueprint(bp)
    return app
