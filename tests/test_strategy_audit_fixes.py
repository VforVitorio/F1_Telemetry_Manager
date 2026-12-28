"""No-LLM regression tests for the strategy-engine backend audit (#442/#465/#486/#435).

Every assertion here is either a deterministic unit check or a check against
the REAL featured parquet -- never a live LLM / orchestrator run, matching the
verification doctrine the whole audit sprint used (see the fix commentary in
``backend/api/v1/endpoints/strategy.py`` and ``backend/mcp_tools.py``).

Tests that need the featured parquet skip (rather than fail) when it is not
present in the current environment, since ``data/`` is fetched from Hugging
Face Hub on first run and may be absent in a bare checkout.
"""

from __future__ import annotations

import pytest

# The lite CI installs neither pandas nor fastmcp, yet the backend modules below
# import both at module load time. Skip the whole suite gracefully there instead of
# erroring at collection, matching how the other dep-heavy suites behave.
pd = pytest.importorskip("pandas")
pytest.importorskip("fastmcp")
pytest.importorskip(
    "src.f1_strat_manager.laps_augment",
    reason="strategy audit tests require the parent F1 StratLab source tree",
)
pytest.importorskip(
    "src.agents.race_state_builder",
    reason="strategy audit tests require the parent F1 StratLab source tree",
)

from backend.api.v1.endpoints.strategy import (  # noqa: E402  (after importorskip)
    _build_lap_state_from_row,
    _read_weather,
    _resolve_race_dir,
    _safe_none,
    get_lap_state,
)
from backend.mcp_tools import (  # noqa: E402
    ToolInputError,
    _normalize_driver_code,
    _normalize_lap,
    _normalize_year,
)
from backend.utils import laps_cache  # noqa: E402
from backend.utils.laps_cache import get_laps_df  # noqa: E402

# ---------------------------------------------------------------------------
# #442 -- MCP normalizers must refuse bad input, never silently substitute
# ---------------------------------------------------------------------------


def test_normalize_year_refuses_unparseable_input():
    """A garbled year must raise, not silently become 2025."""
    with pytest.raises(ToolInputError):
        _normalize_year("banana")


def test_normalize_lap_refuses_unparseable_input():
    """A garbled lap must raise, not silently become lap 1."""
    with pytest.raises(ToolInputError):
        _normalize_lap("twenty-five")


def test_normalize_driver_code_refuses_unmatched_name():
    """Pin for the trigram-fallback bug: "Pereira" must never become "PER".

    Nobody named Pereira raced in 2023-2025; the old fallback took the first
    three letters of any unmatched input and matched them against the real
    code list, so "Pereira"[:3] == "PER" silently resolved to Sergio Perez.
    """
    with pytest.raises(ToolInputError):
        _normalize_driver_code("Pereira")


def test_normalize_driver_code_still_resolves_real_codes_and_surnames():
    """The fix must not break the legitimate resolution paths."""
    assert _normalize_driver_code("ver") == "VER"
    assert _normalize_driver_code("Verstappen") == "VER"
    assert _normalize_driver_code("Max Verstappen") == "VER"


# ---------------------------------------------------------------------------
# #465 F5 -- NaN must stay absent (None), never a searchable 0 sentinel
# ---------------------------------------------------------------------------


def test_safe_none_returns_none_for_nan():
    """The core of F5: an absent reading must come back as None, not 0."""
    assert _safe_none(float("nan")) is None
    assert _safe_none(pd.NA) is None


def test_safe_none_passes_through_real_values_including_zero():
    """0 is a real, distinct reading (e.g. a fresh tyre) and must survive."""
    assert _safe_none(3) == 3
    assert _safe_none(0) == 0


# ---------------------------------------------------------------------------
# Shared: pull one real row (and its GP-scoped frame) from the parquet
# ---------------------------------------------------------------------------


def _first_row_with_prev_lap_time(year: int = 2025):
    """One real row from the featured parquet with a resolvable Prev_LapTime.

    Skips the test (rather than failing) when the featured parquet is not
    available in this environment -- data is fetched from Hugging Face Hub
    on first run and may be absent here.
    """
    df = get_laps_df(year)
    if df is None:
        pytest.skip(f"featured parquet for {year} not available in this environment")
    if "Prev_LapTime" not in df.columns:
        pytest.skip("featured parquet has no Prev_LapTime column in this environment")

    candidates = df[df["Prev_LapTime"].notna()]
    if candidates.empty:
        pytest.skip("no row with a resolvable Prev_LapTime in the featured parquet")

    row = candidates.iloc[0]
    gp_df = df[df["GP_Name"] == row["GP_Name"]]
    return row, gp_df


def _to_seconds(val) -> float:
    """Mirror the production helper: accept a raw seconds float or a timedelta."""
    if hasattr(val, "total_seconds"):
        return float(val.total_seconds())
    return float(val)


# ---------------------------------------------------------------------------
# #486 / #435 -- track_temp_start and prev_lap_time must reach lap_state
# ---------------------------------------------------------------------------


def test_build_lap_state_from_row_includes_track_temp_start_and_prev_lap_time():
    """_build_lap_state_from_row must carry both fields (#486, #435)."""
    row, gp_df = _first_row_with_prev_lap_time()
    total_laps = int(gp_df["LapNumber"].max())
    gp = str(row["GP_Name"])
    weather = _read_weather(_resolve_race_dir(2025, gp))

    lap_state = _build_lap_state_from_row(row, gp_df, gp, 2025, total_laps, weather)

    # In weather, not session_meta: that is the channel the track_temp_delta
    # consumer reads (wx['track_temp_start']), so the key must live there (#486).
    assert "track_temp_start" in lap_state["weather"]
    assert "prev_lap_time" in lap_state["driver"]

    # track_temp_start must be the session's chronologically FIRST TrackTemp
    # reading, not this lap's own value re-served as a constant (#486).
    first = weather.loc[weather["Time"].eq(weather["Time"].min()), "TrackTemp"]
    expected_start = float(first.iloc[-1])
    assert lap_state["weather"]["track_temp_start"] == pytest.approx(expected_start)

    # prev_lap_time must come from the featured parquet's own Prev_LapTime
    # column, never this lap's own lap_time_s reused as a stand-in (#435).
    expected_prev = _to_seconds(row["Prev_LapTime"])
    assert lap_state["driver"]["prev_lap_time"] == pytest.approx(expected_prev)


def test_get_lap_state_includes_track_temp_start_and_prev_lap_time():
    """The /lap-state producer must carry both fields too (#486, #435)."""
    row, _gp_df = _first_row_with_prev_lap_time()
    gp, driver, lap = str(row["GP_Name"]), str(row["Driver"]), int(row["LapNumber"])

    state = get_lap_state(gp=gp, driver=driver, lap=lap, year=2025)

    assert "track_temp_start" in state["weather"]
    assert state["weather"]["track_temp_start"] is not None
    assert "prev_lap_time" in state["driver"]
    expected_prev = _to_seconds(row["Prev_LapTime"])
    assert state["driver"]["prev_lap_time"] == pytest.approx(expected_prev)


# ---------------------------------------------------------------------------
# #465 F5 (integration) -- get_lap_state must round-trip NaN as None
# ---------------------------------------------------------------------------


def test_get_lap_state_tyre_life_and_speed_st_never_coerced_when_nan():
    """Cross-check get_lap_state's output against the real source row.

    Whatever this dataset's TyreLife/SpeedST happens to be for the sampled
    row, the assertion is meaningful either way: a NaN source value must come
    back as None (the #465 fix); a real value must survive unchanged.
    """
    row, _gp_df = _first_row_with_prev_lap_time()
    gp, driver, lap = str(row["GP_Name"]), str(row["Driver"]), int(row["LapNumber"])

    state = get_lap_state(gp=gp, driver=driver, lap=lap, year=2025)
    drv = state["driver"]

    src_tyre_life = row.get("TyreLife")
    if pd.isna(src_tyre_life):
        assert drv["tyre_life"] is None
    else:
        assert drv["tyre_life"] == int(src_tyre_life)

    src_speed_st = row.get("SpeedST")
    if pd.isna(src_speed_st):
        assert drv["speed_st"] is None
    else:
        assert drv["speed_st"] == pytest.approx(float(src_speed_st))


def test_build_lap_state_from_row_nan_tyre_life_stays_none():
    """#500: the /pace-range builder must not coerce NaN TyreLife/Position to a
    searchable sentinel (F5).

    None is safe here: run_from_state or-guards both fields before any arithmetic
    (pace_agent.py:671/:673), and /lap-state already ships None to the SAME consumer
    (run_pace_agent_from_state). The Fable audit confirmed None yields an identical,
    finite prediction to the old 0 sentinel, so this is a contract-honesty fix.
    """
    df = get_laps_df(2025)
    if df is None or "TyreLife" not in df.columns or "Prev_LapTime" not in df.columns:
        pytest.skip("featured parquet with TyreLife/Prev_LapTime not available")

    # The /pace-range gate (Prev_LapTime >= 60) is what lets a NaN-TyreLife row
    # actually reach the builder; without it the row is skipped upstream.
    nan_rows = df[df["TyreLife"].isna() & df["Prev_LapTime"].notna() & (df["Prev_LapTime"] >= 60)]
    if nan_rows.empty:
        pytest.skip("no gate-surviving NaN-TyreLife row in this parquet")

    row = nan_rows.iloc[0]
    gp_df = df[df["GP_Name"] == row["GP_Name"]]
    lap_state = _build_lap_state_from_row(
        row, gp_df, str(row["GP_Name"]), 2025, int(gp_df["LapNumber"].max())
    )
    assert lap_state["driver"]["tyre_life"] is None  # not the old 0 sentinel
    assert lap_state["driver"]["position"] == row["Position"]  # real value untouched


@pytest.mark.parametrize("raw_fallback", [False, True])
def test_lap_state_and_mcp_ignore_future_tyre_age_and_weather(monkeypatch, tmp_path, raw_fallback):
    from backend.api.v1.endpoints import strategy
    from backend.mcp_tools import _build_lap_state

    race_dir = tmp_path / "raw" / "2025" / "Lusail"
    race_dir.mkdir(parents=True)
    (race_dir / "metadata.json").write_text('{"scheduled_laps": 57}', encoding="utf-8")
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    laps = pd.DataFrame(
        {
            "Driver": ["NOR", "NOR", "VER", "NOR"],
            "LapNumber": [9, 10, 10, 11],
            "Time_s": [850.0, 940.0, 955.0, 1030.0],
            "TyreLife": [4, 5, 6, 6],
            "Position": [1, 1, 2, 1],
            "LapTime_s": 90.0,
            "Prev_LapTime": 90.0,
            "GP_Name": "Lusail",
            "Stint": 1,
            "Compound": "MEDIUM",
            "TrackTemp": 99.0,
        }
    )
    weather = pd.DataFrame(
        {
            "Time": pd.to_timedelta([20, 940, 950], unit="s"),
            "TrackTemp": [34.0, 33.0, 90.0],
        }
    )

    def snapshot(frame, samples):
        monkeypatch.setattr(strategy, "get_laps_df", lambda _: None if raw_fallback else frame)
        monkeypatch.setattr(strategy, "_get_race_laps_df", lambda *_: frame)
        monkeypatch.setattr(strategy, "_read_weather", lambda _: samples)
        state = get_lap_state("Lusail", "NOR", 10, 2025)
        assert _build_lap_state("Qatar Grand Prix", "Lando Norris", "10", "2025") == state
        return state

    full = snapshot(laps, weather)
    altered_laps = laps.copy()
    altered_laps.loc[altered_laps["LapNumber"].eq(11), "TyreLife"] = 0
    altered_weather = weather.copy()
    altered_weather.loc[2, "TrackTemp"] = 120.0
    assert snapshot(altered_laps, altered_weather) == full
    assert snapshot(laps.iloc[:3], weather.iloc[:2]) == full
    assert full["driver"]["stint_baseline_tyre_life"] == 4
    assert full["weather"]["track_temp_start"] == 34.0
    assert full["weather"]["track_temp"] == 33.0
    assert full["session_meta"]["total_laps"] == 57

    no_sample = snapshot(laps, weather.iloc[2:])
    assert no_sample["weather"]["track_temp_start"] is None
    assert no_sample["weather"]["track_temp"] is None


# ---------------------------------------------------------------------------
# #550 -- the Art. 30.5(m) flags must reach the API path too
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "driver, stops, compounds",
    [("VER", 0, ["SOFT"]), ("LEC", 1, ["SOFT", "HARD"]), ("NOR", 2, ["MEDIUM"])],
)
def test_get_lap_state_carries_the_mandatory_stop_flags_for_us_and_every_rival(
    driver, stops, compounds, monkeypatch, tmp_path
):
    """A missing stint leaves the obligation unknown unless two compounds are visible."""
    frame = pd.DataFrame(
        [
            ("VER", 3, 1, 1, "SOFT"),
            ("LEC", 1, 2, 1, "SOFT"),
            ("LEC", 3, 2, 2, "HARD"),
            ("NOR", 3, 3, 3, "MEDIUM"),
        ],
        columns=["Driver", "LapNumber", "Position", "Stint", "Compound"],
    ).assign(GP_Name="Austin", LapTime_s=95.0, Time_s=285.0)
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setitem(laps_cache._cache, 2025, frame)

    state = get_lap_state(gp="Austin", driver=driver, lap=3, year=2025)

    expected = {"VER": True, "LEC": False, "NOR": None}
    flags = state["stint_flags"]
    assert set(flags) == {"stops_made", "compounds_used", "mandatory_stop_pending"}
    assert flags["stops_made"] == stops
    assert flags["compounds_used"] == compounds
    assert flags["mandatory_stop_pending"] is expected.pop(driver)

    assert {rival["driver"] for rival in state["rivals"]} == expected.keys()
    pending = state["rival_stop_pending"]
    assert pending.keys() == expected.keys()
    for rival, verdict in expected.items():
        assert pending[rival] is verdict, f"{rival}: expected {verdict}, got {pending[rival]}"


# ---------------------------------------------------------------------------
# #878 -- no car ahead is an ABSENCE, and nothing may rewrite it into a number
# ---------------------------------------------------------------------------


def _first_lap_at_position(df, position: float):
    """One (gp, driver, lap) at the given classified position, from the real frame."""
    row = df[df["Position"] == position].iloc[0]
    return str(row["GP_Name"]), str(row["Driver"]), int(row["LapNumber"])


def test_the_leaders_gap_ahead_is_absent_rather_than_zero():
    """The producer emits an absence for a car with nobody in front.

    It used to emit 0.0, which is ALSO what it measures for two cars side by
    side, and a falsy `or` downstream then rewrote that zero into a
    fabricated 2.0 rival. 1,262 laps of the served 2025 season are this case.
    """
    df = get_laps_df(2025)
    if df is None:
        pytest.skip("featured parquet not present")

    gp, driver, lap = _first_lap_at_position(df, 1.0)
    state = get_lap_state(gp, driver, lap, 2025)

    assert state["driver"]["gap_ahead_s"] is None, "the leader has no car ahead to measure"


def test_a_car_with_someone_in_front_still_reports_a_measurement():
    """The twin guard: making absence explicit must not stop measuring.

    Without this, emitting None unconditionally would pass the test above and
    destroy every real gap in the product.
    """
    df = get_laps_df(2025)
    if df is None:
        pytest.skip("featured parquet not present")

    for _, row in df[df["Position"] == 2.0].head(20).iterrows():
        state = get_lap_state(str(row["GP_Name"]), str(row["Driver"]), int(row["LapNumber"]), 2025)
        gap = state["driver"]["gap_ahead_s"]
        if gap is not None:
            assert isinstance(gap, float) and gap >= 0.0
            return
    pytest.fail("no P2 lap in twenty had a classified car ahead; the producer stopped measuring")


def test_the_bridge_derives_the_gap_instead_of_echoing_a_fallback():
    """The seam the bug actually lived on, asserted on what the builder returns.

    `mcp_tools.recommend_strategy` used to pass
    `driver_state.get("gap_ahead_s") or GAP_UNKNOWN_FALLBACK_S`, and Python's
    falsy 0.0 made that a 2.0 rival for the race leader on every lap they led.
    It now passes nothing and lets the canonical builder derive it, so the
    absence survives all the way to the RaceState the prompt is built from.
    """
    from src.agents.race_state_builder import build_race_state

    df = get_laps_df(2025)
    if df is None:
        pytest.skip("featured parquet not present")

    gp, driver, lap = _first_lap_at_position(df, 1.0)
    lap_state = get_lap_state(gp, driver, lap, 2025)

    race_state = build_race_state(lap_state, pace_delta_s=0.0)  # mcp_tools' exact call shape

    assert race_state.gap_ahead_s is None, "the leader reaches the prompt without a fake rival"
