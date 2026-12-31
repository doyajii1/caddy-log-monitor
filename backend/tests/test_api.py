import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError
from app.main import create_app
from test_blocking import FakeCaddy

PW = "correct-horse-battery"


def line(ip, uri="/x", status=200, host="ha.example.org", ts=None):
    return json.dumps({
        "ts": time.time() if ts is None else ts,
        "logger": "http.log.access.log0",
        "request": {"client_ip": ip, "remote_ip": ip, "host": host, "method": "GET",
                    "uri": uri, "headers": {"User-Agent": ["UA/1"]}},
        "duration": 0.01, "size": 10, "status": status,
    }) + "\n"


@pytest.fixture
def app_env(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "ha.log").write_text(
        line("203.0.113.5", "/api/states?token=secret", 200)
        + line("203.0.113.5", "/missing", 404)
        + line("198.51.100.7", "/boom", 502, host="jelly.example.org")
    )
    env = {
        "ADMIN_PASSWORD": PW,
        "LOG_GLOB": str(log_dir / "*.log"),
        "DATA_DIR": str(tmp_path / "data"),
        "BLOCKLIST_DIR": str(tmp_path / "blocklist"),
        "RELOAD_TIMEOUT_SECONDS": "3",
    }
    return env, tmp_path


@pytest.fixture
def client(app_env):
    env, _ = app_env
    app = create_app(env, start_poller=False)
    with TestClient(app) as c:
        c.app.state.ctx.ingestor.poll()  # synchronous first poll
        yield c


def login(client, password=PW):
    return client.post("/api/login", json={"password": password})


def test_refuses_to_start_without_password(tmp_path):
    with pytest.raises(ConfigError):
        create_app({"DATA_DIR": str(tmp_path)}, start_poller=False)


def test_protected_routes_need_login(client):
    assert client.get("/api/ips").status_code == 401
    assert client.post("/api/blocks", json={"ip": "203.0.113.5"}).status_code == 401


def test_login_sets_strict_httponly_cookie(client):
    r = login(client)
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get("/api/ips").status_code == 200


def test_wrong_password_rejected(client):
    assert login(client, "nope-nope-nope").status_code == 401


def test_login_is_rate_limited(client):
    for _ in range(5):
        assert login(client, "wrong-password").status_code == 401
    r = login(client)  # even the right password waits
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0


def test_logout_ends_session(client):
    login(client)
    client.post("/api/logout")
    assert client.get("/api/ips").status_code == 401


def test_ip_list_aggregates_hits_and_errors(client):
    login(client)
    body = client.get("/api/ips", params={"range": "all"}).json()
    by_ip = {i["ip"]: i for i in body["items"]}
    assert body["total"] == 2
    assert by_ip["203.0.113.5"]["hits"] == 2
    assert by_ip["203.0.113.5"]["c4xx"] == 1
    assert by_ip["198.51.100.7"]["c5xx"] == 1
    assert by_ip["198.51.100.7"]["hosts"] == ["jelly.example.org"]


def test_search_and_sort(client):
    login(client)
    body = client.get("/api/ips", params={"range": "all", "q": "198.51", "sort": "hits"}).json()
    assert [i["ip"] for i in body["items"]] == ["198.51.100.7"]
    body = client.get("/api/ips", params={"range": "all", "sort": "hits", "order": "desc"}).json()
    assert body["items"][0]["ip"] == "203.0.113.5"


def test_search_treats_wildcards_literally(client):
    login(client)
    body = client.get("/api/ips", params={"range": "all", "q": "%"}).json()
    assert body["total"] == 0


def test_bad_sort_rejected(client):
    login(client)
    assert client.get("/api/ips", params={"sort": "ip; DROP TABLE events"}).status_code == 400


def test_events_for_ip_have_query_stripped(client):
    login(client)
    body = client.get("/api/ips/203.0.113.5/events", params={"range": "all"}).json()
    uris = [e["uri"] for e in body["items"]]
    assert "/api/states" in uris
    assert not any("token" in u for u in uris)


def test_events_reject_bad_ip(client):
    login(client)
    assert client.get("/api/ips/not-an-ip/events").status_code == 400


def test_block_and_unblock_round_trip(app_env, client):
    env, tmp = app_env
    login(client)
    s = client.app.state.ctx.settings
    with FakeCaddy(s):
        r = client.post("/api/blocks", json={"ip": "203.0.113.5", "note": "scanner"})
        assert r.status_code == 201
        assert "203.0.113.5" in s.blocklist_file.read_text()
        listing = client.get("/api/blocks").json()["items"]
        assert listing[0]["ip"] == "203.0.113.5" and listing[0]["note"] == "scanner"

        ips = client.get("/api/ips", params={"range": "all"}).json()["items"]
        assert [i for i in ips if i["ip"] == "203.0.113.5"][0]["blocked"] is True

        r = client.delete("/api/blocks/203.0.113.5")
        assert r.status_code == 200
    assert "203.0.113.5" not in s.blocklist_file.read_text()
    assert client.get("/api/blocks").json()["items"] == []


def test_private_address_block_is_400(app_env, client):
    login(client)
    r = client.post("/api/blocks", json={"ip": "192.168.1.20"})
    assert r.status_code == 400


def test_failed_reload_does_not_mark_blocked(app_env, client):
    login(client)
    s = client.app.state.ctx.settings
    with FakeCaddy(s, fail_marker="203.0.113.5"):
        r = client.post("/api/blocks", json={"ip": "203.0.113.5"})
    assert r.status_code == 409
    assert "caddy validate failed" in r.json()["detail"]
    assert client.get("/api/blocks").json()["items"] == []
    assert "203.0.113.5" not in s.blocklist_file.read_text()
    status = client.get("/api/status").json()
    assert status["last_block_error"]["message"]


def test_unblock_unknown_is_404(client):
    login(client)
    assert client.delete("/api/blocks/203.0.113.99").status_code == 404


def test_write_requires_json_content_type(client):
    login(client)
    r = client.post("/api/blocks", content="ip=203.0.113.5",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415


def test_status_reports_poll_and_bad_lines(client):
    login(client)
    body = client.get("/api/status").json()
    assert body["last_poll"] is not None
    assert body["bad_lines"] == 0
    assert body["last_error"] is None


def test_security_headers_present(client):
    r = client.get("/api/session")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["Cache-Control"] == "no-store"


def test_docs_not_exposed(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_concurrent_reads_do_not_fail_across_threads(client):
    # Regression: the per-request connection used to be created in one worker thread and
    # used in another, which raised sqlite3.ProgrammingError under concurrent refreshes.
    from concurrent.futures import ThreadPoolExecutor

    assert login(client).status_code == 200
    paths = ["/api/ips", "/api/status"] * 25
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda p: client.get(p).status_code, paths))
    assert set(codes) == {200}, codes
