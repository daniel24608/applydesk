"""Start ApplyDesk locally: python run.py  → http://127.0.0.1:5055"""
from applydesk import create_app
from applydesk.config import Config

if __name__ == "__main__":
    cfg = Config()
    app = create_app(cfg)
    print(f"ApplyDesk running at http://{cfg.host}:{cfg.port}  (data: {cfg.data_dir})")
    app.run(host=cfg.host, port=cfg.port, debug=False)
