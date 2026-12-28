"""Provider selection and request compatibility for streamed simulations."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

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


def test_optional_driver2_preserves_simulation_stream(tmp_path, monkeypatch):
    """Run the route and service with one synthetic replay lap."""
    pytest.importorskip("src.simulation.replay_engine")
    from backend.api.v1.endpoints.strategy import router
    from backend.services.simulation import simulator
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("F1_RATE_LIMIT_OFF", "1")
    (tmp_path / "raw" / "2025" / "Melbourne").mkdir(parents=True)
    lap = {
        "lap_number": 1,
        "driver": {"position": 2, "tyre_life": 1, "lap_time_s": 91.0},
        "rivals": [{"driver": "PIA", "position": 1, "interval_to_driver_s": -1.0}],
    }
    replay = SimpleNamespace(total_laps=1, replay=lambda: iter([lap]))
    state = SimpleNamespace(lap=1, position=2, tyre_life=1, compound="MEDIUM", gap_ahead_s=1.0)
    monkeypatch.setattr(simulator, "RaceReplayEngine", lambda *args, **kwargs: replay)
    monkeypatch.setattr(simulator, "_load_laps_df", lambda year: None)
    monkeypatch.setattr(simulator, "_build_rcm_feed", lambda *args: (None, None))
    monkeypatch.setattr(simulator, "_local_build_race_state", lambda *args, **kwargs: state)
    monkeypatch.setattr(simulator, "_run_no_llm_path", lambda *args: {"action": "STAY_OUT"})

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    schema = app.openapi()["components"]["schemas"]["SimulateRequest"]
    rival = schema["properties"]["driver2"]
    assert "driver2" not in schema.get("required", [])
    assert {variant["type"] for variant in rival["anyOf"]} == {"string", "null"}
    streams = []
    with TestClient(app) as client:
        for driver2 in ({}, {"driver2": None}, {"driver2": "PIA"}):
            response = client.post(
                "/api/v1/strategy/simulate",
                json={"gp": "Melbourne", "driver": "NOR", "team": "McLaren", "no_llm": True}
                | driver2,
            )
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            events = [
                json.loads(line[6:])
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]
            assert [event["type"] for event in events] == ["start", "lap", "summary"]
            assert "driver2" not in events[0]["data"]
            assert events[1]["data"]["action"] == "STAY_OUT"
            events[0]["data"].pop("timestamp")
            events[-1]["data"]["timing"].pop("wallclock_s")
            events[-1]["data"].pop("time_compression")
            streams.append(events)

    omitted, explicit_null, supplied = streams
    assert omitted == explicit_null == supplied
