"""Start ApplyDesk locally: python run.py  → http://127.0.0.1:5055"""
from applydesk import create_app
from applydesk.config import Config

if __name__ == "__main__":
    cfg = Config()
    app = create_app(cfg)
    print(f"ApplyDesk running at http://127.0.0.1:{cfg.port}  (data: {cfg.data_dir})")
    # 127.0.0.1 on purpose: there is no login, so nothing outside this computer may connect.
    app.run(host="127.0.0.1", port=cfg.port, debug=False)
