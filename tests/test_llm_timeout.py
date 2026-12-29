"""Verify import-time timeouts and both provider request paths in cold children."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import call, patch

import pytest

from tests.fake_openai import build_completion

INVALID_TIMEOUTS = ("NaN", "Infinity", "-Infinity", "0", "-1", "86401", "1e30", "bad")
TIMEOUT_ERROR = "F1_LLM_TIMEOUT must be greater than 0 and at most 86400 seconds"


class _ProviderResponse:
    """Return one completion or a two-delta SSE response."""

    status_code = 200

    def json(self):
        return build_completion("ok")

    def iter_lines(self):
        return [
            b'data: {"choices":[{"delta":{"content":"ok"}}]}',
            b'data: {"choices":[{"delta":{"content":"!"}}]}',
            b"data: [DONE]",
            b'data: {"choices":[{"delta":{"content":"after done"}}]}',
        ]

    def close(self):
        pass


def _assert_requests(service, provider: str, timeout: float, case: str):
    label = f"{provider}/{case}"
    assert service.LLM_PROVIDER == provider, label
    assert service.DEFAULT_TIMEOUT == timeout, label
    messages = [{"role": "user", "content": "probe"}]
    with patch.object(service.requests, "post", return_value=_ProviderResponse()) as post:
        response = service.send_message(messages, model="gpt-probe")
        chunks = list(service.stream_message(messages, model="gpt-probe"))

    assert response == build_completion("ok"), label
    assert chunks == ["ok", "!"], label
    token_key = "max_completion_tokens" if provider == "openai" else "max_tokens"
    payload = {"messages": messages, "model": "gpt-probe", "temperature": 0.7, token_key: 1000}
    headers = {"Content-Type": "application/json"}
    assert post.call_args_list == [
        call(
            service.COMPLETIONS_URL,
            headers=headers,
            json={**payload, "stream": False},
            timeout=timeout,
        ),
        call(
            service.COMPLETIONS_URL,
            headers=headers,
            json={**payload, "stream": True},
            stream=True,
            timeout=timeout,
        ),
    ], label


def _load_with_timeout(spec, value: str):
    with patch.dict(os.environ, {"F1_LLM_TIMEOUT": value}):
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def _probe_provider(provider: str, default: float, override: str):
    from backend.services.chatbot import llm_service

    _assert_requests(llm_service, provider, default, "default")
    spec = llm_service.__spec__
    assert spec is not None and spec.loader is not None, provider
    canonical_error = llm_service.LLMServiceError

    overridden = _load_with_timeout(spec, override)
    _assert_requests(overridden, provider, float(override), f"override={override}")
    assert _load_with_timeout(spec, "86400").DEFAULT_TIMEOUT == 86400.0, f"{provider}/86400"
    for value in INVALID_TIMEOUTS:
        try:
            _load_with_timeout(spec, value)
        except ValueError as exc:
            assert str(exc) == TIMEOUT_ERROR, f"{provider}/{value!r}: {exc}"
        else:
            raise AssertionError(f"{provider} accepted invalid timeout {value!r}")

    assert sys.modules[llm_service.__name__] is llm_service, provider
    assert llm_service.LLMServiceError is canonical_error, provider
    assert llm_service.DEFAULT_TIMEOUT == default, provider
    assert "F1_LLM_TIMEOUT" not in os.environ, provider


@pytest.mark.parametrize(
    ("provider", "default", "override"),
    [("lmstudio", 120, "42"), ("openai", 60, "37")],
    ids=["lmstudio", "openai"],
)
def test_provider_timeouts_in_cold_process(provider, default, override):
    env = {
        **os.environ,
        "F1_LLM_PROVIDER": provider,
        "PYTHON_DOTENV_DISABLED": "1",
        "OPENAI_API_KEY": "",
    }
    env.pop("F1_LLM_TIMEOUT", None)
    command = [sys.executable, "-B", "-X", "utf8", "-m", "tests.test_llm_timeout"]
    result = subprocess.run(
        [*command, provider, str(default), override],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, (
        f"{provider} timeout probe failed:\n{result.stdout}{result.stderr}"
    )


if __name__ == "__main__":
    _probe_provider(sys.argv[1], float(sys.argv[2]), sys.argv[3])
