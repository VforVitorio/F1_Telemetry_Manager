"""Unit tests for the MCP bridge pure helpers.

The bridge has two concerns: format MCP tool definitions for the OpenAI
``tools=`` parameter, and parse the ``arguments`` field that comes back
from the model's tool_call.  Both are covered here without spinning up
a FastMCP server, since the live ``list_openai_tools`` / ``call_mcp_tool``
paths are exercised end-to-end by manual smoke tests against the running
backend.
"""

from __future__ import annotations

import pytest
from backend.services.chatbot.mcp_bridge import (
    coerce_tool_arguments,
    to_openai_tool,
)


class TestToOpenaiTool:
    """Wrap an MCP Tool's metadata in the ``{"type": "function", ...}`` shape."""

    def test_full_tool(self):
        schema = {
            "type": "object",
            "properties": {"gp": {"type": "string"}, "lap": {"type": "integer"}},
            "required": ["gp", "lap"],
        }
        tool = to_openai_tool("predict_pace", "Predict next-lap delta", schema)
        assert tool["type"] == "function"
        assert tool["function"]["name"] == "predict_pace"
        assert tool["function"]["description"] == "Predict next-lap delta"
        assert tool["function"]["parameters"] == schema

    def test_missing_description_becomes_empty_string(self):
        # OpenAI accepts an empty description; we should not pass ``None``.
        tool = to_openai_tool("list_gps", None, None)
        assert tool["function"]["description"] == ""

    @pytest.mark.parametrize("schema", [None, "not a dict"], ids=["missing", "malformed"])
    def test_invalid_schema_yields_empty_object(self, schema):
        tool = to_openai_tool("ping", "Health check", schema)
        assert tool["function"]["parameters"] == {"type": "object", "properties": {}}


class TestCoerceToolArguments:
    """OpenAI returns arguments as a JSON-encoded string; some providers send a dict."""

    def test_dict_passes_through(self):
        assert coerce_tool_arguments({"gp": "Monza"}) == {"gp": "Monza"}

    def test_json_string_is_parsed(self):
        assert coerce_tool_arguments('{"gp": "Monza", "lap": 30}') == {"gp": "Monza", "lap": 30}

    def test_empty_string_yields_empty_dict(self):
        assert coerce_tool_arguments("") == {}

    def test_none_yields_empty_dict(self):
        assert coerce_tool_arguments(None) == {}

    def test_malformed_json_yields_empty_dict_without_logging_arguments(self, caplog):
        arguments = '"private-argument-canary": not json'
        assert coerce_tool_arguments(arguments) == {}
        assert "private-argument-canary" not in caplog.text

    def test_json_array_is_rejected(self):
        # Tool kwargs must be a dict; arrays come back as empty kwargs.
        assert coerce_tool_arguments("[1, 2, 3]") == {}
