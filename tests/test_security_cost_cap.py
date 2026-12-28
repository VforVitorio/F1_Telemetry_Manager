"""Chat token cap configuration and clamp boundaries."""

from __future__ import annotations

from backend.core.config import chat_max_tokens, clamp_max_tokens

# ---------------------------------------------------------------------------
# The cap + clamp helpers
# ---------------------------------------------------------------------------

def test_chat_max_tokens_default_and_override(monkeypatch):
    monkeypatch.delenv("F1_CHAT_MAX_TOKENS", raising=False)
    assert chat_max_tokens() == 2048
    monkeypatch.setenv("F1_CHAT_MAX_TOKENS", "256")
    assert chat_max_tokens() == 256
    monkeypatch.setenv("F1_CHAT_MAX_TOKENS", "not-a-number")
    assert chat_max_tokens() == 2048  # garbage falls back to the default


def test_clamp_reduces_only_above_the_cap(monkeypatch):
    monkeypatch.setenv("F1_CHAT_MAX_TOKENS", "256")
    assert clamp_max_tokens(1_000_000) == 256
    assert clamp_max_tokens(8192) == 256
    assert clamp_max_tokens(100) == 100  # already under the cap, untouched
