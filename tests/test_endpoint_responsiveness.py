import asyncio
import json
import select
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import perf_counter

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from starlette.testclient import TestClient

from tests.fake_openai import _StubHandler


@pytest.fixture
def application(monkeypatch, tmp_path):
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("F1_RATE_LIMIT_OFF", "1")
    from backend.api.v1.endpoints import chat, comparison

    app = FastAPI()
    app.include_router(chat.router, prefix="/api/v1")
    app.include_router(comparison.router, prefix="/api/v1")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app


@pytest.fixture
def client(application):
    with TestClient(application, client=("127.0.0.1", 50000)) as client:
        yield client


def _check_health_during(client, make_request, entered, release, delay_expired):
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(make_request)
        try:
            assert entered.wait(5), "Slow operation never started"
            started = perf_counter()
            health = client.get("/health")
            health_elapsed = perf_counter() - started
            print(f"concurrent health: {health_elapsed * 1000:.1f} ms")
            assert health.json() == {"status": "ok"}
            assert not delay_expired.is_set(), "Health waited for the slow operation"
            assert not pending.done()
        finally:
            release.set()
        return pending.result(timeout=5)


@pytest.fixture
def delay():
    entered, release, expired = Event(), Event(), Event()

    def wait():
        entered.set()
        if not release.wait(0.6):
            expired.set()

    return wait, entered, release, expired


def test_health_during_cold_comparison(client, monkeypatch, delay):
    from backend.api.v1.endpoints import comparison

    wait, *state = delay

    def load_session(*_):
        wait()
        raise ValueError("Synthetic missing session")

    monkeypatch.setattr(comparison, "get_loaded_session", load_session)
    response = _check_health_during(
        client,
        lambda: client.get(
            "/api/v1/comparison/compare",
            params={"year": 2025, "gp": "Monza", "session": "Q", "driver1": "VER", "driver2": "NOR"},
        ),
        *state,
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "route", ["health", "models", "message", "stream", "stream-iteration", "report"]
)
def test_health_during_provider_call(client, fake_openai, monkeypatch, delay, route):
    from backend.services.chatbot import chat_engine

    wait, entered, release, expired = delay
    probe = route in ("health", "models")
    method = "do_GET" if probe else "do_POST"
    original = getattr(_StubHandler, method)

    def delayed(handler):
        if not entered.is_set():
            wait()
        original(handler)

    monkeypatch.setattr(_StubHandler, method, delayed)
    fake_openai.push_text("Recap").push_text("Reply")
    body = {"text": "Summarize the result"}
    if route in ("stream", "report"):
        body["chat_history"] = [{"role": "user", "content": "Earlier lap"}] * 11
    if route == "report":
        async def list_tools():
            return []

        monkeypatch.setattr(chat_engine, "_safe_list_tools", list_tools)
        body["chat_history"].append({
            "role": "user",
            "type": "report_tool_result",
            "tool_name": "query_regulations",
            "content": {"data": {"article": 33}},
        })

    def request():
        endpoint = {"report": "tool-message", "stream-iteration": "stream"}.get(route, route)
        path = f"/api/v1/chat/{endpoint}"
        if probe:
            return client.get(path)
        return client.post(path, json=body)

    response = _check_health_during(client, request, entered, release, expired)
    assert response.status_code == 200
    if route == "health":
        assert response.json()["lm_studio_reachable"]
    elif route == "models":
        assert response.json() == {"models": ["fake-model"]}
    elif route == "message":
        assert response.json()["response"] == "Recap"
    elif route == "stream-iteration":
        assert response.text == "Recap"
    else:
        assert len(fake_openai.requests) == 2  # history compression, then completion
        assert "Recap" in json.dumps(fake_openai.requests[1]["messages"])
        if route == "report":
            assert response.json()["response"] == "Reply"
            assert "article" in json.dumps(fake_openai.requests[1]["messages"])
        else:
            assert response.text == "Reply"


@pytest.mark.parametrize("route", ["message", "stream"])
def test_legacy_provider_read_timeout(client, fake_openai, monkeypatch, route):
    from backend.core.public_errors import PROVIDER_ERROR
    from backend.services.chatbot import llm_service

    release = Event()
    monkeypatch.setattr(llm_service, "DEFAULT_TIMEOUT", 0.15)
    monkeypatch.setattr(_StubHandler, "do_POST", lambda _: release.wait(5))
    try:
        response = client.post(f"/api/v1/chat/{route}", json={"text": "Hello"})
    finally:
        release.set()

    if route == "stream":
        assert response.status_code == 200
        assert response.text == f"\n\nError: {PROVIDER_ERROR}"
    else:
        assert response.status_code == 503
        assert response.json() == {"detail": PROVIDER_ERROR}
    assert client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize(
    "route,keepalive,tool",
    [
        ("stream", b": heartbeat\n\n", False),
        ("stream", b'data: {"choices":[{"delta":{}}]}\n\n', False),
        ("stream", b": partial ", False),
        ("tool-message-stream", b": heartbeat\n\n", False),
        ("tool-message-stream", b": heartbeat\n\n", True),
    ],
    ids=["comments", "empty-deltas", "partial-line", "tool-plain", "tool-summary"],
)
@pytest.mark.asyncio
async def test_disconnect_closes_provider_socket(
    application, fake_openai, monkeypatch, route, keepalive, tool
):
    from backend.core import streaming
    from backend.services.chatbot import chat_engine, llm_service

    sent, release, closed = Event(), Event(), Event()

    def send_keepalives(handler, _text):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        try:
            while not release.is_set():
                handler.wfile.write(keepalive)
                sent.set()
                readable, _, _ = select.select([handler.connection], [], [], 0.02)
                if readable and not handler.connection.recv(1):
                    closed.set()
                    return
            handler.wfile.write(b"\n\ndata: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError):
            closed.set()

    monkeypatch.setattr(llm_service, "DEFAULT_TIMEOUT", 2)
    monkeypatch.setattr(streaming, "SSE_HEARTBEAT_SECONDS", 0.1)
    monkeypatch.setattr(_StubHandler, "_send_stream", send_keepalives)
    if route == "tool-message-stream":
        async def list_tools():
            return []

        async def call_tool(*args, **kwargs):
            return {"article": 33}, None

        monkeypatch.setattr(chat_engine, "_safe_list_tools", list_tools)
        if tool:
            monkeypatch.setattr(chat_engine, "_safe_call_tool", call_tool)
            fake_openai.push_tool_call("query_regulations", {"query": "article 33"})
        else:
            fake_openai.push_text("Buffered answer")

    body = {"text": "Hello"}
    if route == "tool-message-stream":
        body["stream_tokens"] = True
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(application, log_level="error", ws="none"))
        serving = asyncio.create_task(server.serve(sockets=[listener]))

        async def wait_started():
            while not server.started:
                await asyncio.sleep(0.01)

        try:
            await asyncio.wait_for(wait_started(), 5)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
                async with client.stream("POST", f"/api/v1/chat/{route}", json=body) as response:
                    assert response.status_code == 200
                    if route == "tool-message-stream":
                        assert response.headers["content-type"].startswith("text/event-stream")
                        assert response.headers["cache-control"] == "no-cache"
                        assert response.headers["x-accel-buffering"] == "no"
                        assert response.headers["connection"] == "keep-alive"
                        stage = "summarizing_with_llm" if tool else "composing_response"
                        # Keep the iterator alive until the response context closes the socket.
                        response_lines = response.aiter_lines()
                        async with asyncio.timeout(2):
                            async for line in response_lines:
                                if line == f'data: {{"stage": "{stage}"}}':
                                    break
                            else:
                                pytest.fail(f"Missing SSE stage {stage}")
                            assert await anext(response_lines) == ""
                            assert await anext(response_lines) == ": heartbeat"
                            assert await anext(response_lines) == ""
                    assert await asyncio.to_thread(sent.wait, 2)
                    assert (await client.get("/health")).json() == {"status": "ok"}
                    assert not closed.is_set()
                started = perf_counter()
                assert await asyncio.to_thread(closed.wait, 1), "Provider kept its socket open"
                elapsed_ms = (perf_counter() - started) * 1000
                print(f"{route} upstream socket closed in {elapsed_ms:.1f} ms")
                assert len(fake_openai.requests) == (1 if route == "stream" else 2)
        finally:
            release.set()
            server.should_exit = True
            await asyncio.wait_for(serving, 5)
