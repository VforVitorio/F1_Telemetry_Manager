"""Every agent entry point on the web side is handed ONE race, not the whole season.

The agents' lookups (`_get_lap_row`, `_get_position_map`, `_get_undercut_candidates`,
`_get_driver_stint`, the SC and overtake feature builders) filter by Driver and LapNumber
and never by GP. Handed the season, they resolve to whichever race sorts first in the file.

Measured on the augmented 2025 frame: `(VER, lap 20)` matches **21 rows across 21 Grands
Prix**, and `iloc[0]` picks Austin every time. A Model Lab run for Qatar computed its gap,
its DRS window and every N12/N14 feature from Austin's telemetry, then rendered the answer
as Qatar's.

The #429/#480 lesson had reached `run_lap`, `/recommend` and the tyre-eval route — each with
its own explanatory comment in this repository — and none of the four per-agent POST routes
or the five MCP tools the chat calls.
"""

from __future__ import annotations

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip(
    "src.f1_strat_manager.laps_augment", reason="needs the parent F1-StratLab checkout"
)
pytest.importorskip(
    "src.strategy.inference.scoping", reason="needs the parent F1-StratLab checkout"
)

from backend.utils.laps_cache import scope_to_race  # noqa: E402


@pytest.fixture
def season():
    return pd.DataFrame(
        {
            "GP_Name": ["Austin", "Lusail", "Miami"],
            "Driver": ["VER", "VER", "VER"],
            "LapNumber": [20, 20, 20],
            "LapTime_s": [97.0, 84.0, 92.0],
        }
    )


def _lap_state(gp: str, driver: str, lap: int) -> dict:
    return {
        "lap_number": lap,
        "driver": {"driver": driver, "lap_number": lap},
        "session_meta": {"gp_name": gp, "year": 2025, "driver": driver},
    }


def test_the_metadata_spelling_of_a_race_also_resolves(season):
    """`session_meta.gp_name` arrives in whichever of the four spellings the caller holds.

    Miami is the race where they differ, and PR 3's resolver is what makes this work — so
    if someone replaces `_scope_laps_to_gp` here with a plain `==` mask, this fails.
    """
    scoped = scope_to_race(season, _lap_state("Miami Gardens", "VER", 20))

    assert scoped["GP_Name"].nunique() == 1
    assert str(scoped["GP_Name"].iloc[0]) == "Miami"


def test_an_unresolvable_race_keeps_the_full_frame_rather_than_an_empty_one(season):
    """An unknown GP keeps the full frame for the caller's fallback."""
    scoped = scope_to_race(season, _lap_state("Nowhere Grand Prix", "VER", 20))

    pd.testing.assert_frame_equal(scoped, season)


def test_an_explicit_gp_name_wins_over_the_lap_state(season):
    """`/recommend` accepts a `gp_name` field, and the first version of this dropped it.

    A caller that fills the field but not the meta would otherwise get the whole season
    back — the exact bug the helper exists to kill, reintroduced through the fix for it.
    """
    scoped = scope_to_race(season, _lap_state("Miami", "VER", 20), gp_name="Lusail")

    assert set(scoped["GP_Name"].astype(str)) == {"Lusail"}


@pytest.mark.parametrize(
    "lap_state",
    [
        {"session_meta": None},
        {},
        {"session_meta": {"gp_name": None}},
        {"session_meta": {}},
    ],
    ids=["meta-is-null", "no-meta", "name-is-null", "empty-meta"],
)
def test_a_malformed_lap_state_falls_back_instead_of_raising(lap_state, season):
    """`{"session_meta": null}` is a present key holding None, so the two-arg get never fires.

    The chained `.get` raised AttributeError there — a 500 where the honest answer is the
    same loud fallback an unknown GP already takes. Fourth form of this trap in this
    project, after dict.get, Series.get and getattr.
    """
    pd.testing.assert_frame_equal(scope_to_race(season, lap_state), season)


def test_the_helper_does_not_drag_in_the_agent_family():
    """It used to import `engine`, which builds the radio agent's three NLP models.

    Measured at 16.7 s and a worker holding RoBERTa, the NER head, the RAG agent and the
    orchestrator in RAM and VRAM to serve a tyre request. `src/agents/__init__` is lazy for
    precisely that reason, and importing the helper from `engine` undid it one layer up.
    """
    import os
    import subprocess
    import sys
    from pathlib import Path

    probe = (
        "import sys; from backend.utils.laps_cache import scope_to_race; "
        "from pandas import DataFrame; "
        "scoped = scope_to_race(DataFrame({'GP_Name': ['Austin', 'Lusail']}), "
        "{'session_meta': {'gp_name': 'Lusail'}}); "
        "assert scoped['GP_Name'].tolist() == ['Lusail']; "
        "print(','.join(m for m in sys.modules if m.startswith('src.agents.')))"
    )
    checkout = Path(__file__).resolve().parents[1]
    parent = os.environ.get("F1_PARENT_SOURCE", str(checkout.parents[1]))
    pythonpath = os.pathsep.join(filter(None, (os.environ.get("PYTHONPATH"), parent)))
    result = subprocess.run(
        [sys.executable, "-B", "-c", probe],
        capture_output=True,
        text=True,
        cwd=checkout,
        env={**os.environ, "PYTHONPATH": pythonpath},
        timeout=30,
    )
    assert result.returncode == 0, result.stderr[-500:]
    loaded = [name for name in result.stdout.strip().split(",") if name]
    assert loaded == [], f"the scoping helper pulled in agent modules: {loaded}"


def test_scope_to_race_keeps_only_the_requested_gp_for_a_shared_driver_and_lap(season):
    state = _lap_state("Lusail", "VER", 20)
    scoped = scope_to_race(season, state)

    pd.testing.assert_frame_equal(scoped, season.iloc[[1]])
    pd.testing.assert_frame_equal(scope_to_race(scoped, state), scoped)


def test_http_and_mcp_specialists_receive_the_same_observed_frame(tmp_path, monkeypatch):
    pytest.importorskip("fastmcp")
    import json
    import sys
    from types import ModuleType, SimpleNamespace

    from backend.api.v1.endpoints import strategy
    from backend.mcp_tools import predict_situation
    from backend.utils import laps_cache
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    from src.f1_strat_manager import laps_augment

    if not hasattr(laps_augment, "decision_weather_at"):
        pytest.skip("requires the parent decision weather overlay")

    race_dir = tmp_path / "raw" / "2025" / "Lusail"
    race_dir.mkdir(parents=True)
    raw = pd.DataFrame(
        {
            "Driver": ["NOR", "VER", "NOR"],
            "LapNumber": [10, 10, 11],
            "Time": pd.to_timedelta([940, 955, 1030], unit="s"),
            "Position": [1, 2, 1],
            "LapTime_s": [90.0, 95.0, 89.0],
            "TrackStatus": "1",
        }
    )
    raw.to_parquet(race_dir / "laps.parquet")
    weather = pd.DataFrame(
        {"Time": pd.to_timedelta([940, 950], unit="s"), "TrackTemp": [33.0, 90.0]}
    )
    weather.to_parquet(race_dir / "weather.parquet")
    featured = raw.drop(columns=["Time"]).assign(GP_Name="Lusail", TrackTemp=99.0)
    season = pd.concat([featured.assign(GP_Name="Austin"), featured], ignore_index=True)
    processed = tmp_path / "processed"
    processed.mkdir()
    season.to_parquet(processed / "laps_featured_2025.parquet")

    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("F1_LLM_PROVIDER", "lmstudio")
    monkeypatch.setattr(laps_cache, "_cache", {})
    observed = []

    def predict(state, frame):
        observed.append(frame)
        return SimpleNamespace(sc_prob_3lap=0.25, overtake_prob=None, threat_level="HIGH")

    agent = ModuleType("src.agents.race_situation_agent")
    agent.run_race_situation_agent_from_state = predict
    monkeypatch.setitem(sys.modules, agent.__name__, agent)

    app = FastAPI()
    app.include_router(strategy.router, prefix="/api/v1")
    state = _lap_state("Qatar Grand Prix", "NOR", 10)
    with TestClient(app) as client:
        response = client.post("/api/v1/strategy/situation", json={"lap_state": state})

    assert response.status_code == 200
    expected = {"sc_prob_3lap": 0.25, "overtake_prob": None, "threat_level": "HIGH"}
    assert response.json() == {"agent": "situation", "result": expected}
    assert json.loads(predict_situation("Qatar", "NOR", 10)) == expected
    http_frame, mcp_frame = observed
    assert http_frame["GP_Name"].tolist() == ["Lusail", "Lusail"]
    assert http_frame["LapNumber"].tolist() == [10, 10]
    assert http_frame["TrackTemp"].tolist() == [33.0, 33.0]
    pd.testing.assert_frame_equal(mcp_frame, http_frame)
    stored = laps_cache.get_laps_df(2025)
    assert stored["TrackTemp"].eq(99.0).all()
    assert stored["GP_Name"].tolist() == season["GP_Name"].tolist()


def test_tire_range_returns_predictions_from_only_the_requested_gp(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace

    from backend.api.v1.endpoints import strategy

    season = pd.DataFrame(
        [
            ("Austin", "VER", 1, "MEDIUM", 1, 0.1),
            ("Austin", "VER", 2, "MEDIUM", 2, 0.2),
            ("Lusail", "VER", 1, "MEDIUM", 1, 0.3),
            ("Lusail", "VER", 2, "MEDIUM", 2, 0.4),
        ],
        columns=[
            "GP_Name",
            "Driver",
            "LapNumber",
            "Compound",
            "TyreLife",
            "FuelAdjustedDegAbsolute",
        ],
    ).assign(
        Team="Red Bull Racing",
        Stint=1,
        LapTime_s=90.0,
        TrackStatus="1",
    )
    observed = []

    class Agent:
        cfg = SimpleNamespace(cluster_for=lambda _gp, _default: 1, team_id_map={})
        bundles = {}

        def _get_driver_stint(self, _driver, _tyre_life):
            observed.append((self.laps_df, self.session_meta["fastest_lap_s"]))

    agent = Agent()
    season.loc[season["GP_Name"].eq("Lusail") & season["LapNumber"].eq(2), "LapTime_s"] = 80.0

    class _TireAgentConfig:
        _TRAINED_CLUSTER_MEAN_LAP_S = {}

    tire_agent = ModuleType("src.agents.tire_agent")
    tire_agent.TireAgentConfig = _TireAgentConfig
    tire_agent._get_default_tire_agent = lambda: agent
    tire_agent._compound_name_to_id = lambda *_args: "C2"
    monkeypatch.setitem(sys.modules, "src.agents.tire_agent", tire_agent)
    monkeypatch.setattr(strategy, "get_laps_df", lambda _year: season)
    request = strategy.PaceRangeRequest(
        gp="Qatar", driver="VER", lap_start=1, lap_end=2, year=2025
    )

    result = strategy.predict_tire_range(request, laps_df=season)

    assert result["count"] == 2
    assert [row["actual"] for row in result["predictions"]] == [0.3, 0.4]
    assert [frame["LapNumber"].tolist() for frame, _ in observed] == [[1], [1, 2]]
    assert [fastest for _, fastest in observed] == [90.0, 80.0]
    assert all(set(frame["GP_Name"]) == {"Lusail"} and frame is not season for frame, _ in observed)
    assert not hasattr(agent, "laps_df")
