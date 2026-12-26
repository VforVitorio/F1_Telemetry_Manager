"""A1b — API-key middleware + fail-closed startup guard (issue #224).

Two hermetic layers, no real provider, no heavy imports:
- pure functions ``_is_loopback`` / ``enforce_startup_security`` (unit);
- the ``ApiKeyMiddleware`` driven over a bare FastAPI app via ``TestClient``.
"""

from __future__ import annotations

import pytest
from backend.core.auth import (
    ApiKeyMiddleware,
    _is_loopback,
    enforce_startup_security,
)
from fastapi import FastAPI
from starlette.testclient import TestClient

PROTECTED = "/api/v1/strategy/ping"


def _build_app() -> FastAPI:
    """A minimal app carrying only the auth middleware + open/protected routes."""
    app = FastAPI()
    app.add_middleware(ApiKeyMiddleware)

    @app.get("/")
    def root():
        return {"ok": True}

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get(PROTECTED)
    def protected():
        return {"pong": True}

    return app


# ---------------------------------------------------------------------------
# Startup guard — the fail-closed unit
# ---------------------------------------------------------------------------


def test_is_loopback_classifies_binds():
    for host in (
        "127.0.0.1",
        "127.0.0.2",
        "localhost",
        "::1",
        "[::1]",
        "127.0.1.1",
        " 127.0.0.1 ",
    ):
        assert _is_loopback(host), host
    for host in (
        "0.0.0.0",
        "192.168.1.5",
        "::",
        "[::]",
        "",
        "10.0.0.2",
        "127.999.999.999",
    ):
        assert not _is_loopback(host), host


def test_guard_raises_on_public_bind_without_key(monkeypatch):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    monkeypatch.delenv("F1_COMPOSE", raising=False)
    monkeypatch.delenv("F1_PUBLISH_HOST", raising=False)
    monkeypatch.setenv("F1_HOST", "0.0.0.0")
    with pytest.raises(RuntimeError):
        enforce_startup_security()


def test_guard_allows_loopback_without_key(monkeypatch):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    monkeypatch.delenv("F1_COMPOSE", raising=False)
    monkeypatch.delenv("F1_PUBLISH_HOST", raising=False)
    monkeypatch.setenv("F1_HOST", "127.0.0.1")
    enforce_startup_security()  # must not raise


def test_guard_uses_published_host_for_compose_listener(monkeypatch):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    monkeypatch.setenv("F1_HOST", "0.0.0.0")
    monkeypatch.setenv("F1_COMPOSE", "true")
    monkeypatch.setenv("F1_PUBLISH_HOST", "127.0.0.1")
    enforce_startup_security()  # container listener is private; host port is loopback-only


def test_guard_accepts_bracketed_ipv6_loopback_compose_host(monkeypatch):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    monkeypatch.setenv("F1_COMPOSE", "true")
    monkeypatch.setenv("F1_PUBLISH_HOST", "[::1]")
    enforce_startup_security()


def test_guard_rejects_non_loopback_published_host_without_key(monkeypatch):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    monkeypatch.setenv("F1_HOST", "0.0.0.0")
    monkeypatch.setenv("F1_COMPOSE", "true")
    monkeypatch.setenv("F1_PUBLISH_HOST", "0.0.0.0")
    with pytest.raises(RuntimeError):
        enforce_startup_security()


def test_guard_allows_non_loopback_published_host_with_key(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "secret")
    monkeypatch.setenv("F1_HOST", "0.0.0.0")
    monkeypatch.setenv("F1_COMPOSE", "true")
    monkeypatch.setenv("F1_PUBLISH_HOST", "0.0.0.0")
    enforce_startup_security()


def test_guard_allows_public_bind_with_key(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "secret")
    monkeypatch.delenv("F1_COMPOSE", raising=False)
    monkeypatch.delenv("F1_PUBLISH_HOST", raising=False)
    monkeypatch.setenv("F1_HOST", "0.0.0.0")
    enforce_startup_security()  # a key covers any bind


def test_direct_bind_ignores_stale_compose_publish_host(monkeypatch):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    monkeypatch.delenv("F1_COMPOSE", raising=False)
    monkeypatch.setenv("F1_HOST", "0.0.0.0")
    monkeypatch.setenv("F1_PUBLISH_HOST", "127.0.0.1")
    with pytest.raises(RuntimeError):
        enforce_startup_security()


# ---------------------------------------------------------------------------
# Middleware — safe-by-default + gate when a key is set
# ---------------------------------------------------------------------------


def test_no_key_configured_passes_everything(monkeypatch):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    client = TestClient(_build_app(), client=("127.0.0.1", 50000))
    assert client.get(PROTECTED).status_code == 200


def test_key_set_blocks_protected_without_header(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "secret")
    client = TestClient(_build_app())
    assert client.get(PROTECTED).status_code == 401


def test_key_set_allows_correct_header(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "secret")
    client = TestClient(_build_app())
    resp = client.get(PROTECTED, headers={"X-API-Key": "secret"})
    assert resp.status_code == 200
    assert resp.json() == {"pong": True}


def test_key_set_rejects_wrong_header(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "secret")
    client = TestClient(_build_app())
    assert client.get(PROTECTED, headers={"X-API-Key": "nope"}).status_code == 401


def test_open_paths_pass_without_key(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "secret")
    client = TestClient(_build_app())
    assert client.get("/").status_code == 200
    assert client.get("/health").status_code == 200


def test_options_is_never_blocked(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "secret")
    client = TestClient(_build_app())
    # No CORS on this bare app, so OPTIONS falls through to a 405 — the point is
    # the middleware did NOT turn it into a 401 (preflight must reach CORS).
    assert client.options(PROTECTED).status_code != 401


# ---------------------------------------------------------------------------
# WebSocket scope — gated at the ASGI layer (no live route today, but the
# roadmap has one). Driven directly, since Starlette's TestClient WS transport
# is unavailable in the deps-lite tier.
# ---------------------------------------------------------------------------


def _ws_scope(headers=None, client=("127.0.0.1", 50000)) -> dict:
    return {"type": "websocket", "path": "/ws", "headers": headers or [], "client": client}


async def _run_ws(scope) -> tuple[list, list]:
    """Drive ``ApiKeyMiddleware`` over *scope*; return (delegated_types, sent)."""
    delegated: list = []
    sent: list = []

    async def inner(inner_scope, receive, send):
        delegated.append(inner_scope["type"])

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "websocket.connect"}

    await ApiKeyMiddleware(inner)(scope, receive, send)
    return delegated, sent


async def test_websocket_rejected_without_key(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "secret")
    delegated, sent = await _run_ws(_ws_scope(headers=[]))
    assert delegated == []  # never reached the app
    assert sent == [{"type": "websocket.close", "code": 1008}]


async def test_websocket_allowed_with_key(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "secret")
    delegated, sent = await _run_ws(_ws_scope(headers=[(b"x-api-key", b"secret")]))
    assert delegated == ["websocket"]  # delegated to the app
    assert sent == []


async def test_websocket_passes_when_no_key_configured(monkeypatch):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    delegated, _ = await _run_ws(_ws_scope(headers=[]))
    assert delegated == ["websocket"]


@pytest.mark.parametrize("client", [("192.0.2.8", 50000), None, ("testclient", 50000)])
async def test_direct_keyless_middleware_rejects_nonloopback_or_unknown_peer(monkeypatch, client):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    monkeypatch.delenv("F1_COMPOSE", raising=False)
    entered = []
    sent = []

    async def inner(_scope, _receive, _send):
        entered.append(True)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": PROTECTED,
        "headers": [],
        "client": client,
    }
    await ApiKeyMiddleware(inner)(scope, receive, send)

    assert not entered
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 401


@pytest.mark.parametrize("client", [None, ("testclient", 50000)])
async def test_keyless_websocket_rejects_unknown_peer(monkeypatch, client):
    monkeypatch.delenv("F1_API_KEY", raising=False)
    monkeypatch.delenv("F1_COMPOSE", raising=False)
    delegated, sent = await _run_ws(_ws_scope(client=client))
    assert delegated == []
    assert sent == [{"type": "websocket.close", "code": 1008}]
