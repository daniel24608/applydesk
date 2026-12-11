"""ApplyDesk — a local-first, semi-automated job application assistant."""
from __future__ import annotations

import logging
import secrets
import traceback

import time
from datetime import timedelta

from flask import Flask, abort, g, redirect, render_template, request, session, url_for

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
            import re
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


OPEN_ENDPOINTS = {"login", "healthz", "static"}
MAX_FAILED_LOGINS = 5
LOCKOUT_SECONDS = 300


def _require_login(app: Flask, cfg: Config) -> None:
    """One shared password in front of every page, for a copy of ApplyDesk reachable from the internet.
    Off when APPLYDESK_PASSWORD is unset (the local default)."""
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # hosts terminate HTTPS in front of the app
    app.config["SESSION_COOKIE_SECURE"] = cfg.cookie_secure
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
    failures = {"count": 0, "locked_until": 0.0}

    local_names = ("127.0.0.1", "localhost", "[::1]")

    @app.before_request
    def _auth():
        # The password must never travel over plain http: anything that is not this computer goes to https first.
        if (cfg.cookie_secure and not request.is_secure and request.endpoint != "healthz"
                and request.host.rsplit(":", 1)[0] not in local_names):
            return redirect(request.url.replace("http://", "https://", 1), code=308)
        if request.endpoint in OPEN_ENDPOINTS or session.get("auth") is True:
            return None
        if request.method == "GET":
            return redirect(url_for("login", next=request.path))
        abort(401, "Log in first.")

    def _safe_next(target: str | None) -> str:
        # only a path on this site: never an address someone else could plant in a link
        if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
            return target
        return url_for("main.dashboard")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error, status = "", 200
        if request.method == "POST":
            now = time.monotonic()
            if now < failures["locked_until"]:
                error, status = "Too many wrong passwords. Wait a few minutes and try again.", 429
            elif secrets.compare_digest((request.form.get("password") or "").encode(), cfg.password.encode()):
                failures.update(count=0, locked_until=0.0)
                session.clear()
                session["auth"] = True
                session.permanent = True
                return redirect(_safe_next(request.form.get("next")), code=303)
            else:
                failures["count"] += 1
                if failures["count"] >= MAX_FAILED_LOGINS:
                    failures.update(count=0, locked_until=now + LOCKOUT_SECONDS)
                logging.getLogger("applydesk").warning("failed login attempt")
                error, status = "Wrong password.", 401
        return render_template("login.html", error=error, next=_safe_next(request.values.get("next"))), status

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"), code=303)

    @app.after_request
    def _https_only(resp):
        if request.is_secure:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp

    @app.get("/healthz")
    def healthz():
        return "ok", 200, {"Content-Type": "text/plain"}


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
    app.jinja_env.globals["login_enabled"] = bool(cfg.password)

    if cfg.password:
        _require_login(app, cfg)
    else:
        @app.before_request
        def _local_only():
            # No password means "my own computer only". A request that arrived through a tunnel or proxy came
            # from somewhere else, so it gets nothing rather than the resume and applications.
            if any(h in request.headers for h in ("Cf-Ray", "Cf-Connecting-Ip", "X-Forwarded-For", "Forwarded")):
                abort(503, "ApplyDesk is not set up for outside access: set APPLYDESK_PASSWORD and restart it.")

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
        from flask import render_template
        return render_template("error.html", error=e.__class__.__name__), 500

    from .web import bp
    app.register_blueprint(bp)
    return app
