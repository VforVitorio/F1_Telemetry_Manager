"""Verify that strategy snapshots use the scheduled distance for fuel."""

from types import SimpleNamespace

import pandas as pd
import pytest

pytest.importorskip(
    "src.f1_strat_manager",
    reason="fuel strategy tests require the parent F1 StratLab source tree",
    exc_type=ModuleNotFoundError,
)

from backend.api.v1.endpoints import strategy  # noqa: E402
from backend.services import strategy_data  # noqa: E402
from backend.services.telemetry import historical_metadata  # noqa: E402
from backend.core import gp_paths  # noqa: E402


@pytest.mark.parametrize(
    "year, gp, scheduled",
    [(2022, "Suzuka", 53), (2023, "Monza", 53), (2025, "Melbourne", 58)],
)
def test_shortened_races_keep_their_published_distance(year, gp, scheduled):
    assert historical_metadata.scheduled_race_laps(year, gp) == scheduled


@pytest.fixture
def race(monkeypatch, tmp_path):
    race_dir = tmp_path / "raw" / "2025" / "Lusail"
    race_dir.mkdir(parents=True)
    # Keep the pace agent's import-time model paths on the real data root.
    monkeypatch.setattr(gp_paths, "get_data_root", lambda: tmp_path)
    monkeypatch.setattr(strategy, "_read_weather", lambda _: None)
    monkeypatch.setattr(strategy_data, "_read_weather", lambda _: None)
    return race_dir / "metadata.json"


def _race_laps(finish):
    laps = pd.DataFrame(
        {
            "GP_Name": "Lusail",
            "Driver": "NOR",
            "LapNumber": [9, 10, finish],
            "LapTime_s": 90.0,
            "Prev_LapTime": 90.0,
            "Time_s": [810.0, 900.0, finish * 90.0],
            "Position": 1,
            "Stint": 1,
            "Compound": "MEDIUM",
            "TyreLife": [4, 5, finish - 5],
        }
    )
    laps["FuelLoad"] = (1 - laps["LapNumber"] / finish).round(4)
    return laps


@pytest.mark.parametrize("raw_fallback", [False, True])
@pytest.mark.parametrize("metadata", [None, '{"scheduled_laps": 57}'])
def test_lap_state_fuel_ignores_earlier_realized_finish(monkeypatch, race, raw_fallback, metadata):
    if metadata is not None:
        race.write_text(metadata, encoding="utf-8")
    states = []
    for finish in (57, 45):
        laps = _race_laps(finish)
        featured = laps.loc[laps["LapNumber"].ne(10)] if raw_fallback else laps
        monkeypatch.setattr(strategy_data, "get_laps_df", lambda _: featured)
        monkeypatch.setattr(strategy_data, "_get_race_laps_df", lambda *_: laps)
        states.append(strategy.get_lap_state("Lusail", "NOR", 10, 2025))

    assert laps.loc[laps["LapNumber"].eq(10), "FuelLoad"].item() == 0.7778
    assert states[0] == states[1]
    assert states[1]["driver"]["fuel_load"] == 0.8246
    assert states[1]["session_meta"]["total_laps"] == 57


@pytest.mark.parametrize(
    "metadata, calendar_available, expected",
    [
        ('{"scheduled_laps": 60}', True, (60, 0.8333)),
        (None, True, (57, 0.8246)),
        ('{"scheduled_laps": true}', True, (57, 0.8246)),
        (None, False, (10, 0.37)),
    ],
)
def test_individual_and_pace_range_fuel_share_schedule_and_legacy_rules(
    monkeypatch, race, metadata, calendar_available, expected
):
    from src.agents import pace_agent

    if metadata is not None:
        race.write_text(metadata, encoding="utf-8")
    if not calendar_available:
        monkeypatch.setattr(historical_metadata, "_METADATA", {})
    range_states = []

    def record(state):
        range_states.append(state)
        return SimpleNamespace(lap_time_pred=90.0, ci_p10=89.0, ci_p90=91.0)

    monkeypatch.setattr(pace_agent, "run_pace_agent_from_state", record)
    request = strategy.PaceRangeRequest(gp="Qatar", driver="NOR", lap_start=10, lap_end=10)
    individual_states = []
    for finish in (45, 57):
        laps = _race_laps(finish)
        if not calendar_available:
            laps.loc[laps["LapNumber"].eq(10), "FuelLoad"] = 0.37
        monkeypatch.setattr(strategy, "get_laps_df", lambda _: laps)
        monkeypatch.setattr(strategy_data, "get_laps_df", lambda _: laps)
        individual_states.append(strategy.get_lap_state("Lusail", "NOR", 10, 2025))
        result = strategy.predict_pace_range(request)
        assert result["predictions"][0]["pred"] == 90.0

    assert individual_states[0] == individual_states[1]
    assert range_states[0] == range_states[1]
    for state in (*individual_states, *range_states):
        assert (state["session_meta"]["total_laps"], state["driver"]["fuel_load"]) == expected
