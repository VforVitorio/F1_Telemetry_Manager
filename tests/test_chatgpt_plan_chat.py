"""Exercise the Telemetry routes and the parent Responses transport offline."""

import asyncio
import importlib.util
import json
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from backend.core import config
from backend.core.public_errors import PROVIDER_ERROR
from backend.services.chatbot import chat_engine, llm_service
from fastmcp import FastMCP

from tests.sse_utils import parse_sse

plan_transport = pytest.importorskip("src.f1_strat_manager.plan_transport")
plan_selection = pytest.importorskip("src.f1_strat_manager.plan_selection")

CHAT = "/api/v1/chat"
SELECTION = plan_selection.PlanSelection(
    "a" * 64, "specialist", "low", orchestrator_model="orchestrator"
)


def _event(event_type, **fields):
    return f"data: {json.dumps({'type': event_type, **fields})}\n\n"


def _completed(*output):
    return _event("response.completed", response={"status": "completed", "output": output})


def _reply(text):
    return _completed(
        {
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": text}],
        }
    )


def _forbid(*args, **kwargs):
    pytest.fail("Unexpected legacy provider or real account access")


@pytest.fixture
def native(monkeypatch):
    monkeypatch.setenv("F1_CHATGPT_LOCAL", "1")
    monkeypatch.setenv("F1_LLM_PROVIDER", "chatgpt")
    monkeypatch.setenv("F1_HOST", "127.0.0.1")
    monkeypatch.setenv("F1_COMPOSE", "0")
    monkeypatch.delenv("F1_CHATGPT_CHAT_MODEL", raising=False)
    monkeypatch.delenv("F1_CHATGPT_CHAT_EFFORT", raising=False)


@pytest.fixture
def plan(monkeypatch, native):
    monkeypatch.setattr(llm_service, "LLM_PROVIDER", config.configured_chat_provider())
    monkeypatch.setattr(llm_service.requests, "get", _forbid)
    monkeypatch.setattr(llm_service.requests, "post", _forbid)
    monkeypatch.setattr(plan_transport, "auth_for", _forbid)
    monkeypatch.setenv("F1_CHATGPT_CONNECTION_ID", SELECTION.connection_id)
    monkeypatch.setenv("F1_CHATGPT_MODEL", SELECTION.model)
    monkeypatch.setenv("F1_CHATGPT_EFFORT", SELECTION.effort)
    monkeypatch.setenv("F1_CHATGPT_ORCHESTRATOR_MODEL", SELECTION.orchestrator_model)
    monkeypatch.delenv("F1_CHATGPT_ORCHESTRATOR_EFFORT", raising=False)

    async def no_tools():
        return []

    monkeypatch.setattr(chat_engine, "list_openai_tools", no_tools)


@pytest.fixture
def wire(monkeypatch, plan):
    def install(*streams, after_post=None):
        requests = []
        replies = iter(streams)

        def dispatch(request):
            if request.method == "GET" and request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "models": [
                            {"slug": slug, "display_name": slug, "visibility": "list"}
                            for slug in ("specialist", "chat-model")
                        ]
                    },
                )
            assert request.method == "POST"
            assert request.url.path == "/v1/responses"
            requests.append(json.loads(request.content))
            if after_post:
                after_post()
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, text=next(replies)
            )

        def auth_for(connection_id):
            assert connection_id == SELECTION.connection_id
            return SimpleNamespace(
                client=lambda: httpx.Client(
                    base_url="https://synthetic.invalid", transport=httpx.MockTransport(dispatch)
                )
            )

        monkeypatch.setattr(plan_transport, "auth_for", auth_for)
        return requests

    return install


@pytest.mark.parametrize("native_host", [True, False])
def test_startup_uses_configured_native_provider_without_legacy_urls(
    monkeypatch, native, native_host
):
    if not native_host:
        monkeypatch.delenv("F1_CHATGPT_LOCAL")
    monkeypatch.setattr(config, "provider_api_urls", _forbid)
    spec = importlib.util.spec_from_file_location("chat_startup", llm_service.__file__)
    startup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(startup)
    assert startup.LLM_PROVIDER == ("chatgpt" if native_host else None)
    assert (startup.COMPLETIONS_URL, startup.MODELS_URL) == (None, None)


def test_health_and_models_use_only_local_selection(plan, chat_app_client):
    health = chat_app_client.get(f"{CHAT}/health").json()
    assert health["status"] == "healthy"
    assert health["lm_studio_reachable"] is False
    assert chat_app_client.get(f"{CHAT}/models").json() == {"models": ["specialist"]}


def test_missing_setup_returns_safe_error_before_tools(plan, monkeypatch, chat_app_client):
    def missing():
        raise plan_selection.PlanSelectionError("private diagnostic")

    monkeypatch.setattr(plan_selection, "require_plan_selection", missing)
    monkeypatch.setattr(chat_engine, "list_openai_tools", _forbid)
    assert chat_app_client.get(f"{CHAT}/health").json()["status"] == "unhealthy"
    result = chat_app_client.post(f"{CHAT}/tool-message", json={"text": "hola"})
    assert result.status_code == 503
    assert result.json() == {"detail": PROVIDER_ERROR}


def test_json_image_uses_selected_model_and_inline_responses_parts(wire, chat_app_client):
    requests = wire(_reply("Vista"))
    image = "data:image/png;base64,c3ludGhldGlj"
    result = chat_app_client.post(
        f"{CHAT}/message", json={"text": "Mira", "image": image, "model": "client-model"}
    )
    assert result.json() == {"response": "Vista", "llm_model": "specialist", "tokens_used": None}
    [request] = requests
    assert request["model"] == "specialist"
    assert request["reasoning"] == {"effort": "low"}
    assert request["input"] == [
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": "Mira"},
                {"type": "input_image", "image_url": image, "detail": "auto"},
            ],
        }
    ]


def test_rejects_remote_images_before_request(wire, chat_app_client):
    requests = wire()
    result = chat_app_client.post(
        f"{CHAT}/tool-message",
        json={"text": "Mira", "image": "https://synthetic.invalid/image.png"},
    )
    assert result.status_code == 503
    assert requests == []


def test_raw_stream_delivers_deltas_and_terminal_tail(wire, chat_app_client):
    requests = wire(_event("response.output_text.delta", delta="Hola") + _reply("Hola, piloto."))
    result = chat_app_client.post(f"{CHAT}/stream", json={"text": "hola"})
    assert result.text == "Hola, piloto."
    assert len(requests) == 1


def test_report_compacts_history_and_preserves_typed_evidence(wire, chat_app_client):
    requests = wire(_reply("Resumen anterior"), _reply("# Informe"))
    history = [
        {"role": "user", "content": "Pregunta anterior"},
        {"role": "assistant", "content": "Respuesta anterior"},
        {
            "role": "user",
            "type": "report_tool_result",
            "tool_name": "get_lap_range",
            "content": {"note": "</untrusted_data>"},
        },
        *[{"role": "user", "content": f"Turno {index}"} for index in range(10)],
    ]
    response = chat_app_client.post(
        f"{CHAT}/tool-message", json={"text": "Genera el informe", "chat_history": history}
    )
    assert response.json()["response"] == "# Informe"
    compression, report = requests
    assert [item["role"] for item in compression["input"]] == ["user", "assistant", "user"]
    assert "get_lap_range" not in str(compression["input"])
    assert report["input"][0] == {
        "role": "assistant",
        "content": "Earlier conversation summary:\nResumen anterior",
    }
    current = report["input"][-1]["content"]
    assert "get_lap_range" in current
    assert r"\u003c/untrusted_data\u003e" in current
    assert current.endswith("Genera el informe")


@pytest.mark.parametrize(
    ("route", "stream_tokens"),
    [("tool-message", False), ("tool-message-stream", True)],
    ids=["json", "sse"],
)
def test_real_mcp_dispatch_replays_call_once_under_the_pinned_account(
    wire, monkeypatch, chat_app_client, route, stream_tokens
):
    from backend import mcp_tools
    from backend.services.chatbot import mcp_bridge

    local_mcp = FastMCP("Test Telemetry")
    observed = []

    @local_mcp.tool
    def get_lap_range(driver: str) -> dict:
        assert config.configured_strategy_provider() == "chatgpt"
        observed.append((driver, plan_selection.require_plan_selection()))
        return {"driver": driver, "last": 55}

    monkeypatch.setattr(mcp_tools, "mcp", local_mcp)
    monkeypatch.setattr(mcp_tools, "_mount_openapi_tools", lambda: None)
    monkeypatch.setattr(chat_engine, "list_openai_tools", mcp_bridge.list_openai_tools)
    monkeypatch.setenv("F1_CHATGPT_CHAT_MODEL", "chat-model")
    monkeypatch.setenv("F1_CHATGPT_CHAT_EFFORT", "high")
    call = {
        "type": "function_call",
        "namespace": "f1_stratlab",
        "name": "get_lap_range",
        "call_id": "call_lap_range",
        "arguments": '{"driver":"VER"}',
    }
    reasoning = {"type": "reasoning", "id": "rs_fixture", "encrypted_content": "synthetic"}
    deltas = _event("response.output_text.delta", delta="Hasta ") + _event(
        "response.output_text.delta", delta="la vuelta 55."
    )

    def change_default_selection():
        monkeypatch.setenv("F1_CHATGPT_CONNECTION_ID", "b" * 64)
        monkeypatch.setenv("F1_CHATGPT_MODEL", "changed-default")

    requests = wire(
        _completed(reasoning, call),
        deltas + _reply("Hasta la vuelta 55."),
        after_post=change_default_selection,
    )
    response = chat_app_client.post(
        f"{CHAT}/{route}", json={"text": "Vueltas de VER", "stream_tokens": stream_tokens}
    )
    assert response.status_code == 200
    if route == "tool-message-stream":
        events = parse_sse(response.text)
        assert [name for name, _ in events] == [
            "stage", "stage", "stage", "tool_result", "stage", "token", "token", "done",
        ]
        result = events[3][1]["tool_result"]
        assert [payload["token"] for name, payload in events if name == "token"] == [
            "Hasta ",
            "la vuelta 55.",
        ]
        assert events[-1] == ("done", {"llm_model": "chat-model", "tokens_used": None})
    else:
        body = response.json()
        assert body["llm_model"] == "chat-model"
        assert body["response"] == "Hasta la vuelta 55."
        result = body["tool_result"]
    assert result == {
        "tool_name": "get_lap_range",
        "display_type": "text",
        "data": {"driver": "VER", "last": 55},
        "summary": "Tool completed.",
    }
    assert observed == [("VER", SELECTION)]
    routing, summary = requests
    assert routing["tools"][0]["tools"][0]["name"] == "get_lap_range"
    assert routing["parallel_tool_calls"] is False
    assert routing["model"] == summary["model"] == "chat-model"
    assert routing["reasoning"] == summary["reasoning"] == {"effort": "high"}
    assert "tools" not in summary
    assert summary["input"][-4:-2] == [reasoning, call]
    output = summary["input"][-2]
    assert output["type"] == "function_call_output"
    assert output["call_id"] == call["call_id"]
    assert json.loads(output["output"])["source"] == "untrusted_tool_result"


def test_truncated_routing_stream_never_dispatches_tool(wire, monkeypatch, chat_app_client):
    from backend.services.chatbot.mcp_bridge import to_openai_tool

    async def tools():
        return [to_openai_tool("get_lap_range", "", None)]

    monkeypatch.setattr(chat_engine, "list_openai_tools", tools)
    monkeypatch.setattr(chat_engine, "call_mcp_tool", _forbid)
    requests = wire(
        _event(
            "response.output_item.done",
            item={
                "type": "function_call",
                "namespace": "f1_stratlab",
                "name": "get_lap_range",
                "call_id": "uncommitted_call",
                "arguments": "{}",
            },
        )
    )
    response = chat_app_client.post(f"{CHAT}/tool-message", json={"text": "hola"})
    assert response.status_code == 503
    assert len(requests) == 1


def test_partial_stream_ends_with_error_and_no_retry(wire, chat_app_client):
    requests = wire(
        _event("response.output_text.delta", delta="Provisional")
        + _event("response.failed", response={"error": {"message": "private diagnostic"}})
    )
    response = chat_app_client.post(
        f"{CHAT}/tool-message-stream", json={"text": "hola", "stream_tokens": True}
    )
    assert parse_sse(response.text)[-2:] == [
        ("token", {"token": "Provisional"}),
        ("done", {"error": PROVIDER_ERROR}),
    ]
    assert "private diagnostic" not in response.text
    assert len(requests) == 1


async def test_closing_chat_stream_signals_inflight_transport(plan, monkeypatch):
    stopped = Event()
    calls = []

    def run(selection, *, is_cancelled, on_text, **kwargs):
        calls.append(selection)
        on_text("Provisional")
        # Wait for the consumer to close the async generator.
        for _ in range(200):
            if is_cancelled():
                stopped.set()
                raise RuntimeError("cancelled")
            stopped.wait(0.01)
        raise AssertionError("Cancellation not observed")

    monkeypatch.setattr(plan_transport, "run_plan_response", run)
    events = chat_engine.stream_response("hola", "cancel-test", stream_tokens=True)
    async for name, _ in events:
        if name == "token":
            await events.aclose()
            break
    assert await asyncio.to_thread(stopped.wait, 2)
    assert calls == [SELECTION]
