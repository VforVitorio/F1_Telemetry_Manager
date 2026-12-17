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

from backend.core.paths import get_data_root  # noqa: E402
from backend.utils.laps_cache import get_laps_df, scope_to_race  # noqa: E402


@pytest.fixture
def featured_season():
    featured = get_data_root() / "processed" / "laps_featured_2025.parquet"
    if not featured.exists():
        pytest.skip("featured parquet absent")
    season = get_laps_df(2025)
    assert season is not None
    return season


def _lap_state(gp: str, driver: str, lap: int) -> dict:
    return {
        "lap_number": lap,
        "driver": {"driver": driver, "lap_number": lap},
        "session_meta": {"gp_name": gp, "year": 2025, "driver": driver},
    }


def test_the_season_frame_really_does_resolve_to_the_wrong_race(featured_season):
    """The premise. Without it the assertions below could hold for a trivial reason.

    If this ever stops being true — because the frame gained a GP-aware index, say — the
    scoping is no longer load-bearing and the tests after it are measuring nothing.
    """
    season = featured_season

    rows = season[(season["Driver"] == "VER") & (season["LapNumber"] == 20)]
    assert rows["GP_Name"].nunique() > 1, "a (driver, lap) key is unique across the season"
    assert str(rows.iloc[0]["GP_Name"]) != "Lusail", (
        "the first row already happens to be the race we ask for below, so the check "
        "would pass without any scoping"
    )


@pytest.mark.parametrize("gp", ["Lusail", "Sakhir", "Monaco"])
def test_scoping_resolves_the_requested_race_not_the_first_in_the_file(gp, featured_season):
    """The effect, not the call: the row an agent would pick belongs to the right GP."""
    season = featured_season
    scoped = scope_to_race(season, _lap_state(gp, "VER", 20))

    rows = scoped[(scoped["Driver"] == "VER") & (scoped["LapNumber"] == 20)]
    assert not rows.empty, f"{gp}: scoping left no row for the driver's own lap"
    assert set(rows["GP_Name"].astype(str)) == {gp}
    assert rows["GP_Name"].nunique() == 1


def test_the_metadata_spelling_of_a_race_also_resolves(featured_season):
    """`session_meta.gp_name` arrives in whichever of the four spellings the caller holds.

    Miami is the race where they differ, and PR 3's resolver is what makes this work — so
    if someone replaces `_scope_laps_to_gp` here with a plain `==` mask, this fails.
    """
    season = featured_season
    scoped = scope_to_race(season, _lap_state("Miami Gardens", "VER", 20))

    assert scoped["GP_Name"].nunique() == 1
    assert str(scoped["GP_Name"].iloc[0]) == "Miami"


def test_an_unresolvable_race_keeps_the_full_frame_rather_than_an_empty_one(featured_season):
    """Handing an agent an empty frame is worse than the bug this fixes (#429's own rule)."""
    season = featured_season
    scoped = scope_to_race(season, _lap_state("Nowhere Grand Prix", "VER", 20))

    assert len(scoped) == len(season)


def test_an_explicit_gp_name_wins_over_the_lap_state(featured_season):
    """`/recommend` accepts a `gp_name` field, and the first version of this dropped it.

    A caller that fills the field but not the meta would otherwise get the whole season
    back — the exact bug the helper exists to kill, reintroduced through the fix for it.
    """
    season = featured_season
    scoped = scope_to_race(season, _lap_state("Sakhir", "VER", 20), gp_name="Lusail")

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
def test_a_malformed_lap_state_falls_back_instead_of_raising(lap_state, featured_season):
    """`{"session_meta": null}` is a present key holding None, so the two-arg get never fires.

    The chained `.get` raised AttributeError there — a 500 where the honest answer is the
    same loud fallback an unknown GP already takes. Fourth form of this trap in this
    project, after dict.get, Series.get and getattr.
    """
    season = featured_season
    assert len(scope_to_race(season, lap_state)) == len(season)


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
        "import sys; from src.strategy.inference.scoping import _scope_laps_to_gp; "
        "print(','.join(m for m in sys.modules if m.startswith('src.agents.')))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        cwd=os.environ.get("F1_PARENT_SOURCE", Path(__file__).resolve().parents[3]),
    )
    assert result.returncode == 0, result.stderr[-500:]
    loaded = [name for name in result.stdout.strip().split(",") if name]
    assert loaded == [], f"the scoping helper pulled in agent modules: {loaded}"


def test_scoping_twice_changes_nothing(featured_season):
    """Callers already scoped upstream (`run_lap`, `/recommend`) must lose nothing."""
    season = featured_season
    once = scope_to_race(season, _lap_state("Lusail", "VER", 20))
    twice = scope_to_race(once, _lap_state("Lusail", "VER", 20))

    assert len(once) == len(twice)


def test_scope_to_race_keeps_only_the_requested_gp_for_a_shared_driver_and_lap():
    season = pd.DataFrame(
        {
            "GP_Name": ["Austin", "Lusail"],
            "Driver": ["VER", "VER"],
            "LapNumber": [20, 20],
            "LapTime_s": [97.0, 84.0],
        }
    )

    scoped = scope_to_race(season, _lap_state("Lusail", "VER", 20))

    pd.testing.assert_frame_equal(scoped, season.iloc[[1]])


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
    agent = SimpleNamespace(
        cfg=SimpleNamespace(cluster_for=lambda _gp, _default: 1, team_id_map={}),
        session_meta={},
        bundles={},
        _get_driver_stint=lambda _driver, _tyre_life: None,
    )

    class _TireAgentConfig:
        _TRAINED_CLUSTER_MEAN_LAP_S = {}

    tire_agent = ModuleType("src.agents.tire_agent")
    tire_agent.TireAgentConfig = _TireAgentConfig
    tire_agent._get_default_tire_agent = lambda: agent
    tire_agent._compound_name_to_id = lambda *_args: "C2"
    monkeypatch.setitem(sys.modules, "src.agents.tire_agent", tire_agent)
    monkeypatch.setattr(strategy, "get_laps_df", lambda _year: season)
    request = strategy.PaceRangeRequest(
        gp="Lusail", driver="VER", lap_start=1, lap_end=2, year=2025
    )

    result = strategy.predict_tire_range(request, laps_df=season)

    assert result["count"] == 2
    assert [row["actual"] for row in result["predictions"]] == [0.3, 0.4]
    assert set(agent.laps_df["GP_Name"]) == {"Lusail"}
    assert agent.laps_df is not season
