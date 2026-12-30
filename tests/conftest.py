"""Pytest config — make the ``backend`` package importable and share fixtures.

The submodule keeps its source directly under ``backend/`` instead of the
more conventional ``src/backend``, so we add the submodule root to
``sys.path`` here once per session.  This mirrors what the ``backend``
package itself does at runtime via uvicorn's working directory.

Shares the loopback provider stub and clients for the isolated chat router
and the mounted production app.
"""

import os
import sys
from pathlib import Path

import pytest

# Pin the provider to loopback before importing backend modules. The fixture
# below supplies the stub's reserved port.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["F1_LLM_PROVIDER"] = "lmstudio"
os.environ["LLM_PROVIDER"] = "lmstudio"
os.environ["OPENAI_API_KEY"] = ""
os.environ["LM_STUDIO_HOST"] = "127.0.0.1"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
parent_source = Path(os.environ.get("F1_PARENT_SOURCE", ROOT.parents[1]))
if (parent_source / "src" / "f1_strat_manager").is_dir():
    sys.path.append(str(parent_source))

from tests.fake_openai import FakeOpenAIServer  # noqa: E402  (needs sys.path patched first)


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch):
    """Refuse external sockets while permitting asyncio and the provider stub."""
    import ipaddress
    import socket

    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex
    getaddrinfo = socket.getaddrinfo

    def check(address):
        if isinstance(address, tuple):
            host = address[0]
            if isinstance(host, bytes):
                host = host.decode("ascii")
            try:
                local = host in (None, "localhost") or ipaddress.ip_address(host).is_loopback
            except ValueError:
                local = False
            if not local:
                raise AssertionError(f"External connection refused: {host}")

    def guarded_connect(sock, address):
        check(address)
        return connect(sock, address)

    def guarded_connect_ex(sock, address):
        check(address)
        return connect_ex(sock, address)

    def guarded_getaddrinfo(host, port, *args, **kwargs):
        check((host, port))
        return getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)


@pytest.fixture
def fake_openai(monkeypatch):
    """Run the real provider HTTP client against an isolated loopback stub."""
    from backend.services.chatbot import llm_service

    server = FakeOpenAIServer(port=0)
    try:
        monkeypatch.setattr(llm_service, "COMPLETIONS_URL", f"{server.url}/chat/completions")
        monkeypatch.setattr(llm_service, "MODELS_URL", f"{server.url}/models")
        yield server
    finally:
        server.shutdown()


@pytest.fixture(scope="module")
def mounted_client():
    """Run the production app with its lifespan and a fictional API key."""
    from starlette.testclient import TestClient

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("F1_MCP_ENABLED", "true")
        from backend.main import app

        patch.setenv("F1_API_KEY", "fictional-local-225")
        patch.setenv("F1_RATE_LIMIT_OFF", "1")
        with TestClient(app, headers={"X-API-Key": "fictional-local-225"}) as client:
            yield client


@pytest.fixture
def chat_app_client(request):
    """A ``TestClient`` over a bare FastAPI app mounting only the chat router.

    Mirrors the per-router isolation pattern (one router per app) so a chat
    contract test never drags in the strategy/FastMCP import surface.
    Paths match production (``/api/v1/chat/...``) because the router carries its
    own ``/chat`` prefix and is mounted here under ``/api/v1``.
    """
    from backend.api.v1.endpoints import chat
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    app = FastAPI()
    app.include_router(chat.router, prefix="/api/v1")
    # The router's rate limit buckets outlive each app and are keyed by peer.
    with TestClient(app, client=(request.node.nodeid, 50000)) as client:
        yield client
