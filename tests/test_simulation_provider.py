"""Provider selection for simulations stays fixed to the backend process."""

from __future__ import annotations

import os

import pytest
from backend.core.config import ProviderConfigurationError, resolve_simulation_provider


@pytest.mark.parametrize(
    ("configured", "requested", "expected"),
    [
        ("openai", None, "openai"),
        ("openai", "openai", "openai"),
        ("lmstudio", "lmstudio", "lmstudio"),
    ],
)
def test_provider_uses_the_process_configuration(monkeypatch, configured, requested, expected):
    monkeypatch.setenv("F1_LLM_PROVIDER", configured)

    assert resolve_simulation_provider(requested) == expected


def test_provider_rejects_mismatch_without_changing_environment(monkeypatch):
    monkeypatch.setenv("F1_LLM_PROVIDER", "lmstudio")

    with pytest.raises(ValueError, match="conflicts with backend process provider"):
        resolve_simulation_provider("openai")

    assert os.environ["F1_LLM_PROVIDER"] == "lmstudio"


@pytest.mark.parametrize("configured", [None, "", "  ", "unexpected"])
def test_llm_simulation_requires_valid_process_configuration(monkeypatch, configured):
    if configured is None:
        monkeypatch.delenv("F1_LLM_PROVIDER", raising=False)
    else:
        monkeypatch.setenv("F1_LLM_PROVIDER", configured)
    monkeypatch.setenv("LLM_PROVIDER", "openai")

    with pytest.raises(ProviderConfigurationError, match="F1_LLM_PROVIDER=.*no_llm=true"):
        resolve_simulation_provider("openai")
    assert os.getenv("F1_LLM_PROVIDER") == configured


def test_no_llm_ignores_both_configuration_and_requested_provider(monkeypatch):
    monkeypatch.setenv("F1_LLM_PROVIDER", "invalid")

    assert resolve_simulation_provider("invalid", no_llm=True) is None
    assert os.environ["F1_LLM_PROVIDER"] == "invalid"
