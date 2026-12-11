"""Entry point for hosting ApplyDesk on a server:  gunicorn applydesk.wsgi:app

A hosted copy is reachable by anyone who has the address, so it refuses to start without a password."""
from . import create_app
from .config import Config

cfg = Config()
if not cfg.password:
    raise SystemExit("Set APPLYDESK_PASSWORD before hosting ApplyDesk: without it every page, including your "
                     "resume and applications, is open to anyone with the address.")
app = create_app(cfg)
