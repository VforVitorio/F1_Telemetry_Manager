"""Historical lap state and selectors shared by the API and MCP tools."""

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from backend.core.gp_paths import resolve_race_dir, validate_gp_name, validate_radio_paths
from backend.core.public_errors import StrategySelectionNotFound, StrategySelectionUnavailable
from backend.services.telemetry.historical_metadata import resolve_driver_code, scheduled_race_laps
from backend.utils.laps_cache import get_laps_df, scope_to_race
from src.f1_strat_manager.gp_slugs import resolve_gp_key as _resolve_gp_key

logger = logging.getLogger(__name__)


class LapStateNotFound(ValueError):
    """The race data has no requested driver lap."""


class LapStateUnavailable(ValueError):
    """The featured and raw lap data are unavailable."""


def _observed_laps(gp_df: pd.DataFrame, lap: int, year: int | None) -> pd.DataFrame:
    """Use the shared cutoff and stint corrections with a mounted parent."""
    from src.f1_strat_manager import laps_augment

    decision_laps_at = getattr(laps_augment, "decision_laps_at", None)
    if decision_laps_at is not None:
        return decision_laps_at(gp_df, lap, year=year)
    if "LapNumber" not in gp_df:
        return gp_df.iloc[:0]
    return gp_df.loc[pd.to_numeric(gp_df["LapNumber"], errors="coerce").le(lap)]


def _decision_weather_frame(
    observed: pd.DataFrame, driver: str, lap: int, year: int | None
) -> pd.DataFrame:
    """Overlay only timestamped weather available at the selected driver's cutoff."""
    from src.f1_strat_manager import laps_augment, weather_restore

    decision_weather_at = getattr(laps_augment, "decision_weather_at", None)
    if decision_weather_at is not None and {"Driver", "LapNumber"} <= set(observed.columns):
        return decision_weather_at(observed, driver, lap, year=year)
    # Older parent pins lack the decision projection but can still load retrospective laps.
    projected = observed.drop(columns="lap_time_pct_of_race_fastest", errors="ignore").assign(
        **dict.fromkeys(weather_restore.WEATHER_COLUMNS, float("nan"))
    )
    projected.attrs.clear()
    return projected


def _scope_to_race(laps_df, lap_state: dict, gp_name: str | None = None):
    """Pass race-scoped observations through the decision lap to strategy agents."""
    race_laps = scope_to_race(laps_df, lap_state, gp_name=gp_name)
    if race_laps is None:
        return None
    driver = lap_state.get("driver") or {}
    meta = lap_state.get("session_meta") or {}
    lap = lap_state.get("lap_number", lap_state.get("lap", driver.get("lap_number")))
    if lap is None:
        return _decision_weather_frame(race_laps.iloc[:0], "", 0, None)
    lap = int(lap)
    year = meta.get("year")
    if year is not None:
        year = int(year)
    observed = _observed_laps(race_laps, lap, year)
    return _decision_weather_frame(observed, driver.get("driver", meta.get("driver", "")), lap, year)


def _selector_season(year: int) -> pd.DataFrame:
    df = get_laps_df(year)
    if df is None:
        raise StrategySelectionUnavailable(f"Featured race data for {year} is not available.")
    return df


def available_gps(year: int = 2025) -> dict:
    """Return the list of GP names available in the featured parquet."""
    df = _selector_season(year)
    return {"gps": sorted(df["GP_Name"].dropna().unique().tolist())}


def _race_frame(df: pd.DataFrame, gp: str) -> pd.DataFrame:
    """Select a race by any spelling present in the historical data."""
    key = _resolve_gp_key(set(df["GP_Name"].dropna()), gp)
    return df[df["GP_Name"] == key]


def _selector_race(gp: str, year: int) -> pd.DataFrame:
    subset = _race_frame(_selector_season(year), gp)
    if subset.empty:
        raise StrategySelectionNotFound("No featured lap data for the requested Grand Prix.")
    return subset


def available_drivers(gp: str, year: int = 2025) -> dict:
    """Return driver codes for a specific GP in the featured parquet."""
    subset = _selector_race(validate_gp_name(gp, year=year), year)
    return {"drivers": sorted(subset["Driver"].dropna().unique().tolist())}


def lap_range(gp: str, driver: str, year: int = 2025) -> dict:
    """Return the min/max lap numbers for a driver in a GP."""
    gp = validate_gp_name(gp, year=year)
    race = _selector_race(gp, year)
    driver = resolve_driver_code(driver, year, gp=gp) or driver.strip().upper()
    laps = race.loc[race["Driver"].eq(driver), "LapNumber"].dropna()
    if laps.empty:
        raise StrategySelectionNotFound("No featured laps for the requested driver.")
    return {
        "min_lap": int(laps.min()),
        "max_lap": int(laps.max()),
    }


# ---------------------------------------------------------------------------
# Raw per-race fallback — Safety Car / pit / out laps
# ---------------------------------------------------------------------------
# The featured parquet (get_laps_df) drops Safety-Car / pit / out laps PER
# DRIVER because the ML models were not trained on them. The arcade replay,
# by contrast, reads the RAW per-race parquet (data/raw/<year>/<location>/
# laps.parquet), which keeps EVERY lap, so it can run strategy on any lap. To
# reach arcade parity, /lap-state falls back to this raw source when the
# featured parquet is missing the requested lap. The raw parquet already
# carries every column the lap_state builder reads except the pre-converted
# second columns, so we derive LapTime_s / Sector*_s and tag GP_Name, then feed
# it through the SAME builder — the returned lap_state is byte-identical in
# shape to the featured path.

_RACE_LAPS_CACHE: Dict[tuple, pd.DataFrame] = {}


def _resolve_race_dir(year: int, gp: str) -> Path:
    """Resolve the allowlisted raw race folder under the configured data root."""
    return resolve_race_dir(year, gp)


def _scheduled_laps(race_dir: Path, year: int, gp: str) -> int | None:
    """Prefer the race's explicit schedule, then the bundled event schedule."""
    try:
        metadata = json.loads((race_dir / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        metadata = None
    scheduled = metadata.get("scheduled_laps") if isinstance(metadata, dict) else None
    if type(scheduled) is int and scheduled > 0:
        return scheduled
    return scheduled_race_laps(year, gp)


def _get_race_laps_df(year: int, gp: str) -> Optional[pd.DataFrame]:
    """Load the RAW per-race laps parquet, normalised to the featured schema.

    Returns None when the race folder or parquet is absent. Cached per
    (year, gp) since the file never changes within a process. The derived
    *_s columns and GP_Name tag are exactly the fields the featured parquet
    pre-computes, so a raw row is interchangeable with a featured row in the
    lap_state builder.
    """
    race_dir = _resolve_race_dir(year, gp)
    key = (year, gp, race_dir)
    if key in _RACE_LAPS_CACHE:
        return _RACE_LAPS_CACHE[key]

    path = race_dir / "laps.parquet"
    if not path.exists():
        logger.warning("Raw race Parquet is unavailable")
        return None

    df = pd.read_parquet(path)
    df["LapTime_s"] = pd.to_timedelta(df["LapTime"]).dt.total_seconds()
    # Session elapsed time, and it is load-bearing: this raw frame exists to serve the
    # SC / pit / out laps the featured parquet drops, and those are exactly the laps a
    # cumulative LapTime_s sum gets wrong. Without Time_s here, _elapsed_times_at_lap
    # falls back to that sum and any driver with an earlier NaN lap has it silently
    # skipped: at Lusail lap 20 OCO reads as 126.751 s AHEAD of the leader when the
    # truth is 33.950 s BEHIND, because OCO's lap 9 has no LapTime. #447 restores this
    # column onto the FEATURED frame; the fallback frame needs its own line (#437).
    df["Time_s"] = pd.to_timedelta(df["Time"]).dt.total_seconds()
    for src_col, dst_col in (
        ("Sector1Time", "Sector1_s"),
        ("Sector2Time", "Sector2_s"),
        ("Sector3Time", "Sector3_s"),
    ):
        df[dst_col] = pd.to_timedelta(df[src_col]).dt.total_seconds()
    df["GP_Name"] = gp

    _RACE_LAPS_CACHE[key] = df
    logger.info("Loaded raw race laps")
    return df


def _safe(val):
    """Convert numpy types to Python native; NaN -> 0.

    Only for fields where 0 is a legitimate stand-in for "no reading" and is
    never confused with a real, distinct value or used as a lookup key. See
    `_safe_none` below for the fields where that confusion is exactly the bug.
    """
    if pd.isna(val):
        return 0
    try:
        return val.item()
    except AttributeError:
        return val


def _fuel_fraction(lap: int, scheduled_laps: int | None, legacy_fuel: Any) -> float:
    """Estimate remaining fuel from the schedule or preserve the legacy reading."""
    if scheduled_laps is None:
        return float(_safe(legacy_fuel))
    return round(max(0.0, 1 - lap / scheduled_laps), 4)


def _int_or_none(val):
    """An integer car number, or None when the reading is genuinely absent.

    The `_safe`/`_safe_none` split answers "may this become 0?"; this answers
    "and what type is it when it does not?". Both frames this module reads carry
    DriverNumber differently -- the featured parquet as int32, the raw per-race
    fallback as dtype=object holding strings ('1', '10') -- so the coercion has
    to survive the None branch rather than being dropped with it.
    """
    if pd.isna(val):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _safe_none(val):
    """Convert numpy types to Python native; NaN -> None.

    Mirrors the reference contract in `src/simulation/race_state_manager.py`:
    an absent reading stays absent instead of becoming a searchable sentinel.
    Used for TyreLife, weather (AirTemp/TrackTemp/Humidity), SpeedST, and the
    driver's own Position -- fields where 0 is already a real, distinct value
    (a fresh tyre has TyreLife=0; the race leader has Position=1), so coercing
    an absent reading to 0 collides with a genuine reading downstream (a
    car-ahead lookup keyed on `position == 0`, the #428/#430 bug class) (#465).
    """
    if pd.isna(val):
        return None
    try:
        return val.item()
    except AttributeError:
        return val


def _stint_flags_for(gp_df: pd.DataFrame, driver: str, lap: int) -> dict:
    """One driver's Art. 30.5(m) flags as of ``lap``, from the shared implementation.

    A wrapper and nothing more, deliberately. The stint arithmetic lives in
    ``src/simulation/stint_history.py`` and both this endpoint and the replay
    engine call it, so the two cannot answer the question differently.

    ``gp_df`` must already be GP-scoped, which it is by the time the caller has
    a lap row: a season-wide frame would blend a driver's stints across races.
    """
    from src.simulation.stint_history import stint_history_flags

    return stint_history_flags(gp_df, driver, lap)


def get_lap_state(gp: str, driver: str, lap: int, year: int = 2025) -> dict:
    """Build a lap_state dict for one (gp, driver, lap), agent-ready either way.

    Reads the featured parquet first; when that lap was dropped from it
    (Safety Car / pit / out lap), falls back to the raw per-race parquet so any
    lap is runnable, exactly like the arcade replay. Both paths return the same
    shape, and any agent endpoint accepts it.

    It is NOT field-identical to RaceStateManager.get_lap_state(), and this
    docstring used to claim it was. Measured on Lusail 2025 lap 30, the manager
    additionally emits gap_to_leader_s / track_status / is_in_lap / is_out_lap
    on the driver and gap_to_leader_s / speed_st / stint on each rival, while
    this producer adds driver_number and gap_ahead_s to both; weather.rainfall
    is coerced to int here and left None there when the reading is absent.

    The distinction matters because a key this producer omits is not read as
    "unknown" downstream, it is read as its falsy default. That is how
    is_pitting went missing here and made OVERCUT permanently ineligible on
    this path while every other surface could reach it. Before adding a
    consumer, check the field against both producers rather than assuming
    parity.
    """
    def _lap_row(frame: Optional[pd.DataFrame]):
        """The driver's row for this lap in *frame*, or None when unavailable."""
        if frame is None:
            return None
        return frame[(frame["Driver"] == driver) & (frame["LapNumber"] == lap)]

    gp = validate_gp_name(gp, year=year)
    driver = resolve_driver_code(driver, year, gp=gp) or driver.strip().upper()
    race_dir = _resolve_race_dir(year, gp)
    validate_radio_paths(year, gp)
    df = get_laps_df(year)
    gp_df = _race_frame(df, gp) if df is not None else None
    row = _lap_row(gp_df)
    raw_fallback = False

    if row is None or row.empty:
        full = _get_race_laps_df(year, gp)
        if full is not None:
            gp_df = full
            row = _lap_row(gp_df)
            raw_fallback = True

    if gp_df is None:
        raise LapStateUnavailable(f"No data source for {gp} {year}")
    if row is None or row.empty:
        raise LapStateNotFound(f"No data for {driver} lap {lap} at {gp}")

    scheduled_laps = _scheduled_laps(race_dir, year, gp)
    gp_df = _observed_laps(gp_df, lap, year)
    if raw_fallback:
        from src.f1_strat_manager.tyre_stint_repair import repair_tyre_stints

        gp_df, _ = repair_tyre_stints(gp_df)
    r = _lap_row(gp_df).iloc[0]

    cum_times = _elapsed_times_at_lap(gp_df, lap)
    driver_cum = cum_times.get(driver, 0.0)

    # Build position-sorted list for gap computation at this lap
    lap_snapshot = gp_df[gp_df["LapNumber"] == lap].copy()
    lap_snapshot["_cum"] = lap_snapshot["Driver"].map(cum_times)
    lap_snapshot = lap_snapshot.sort_values("Position")

    # Position stays None on an unresolved lap (grid formation, incomplete lap)
    # instead of a coerced 0 -- a value that is ALSO a real position and a real
    # lookup key downstream (#465, same collision class as the #428/#430 rival
    # fix a few lines below).
    drv_pos = _safe_none(r.get("Position"))
    # None, not 0.0, when there is no car directly ahead to measure (#878).
    # The leader, an unresolved Position and a pos-1 car missing from the
    # classified snapshot all used to collapse into 0.0 - a value this same
    # producer ALSO measures for a genuinely side-by-side pair (four laps in
    # 2025) - and a falsy `or` downstream then rewrote it into a fabricated
    # 2.0 rival on the 1,262 laps our driver led. 2,315 laps of the served
    # season carried that zero; 1,049 of them were not even the leader.
    gap_ahead_s: Optional[float] = None
    if drv_pos is not None and drv_pos > 1:
        car_ahead = lap_snapshot[lap_snapshot["Position"] == drv_pos - 1]
        if not car_ahead.empty:
            gap_ahead_s = abs(float(driver_cum - car_ahead.iloc[0]["_cum"]))

    driver_dict = {
        "driver": str(r.get("Driver", "")),
        "team": str(r.get("Team", "")),
        "lap_number": int(_safe(r.get("LapNumber", lap))),
        "lap_time_s": float(_safe(r.get("LapTime_s", 0))),
        # The featured parquet's own previous-lap time (N04's Prev_LapTime
        # column), NOT this lap's own lap_time_s reused as a stand-in -- that
        # self-referential default fed the pace agent's own most recent
        # prediction back in as "previous" and made pace self-fulfilling (#435).
        "prev_lap_time": _prev_lap_time_for_row(r, gp_df, driver),
        "position": drv_pos,
        "compound": str(r.get("Compound", "")),
        "compound_id": int(_safe(r.get("CompoundID", 0))),
        "tyre_life": _safe_none(r.get("TyreLife")),
        "stint": int(_safe(r.get("Stint", 1))),
        "stint_baseline_tyre_life": _stint_baseline_tyre_life(
            gp_df,
            driver,
            r.get("Stint"),
        ),
        "fresh_tyre": bool(r.get("FreshTyre", False)),
        "speed_i1": float(_safe(r.get("SpeedI1", 0))),
        "speed_i2": float(_safe(r.get("SpeedI2", 0))),
        "speed_fl": float(_safe(r.get("SpeedFL", 0))),
        "speed_st": _safe_none(r.get("SpeedST")),
        "fuel_load": _fuel_fraction(lap, scheduled_laps, r.get("FuelLoad")),
        # 0 is not a stand-in for a car number, it is a value the model can FIND:
        # N06 trains on DriverNumber 1-81, so a 0 sorts below every real number
        # and sends each split down its left branch. The sibling on the replay
        # path served exactly this 0 on 100% of laps until #831. Absent stays
        # absent and reaches the model as NaN.
        #
        # `int(...)` is kept and is not decoration: this producer falls back to
        # the RAW per-race parquet, where DriverNumber is dtype=object holding
        # STRINGS ('1', '10'), while the featured frame holds int32. Returning
        # the value untouched would hand the model a string on exactly the
        # Safety-Car and pit laps the fallback exists for.
        "driver_number": _int_or_none(r.get("DriverNumber")),
        "sector1_s": float(_safe(r.get("Sector1_s", 0))),
        "sector2_s": float(_safe(r.get("Sector2_s", 0))),
        "sector3_s": float(_safe(r.get("Sector3_s", 0))),
        "gap_ahead_s": round(gap_ahead_s, 3) if gap_ahead_s is not None else None,
    }

    # Rivals: every other driver still CLASSIFIED on this lap, with real gaps.
    #
    # The null-Position filter is load-bearing, and it fixes two bugs at once
    # (#428, #430). A crashed or retired car keeps a row on the lap it went out but
    # its Position is NaN. Feeding that through `_safe` coerced it to 0, and 0 is a
    # real, searchable key: the pit and situation agents look for the car ahead with
    # `position == driver_pos - 1`, which for the RACE LEADER is exactly 0. So the
    # leader's "car ahead" became, by arithmetic, whichever car had just crashed —
    # the single most absurd car to undercut. Dropping position-less cars here means
    # they are neither targeted nor counted, and no sentinel can collide with a real
    # position. This is what `RaceStateManager` already does (it preserves NaN as
    # None and retired cars fall out naturally); the API path just has to match it.
    rivals_df = lap_snapshot[
        (lap_snapshot["Driver"] != driver) & (lap_snapshot["Position"].notna())
    ]
    rivals = []
    for _, rr in rivals_df.iterrows():
        rival_pos = int(rr["Position"])
        rival_gap: Optional[float] = None  # the same absence rule as the driver slot
        if rival_pos > 1:
            ahead = lap_snapshot[lap_snapshot["Position"] == rival_pos - 1]
            if not ahead.empty:
                rival_gap = abs(float(rr["_cum"] - ahead.iloc[0]["_cum"]))
        # Driver-relative interval (rival elapsed time minus ours): the sign
        # encodes ahead/behind, the magnitude is the on-track gap to OUR car.
        # RaceStateManager already emits this per rival; mirroring it here lets a
        # user-chosen rival be scored against our driver rather than against the
        # car one position ahead of it (#431). Only real when both elapsed times
        # are present — never defaulted to a searchable 0 (the #428 lesson).
        rival_cum = rr["_cum"]
        interval_to_driver = None
        if pd.notna(rival_cum) and driver in cum_times and pd.notna(driver_cum):
            interval_to_driver = round(float(rival_cum) - float(driver_cum), 3)
        rivals.append(
            {
                "driver": str(rr.get("Driver", "")),
                "team": str(rr.get("Team", "")),
                "position": rival_pos,
                "lap_time_s": float(_safe(rr.get("LapTime_s", 0))),
                "compound": str(rr.get("Compound", "")),
                "tyre_life": _safe_none(rr.get("TyreLife")),
                "gap_ahead_s": round(rival_gap, 3) if rival_gap is not None else None,
                "interval_to_driver_s": interval_to_driver,
                # An overcut needs someone in the pit lane, and this producer was
                # not saying whether anyone was. The projection reads the key with
                # a False default, so its absence was not "unknown", it was an
                # assertion that nobody is stopping, and OVERCUT could never be
                # eligible through this endpoint.
                #
                # Derivable only when the frame carries PitInTime. The featured
                # parquet drops that column, but it also drops the pit laps
                # themselves, so a rival who IS in the pit lane always arrives
                # through the raw fallback, which keeps it. None where the column
                # is absent: not knowing is not the same as knowing they stayed
                # out, and this dict is the only place that distinction survives.
                "is_pitting": (
                    bool(pd.notna(rr.get("PitInTime")))
                    if "PitInTime" in lap_snapshot.columns
                    else None
                ),
            }
        )

    weather = _lap_weather(r, _read_weather(race_dir))

    return {
        "lap_number": int(lap),
        "driver": driver_dict,
        "rivals": rivals,
        "weather": weather,
        "session_meta": {
            "gp_name": gp,
            "year": year,
            "driver": driver,
            "team": driver_dict["team"],
            "total_laps": scheduled_laps or lap,
        },
        # Art. 30.5(m) state, for us and for every rival. Imported from the
        # simulation package rather than derived here: this endpoint has a
        # history of reimplementing RaceStateManager and inheriting the bugs
        # that file had already fixed, and stint counting is exactly the kind of
        # arithmetic that drifts between two copies. Without these keys the API
        # path silently loses the terminal liability, since an unknown
        # obligation disables it by design.
        "stint_flags": _stint_flags_for(gp_df, driver, int(lap)),
        "rival_stop_pending": {
            rival["driver"]: _stint_flags_for(gp_df, rival["driver"], int(lap))[
                "mandatory_stop_pending"
            ]
            for rival in rivals
            if rival.get("driver")
        },
    }


def _elapsed_times_at_lap(gp_df, lap: int):
    """Session elapsed time per driver at the end of ``lap``, for gap computation.

    Reads ``Time_s`` (elapsed since session start), which is what FastF1 itself uses
    for gaps and what `RaceStateManager._compute_session_times` settled on. NOT a
    cumulative sum of ``LapTime_s``: the featured parquet drops each driver's SC, pit
    and out laps, so drivers lose different amounts of time from the sum and the
    resulting "gap" is meaningless. Measured at Lusail 2025 lap 20, the sum put NOR
    80.868 s behind PIA where the real gap was 3.578 s, and TSU was off by 173.7 s
    (#437). Elapsed time has no such hole: it is a reading, not a reconstruction.

    Falls back to the old sum, loudly, if ``Time_s`` is absent. The loader restores it
    from the raw per-race parquet (#447), so absence means that restoration failed and
    the caller should know the gaps are degraded rather than silently trust them.

    The all-NaN case is checked explicitly, not just column presence: a GP whose raw
    parquet lacks Time (or failed the restore silently) still gets a Time_s COLUMN from
    the merge, filled entirely with NaN, and ``"Time_s" not in gp_df.columns`` passes
    right over that -- the exact "default only fires when the KEY is missing, never when
    the VALUE is" bug class (#486).
    """
    if "Time_s" not in gp_df.columns or not gp_df["Time_s"].notna().any():
        logger.warning(
            "Time_s absent or entirely NaN in the laps frame: falling back to cumulative "
            "LapTime_s sums, which understate gaps wherever laps were dropped (#437/#447)"
        )
        laps_up_to = gp_df[gp_df["LapNumber"] <= lap]
        return laps_up_to.sort_values(["Driver", "LapNumber"]).groupby("Driver")["LapTime_s"].sum()

    at_lap = gp_df[gp_df["LapNumber"] == lap]
    return at_lap.set_index("Driver")["Time_s"].dropna()


def _stint_baseline_tyre_life(gp_df, driver: str, stint) -> Optional[int]:
    """Minimum observed TyreLife for `driver`'s `stint`, or None if unknown.

    N06 trains `FuelEffect` as `(TyreLife - min(TyreLife of the stint)) * 0.055`, but
    `run_pace_agent_from_state` receives only the lap_state — it has no laps frame to
    take a minimum from. So the baseline has to travel INSIDE the lap_state, and the
    producers (which do hold the frame) are the ones that can compute it (#446).

    Returns None rather than a guess when the stint or its TyreLife is unresolvable; the
    agent then emits NaN plus a warning, which XGBoost handles natively (the training
    parquet itself carries 2% null FuelEffect) and which nobody can mistake for a reading.

    The caller supplies the decision prefix. Featured laps can omit the opening
    out-lap of a stint, so the minimum may come from a later available lap.
    """
    if stint is None or pd.isna(stint):
        return None
    rows = gp_df[(gp_df["Driver"] == driver) & (gp_df["Stint"] == stint)]
    tyre_life = rows["TyreLife"].dropna() if "TyreLife" in rows.columns else None
    if tyre_life is None or tyre_life.empty:
        return None
    return int(tyre_life.min())


def _read_weather(race_dir: Path) -> pd.DataFrame | None:
    from src.f1_strat_manager.weather_restore import read_race_weather

    return read_race_weather(race_dir)


def _lap_weather(row, samples: pd.DataFrame | None, *, range_defaults: bool = False) -> dict:
    """Build snapshot weather from raw samples up to the driver's finish time."""
    cutoff = row.get("Time")
    if pd.isna(cutoff) and pd.notna(row.get("Time_s")):
        cutoff = pd.Timedelta(round(float(row["Time_s"]) * 1_000_000_000), unit="ns")

    current = {}
    start = None
    if samples is not None and "Time" in samples and pd.notna(cutoff):
        available = samples.loc[samples["Time"].le(cutoff)]
        if not available.empty:
            current = available.loc[available["Time"].eq(available["Time"].max())].iloc[-1]
            first = available.loc[available["Time"].eq(available["Time"].min())].iloc[-1]
            start = _safe_none(first.get("TrackTemp"))

    weather = {
        "air_temp": _safe_none(current.get("AirTemp")),
        "track_temp": _safe_none(current.get("TrackTemp")),
        "track_temp_start": start,
        "humidity": _safe_none(current.get("Humidity")),
        "rainfall": int(_safe(current.get("Rainfall", 0))),
    }
    if range_defaults:
        for field, default in (("air_temp", 25.0), ("track_temp", 40.0), ("humidity", 50.0)):
            if weather[field] is None:
                weather[field] = default
    return weather


def _prev_lap_time_for_row(row, gp_df, driver: str) -> Optional[float]:
    """This row's previous-lap time in seconds, or None when unavailable.

    Prefers the featured parquet's own `Prev_LapTime` column (N04's pre-computed
    previous-lap-time feature) when present. The raw per-race fallback frame
    (`_get_race_laps_df`, serving Safety Car / pit / out laps the featured parquet
    drops, #447) carries no such column, so it derives the value from the SAME
    driver's previous SURVIVING lap WITHIN THE SAME STINT, reproducing N04's
    transform rather than reimplementing its intent. Missing either way -> None,
    never the CURRENT lap's own time: that self-referential default is #435.

    The fallback's quality filter (IsAccurate & ~Deleted & LapTime_s < 180 &
    LapNumber > 1) and Stint scoping are load-bearing (#728/#746): an out-lap
    is excluded and is ~22 s wrong as an anchor, worse than the 90.0 default.
    """

    def _to_seconds(val):
        """Accept either a raw seconds float or a timedelta-like value."""
        if pd.isna(val):
            return None
        if hasattr(val, "total_seconds"):
            return float(val.total_seconds())
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    if "Prev_LapTime" in row.index:
        return _to_seconds(row.get("Prev_LapTime"))

    # Fallback: reconstruct N04's Prev_LapTime from the raw frame, scoped to
    # the same Stint and filtered by quality, mirroring RaceStateManager's
    # _precompute_prev_lap_times (#728/#746).
    lap_number = row.get("LapNumber")
    stint = row.get("Stint")
    if pd.isna(lap_number) or pd.isna(stint):
        return None

    if "Stint" not in gp_df.columns:
        return None
    driver_laps = gp_df[(gp_df["Driver"] == driver) & (gp_df["Stint"] == stint)]
    if driver_laps.empty:
        return None

    # Whichever name this frame uses for the same quantity. The raw fallback frame
    # carries `LapTime` as a timedelta and the featured one carries `LapTime_s` as
    # seconds; reading only one of them raises KeyError on the other, and this
    # function is reached from both. The first draft did exactly that and would have
    # raised on whichever frame it was not written for.
    if "LapTime_s" in driver_laps.columns:
        seconds = driver_laps["LapTime_s"].map(_to_seconds)
    elif "LapTime" in driver_laps.columns:
        seconds = driver_laps["LapTime"].map(_to_seconds)
    else:
        return None

    # N04's filter_baseline_laps: IsAccurate & ~Deleted & LapTime_s < 180 &
    # LapNumber > 1. The RAW frame carries both flags, which is what makes this
    # fallback able to exclude an out-lap at all; the FEATURED frame has neither, and
    # excludes nothing on them, which is harmless because that frame reaches here only
    # when its own Prev_LapTime is absent. An earlier version of this comment had the
    # two frames the wrong way round.
    surviving = seconds.notna() & (seconds < 180) & (driver_laps["LapNumber"] > 1)
    if "IsAccurate" in driver_laps.columns:
        surviving &= driver_laps["IsAccurate"].fillna(False).astype(bool)
    if "Deleted" in driver_laps.columns:
        surviving &= ~driver_laps["Deleted"].fillna(False).astype(bool)

    # The LAST surviving lap before this one, which does not require THIS lap to have
    # survived. That matters for SAFETY CAR laps: measured on Lusail 2025, 27 of them
    # get a real anchor this way, where a lookup keyed on the current lap's own quality
    # would have returned None for all of them.
    #
    # It does NOT serve out-laps, and an earlier version of this comment claimed it
    # did. Measured on the same race: 42 out-laps, 0 anchored. Stint scoping makes an
    # out-lap the first lap of its stint, so no earlier lap exists inside it. That is
    # correct rather than a gap: N04 has NaN there too, and the pace agent's own
    # placeholder is what the model was trained to see for a stint's first lap.
    earlier = surviving & (driver_laps["LapNumber"] < int(lap_number))
    if not earlier.any():
        return None

    previous_lap = driver_laps.loc[earlier, "LapNumber"].idxmax()
    return _to_seconds(seconds.loc[previous_lap])
