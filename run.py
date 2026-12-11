"""Start ApplyDesk locally: python run.py  → http://127.0.0.1:5055"""
from applydesk import create_app
from applydesk.config import Config

if __name__ == "__main__":
    cfg = Config()
    if not cfg.is_local and not cfg.password:
        raise SystemExit("ApplyDesk has no login unless APPLYDESK_PASSWORD is set. Refusing to listen on "
                         f"{cfg.host}, where other people could open your resume and applications. "
                         "Set APPLYDESK_PASSWORD, or use APPLYDESK_HOST=127.0.0.1.")
    app = create_app(cfg)
    print(f"ApplyDesk running at http://{cfg.host}:{cfg.port}  (data: {cfg.data_dir})")
    app.run(host=cfg.host, port=cfg.port, debug=False)
