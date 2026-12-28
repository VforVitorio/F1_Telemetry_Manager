"""Allowlisting at tool discovery and chat dispatch."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.models.tool_schemas import (
    CHAT_ALLOWED_TOOLS,
    TOOL_RISK_MAP,
    ToolRisk,
    is_tool_allowed,
)
from backend.services.chatbot import chat_engine, mcp_bridge

# The real dispatched MCP names (must match the system-prompt cheat sheet).
_REAL_TOOL_NAMES = {
    "predict_pace",
    "predict_tire",
    "predict_situation",
    "predict_pit",
    "analyze_radio",
    "list_available_gps",
    "list_available_drivers",
    "get_lap_range",
    "query_regulations",
    "recommend_strategy",
    "compare_drivers",
    "get_lap_times",
    "get_telemetry",
    "get_race_data",
}


# ---------------------------------------------------------------------------
# The allowlist itself
# ---------------------------------------------------------------------------


def test_all_real_tools_are_allowed():
    for name in _REAL_TOOL_NAMES:
        assert is_tool_allowed(name), name


def test_allowlist_is_exactly_the_read_tools():
    assert CHAT_ALLOWED_TOOLS == frozenset(_REAL_TOOL_NAMES)
    assert not any(risk is ToolRisk.MUTATING for risk in TOOL_RISK_MAP.values())


def test_drift_and_hallucinated_names_are_denied():
    # The ToolName enum's "list_gps" drifts from the real "list_available_gps";
    # keying by real names is what makes the drift name correctly denied.
    for name in ("list_gps", "list_drivers", "delete_everything", "export_report", ""):
        assert not is_tool_allowed(name), name


# ---------------------------------------------------------------------------
# Chokepoint 1 — mcp_bridge filter (model never sees a non-allowed tool)
# ---------------------------------------------------------------------------


async def test_list_openai_tools_filters_disallowed(monkeypatch):
    fake_tools = [
        SimpleNamespace(name="predict_pace", description="d", inputSchema={"type": "object"}),
        SimpleNamespace(name="delete_everything", description="d", inputSchema={"type": "object"}),
    ]

    async def fake_fetch():
        return fake_tools

    monkeypatch.setattr(mcp_bridge, "_fetch_tools", fake_fetch)
    tools = await mcp_bridge.list_openai_tools()
    names = {t["function"]["name"] for t in tools}
    assert "predict_pace" in names
    assert "delete_everything" not in names


# ---------------------------------------------------------------------------
# Chokepoint 2 — chat_engine dispatch guard (hallucination never dispatched)
# ---------------------------------------------------------------------------


def test_dispatch_guard_refuses_disallowed_tool(fake_openai, chat_app_client, monkeypatch):
    async def tools():
        return [mcp_bridge.to_openai_tool("predict_pace", "Pace", None)]

    dispatch = AsyncMock(return_value={"unexpected": True})
    monkeypatch.setitem(TOOL_RISK_MAP, "delete_everything", ToolRisk.MUTATING)
    monkeypatch.setattr(chat_engine, "list_openai_tools", tools)
    monkeypatch.setattr(chat_engine, "call_mcp_tool", dispatch)
    fake_openai.push_tool_call("delete_everything")

    response = chat_app_client.post("/api/v1/chat/tool-message-stream", json={"text": "pace?"})

    assert response.status_code == 200
    assert "event: tool_result" not in response.text
    assert "event: done" in response.text
    dispatch.assert_not_called()
    assert fake_openai.traffic == [("POST", "/v1/chat/completions")]
