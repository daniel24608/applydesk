"""There is no login, so ApplyDesk answers only the computer it runs on."""
from __future__ import annotations

from pathlib import Path

import pytest

from applydesk import PROXY_HEADERS, create_app
from applydesk.config import Config


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLYDESK_PASSWORD", "left over in an old .env")
    return create_app(Config(data_dir=tmp_path / "data", env_file=str(tmp_path / "none.env"))).test_client()


@pytest.mark.parametrize("base", ["http://127.0.0.1:5055", "http://localhost:5055", "http://localhost", "http://[::1]:5055"])
def test_this_computer_needs_no_login(client, base):
    r = client.get("/", base_url=base)
    assert r.status_code == 200 and b"Log out" not in r.data
    assert client.get("/login", base_url=base).status_code == 404


@pytest.mark.parametrize("base", ["https://resume.example.test", "http://192.0.2.7:5055", "http://localhost.example.test"])
def test_any_other_address_gets_nothing(client, base):
    for path in ("/", "/profile", "/profile/resume/original", "/applications"):
        r = client.get(path, base_url=base)
        assert r.status_code == 403 and b"Master resume" not in r.data
    assert client.post("/jobs/paste", base_url=base, data={"description": "x"}).status_code == 403


@pytest.mark.parametrize("header", PROXY_HEADERS)
def test_a_tunnel_gets_nothing_even_when_it_claims_to_be_local(client, header):
    assert client.get("/", headers={header: "203.0.113.7"}).status_code == 403


def test_the_server_only_listens_on_this_computer():
    assert 'host="127.0.0.1"' in (Path(__file__).resolve().parent.parent / "run.py").read_text()
