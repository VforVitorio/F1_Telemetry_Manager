import json
import logging
from concurrent.futures import Future
from functools import wraps
from typing import Optional
from weakref import ReferenceType, ref

import numpy as np
import pandas as pd
from backend.models.http_responses import public_errors
from backend.models.telemetry_responses import (
    DriversResponse,
    GPsResponse,
    LapTelemetryResponse,
    LapTimesResponse,
    PrewarmResponse,
    RaceDataResponse,
    RawTelemetryResponse,
    SessionsResponse,
)
from backend.services.telemetry.session_cache import prewarm_session
from backend.services.telemetry_service import (
    get_available_drivers,
    get_available_gps,
    get_available_sessions,
    get_lap_telemetry,
    get_lap_times,
    get_telemetry_data_from_db,
)
from backend.utils import laps_cache
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from fastapi.responses import JSONResponse

from src.f1_strat_manager.gp_slugs import resolve_gp_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/telemetry", tags=["telemetry"])

# NOTE (perf): these handlers are plain ``def`` (NOT ``async def``) on purpose.
# They call synchronous, CPU/IO-blocking FastF1 code; a ``def`` handler runs in
# Starlette's threadpool, so several telemetry requests fired by one selection
# (lap-times + N lap-telemetry + circuit-domination) run concurrently instead of
# serializing on the event loop — and a slow FastF1 parse no longer freezes the
# whole server. See session_cache.py for the parse-once half of the fix.


@router.get(
    "/data", operation_id="get_telemetry_data", response_model=RawTelemetryResponse,
    responses=public_errors(404, 503, 500),
)
def get_telemetry_data(
    year: int = Query(...),
    gp: str = Query(...),
    session: str = Query(...),
    drivers: str = Query(...)
):
    driver_list = drivers.split(",")
    data = get_telemetry_data_from_db(year, gp, session, driver_list)
    return data


@router.post(
    "/prewarm", status_code=202, operation_id="prewarm_telemetry", response_model=PrewarmResponse
)
def prewarm(
    background_tasks: BackgroundTasks,
    year: int = Query(...),
    gp: str = Query(...),
    session: str = Query(...),
):
    """Warm the FastF1 session cache for (year, gp, session) in the background.

    The frontend calls this when the user picks a session, so the ~2-15s parse
    starts while they choose drivers — by the time lap-times/telemetry fire, the
    session is already loaded and the charts fall in instead of hanging.
    Returns 202 immediately; the load runs after the response is sent.
    """
    background_tasks.add_task(prewarm_session, year, gp, session)
    return {"status": "prewarming", "year": year, "gp": gp, "session": session}


@router.get(
    "/gps", operation_id="get_telemetry_gps", response_model=GPsResponse,
    responses=public_errors(503, 500),
)
def get_gps(year: int = Query(..., description="Year of the season (e.g., 2024)")):
    """
    Get available Grand Prix events for a specific year.
    """
    gp_list = get_available_gps(year)
    return {"gps": gp_list}


@router.get(
    "/sessions", operation_id="get_telemetry_sessions", response_model=SessionsResponse,
    responses=public_errors(404, 503, 500),
)
def get_sessions(
    year: int = Query(..., description="Year of the season"),
    gp: str = Query(..., description="Grand Prix name")
):
    """
    Get available sessions for a specific Grand Prix.
    """
    session_list = get_available_sessions(year, gp)
    return {"sessions": session_list}


@router.get(
    "/drivers", operation_id="get_telemetry_drivers", response_model=DriversResponse,
    responses=public_errors(404, 503, 500),
)
def get_drivers(
    year: int = Query(..., description="Year of the season"),
    gp: str = Query(..., description="Grand Prix name"),
    session: str = Query(..., description="Session type (FP1, FP2, FP3, SQ, Q, S, R)")
):
    """
    Get available drivers for a specific session.
    """
    driver_list = get_available_drivers(year, gp, session)
    return {"drivers": driver_list}


@router.get(
    "/lap-times",
    operation_id="get_lap_times",
    response_model=LapTimesResponse,
    responses=public_errors(404, 503, 500),
    summary="Lap-time series for one or more drivers (pace comparison chart)",
    description=(
        "Use this tool when the user wants a CHART of lap times across a "
        "stint or race — pace evolution, who was faster lap-by-lap, "
        "tyre-life effects on lap time.  Accepts one driver (single "
        "trace) or several comma-separated codes (overlay).  Returns the "
        "timed laps per driver with independent is_valid and is_personal_best "
        "flags; invalid laps remain available for the chart. Prefer this over predict_pace for "
        "historical pace comparison; use predict_pace only when the user "
        "asks to FORECAST a future race lap."
    ),
)
def get_laps(
    year: int = Query(..., description="Season year (2023, 2024 or 2025)."),
    gp: str = Query(..., description="Grand Prix name (city/circuit form preferred, country names also accepted)."),
    session: str = Query(
        ...,
        description="Session code: R (race), Q (qualifying), S (sprint), SQ (sprint qualifying), FP1 / FP2 / FP3.  Default to R unless the user explicitly mentions another session.",
    ),
    drivers: str = Query(..., description="Comma-separated 3-letter driver codes, e.g. 'VER,HAM,LEC'.  Pass a single code for a single-driver trace."),
):
    """
    Get lap times for specified drivers in a session.
    """
    driver_list = drivers.split(",")
    lap_times = get_lap_times(year, gp, session, driver_list)
    return {"lap_times": lap_times}


@router.get(
    "/lap-telemetry",
    operation_id="get_telemetry",
    response_model=LapTelemetryResponse,
    responses=public_errors(404, 503, 500),
    summary="Speed / throttle / brake trace for ONE driver on ONE lap",
    description=(
        "Use this tool when the user wants the telemetry of a SPECIFIC "
        "lap for a single driver — speed graph, throttle / brake / RPM "
        "trace, gear shifts, DRS activations.  Requires a concrete lap "
        "number (1-80).  Lap 1 typically has no data (formation lap) — "
        "do not default to 1; either pick a sensible mid-race lap or "
        "ask the user.  For comparing telemetry of two drivers use "
        "compare_drivers instead."
    ),
)
def get_lap_telemetry_endpoint(
    year: int = Query(..., description="Season year (2023, 2024 or 2025)."),
    gp: str = Query(..., description="Grand Prix name (city/circuit form preferred)."),
    session: str = Query(
        ...,
        description="Session code: R, Q, S, SQ, FP1, FP2, FP3.  Default R for race telemetry.",
    ),
    driver: str = Query(..., description="Driver — 3-letter code (VER, HAM, LEC, NOR, PIA, …)."),
    lap_number: int = Query(..., description="Lap number, integer between 2 and the race length.  Avoid lap 1 — usually no telemetry."),
):
    """
    Get telemetry data for a specific lap.

    Returns:
        Telemetry data including distance, speed, throttle, brake, rpm, gear, and drs
    """
    telemetry_data = get_lap_telemetry(year, gp, session, driver, lap_number)

    if not telemetry_data:
        raise HTTPException(
            status_code=404,
            detail=f"No telemetry data found for {driver} lap {lap_number} in {year} {gp} {session}"
        )

    return telemetry_data


# ---------------------------------------------------------------------------
# /race-data — full featured DataFrame from the pre-built parquet
# ---------------------------------------------------------------------------


def _compute_gaps(df: pd.DataFrame) -> pd.DataFrame:
    """Return gaps in lap and position order using a single clock for the race.

    With session timing, a gap requires two timestamps and consecutive, unique
    positions on the same lap. Missing evidence leaves both sides of that pair null.
    If `Time_s` is absent, retain the legacy cumulative lap-time fallback (#447).
    """
    df = df.sort_values(["Driver", "LapNumber"])
    has_session_time = "Time_s" in df.columns
    if has_session_time:
        df["_cum_time"] = df["Time_s"]
    else:
        logger.warning(
            "Time_s absent from the laps frame: falling back to cumulative LapTime_s "
            "sums, which understate gaps wherever laps were dropped (#447)"
        )
        df["_cum_time"] = df.groupby("Driver")["LapTime_s"].cumsum()

    parts = []
    for _, lap_df in df.groupby("LapNumber"):
        lap_sorted = lap_df.sort_values("Position").copy()
        times = lap_sorted["_cum_time"].to_numpy(dtype=float, na_value=np.nan)
        gaps = np.abs(np.diff(times))
        if has_session_time:
            positions = lap_sorted["Position"]
            unique_positions = positions.mask(positions.duplicated(keep=False))
            position_steps = np.diff(unique_positions.to_numpy(dtype=float, na_value=np.nan))
            gaps[(position_steps != 1) | ~np.isfinite(gaps)] = np.nan

        lap_sorted["GapToCarAhead"] = np.r_[np.nan, gaps]
        lap_sorted["GapToCarBehind"] = np.r_[gaps, np.nan]
        parts.append(lap_sorted)

    result = pd.concat(parts) if parts else df.iloc[:0].assign(
        GapToCarAhead=np.nan, GapToCarBehind=np.nan
    )
    return result.drop(columns="_cum_time")


def _compute_gap_consistency(df: pd.DataFrame) -> pd.DataFrame:
    """Count successive observations in the same gap window for each driver."""
    gap_columns = ["GapToCarAhead", "GapToCarBehind"]
    streak_columns = ["consistent_gap_ahead_laps", "consistent_gap_behind_laps"]
    df[streak_columns] = 1
    for _, driver_laps in df.groupby("Driver", sort=False, observed=True):
        driver_laps = driver_laps.sort_values("LapNumber")
        gaps = driver_laps[gap_columns].to_numpy(dtype=float, na_value=np.nan)
        # NaN shares a window with NaN, and zero is a measured close gap.
        windows = np.select([gaps < 2.0, gaps < 3.5, np.isnan(gaps)], [0, 1, 2], default=3)
        starts_run = np.ones(windows.shape, dtype=bool)
        starts_run[1:] = windows[1:] != windows[:-1]
        positions = np.arange(len(driver_laps))[:, None]
        run_starts = np.maximum.accumulate(np.where(starts_run, positions, 0), axis=0)
        df.loc[driver_laps.index, streak_columns] = positions - run_starts + 1
    return df


get_laps_df = laps_cache.get_laps_df
_MAX_CACHED_RACES = 72
_RACE_GAPS_CACHE: dict[tuple[int, str], pd.DataFrame] = {}
_RACE_SOURCES: dict[tuple[int, str], ReferenceType[pd.DataFrame]] = {}
_RACE_LOADS: dict[tuple[int, str, int], Future[pd.DataFrame]] = {}


def invalidate_race_frames(year: int) -> None:
    """Drop derived frames and prevent active builders from republishing them."""
    with laps_cache._CACHE_LOCK:
        for key in list(_RACE_GAPS_CACHE):
            if key[0] == year:
                del _RACE_GAPS_CACHE[key]
                _RACE_SOURCES.pop(key, None)
        for flight_key in list(_RACE_LOADS):
            if flight_key[0] == year:
                del _RACE_LOADS[flight_key]


def _race_frame_with_gaps(year: int, gp: str, season_laps: pd.DataFrame) -> pd.DataFrame:
    """Borrow the read-only, full-field race frame for this season snapshot."""
    key = (year, gp)
    flight_key = (year, gp, id(season_laps))
    with laps_cache._CACHE_LOCK:
        current = laps_cache._cache.get(year) is season_laps
        source = _RACE_SOURCES.get(key)
        if current and source is not None and source() is season_laps:
            cached = _RACE_GAPS_CACHE.get(key)
            if cached is not None:
                return cached
        follower = _RACE_LOADS.get(flight_key)
        pending = None
        if current and follower is None:
            pending = _RACE_LOADS[flight_key] = Future()

    if follower is not None:
        return follower.result()
    if pending is None:
        return _build_race_frame(season_laps, gp)

    try:
        frame = _build_race_frame(season_laps, gp)
    except BaseException as exc:
        with laps_cache._CACHE_LOCK:
            if _RACE_LOADS.get(flight_key) is pending:
                del _RACE_LOADS[flight_key]
        pending.set_exception(exc)
        raise

    with laps_cache._CACHE_LOCK:
        if _RACE_LOADS.get(flight_key) is pending:
            del _RACE_LOADS[flight_key]
            if laps_cache._cache.get(year) is season_laps:
                _store_race_frame(key, season_laps, frame)
    pending.set_result(frame)
    return frame


def _store_race_frame(
    key: tuple[int, str], season_laps: pd.DataFrame, frame: pd.DataFrame
) -> None:
    _RACE_GAPS_CACHE.pop(key, None)
    _RACE_GAPS_CACHE[key] = frame
    _RACE_SOURCES[key] = ref(season_laps)
    if len(_RACE_GAPS_CACHE) > _MAX_CACHED_RACES:
        oldest = next(iter(_RACE_GAPS_CACHE))
        del _RACE_GAPS_CACHE[oldest]
        del _RACE_SOURCES[oldest]


def _build_race_frame(season_laps: pd.DataFrame, gp: str) -> pd.DataFrame:
    frame = season_laps.loc[season_laps["GP_Name"].eq(gp)].copy()
    frame.attrs = {}
    if "LapTime_s" in frame.columns and "Position" in frame.columns:
        frame = _compute_gaps(frame)
        frame = _compute_gap_consistency(frame)
    return frame


_RACE_DATA_COLS = [
    "Driver", "DriverNumber", "LapNumber", "Stint", "SpeedI1", "SpeedI2",
    "SpeedFL", "SpeedST", "Compound", "TyreLife", "FreshTyre", "Team",
    "Position", "CompoundID", "LapTime_s", "FuelLoad", "FuelAdjustedLapTime",
    "FuelAdjustedDegAbsolute", "FuelAdjustedDegPercent", "DegradationRate",
    "AirTemp", "TrackTemp", "GP_Name",
    "GapToCarAhead", "GapToCarBehind",
    "consistent_gap_ahead_laps", "consistent_gap_behind_laps",
]


def get_race_data(
    year: int = Query(2025, description="Season year (2023, 2024 or 2025)."),
    gp: str = Query(..., description="Grand Prix name (city/circuit form preferred, country names also accepted)."),
    driver: Optional[str] = Query(None, description="Optional comma-separated 3-letter driver codes (e.g. 'VER,LEC').  Omit to get the whole field."),
):
    """Return featured laps for a GP, ready for chart rendering.

    An ASGI task cancellation can abandon its response while this synchronous
    worker finishes. Other requests can still use the published snapshot.
    """
    # Borrow the season snapshot for derivation. Serialization writes to a copy.
    df = laps_cache._get_laps_snapshot(year)
    if df is None:
        raise HTTPException(404, detail=f"No parquet data for {year}")

    # The parameter's own description promises the country form is accepted; without a
    # resolution step that was only true for the names the parquet already stores, so
    # 'Miami Gardens' 404'd on a season whose data is there under 'Miami'.
    gp_names = set(df["GP_Name"].dropna().unique())
    gp_name = resolve_gp_key(gp_names, gp)
    if gp_name not in gp_names:
        raise HTTPException(404, detail=f"GP '{gp}' not found in {year} data")

    # Gaps first, driver filter second, and the order is not cosmetic. A gap is
    # a relation between cars, so computing it after the filter left a
    # single-driver request with nothing to measure against: every
    # GapToCarAhead came back null. Doing it on the whole field also makes the
    # result a pure function of (year, gp), which lets us cache both the gaps
    # and the per-driver streaks.
    subset = _race_frame_with_gaps(year, gp_name, df)

    if driver:
        codes = [d.strip() for d in driver.split(",")]
        subset = subset[subset["Driver"].isin(codes)]
        if subset.empty:
            raise HTTPException(404, detail=f"Driver(s) {codes} not found in {gp} {year}")

    subset = subset.copy()

    # Add TyreAge alias expected by tire charts
    subset["TyreAge"] = subset["TyreLife"]

    # Keep only the columns the frontend needs
    cols = [c for c in _RACE_DATA_COLS + ["TyreAge"] if c in subset.columns]
    subset = subset[cols]

    # Sanitize for JSON: NaN/inf → null via pandas .to_json() which handles
    # numpy NaN natively (unlike .to_dict() + json.dumps which chokes on NaN)
    subset = subset.replace([np.inf, -np.inf], np.nan)
    records = json.loads(subset.to_json(orient="records"))

    return {
        "race_data": records,
        "count": len(subset),
    }


@router.get(
    "/race-data",
    operation_id="get_race_data",
    response_model=RaceDataResponse,
    responses=public_errors(404, 500),
    summary="Full race overview — positions and lap times for a Grand Prix",
    description=(
        "Use this tool when the user wants a HIGH-LEVEL view of a race "
        "(position evolution lap-by-lap, multi-driver pace overview, "
        "stint-by-stint chart) rather than a single driver's telemetry "
        "or a head-to-head comparison.  Reads the pre-built featured "
        "parquet so it's fast and covers the whole field by default; "
        "pass driver codes to restrict.  Frontend renders position + "
        "lap-time subplots."
    ),
)
@wraps(get_race_data)
def _race_data_response(year: int, gp: str, driver: Optional[str]) -> JSONResponse:
    """Render the sanitized payload in the route worker thread."""
    return JSONResponse(get_race_data(year, gp, driver))
