"""Provider, request and replay compatibility for streamed simulations."""

from __future__ import annotations

import json
import os
import sys
from inspect import signature
from types import SimpleNamespace

import pandas as pd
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


@pytest.mark.parametrize(
    ("provider", "profile", "missing_module", "detail"),
    [
        ("chatgpt", "rich", "src.f1_strat_manager.plan_model", "ChatGPT"),
        ("chatgpt", "fast", "src.f1_strat_manager.plan_model", "ChatGPT"),
        ("lmstudio", "fast", "src.strategy.inference.fast", "fast inference"),
    ],
)
def test_missing_inference_support_fails_before_stream(
    monkeypatch, provider, profile, missing_module, detail
):
    pytest.importorskip("src.simulation.replay_engine")
    from backend.api.v1.endpoints.strategy import router
    from backend.services.simulation import simulator
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    def unexpected_replay(*args, **kwargs):
        raise AssertionError("Provider compatibility must be checked before preparing the replay")

    monkeypatch.setenv("F1_LLM_PROVIDER", provider)
    monkeypatch.setenv("F1_CHATGPT_LOCAL", "1")
    monkeypatch.setenv("F1_COMPOSE", "0")
    monkeypatch.setenv("F1_HOST", "127.0.0.1")
    monkeypatch.setenv("F1_RATE_LIMIT_OFF", "1")
    monkeypatch.setitem(sys.modules, missing_module, None)
    monkeypatch.setattr(simulator, "_prepare_replay", unexpected_replay)

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/strategy/simulate",
            json={"gp": "Melbourne", "driver": "NOR", "team": "McLaren", "profile": profile},
        )

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/json"
    assert detail in response.json()["detail"]


@pytest.mark.parametrize("profile", ["rich", "fast"])
def test_optional_driver2_preserves_simulation_stream(tmp_path, monkeypatch, profile):
    """Run the route and service with one synthetic replay lap."""
    pytest.importorskip("src.simulation.replay_engine")
    from backend.api.v1.endpoints.strategy import router
    from backend.services.simulation import simulator
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("F1_RATE_LIMIT_OFF", "1")
    monkeypatch.setenv("F1_LLM_PROVIDER", "chatgpt")
    monkeypatch.setitem(sys.modules, "src.f1_strat_manager.plan_model", None)
    monkeypatch.setitem(sys.modules, "src.strategy.inference.fast", None)
    race_dir = tmp_path / "raw" / "2025" / "Melbourne"
    race_dir.mkdir(parents=True)
    (race_dir / "laps.parquet").touch()
    lap = {
        "lap_number": 1,
        "driver": {"position": 2, "tyre_life": 1, "lap_time_s": 91.0},
        "rivals": [{"driver": "PIA", "position": 1, "interval_to_driver_s": -1.0}],
    }
    laps_df = pd.DataFrame({"GP_Name": ["Melbourne"], "Driver": ["NOR"]})
    rsm = SimpleNamespace(_driver=laps_df)
    replay = SimpleNamespace(total_laps=1, replay=lambda: iter([lap]), rsm=rsm)
    state = SimpleNamespace(lap=1, position=2, tyre_life=1, compound="MEDIUM", gap_ahead_s=1.0)

    def legacy_replay(race_dir, driver_code, team, interval_seconds=0.0):
        return replay

    monkeypatch.setattr(simulator, "RaceReplayEngine", legacy_replay)
    monkeypatch.setattr(simulator, "_load_laps_df", lambda year: laps_df)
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
                json={
                    "gp": "Melbourne", "driver": "NOR", "team": "McLaren",
                    "no_llm": True, "profile": profile,
                }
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
            assert events[0]["data"]["provider"] is None
            assert events[1]["data"]["action"] == "STAY_OUT"
            events[0]["data"].pop("timestamp")
            events[-1]["data"]["timing"].pop("wallclock_s")
            events[-1]["data"].pop("time_compression")
            streams.append(events)

    omitted, explicit_null, supplied = streams
    assert omitted == explicit_null == supplied


@pytest.mark.parametrize(("metadata", "schedule"), [(None, 58), (60, 60)])
def test_simulation_uses_the_same_lap_10_model_inputs_with_truncated_timing(
    tmp_path, monkeypatch, metadata, schedule
):
    replay_module = pytest.importorskip("src.simulation.replay_engine")
    from backend.services.simulation import simulator

    if "scheduled_laps" not in signature(replay_module.RaceReplayEngine).parameters:
        pytest.skip("The parent replay engine predates scheduled lap inputs")

    race_dir = tmp_path / "raw" / "2025" / "Melbourne"
    race_dir.mkdir(parents=True)
    if metadata is not None:
        (race_dir / "metadata.json").write_text(
            json.dumps({"scheduled_laps": metadata}), encoding="utf-8"
        )
    monkeypatch.setattr(simulator, "_resolve_race_dir", lambda year, gp: race_dir)
    monkeypatch.setattr(simulator, "_build_rcm_feed", lambda *args: (None, None))

    full_laps = pd.DataFrame(
        [
            {
                "GP_Name": "Melbourne",
                "Driver": "NOR",
                "DriverNumber": "4",
                "LapNumber": lap,
                "LapTime_s": 90.0,
                "LapTime": pd.Timedelta(seconds=90),
                "Time": pd.Timedelta(seconds=90 * lap),
                "TrackStatus": "1",
                "Position": 1,
                "Compound": "MEDIUM",
                "TyreLife": lap,
                "Stint": 1,
                "PitInTime": pd.NaT,
                "Team": "McLaren",
            }
            for lap in range(1, schedule + 1)
        ]
    )
    monkeypatch.setattr(simulator, "_load_laps_df", lambda year: full_laps)
    lap_10_inputs = []

    def capture_model_inputs(race_state, lap_state, laps_df):
        if lap_state["lap_number"] == 10:
            lap_10_inputs.append(
                (race_state.total_laps, lap_state["driver"]["fuel_load"])
            )
        return {"action": "STAY_OUT"}

    monkeypatch.setattr(simulator, "_run_no_llm_path", capture_model_inputs)
    config = simulator.SimConfig(2025, "Melbourne", "NOR", "McLaren", no_llm=True)

    for recorded_end in (12, schedule):
        full_laps.iloc[:recorded_end].to_parquet(race_dir / "laps.parquet")
        events = list(simulator.simulate_race(config))

        assert events[0]["data"]["total_laps"] == recorded_end
        assert events[0]["data"]["lap_end"] == recorded_end
        emitted_laps = [event["data"]["lap_number"] for event in events if event["type"] == "lap"]
        assert emitted_laps == list(range(1, recorded_end + 1))
        assert events[-1]["type"] == "summary"

    expected_inputs = (schedule, round(1 - 10 / schedule, 4))
    assert lap_10_inputs == [expected_inputs, expected_inputs]
