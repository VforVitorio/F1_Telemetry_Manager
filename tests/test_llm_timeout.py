"""Provider request timeouts must stay within the platform's supported range.

A ``None`` timeout on the LM Studio path let a hung local model freeze the
backend forever (``requests`` treats ``timeout=None`` as "wait indefinitely").
These tests pin that ``DEFAULT_TIMEOUT`` stays a real positive number for every
provider, and that the ``F1_LLM_TIMEOUT`` env override reaches both completion paths.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys

import pytest


def _provider_timeout_process(
    monkeypatch, provider: str, override: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Inspect import-time configuration without replacing other tests' exception types."""
    monkeypatch.setenv("F1_LLM_PROVIDER", provider)
    if override is None:
        monkeypatch.delenv("F1_LLM_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("F1_LLM_TIMEOUT", override)
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "from backend.services.chatbot.llm_service import DEFAULT_TIMEOUT; print(DEFAULT_TIMEOUT)",
        ],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(("provider", "expected"), [("lmstudio", 120), ("openai", 60)])
def test_provider_default_timeout_is_finite_and_expected(monkeypatch, provider, expected):
    result = _provider_timeout_process(monkeypatch, provider)
    assert result.returncode == 0, result.stderr
    timeout = float(result.stdout.strip())
    assert math.isfinite(timeout) and timeout == expected


@pytest.mark.parametrize(("provider", "override"), [("lmstudio", "42"), ("openai", "37")])
def test_timeout_override_reaches_normal_and_streaming_requests(monkeypatch, provider, override):
    monkeypatch.setenv("F1_LLM_PROVIDER", provider)
    monkeypatch.setenv("F1_LLM_TIMEOUT", override)
    source = """
import json
from unittest.mock import patch
from backend.services.chatbot import llm_service

calls = []
class Response:
    status_code = 200
    def json(self):
        return {"ok": True}
    def iter_lines(self):
        return [b'data: {"choices":[{"delta":{"content":"ok"}}]}', b'data: [DONE]']

def post(*args, **kwargs):
    calls.append(kwargs)
    return Response()

with patch.object(llm_service.requests, "post", side_effect=post):
    llm_service.send_message([{"role": "user", "content": "probe"}])
    chunks = list(llm_service.stream_message([{"role": "user", "content": "probe"}]))

print(json.dumps({
    "count": len(calls),
    "completion_modes": [call["json"]["stream"] for call in calls],
    "transport_stream": [call.get("stream", False) for call in calls],
    "timeouts": [call["timeout"] for call in calls],
    "chunks": chunks,
}))
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", source],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "count": 2,
        "completion_modes": [False, True],
        "transport_stream": [False, True],
        "timeouts": [float(override), float(override)],
        "chunks": ["ok"],
    }


@pytest.mark.parametrize("provider", ["lmstudio", "openai"])
def test_timeout_accepts_the_maximum_supported_value(monkeypatch, provider):
    result = _provider_timeout_process(monkeypatch, provider, "86400")
    assert result.returncode == 0, result.stderr
    assert float(result.stdout.strip()) == 86400.0


@pytest.mark.parametrize("provider", ["lmstudio", "openai"])
@pytest.mark.parametrize("override", ["NaN", "Infinity", "-Infinity", "0", "-1", "86401", "1e30"])
def test_timeout_rejects_non_finite_or_out_of_range_overrides(monkeypatch, provider, override):
    result = _provider_timeout_process(monkeypatch, provider, override)
    assert result.returncode != 0
    assert "F1_LLM_TIMEOUT must be greater than 0 and at most 86400 seconds" in result.stderr
