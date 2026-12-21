"""GARMIN_MCP_ALLOWED_HOSTS: accept a proxy's public Host header on a loopback bind."""
from starlette.testclient import TestClient
from mcp.server.fastmcp import FastMCP

from garmin_mcp import _resolve_transport_security


def _app(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("GARMIN_MCP_ALLOWED_HOSTS", raising=False)
    else:
        monkeypatch.setenv("GARMIN_MCP_ALLOWED_HOSTS", value)
    sec = _resolve_transport_security("127.0.0.1")
    return FastMCP("t", host="127.0.0.1", stateless_http=True, transport_security=sec).streamable_http_app()


INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "t", "version": "1"}}}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _codes(app, *hosts):
    with TestClient(app) as c:
        return [c.post("/mcp/", json=INIT, headers={**HEADERS, "Host": h}).status_code for h in hosts]


def test_unset_keeps_default(monkeypatch):
    monkeypatch.delenv("GARMIN_MCP_ALLOWED_HOSTS", raising=False)
    assert _resolve_transport_security("127.0.0.1") is None


def test_public_host_rejected_without_setting(monkeypatch):
    assert _codes(_app(monkeypatch, None), "poseidon.example.ts.net") == [421]


def test_public_host_allowed_with_setting(monkeypatch):
    app = _app(monkeypatch, " poseidon.example.ts.net , other.example ")
    assert _codes(app, "poseidon.example.ts.net", "localhost:8000", "evil.example") == [200, 200, 421]
