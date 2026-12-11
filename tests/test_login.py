"""Password login for a hosted copy. Off by default; when on, nothing is reachable without it."""
from __future__ import annotations

import re

import pytest

import applydesk
from applydesk import create_app
from applydesk.config import Config

SECRET = "correct horse battery staple"


def client(tmp_path, password=SECRET):
    cfg = Config(data_dir=tmp_path / "data", env_file=str(tmp_path / "none.env"), password=password, cookie_secure=False)
    return create_app(cfg).test_client()


def csrf(c):
    return re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").data.decode()).group(1)


def test_no_password_means_no_login(tmp_path):
    c = client(tmp_path, password=None)
    assert c.get("/").status_code == 200
    assert c.get("/login").status_code == 404 and b"Log out" not in c.get("/").data


def test_every_page_needs_the_password(tmp_path):
    c = client(tmp_path)
    for path in ("/", "/profile", "/applications", "/settings", "/profile/resume/original"):
        r = c.get(path)
        assert r.status_code == 302 and "/login" in r.headers["Location"], path
    assert c.post("/jobs/paste", data={"description": "x"}).status_code == 401
    assert c.get("/healthz").data == b"ok"
    assert c.get("/static/style.css").status_code == 200


def test_login_logout_and_wrong_password(tmp_path):
    c = client(tmp_path)
    assert c.post("/login", data={"password": SECRET}).status_code == 400  # no CSRF token
    bad = c.post("/login", data={"_csrf": csrf(c), "password": "nope"})
    assert bad.status_code == 401 and b"Wrong password" in bad.data and SECRET.encode() not in bad.data
    assert c.get("/").status_code == 302
    ok = c.post("/login", data={"_csrf": csrf(c), "password": SECRET, "next": "/profile"})
    assert ok.status_code == 303 and ok.headers["Location"].endswith("/profile")
    page = c.get("/")
    assert page.status_code == 200 and b"Log out" in page.data
    tok = re.search(r'name="_csrf" value="([^"]+)"', page.data.decode()).group(1)
    assert c.post("/logout", data={"_csrf": tok}).status_code == 303
    assert c.get("/").status_code == 302


def test_next_never_leaves_the_site(tmp_path):
    c = client(tmp_path)
    for evil in ("https://evil.example/", "//evil.example/", "/\\evil.example"):
        r = c.post("/login", data={"_csrf": csrf(c), "password": SECRET, "next": evil})
        assert r.status_code == 303 and "evil.example" not in r.headers["Location"]
        c.post("/logout", data={"_csrf": re.search(r'value="([^"]+)"', c.get("/").data.decode()).group(1)})


def test_lockout_after_repeated_failures(tmp_path, monkeypatch):
    c = client(tmp_path)
    for _ in range(applydesk.MAX_FAILED_LOGINS):
        assert c.post("/login", data={"_csrf": csrf(c), "password": "guess"}).status_code == 401
    locked = c.post("/login", data={"_csrf": csrf(c), "password": SECRET})
    assert locked.status_code == 429 and c.get("/").status_code == 302  # even the right password waits
    real = applydesk.time.monotonic
    monkeypatch.setattr(applydesk.time, "monotonic", lambda: real() + applydesk.LOCKOUT_SECONDS + 1)
    assert c.post("/login", data={"_csrf": csrf(c), "password": SECRET}).status_code == 303


def test_hosted_entry_point_refuses_to_start_without_a_password(tmp_path, monkeypatch):
    import importlib, sys
    monkeypatch.setenv("APPLYDESK_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.delenv("APPLYDESK_PASSWORD", raising=False)
    monkeypatch.setattr("applydesk.config.load_env_file", lambda path: None)
    sys.modules.pop("applydesk.wsgi", None)
    with pytest.raises(SystemExit, match="APPLYDESK_PASSWORD"):
        importlib.import_module("applydesk.wsgi")
    monkeypatch.setenv("APPLYDESK_PASSWORD", SECRET)
    sys.modules.pop("applydesk.wsgi", None)
    assert importlib.import_module("applydesk.wsgi").app.test_client().get("/").status_code == 302
    sys.modules.pop("applydesk.wsgi", None)


def test_without_a_password_nothing_is_served_through_a_tunnel(tmp_path):
    c = client(tmp_path, password=None)
    assert c.get("/").status_code == 200
    for header in ("Cf-Ray", "X-Forwarded-For"):
        r = c.get("/", headers={header: "203.0.113.7"})
        assert r.status_code == 503 and b"Master resume" not in r.data


def test_plain_http_is_sent_to_https_before_any_password_is_typed(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", env_file=str(tmp_path / "none.env"), password=SECRET)
    c = create_app(cfg).test_client()
    r = c.get("/login", base_url="http://resume.example.test")
    assert r.status_code == 308 and r.headers["Location"] == "https://resume.example.test/login"
    assert c.post("/login", base_url="http://resume.example.test", data={"password": SECRET}).status_code == 308
    assert c.get("/healthz", base_url="http://resume.example.test").status_code == 200
    proxied = c.get("/login", base_url="http://resume.example.test", headers={"X-Forwarded-Proto": "https"})
    assert proxied.status_code == 200 and "max-age" in proxied.headers["Strict-Transport-Security"]
    assert c.get("/login", base_url="http://127.0.0.1:5055").status_code == 200  # this computer itself
