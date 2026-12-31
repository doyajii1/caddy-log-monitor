"""Regression test against a real Home Assistant access log captured from ha.log."""
from pathlib import Path

from app.parser import parse_line

FIXTURE = Path(__file__).parent / "fixtures" / "ha_sample.log"
TOKEN = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


def lines():
    return FIXTURE.read_text().splitlines()


def test_all_sample_lines_parse():
    events = [parse_line(l) for l in lines()]
    assert all(e is not None for e in events)
    assert len(events) == 3


def test_client_ip_method_status_and_size():
    events = [parse_line(l) for l in lines()]
    assert {e.ip for e in events} == {"203.0.113.10"}
    assert [e.status for e in events] == [200, 404, 101]
    assert [e.method for e in events] == ["POST", "GET", "GET"]
    assert events[0].size == 1990
    assert events[1].host == "ha.example.duckdns.org"


def test_webhook_token_never_stored():
    ev = parse_line(lines()[0])
    assert TOKEN not in ev.uri
    assert ev.uri == "/api/webhook/<redacted>"


def test_authorization_header_not_stored():
    ev = parse_line(lines()[1])
    assert "REDACTED" not in ev.ua and ev.ua.startswith("Home Assistant/")
    assert not hasattr(ev, "authorization")


def test_user_agent_taken_from_headers():
    ev = parse_line(lines()[2])
    assert ev.ua == "Home Assistant/2026.12.0 (io.example.HomeAssistant; build:2026.1; iOS 18.0)"
