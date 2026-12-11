"""API-key authentication + fail-closed startup guard (Security A1, issue #224).

A single shared secret is the whole identity model here: this is a single-user
TFG deploy with no IdP or user store, so one static key (``F1_API_KEY``) enforced
by one ASGI middleware is the minimal control that covers BOTH the routers and
the ``/mcp`` sub-app from a single insertion point. A router-level ``Depends``
cannot guard an ``app.mount()`` sub-app; middleware runs before mount dispatch,
so it can.

Safe-by-default:
- When ``F1_API_KEY`` is unset, direct mode accepts protected requests only from
  loopback peers. Compose trusts its private service network and separately
  requires loopback host publication unless a key is configured.
- ``OPTIONS`` (CORS preflight) and the unauthenticated paths ``/`` and
  ``/health`` always pass.

Pure ASGI on purpose (not ``BaseHTTPMiddleware``): the latter buffers the whole
response body, which would break the SSE streams
(``/chat/tool-message-stream``, ``/simulate``). A pass-through ASGI wrapper
leaves streaming untouched.

--- WHERE TO CHANGE IF THE AUTH CONTRACT CHANGES ---
- Header name: ``_API_KEY_HEADER`` below.
- Open (keyless) paths: ``OPEN_PATHS`` below.
- The env vars (``F1_API_KEY``, ``F1_HOST``, ``F1_PUBLISH_HOST``) are read via ``core.config``.
- Registration order lives in ``main.py`` (added after CORS so auth is outermost).
"""

from __future__ import annotations

import hmac
import ipaddress
import logging

from backend.core.config import api_key, compose_mode, exposure_host

logger = logging.getLogger(__name__)

# ASGI lowercases HTTP header names in ``scope``; match in lowercase bytes.
_API_KEY_HEADER = b"x-api-key"

# Liveness/root paths that must answer without a key (uptime probes, a human
# hitting ``/``). Everything else is gated once a key is configured.
OPEN_PATHS = frozenset({"/", "/health"})


def _is_loopback(host: str) -> bool:
    """True when *host* binds only the loopback interface.

    ``0.0.0.0`` / ``::`` (all interfaces) and any concrete LAN/public address are
    NOT loopback — those are exactly the binds that must carry a key.
    """
    normalized = (host or "").strip().lower()
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _client_is_loopback(scope) -> bool:
    """Return true only when ASGI identifies the peer as a loopback IP."""
    client = scope.get("client")
    if not isinstance(client, (tuple, list)) or len(client) < 2:
        return False
    host = client[0]
    if not isinstance(host, str) or not host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def enforce_startup_security() -> None:
    """Fail closed when published on a non-loopback host without an API key.

    Compose's listener may bind all interfaces inside its private network, but its
    host-published address must be loopback unless a key is configured. Direct
    Uvicorn runs use ``F1_HOST``; the middleware also checks direct request peers.

    Raises:
        RuntimeError: on a non-loopback publish with ``F1_API_KEY`` unset.
    """
    if api_key():
        return
    host = exposure_host()
    if not _is_loopback(host):
        raise RuntimeError(
            f"Refusing to start: published on non-loopback host {host!r} without "
            "F1_API_KEY set. Set F1_API_KEY or restrict F1_PUBLISH_HOST/F1_HOST to loopback."
        )
    logger.warning(
        "F1_API_KEY is not set; API authentication is disabled for loopback publication (%r).",
        host,
    )


class ApiKeyMiddleware:
    """Pure-ASGI shared-secret gate. Policy lives in the module docstring."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        # Gate HTTP and WebSocket alike. There is no WS route today, but the
        # architecture anticipates a live WS feed, and a passthrough here would
        # hand a future WS endpoint an unauthenticated door. `lifespan` and other
        # non-connection scopes are never gated.
        if scope["type"] not in ("http", "websocket") or self._is_authorized(scope):
            await self.app(scope, receive, send)
            return
        await self._reject(scope, send)

    def _is_authorized(self, scope) -> bool:
        """True when the request may proceed without or with a valid key."""
        if scope.get("method") == "OPTIONS":
            return True
        if scope.get("path") in OPEN_PATHS:
            return True
        expected = api_key()
        if not expected:
            # Compose is a private service network with a separately checked host
            # publish. Direct runs allow keyless protected routes only to loopback
            # peers, even if an explicit uvicorn --host bypasses the startup guard.
            return compose_mode() or _client_is_loopback(scope)
        provided = self._header(scope, _API_KEY_HEADER)
        if provided is None:
            return False
        return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))

    @staticmethod
    def _header(scope, name: bytes) -> str | None:
        """Return the first value of header *name* (lowercased bytes) or None."""
        for key, value in scope.get("headers") or []:
            if key == name:
                return value.decode("latin-1")
        return None

    @staticmethod
    async def _reject(scope, send) -> None:
        """Refuse an unauthenticated request without touching the downstream app.

        HTTP → a bare 401 JSON body; WebSocket → a policy-violation close (1008)
        before the handshake is accepted.
        """
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b'{"detail":"Missing or invalid API key."}'
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
