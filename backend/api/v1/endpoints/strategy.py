"""
Strategy API Endpoints

HTTP interface for the N25–N31 multi-agent strategy pipeline.
Each sub-agent and the orchestrator are exposed as individual POST endpoints
so the frontend (and future MCP clients) can call them independently.

Sys-path note: this file resolves the repo root via the .git walker and inserts
it into sys.path so that `src.agents.*` imports work regardless of how the
telemetry backend is started.
"""

import json
import logging
import sys
from collections.abc import Callable
from copy import copy
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Literal, Optional

import pandas as pd

# ---------------------------------------------------------------------------
# Repo-root injection — `src/agents/` must be importable from here
# ---------------------------------------------------------------------------
from backend.core.config import (
    ProviderConfigurationError,
    ProviderConflictError,
    configured_strategy_provider,
    resolve_simulation_provider,
)
from backend.core.gp_paths import (
    InvalidGPError,
    contained_data_path,
    resolve_race_dir,
    resolve_radio_slug,
    validate_gp_name,
    validate_radio_paths,
)
from backend.core.paths import get_data_root, get_repo_root
from backend.core.public_errors import INTERNAL_ERROR
from backend.core.rate_limit import rate_limit
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationInfo, field_validator

_REPO_ROOT = get_repo_root()
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

logger = logging.getLogger(__name__)


async def _validate_gp_boundary(request: Request) -> None:
    """Reject GP paths before route dependencies load data or invoke agents."""
    payload = {}
    if request.method == "POST":
        try:
            payload = await request.json()
        except json.JSONDecodeError:
            return  # FastAPI retains its normal malformed-body validation.
    if not isinstance(payload, dict):
        return
    lap_state = payload.get("lap_state") or {}
    session_meta = lap_state.get("session_meta") if isinstance(lap_state, dict) else {}
    session_meta = session_meta if isinstance(session_meta, dict) else {}
    gps = (
        request.query_params.get("gp"),
        payload.get("gp"),
        payload.get("gp_name"),
        session_meta.get("gp_name"),
    )
    supplied_gps = [gp for gp in gps if gp is not None and gp != ""]
    if not supplied_gps:
        return
    try:
        year = int(request.query_params.get("year", payload.get("year", 2025)))
        for gp in supplied_gps:
            resolve_race_dir(year, gp)
            validate_radio_paths(year, gp)
    except (InvalidGPError, TypeError, ValueError) as exc:
        raise HTTPException(400, detail="Unknown GP or unavailable race path.") from exc


router = APIRouter(
    prefix="/strategy", tags=["strategy"], dependencies=[Depends(_validate_gp_boundary)]
)


def _require_strategy_provider() -> None:
    """Reject LLM-backed strategy requests before loading data or agents."""
    try:
        configured_strategy_provider()
    except ProviderConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class PaceRequest(BaseModel):
    """Request body for the /pace endpoint (N25 XGBoost lap-time prediction)."""

    lap_state: Dict[str, Any]


class TireRequest(BaseModel):
    """Request body for the /tire endpoint (N26 TireDegTCN cliff estimation)."""

    lap_state: Dict[str, Any]


class SituationRequest(BaseModel):
    """Request body for the /situation endpoint (N27 overtake + SC probability)."""

    lap_state: Dict[str, Any]


class PitRequest(BaseModel):
    """Request body for the /pit endpoint (N28 stop duration + N16 undercut)."""

    lap_state: Dict[str, Any]


class RadioRequest(BaseModel):
    """
    Request body for the /radio endpoint (N29 NLP pipeline + RCM parser).

    radio_msgs and rcm_events must be lists of plain dicts matching the
    RadioMessage / RCMEvent field names respectively.
    """

    lap_state: Dict[str, Any]
    radio_msgs: List[Dict[str, Any]] = Field(default_factory=list)
    rcm_events: List[Dict[str, Any]] = Field(default_factory=list)


class PaceRangeRequest(BaseModel):
    """Batch pace predictions across a lap range."""

    year: int = 2025
    gp: str
    driver: str
    lap_start: int
    lap_end: int


class RagRequest(BaseModel):
    """Request body for the /rag regulation-lookup endpoint.

    ``year=None`` preserves the historical unscoped chat behaviour. A supplied
    season is forwarded to the RAG agent so both retrieval sites use the same
    regulation edition.
    """

    question: str
    year: Optional[int] = None


class RecommendRequest(BaseModel):
    """
    Request body for the full orchestrator endpoint (/recommend).

    Accepts the raw lap_state dict produced by RaceStateManager.  The
    endpoint derives RaceState from it internally so the caller does not
    need to know the RaceState schema.
    """

    lap_state: Dict[str, Any]
    gp_name: str = ""
    year: int = 2025
    # None = "derive it from the lap_state in this same body", which the
    # canonical builder does - strictly better information than a client
    # echo. Widening a REQUEST field is non-breaking: a client that sends a
    # number keeps byte-identical behaviour (#878).
    gap_ahead_s: Optional[float] = None
    pace_delta_s: float = 0.0
    risk_tolerance: float = 0.5
    radio_msgs: Optional[List[Dict[str, Any]]] = None
    rcm_events: Optional[List[Dict[str, Any]]] = None
    # Three-letter code of the rival the user selected in the Strategy tab. When
    # set, build_race_state measures gap_ahead_s / pace_delta_s against this car
    # instead of the positional car ahead (#431). None keeps current behaviour.
    rival: Optional[str] = None


# ---------------------------------------------------------------------------
# Typed result models — self-documenting Swagger schemas per agent
# ---------------------------------------------------------------------------


class PaceResult(BaseModel):
    """N25 Pace Agent output."""

    lap_time_pred: float
    delta_vs_prev: float
    delta_vs_median: float
    ci_p10: float
    ci_p90: float
    reasoning: str = ""


class TireResult(BaseModel):
    """N26 Tire Agent output."""

    compound: str
    current_tyre_life: int
    deg_rate: float
    laps_to_cliff_p10: float
    laps_to_cliff_p50: float
    laps_to_cliff_p90: float
    warning_level: str
    reasoning: str = ""


class SituationResult(BaseModel):
    """N27 Race Situation Agent output."""

    # Nullable because N11 has a domain and N27 now says so: the model was trained only on
    # pairs within 2.5 s and returns None beyond it, which is 43.1% of real
    # position-adjacent pairs in 2025.
    #
    # This class is NOT wired as a response_model anywhere — every route in this file
    # declares `StrategyResponse`, whose `result` is a bare `Dict[str, Any]` — so nothing
    # here validates a payload today and the old `float` was never producing a 500. What
    # it does is DOCUMENT the shape, and `webapp/src/lib/api/strategy.ts` mirrors it by
    # hand. Left declaring a non-nullable float, it would have gone on describing a
    # contract the producer no longer honours, and the first route to adopt it as a real
    # response_model would then 500 on 43% of laps.
    #
    # null is NOT zero here. Zero is what the regulation asserts under a Safety Car
    # (Art. 55.8); null is "the model has no labelled example this far apart".
    overtake_prob: Optional[float]
    sc_prob_3lap: float
    threat_level: str
    # None = no pair was scored (leading / no classified car ahead / the tool
    # was never called), the absence semantics `overtake_prob` above already
    # carries. 0.0 stays exactly what the agent OBSERVED, a genuinely
    # side-by-side pair: substituting a number for either case invents a
    # measurement. This IS the `float | None` migration #633 deferred and
    # nothing then tracked - both trackers were closed - landing via #878.
    gap_ahead_s: Optional[float] = None
    pace_delta_s: float = 0.0
    reasoning: str = ""


class PitResult(BaseModel):
    """N28 Pit Strategy Agent output."""

    action: str
    recommended_lap: Optional[int] = None
    compound_recommendation: str = ""
    stop_duration_p05: float = 0.0
    stop_duration_p50: float = 0.0
    stop_duration_p95: float = 0.0
    undercut_prob: Optional[float] = None
    undercut_target: Optional[str] = None
    sc_reactive: bool = False
    reasoning: str = ""


class RadioResult(BaseModel):
    """N29 Radio Agent output."""

    radio_events: list = Field(default_factory=list)
    rcm_events: list = Field(default_factory=list)
    alerts: list = Field(default_factory=list)
    reasoning: str = ""
    corrections: list = Field(default_factory=list)


class RagResult(BaseModel):
    """N30 RAG Agent output."""

    question: str = ""
    answer: str = ""
    articles: List[str] = Field(default_factory=list)
    reasoning: str = ""


class StrategyResponse(BaseModel):
    """Generic envelope returned by every strategy endpoint."""

    agent: str
    result: Dict[str, Any]


# ---------------------------------------------------------------------------
# Structured error helper
# ---------------------------------------------------------------------------


class StrategyError(BaseModel):
    """Structured error payload for strategy endpoints."""

    error: str
    agent: str
    detail: str


def _agent_error(agent: str, exc: Exception, status: int = 500) -> HTTPException:
    """Build a structured error response."""
    logger.error("%s failed (%s)", agent, type(exc).__name__)
    return HTTPException(
        status_code=status,
        detail=StrategyError(
            error="invalid_request" if status in (400, 422) else "internal_error",
            agent=agent,
            detail="Invalid strategy input." if status in (400, 422) else INTERNAL_ERROR,
        ).model_dump(),
    )


# ---------------------------------------------------------------------------
# Shared helpers (DRY — extracted to backend.utils)
# ---------------------------------------------------------------------------

from backend.utils.laps_cache import get_laps_df, scope_to_race  # noqa: E402
from backend.utils.laps_cache import require_laps_df as _require_laps_df  # noqa: E402
from backend.utils.serialization import agent_output_to_dict as _to_dict  # noqa: E402

from src.f1_strat_manager.gp_slugs import COUNTRY_SLUG_BY_GP  # noqa: E402
from src.f1_strat_manager.gp_slugs import resolve_gp_key as _resolve_gp_key  # noqa: E402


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


# ---------------------------------------------------------------------------
# Helper GET endpoints — parquet metadata for frontend selectors
# ---------------------------------------------------------------------------


@router.get("/available-gps")
def available_gps(year: int = 2025):
    """Return the list of GP names available in the featured parquet."""
    df = get_laps_df(year)
    if df is None:
        return {"gps": []}
    return {"gps": sorted(df["GP_Name"].dropna().unique().tolist())}


@router.get("/available-drivers")
def available_drivers(gp: str, year: int = 2025):
    """Return driver codes for a specific GP in the featured parquet."""
    df = get_laps_df(year)
    if df is None:
        return {"drivers": []}
    subset = df[df["GP_Name"] == gp]
    return {"drivers": sorted(subset["Driver"].dropna().unique().tolist())}


@router.get("/lap-range")
def lap_range(gp: str, driver: str, year: int = 2025):
    """Return the min/max lap numbers for a driver in a GP."""
    df = get_laps_df(year)
    if df is None:
        return {"min_lap": 1, "max_lap": 1}
    subset = df[(df["GP_Name"] == gp) & (df["Driver"] == driver)]
    if subset.empty:
        return {"min_lap": 1, "max_lap": 1}
    return {
        "min_lap": int(subset["LapNumber"].min()),
        "max_lap": int(subset["LapNumber"].max()),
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


def _race_distance(race_dir: Path, gp_df: pd.DataFrame) -> tuple[int, int | None]:
    """Return the snapshot distance and the trusted schedule, when recorded."""
    try:
        metadata = json.loads((race_dir / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        metadata = None
    scheduled = metadata.get("scheduled_laps") if isinstance(metadata, dict) else None
    if type(scheduled) is int and scheduled > 0:
        return scheduled, scheduled
    return int(gp_df["LapNumber"].max()), None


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


@router.get("/lap-state")
def get_lap_state(
    gp: str,
    driver: str,
    lap: int,
    year: int = 2025,
):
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
    from fastapi import HTTPException as _HTTPExc

    def _lap_row(frame: Optional[pd.DataFrame]):
        """The driver's row for this lap in *frame*, or None when unavailable."""
        if frame is None:
            return None
        return frame[(frame["Driver"] == driver) & (frame["LapNumber"] == lap)]

    try:
        gp = validate_gp_name(gp)
        race_dir = _resolve_race_dir(year, gp)
        validate_radio_paths(year, gp)
    except InvalidGPError as exc:
        raise HTTPException(400, detail="Unknown GP or unavailable race path.") from exc
    df = get_laps_df(year)
    gp_df = df[df["GP_Name"] == _resolve_gp_key(set(df["GP_Name"]), gp)] if df is not None else None
    row = _lap_row(gp_df)
    raw_fallback = False

    if row is None or row.empty:
        full = _get_race_laps_df(year, gp)
        if full is not None:
            gp_df = full
            row = _lap_row(gp_df)
            raw_fallback = True

    if gp_df is None:
        raise _HTTPExc(503, detail=f"No data source for {gp} {year}")
    if row is None or row.empty:
        raise _HTTPExc(404, detail=f"No data for {driver} lap {lap} at {gp}")

    total_laps, scheduled_laps = _race_distance(race_dir, gp_df)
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
            "total_laps": total_laps,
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


# ---------------------------------------------------------------------------
# /pace — N25 XGBoost lap-time prediction + bootstrap CI
# ---------------------------------------------------------------------------


@router.post(
    "/pace",
    response_model=StrategyResponse,
    dependencies=[Depends(rate_limit("pace", capacity=20, per_minute=60))],
)
def predict_pace(request: PaceRequest):
    """Run the Pace Agent (N25) for a single lap."""
    try:
        from src.agents.pace_agent import run_pace_agent_from_state

        result = run_pace_agent_from_state(request.lap_state)
        return StrategyResponse(agent="pace", result=_to_dict(result))
    except (KeyError, TypeError, ValueError) as exc:
        raise _agent_error("pace", exc, status=422)
    except Exception as exc:
        raise _agent_error("pace", exc)


# ---------------------------------------------------------------------------
# /pace-range — batch pace predictions for a lap range (Model Lab chart)
# ---------------------------------------------------------------------------


@router.post(
    "/pace-range", dependencies=[Depends(rate_limit("pace-range", capacity=5, per_minute=10))]
)
def predict_pace_range(request: PaceRangeRequest):
    """Run Pace Agent across a lap range and return actual vs predicted."""

    from src.agents.pace_agent import run_pace_agent_from_state

    df = get_laps_df(request.year)
    if df is None:
        raise HTTPException(503, detail=f"No parquet for {request.year}")

    # Through the resolver: a GP arrives in whichever of its four spellings the caller
    # holds, and a bare mask 404s on data that is present — 'Miami Gardens' against a
    # frame that stores 'Miami' matches nothing. Loud rather than corrupting, but still
    # a route refusing a race it has.
    gp_df = df[
        df["GP_Name"] == _resolve_gp_key(set(df["GP_Name"].dropna().astype(str)), request.gp)
    ]
    if gp_df.empty:
        raise HTTPException(404, detail=f"GP '{request.gp}' not found")

    drv_df = gp_df[gp_df["Driver"] == request.driver].sort_values("LapNumber")
    if drv_df.empty:
        raise HTTPException(404, detail=f"Driver '{request.driver}' not found")

    drv_df = drv_df[
        (drv_df["LapNumber"] >= request.lap_start) & (drv_df["LapNumber"] <= request.lap_end)
    ]

    race_dir = _resolve_race_dir(request.year, request.gp)
    total_laps, scheduled_laps = _race_distance(race_dir, gp_df)
    weather_samples = _read_weather(race_dir)
    results = []

    for _, row in drv_df.iterrows():
        lap_num = int(row["LapNumber"])
        actual = float(row["LapTime_s"]) if not pd.isna(row.get("LapTime_s")) else None

        # Skip laps without a valid previous lap time (lap 1 of each stint)
        prev_lt = row.get("Prev_LapTime")
        if pd.isna(prev_lt) or (prev_lt is not None and prev_lt < 60):
            observed = _observed_laps(gp_df, lap_num, request.year)
            row = observed.loc[row.name]
            results.append(
                {
                    "lap": lap_num,
                    "actual": actual,
                    "pred": None,
                    "ci_p10": None,
                    "ci_p90": None,
                    "compound": str(row.get("Compound", "")),
                    "stint": int(row.get("Stint", 1)),
                }
            )
            continue

        # Build a minimal lap_state for this row
        lap_state = _build_lap_state_from_row(
            row,
            gp_df,
            request.gp,
            request.year,
            total_laps,
            weather_samples,
            scheduled_laps=scheduled_laps,
        )

        try:
            out = run_pace_agent_from_state(lap_state)
            results.append(
                {
                    "lap": lap_num,
                    "actual": actual,
                    "pred": out.lap_time_pred,
                    "ci_p10": out.ci_p10,
                    "ci_p90": out.ci_p90,
                    "compound": lap_state["driver"]["compound"],
                    "stint": lap_state["driver"]["stint"],
                }
            )
        except Exception as exc:
            logger.warning("Pace range skipped lap %s (%s)", lap_num, type(exc).__name__)
            results.append(
                {
                    "lap": lap_num,
                    "actual": actual,
                    "pred": None,
                    "ci_p10": None,
                    "ci_p90": None,
                    "compound": lap_state["driver"]["compound"],
                    "stint": lap_state["driver"]["stint"],
                }
            )

    return {"predictions": results, "count": len(results)}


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


def _build_lap_state_from_row(
    row,
    gp_df,
    gp: str,
    year: int,
    total_laps: int,
    weather_samples: pd.DataFrame | None = None,
    *,
    scheduled_laps: int | None = None,
) -> dict:
    """Build the canonical lap_state dict from a single parquet row."""

    def _s(val, default=0):
        if pd.isna(val):
            return default
        try:
            return val.item()
        except AttributeError:
            return val

    lap = int(row["LapNumber"])
    driver_code = str(row.get("Driver", ""))
    gp_df = _observed_laps(gp_df, lap, year)
    row = gp_df.loc[row.name]
    return {
        "lap_number": lap,
        "driver": {
            "driver": driver_code,
            "team": str(row.get("Team", "")),
            "lap_number": lap,
            "lap_time_s": float(_s(row.get("LapTime_s", 0))),
            "prev_lap_time": _prev_lap_time_for_row(row, gp_df, driver_code),
            "position": _safe_none(row.get("Position")),
            "compound": str(row.get("Compound", "")),
            "compound_id": int(_s(row.get("CompoundID", 0))),
            "tyre_life": _safe_none(row.get("TyreLife")),
            "stint": int(_s(row.get("Stint", 1))),
            "stint_baseline_tyre_life": _stint_baseline_tyre_life(
                gp_df,
                driver_code,
                row.get("Stint"),
            ),
            "fresh_tyre": bool(row.get("FreshTyre", False)),
            "speed_i1": float(_s(row.get("SpeedI1", 0))),
            "speed_i2": float(_s(row.get("SpeedI2", 0))),
            "speed_fl": float(_s(row.get("SpeedFL", 0))),
            "speed_st": float(_s(row.get("SpeedST", 0))),
            "fuel_load": _fuel_fraction(lap, scheduled_laps, row.get("FuelLoad")),
            # The twin of the producer above, and it had the same 0 default.
            # See there for why 0 is a findable value, and why the int stays.
            "driver_number": _int_or_none(row.get("DriverNumber")),
            "sector1_s": float(_s(row.get("Sector1_s", 0))),
            "sector2_s": float(_s(row.get("Sector2_s", 0))),
            "sector3_s": float(_s(row.get("Sector3_s", 0))),
        },
        "rivals": [],
        "weather": _lap_weather(row, weather_samples, range_defaults=True),
        "session_meta": {
            "gp_name": gp,
            "year": year,
            "driver": driver_code,
            "team": str(row.get("Team", "")),
            "total_laps": total_laps,
        },
    }


# ---------------------------------------------------------------------------
# /tire-range — TCN degradation across a lap range (Tyres agent-tab chart)
# ---------------------------------------------------------------------------


def _fastest_observed_lap(observed: pd.DataFrame) -> float:
    """Use the fastest available green lap, with the established timing fallback."""
    time_column = "LapTime_s" if "LapTime_s" in observed else "LapTime"
    if time_column not in observed:
        return 90.0
    times = observed[time_column]
    if "TrackStatus" in observed:
        green = observed["TrackStatus"].isin(("1", 1))
        if green.any():
            times = times.loc[green]
    if pd.api.types.is_timedelta64_dtype(times):
        times = times.dt.total_seconds()
    else:
        times = pd.to_numeric(times, errors="coerce")
    fastest = times.loc[times.gt(0) & times.lt(float("inf"))].min()
    return float(fastest) if pd.notna(fastest) else 90.0


@router.post(
    "/tire-range", dependencies=[Depends(rate_limit("tire-range", capacity=5, per_minute=10))]
)
def predict_tire_range(
    request: PaceRangeRequest,
    laps_df: pd.DataFrame = Depends(_require_laps_df),
):
    """Run the TireDegTCN across a lap range for the Tyres agent-tab chart.

    Returns, per lap in the window, the ACTUAL cumulative fuel-adjusted degradation
    (the parquet's `FuelAdjustedDegAbsolute`, i.e. the TCN's own training target)
    and the model's PREDICTED value (a deterministic forward pass over the stint up
    to that lap). Laps the featured parquet dropped (Safety Car / out laps) are
    simply absent from the series, so the lines break there rather than erroring.

    The tire agent is set up once (its `laps_df`/`session_meta`), then only the
    cheap deterministic predict path runs per lap — no per-lap MC Dropout.
    """
    import torch

    from src.agents.tire_agent import (
        TireAgentConfig,
        _compound_name_to_id,
        _get_default_tire_agent,
    )

    df = get_laps_df(request.year)
    if df is None:
        raise HTTPException(503, detail=f"No parquet for {request.year}")
    # Through the resolver: a GP arrives in whichever of its four spellings the caller
    # holds, and a bare mask 404s on data that is present — 'Miami Gardens' against a
    # frame that stores 'Miami' matches nothing. Loud rather than corrupting, but still
    # a route refusing a race it has.
    gp_df = df[
        df["GP_Name"] == _resolve_gp_key(set(df["GP_Name"].dropna().astype(str)), request.gp)
    ]
    if gp_df.empty:
        raise HTTPException(404, detail=f"GP '{request.gp}' not found")
    drv_df = gp_df[gp_df["Driver"] == request.driver].sort_values("LapNumber")
    if drv_df.empty:
        raise HTTPException(404, detail=f"Driver '{request.driver}' not found")
    drv_df = drv_df[
        (drv_df["LapNumber"] >= request.lap_start) & (drv_df["LapNumber"] <= request.lap_end)
    ]

    total_laps, _ = _race_distance(_resolve_race_dir(request.year, request.gp), gp_df)
    agent = copy(_get_default_tire_agent())

    # Set the agent up ONCE, directly (NO run_from_state → no LLM): fill laps_df +
    # session_meta exactly as run_from_state's setup does, then only the cheap
    # deterministic TCN forward runs per lap. Running the full agent per lap would
    # invoke the LLM (slow) and leaves the model in MC-train mode, which corrupts
    # the eval-mode prediction scale — the manual setup keeps the forward clean.
    team = str(drv_df.iloc[0].get("Team", "")) if not drv_df.empty else ""
    agent.session_meta = {
        # The TRAINED per-cluster constant, not this race's own mean lap time. N04 built
        # lap_time_vs_cluster_mean by subtracting one constant per CLUSTER (standard
        # deviation 0.0 within a cluster); a race's own mean is a different quantity that
        # happens to share the units. The two sibling builders in the parent repo were
        # corrected together and this third one was missed, which left the Tyres tab's TCN
        # chart running on a delta shifted by a mean of 6.14 s and up to 14.56 s.
        # `cluster_for`, not a raw `.get`: request.gp arrives in whichever of the four GP
        # spellings the caller holds, and the map is keyed by the parquet slug.
        "cluster_mean_lap_s": TireAgentConfig._TRAINED_CLUSTER_MEAN_LAP_S.get(
            agent.cfg.cluster_for(request.gp, 0), 0.0
        ),
        "total_laps": total_laps,
        "cluster_id": agent.cfg.cluster_for(request.gp, 0),
        "team_id": agent.cfg.team_id_map.get(team, 4),
        "year": request.year,
        "AirTemp": 28.0,
        "TrackTemp": 38.0,
        "Humidity": 50.0,
        "Rainfall": 0.0,
    }

    results = []
    for _, row in drv_df.iterrows():
        lap = int(row["LapNumber"])
        observed = _observed_laps(gp_df, lap, request.year)
        row = observed.loc[row.name]
        compound = str(row.get("Compound", ""))
        tyre_life = int(row["TyreLife"]) if not pd.isna(row.get("TyreLife")) else 0
        actual = (
            float(row["FuelAdjustedDegAbsolute"])
            if "FuelAdjustedDegAbsolute" in row.index
            and not pd.isna(row.get("FuelAdjustedDegAbsolute"))
            else None
        )

        pred = None
        try:
            agent.laps_df = _decision_weather_frame(observed, request.driver, lap, request.year)
            agent.session_meta["fastest_lap_s"] = _fastest_observed_lap(observed)
            compound_id = (
                compound
                if compound.startswith("C")
                else _compound_name_to_id(compound, request.gp, request.year)
            )
            # Feed the same stint/lap scope keys run_from_state sets, so the TCN window
            # is this driver's current stint up to this lap, not every stint on the
            # compound and not future laps (#449/#485). Set per lap since the loop walks
            # the stint forward.
            stint_key = f"{request.driver}_stint"
            stint_number = _int_or_none(row.get("Stint"))
            if stint_number is None:
                agent.session_meta.pop(stint_key, None)
            else:
                agent.session_meta[stint_key] = stint_number
            # _get_driver_stint matches this against the raw Compound column;
            # `compound_id` above is the separate, normalized model lookup key.
            agent.session_meta[f"{request.driver}_compound"] = (
                None if pd.isna(row.get("Compound")) else compound
            )
            agent.session_meta["current_lap"] = lap
            stint = agent._get_driver_stint(request.driver, tyre_life)
            if stint is not None and compound_id in agent.bundles:
                tensor = agent._build_stint_tensor(stint, compound_id, agent.session_meta)
                model = agent.bundles[compound_id]["model"]
                with torch.no_grad():
                    model.eval()
                    pred = float(model(tensor).item())
        except Exception as exc:  # noqa: BLE001 — a bad lap just leaves a gap, never a 500
            logger.warning("Tire range skipped lap %s (%s)", lap, type(exc).__name__)
            pred = None

        results.append(
            {
                "lap": lap,
                "actual": actual,
                "pred": pred,
                "compound": compound,
                "tyre_life": tyre_life,
            }
        )

    return {"predictions": results, "count": len(results)}


# ---------------------------------------------------------------------------
# /tire — N26 TireDegTCN + MC Dropout cliff estimation
# ---------------------------------------------------------------------------


@router.post(
    "/tire",
    response_model=StrategyResponse,
    dependencies=[
        Depends(rate_limit("tire", capacity=20, per_minute=60)),
        Depends(_require_strategy_provider),
    ],
)
def predict_tire(
    request: TireRequest,
    laps_df: pd.DataFrame = Depends(_require_laps_df),
):
    """Run the Tire Agent (N26) for a single lap."""
    try:
        from src.agents.tire_agent import run_tire_agent_from_state

        result = run_tire_agent_from_state(
            request.lap_state, _scope_to_race(laps_df, request.lap_state)
        )
        return StrategyResponse(agent="tire", result=_to_dict(result))
    except (KeyError, TypeError, ValueError) as exc:
        raise _agent_error("tire", exc, status=422)
    except HTTPException:
        raise
    except Exception as exc:
        raise _agent_error("tire", exc)


# ---------------------------------------------------------------------------
# /situation — N27 LightGBM overtake + SC probability
# ---------------------------------------------------------------------------


@router.post(
    "/situation",
    response_model=StrategyResponse,
    dependencies=[
        Depends(rate_limit("situation", capacity=20, per_minute=60)),
        Depends(_require_strategy_provider),
    ],
)
def predict_situation(
    request: SituationRequest,
    laps_df: pd.DataFrame = Depends(_require_laps_df),
):
    """Run the Race Situation Agent (N27) for a single lap."""
    try:
        from src.agents.race_situation_agent import run_race_situation_agent_from_state

        result = run_race_situation_agent_from_state(
            request.lap_state, _scope_to_race(laps_df, request.lap_state)
        )
        return StrategyResponse(agent="situation", result=_to_dict(result))
    except (KeyError, TypeError, ValueError) as exc:
        raise _agent_error("situation", exc, status=422)
    except HTTPException:
        raise
    except Exception as exc:
        raise _agent_error("situation", exc)


# ---------------------------------------------------------------------------
# /pit — N28 quantile stop duration + N16 undercut predictor
# ---------------------------------------------------------------------------


@router.post(
    "/pit",
    response_model=StrategyResponse,
    dependencies=[
        Depends(rate_limit("pit", capacity=20, per_minute=60)),
        Depends(_require_strategy_provider),
    ],
)
def predict_pit(
    request: PitRequest,
    laps_df: pd.DataFrame = Depends(_require_laps_df),
):
    """Run the Pit Strategy Agent (N28) for a single lap."""
    try:
        from src.agents.pit_strategy_agent import run_pit_strategy_agent_from_state

        result = run_pit_strategy_agent_from_state(
            request.lap_state, _scope_to_race(laps_df, request.lap_state)
        )
        return StrategyResponse(agent="pit", result=_to_dict(result))
    except (KeyError, TypeError, ValueError) as exc:
        raise _agent_error("pit", exc, status=422)
    except HTTPException:
        raise
    except Exception as exc:
        raise _agent_error("pit", exc)


# ---------------------------------------------------------------------------
# /radio — N29 RoBERTa sentiment + SetFit intent + BERT NER + RCM parser
# ---------------------------------------------------------------------------


@router.post(
    "/radio",
    response_model=StrategyResponse,
    dependencies=[
        Depends(rate_limit("radio", capacity=20, per_minute=60)),
        Depends(_require_strategy_provider),
    ],
)
def analyze_radio(
    request: RadioRequest,
    laps_df: pd.DataFrame = Depends(_require_laps_df),
):
    """Run the Radio Agent (N29) for a single lap."""
    try:
        from src.agents.radio_agent import (
            RadioMessage,
            RCMEvent,
            run_radio_agent_from_state,
        )

        radio_msgs = [RadioMessage(**m) for m in request.radio_msgs]
        rcm_events = [RCMEvent(**e) for e in request.rcm_events]

        lap_state = {
            **request.lap_state,
            "lap": request.lap_state.get("lap_number", 0),
            "radio_msgs": radio_msgs,
            "rcm_events": rcm_events,
        }

        result = run_radio_agent_from_state(lap_state, _scope_to_race(laps_df, lap_state))
        return StrategyResponse(agent="radio", result=_to_dict(result))
    except (KeyError, TypeError, ValueError) as exc:
        raise _agent_error("radio", exc, status=422)
    except HTTPException:
        raise
    except Exception as exc:
        raise _agent_error("radio", exc)


# ---------------------------------------------------------------------------
# /rag — N30 Qdrant retrieval + LLM synthesis for regulation questions
# ---------------------------------------------------------------------------


@router.post(
    "/rag",
    response_model=StrategyResponse,
    dependencies=[
        Depends(rate_limit("rag", capacity=5, per_minute=10)),
        Depends(_require_strategy_provider),
    ],
)
def query_rag(request: RagRequest):
    """Run the RAG Agent (N30) to answer a regulation question."""
    try:
        from backend.mcp_tools import _normalize_year

        from src.agents.rag_agent import run_rag_agent

        year = _normalize_year(request.year) if request.year is not None else None
        result = run_rag_agent(request.question, year=year)
        return StrategyResponse(agent="rag", result=_to_dict(result))
    except (KeyError, TypeError, ValueError) as exc:
        raise _agent_error("rag", exc, status=422)
    except Exception as exc:
        raise _agent_error("rag", exc)


# ---------------------------------------------------------------------------
# Safety-Car context — RCM events for the analysed lap
# ---------------------------------------------------------------------------
# The orchestrator only recommends PIT_NOW under a Safety Car when the
# SAFETY_CAR_DEPLOYED race-control message reaches the Race Situation agent (N27),
# which then flips sc_currently_active -> forces sc_prob_3lap=1.0 -> routes the pit
# + RAG agents (RCMContextResolver, thesis 6.3). A "SAFETY CAR DEPLOYED" message is
# a one-shot row at the deploy lap, so a single-lap run several laps into the
# neutralisation would miss it. This mirrors the arcade/CLI exactly: replay every
# lap's RCM window in order through a stateful RaceControlStateTracker and re-assert
# (inject a synthetic event) on laps that carry no fresh message. RCM only — no
# Whisper / radio transcription (disable_transcription keeps it out of the request
# path; radio_msgs, which feed only N29, stay empty as before).

_RADIO_RUNNER_CACHE: Dict[tuple, Any] = {}


def _get_radio_runner(year: int, gp: str, laps_df: pd.DataFrame):
    """A transcription-disabled RadioPipelineRunner for (year, gp), or None.

    Cached per (year, gp). `disable_transcription` keeps Whisper out of the
    request path — only the pre-parsed rcm.parquet is needed for the SC override.
    A missing corpus degrades to None (no RCM), never an error.
    """
    gp = validate_gp_name(gp)
    validate_radio_paths(year, gp)
    key = (year, gp)
    if key in _RADIO_RUNNER_CACHE:
        return _RADIO_RUNNER_CACHE[key]
    runner = None
    try:
        from src.nlp.radio_runner import RadioPipelineRunner

        runner = RadioPipelineRunner(
            year=year,
            gp_name=gp,
            laps_df=laps_df,
            data_root=get_data_root(),
            disable_transcription=True,
        )
    except Exception as exc:  # noqa: BLE001 - corpus is optional; degrade to no RCM
        logger.warning("Radio/RCM corpus unavailable (%s)", type(exc).__name__)
    _RADIO_RUNNER_CACHE[key] = runner
    return runner


def _rcm_events_for_lap(
    year: int, gp: str, laps_df: pd.DataFrame, lap: int
) -> List[Dict[str, Any]]:
    """RCM events active at *lap*, replaying the stateful SC tracker from lap 1.

    Returns the lap's own RCM rows plus a synthetic SAFETY CAR DEPLOYED when a
    neutralisation is still in force but this lap carried no fresh message
    (mirrors ``src/arcade/strategy.py``). Empty list when the corpus is missing.
    """
    runner = _get_radio_runner(year, gp, laps_df)
    if runner is None:
        return []
    from src.nlp.rcm_state import RaceControlStateTracker

    tracker = RaceControlStateTracker()
    rcm_at_lap: List[Dict[str, Any]] = []
    for n in range(1, lap + 1):
        _radios, rcm = runner.radios_for_lap(n)
        tracker.ingest(n, rcm)
        if n == lap:
            rcm_at_lap = list(rcm)
    if tracker.should_inject(lap):
        rcm_at_lap.append(tracker.synthetic_event())
    return rcm_at_lap


# ---------------------------------------------------------------------------
# /recommend — N31 full orchestrator (all sub-agents + MC simulation + LLM)
# ---------------------------------------------------------------------------


@router.post(
    "/recommend",
    response_model=StrategyResponse,
    dependencies=[
        Depends(rate_limit("recommend", capacity=5, per_minute=10)),
        Depends(_require_strategy_provider),
    ],
)
def recommend_strategy(
    request: RecommendRequest,
    laps_df: pd.DataFrame = Depends(_require_laps_df),
):
    """Run the full Strategy Orchestrator (N31) for a single lap."""
    try:
        from backend.utils.race_state_builder import build_race_state

        from src.agents.strategy_orchestrator import run_strategy_orchestrator_from_state

        # Safety-Car override: when the caller didn't supply RCM events, load them
        # for this lap so an active Safety Car reaches N27 (arcade parity — without
        # this the orchestrator never sees the neutralisation and stays out).
        gp = request.gp_name or request.lap_state.get("session_meta", {}).get("gp_name", "")

        rcm_events = request.rcm_events
        if rcm_events is None:
            lap = int(request.lap_state.get("lap_number", 0) or 0)
            if gp and lap:
                rcm_events = _rcm_events_for_lap(request.year, gp, laps_df, lap)

        # Scope the frame to THIS race before the agents see it (#429). The cached
        # parquet holds the whole season, and every agent lookup that takes it
        # (_get_lap_row, _get_position_map, _get_undercut_candidates,
        # _get_driver_stint, the SC feature builder) filters by Driver/LapNumber but
        # NOT by GP — so they silently resolved to whichever race sorted first or
        # last in the file. Measured before this filter: the lap-7 position map came
        # from Zandvoort and PIA's lap-7 row from Barcelona, while analysing Lusail.
        # Every one of those lookups wants the single race, so one filter here fixes
        # them all without touching the agents.
        #
        # Through the shared helper rather than the raw `==` this used to be. A bare mask
        # neither resolves the four spellings of a GP name — 'Miami Gardens' against a
        # frame that stores 'Miami' matches nothing — nor guards the result, so an
        # unresolved name handed the agents an EMPTY frame, which is worse than the
        # unscoped one this filter exists to replace.
        # `gp` first, mirroring the old `request.gp_name or session_meta` precedence: the
        # request carries an explicit field and reading only the lap_state would drop a
        # documented input, handing the season back to the agents for any caller that
        # fills the field but not the meta.
        race_laps_df = _scope_to_race(laps_df, request.lap_state, gp_name=gp or None)

        race_state = build_race_state(
            request.lap_state,
            gap_ahead_s=request.gap_ahead_s,
            pace_delta_s=request.pace_delta_s,
            risk_tolerance=request.risk_tolerance,
            radio_msgs=request.radio_msgs,
            rcm_events=rcm_events,
            rival=request.rival,
        )

        result = run_strategy_orchestrator_from_state(
            race_state=race_state,
            laps_df=race_laps_df,
            lap_state=request.lap_state,
        )
        return StrategyResponse(agent="orchestrator", result=_to_dict(result))
    except (KeyError, TypeError, ValueError) as exc:
        raise _agent_error("orchestrator", exc, status=422)
    except HTTPException:
        raise
    except Exception as exc:
        raise _agent_error("orchestrator", exc)


# ---------------------------------------------------------------------------
# Radio corpus endpoints — query pre-built radio data from parquet
# ---------------------------------------------------------------------------


def _driver_number_to_code(year: int = 2025) -> dict:
    """Build a {driver_number: 'VER'} mapping from the featured parquet."""
    df = get_laps_df(year)
    if df is None:
        return {}
    mapping = df[["DriverNumber", "Driver"]].drop_duplicates()
    return dict(zip(mapping["DriverNumber"].astype(int), mapping["Driver"]))


_RADIO_CORPUS_CACHE: Dict[tuple, pd.DataFrame] = {}


def _get_radio_corpus(year: int, slug: str) -> Optional[pd.DataFrame]:
    """The radio parquet for one race, or None when the corpus is absent."""
    slug = resolve_radio_slug(slug)
    path = contained_data_path("processed", "race_radios", str(year), slug, "radios.parquet")
    key = (year, slug, path)
    if key in _RADIO_CORPUS_CACHE:
        return _RADIO_CORPUS_CACHE[key]

    if not path.is_file():
        return None
    frame = pd.read_parquet(path)
    _RADIO_CORPUS_CACHE[key] = frame
    return frame


def _legacy_radio_key(row: pd.Series, year: int, slug: str) -> str:
    path = row.get("audio_path")
    if not isinstance(path, str) or not path:
        return ""
    relative = PureWindowsPath(path)
    if relative.anchor or ".." in relative.parts or ":" in path:
        return ""
    return relative.as_posix()


def _legacy_radio_transcripts(path: Path) -> dict:
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        logger.warning("Transcript cache unreadable (%s)", type(exc).__name__)
        return {}
    if not isinstance(entries, dict):
        return {}
    return {
        key.replace("\\", "/"): value
        for key, value in entries.items()
        if isinstance(value, dict) and isinstance(value.get("text"), str) and value["text"].strip()
    }


def _radio_transcript_lookup(
    year: int, slug: str
) -> tuple[Callable[[pd.Series, int, str], str], dict]:
    """Read the contained per-race cache again so new transcripts are visible."""
    slug = resolve_radio_slug(slug)
    path = contained_data_path("processed", "radio_nlp", str(year), slug, "transcripts.json")
    try:
        import src.f1_strat_manager.radio_cache as radio_cache
    except ModuleNotFoundError as exc:
        if exc.name != "src.f1_strat_manager.radio_cache":
            raise
        return _legacy_radio_key, _legacy_radio_transcripts(path)
    return radio_cache.radio_key, radio_cache.read_transcripts(path, year, slug)


@router.get("/radio-available-gps")
def radio_available_gps(year: int = 2025):
    """Return GP names that have a radio corpus for the given year."""
    try:
        corpus = contained_data_path("processed", "race_radios", str(year))
    except InvalidGPError as exc:
        raise HTTPException(400, detail="Radio data path is unavailable.") from exc
    if not corpus.is_dir():
        return {"gps": []}

    # Invert slug map to translate on-disk slugs back to friendly names
    slug_to_gp = {v: k for k, v in COUNTRY_SLUG_BY_GP.items()}
    # Deduplicate (Montreal/Montréal both map to canada)
    seen = {}
    slugs = []
    for entry in corpus.iterdir():
        try:
            contained_entry = contained_data_path("processed", "race_radios", str(year), entry.name)
        except InvalidGPError:
            continue
        if contained_entry.is_dir():
            slugs.append(entry.name)
    for slug in sorted(slugs):
        friendly = slug_to_gp.get(slug, slug.replace("_", " ").title())
        if friendly not in seen:
            seen[friendly] = slug
    return {"gps": sorted(seen.keys())}


@router.get("/radio-laps")
def radio_laps(gp: str, year: int = 2025, driver: Optional[str] = None):
    """Return drivers and their laps that have radio messages.

    If *driver* is provided (3-letter code, e.g. 'VER'), only that driver's
    laps are returned.  Otherwise all drivers with radio are listed.
    """
    try:
        slug = validate_radio_paths(year, gp)
    except ValueError as exc:
        raise HTTPException(400, detail="Unknown GP or unavailable radio path.") from exc

    rdf = _get_radio_corpus(year, slug)
    if rdf is None:
        return {"drivers": []}

    drv_map = _driver_number_to_code(year)
    radio_key, transcripts = _radio_transcript_lookup(year, slug)

    # Optionally filter by driver code
    if driver:
        # Find the driver_number for this code
        code_to_num = {v: k for k, v in drv_map.items()}
        drv_num = code_to_num.get(driver)
        if drv_num is not None:
            rdf = rdf[rdf["driver_number"] == drv_num]
        else:
            return {"drivers": []}

    result = []
    for drv_num, grp in rdf.groupby("driver_number"):
        code = drv_map.get(int(drv_num), f"#{drv_num}")
        laps_data = []
        for _, row in grp.sort_values("lap_number").iterrows():
            audio_key = radio_key(row, year, slug)
            tx = transcripts.get(audio_key, {}) if audio_key else {}
            laps_data.append(
                {
                    "lap": int(row["lap_number"]),
                    "text": tx.get("text", ""),
                    "has_transcript": bool(tx.get("text")),
                    "audio_path": audio_key,
                }
            )
        result.append({"driver": code, "driver_number": int(drv_num), "laps": laps_data})

    result.sort(key=lambda d: d["driver"])
    return {"drivers": result}


@router.get("/radio-transcript")
def radio_transcript(gp: str, driver: str, lap: int, year: int = 2025):
    """Return the transcript text for a specific driver/lap radio message."""
    try:
        slug = validate_radio_paths(year, gp)
    except ValueError as exc:
        raise HTTPException(400, detail="Unknown GP or unavailable radio path.") from exc

    rdf = _get_radio_corpus(year, slug)
    if rdf is None:
        raise HTTPException(404, detail=f"No radio corpus for {gp} {year}")

    drv_map = _driver_number_to_code(year)
    code_to_num = {v: k for k, v in drv_map.items()}
    drv_num = code_to_num.get(driver)

    if drv_num is None:
        raise HTTPException(404, detail=f"Driver {driver} not found")

    rows = rdf[(rdf["driver_number"] == drv_num) & (rdf["lap_number"] == lap)]
    if rows.empty:
        raise HTTPException(404, detail=f"No radio for {driver} at lap {lap}")

    radio_key, transcripts = _radio_transcript_lookup(year, slug)

    results = []
    for _, row in rows.iterrows():
        audio_key = radio_key(row, year, slug)
        tx = transcripts.get(audio_key, {}) if audio_key else {}
        results.append(
            {
                "driver": driver,
                "lap": lap,
                "text": tx.get("text", "[no transcript available]"),
                "duration_s": tx.get("duration_s"),
                "audio_path": audio_key,
            }
        )

    return {"messages": results}


# ---------------------------------------------------------------------------
# Simulation streaming endpoint \u2014 /api/v1/strategy/simulate
# ---------------------------------------------------------------------------


class SimulateRequest(BaseModel):
    """Inputs for a streamed race simulation run.

    Mirrors the ``SimConfig`` dataclass in the simulation service; we keep a
    Pydantic equivalent here so FastAPI can validate and document the payload
    without importing the service module at schema-generation time.
    """

    year: int = Field(2025, ge=2023, le=2025)
    gp: str
    driver: str
    team: str
    driver2: Optional[str] = Field(
        None, description="Optional rival driver code accepted for compatibility and ignored."
    )
    lap_range: Optional[tuple[int, int]] = None
    risk_tolerance: float = Field(0.5, ge=0.0, le=1.0)
    no_llm: bool = False
    profile: Literal["rich", "fast"] = Field(
        "rich", description="Online synthesis policy. no_llm overrides this selection."
    )
    provider: Optional[str] = Field(
        None,
        pattern="^(lmstudio|openai|chatgpt)$",
        description="Provider assertion for LLM runs. It must match the backend configuration.",
    )
    interval_s: float = Field(0.0, ge=0.0, le=10.0)

    @field_validator("provider", mode="before")
    @classmethod
    def ignore_provider_when_disabled(cls, value: Any, info: ValidationInfo) -> Any:
        """Skip provider validation when the request disables inference."""
        return None if info.data.get("no_llm") else value


@router.post(
    "/simulate",
    dependencies=[Depends(rate_limit("simulate", capacity=3, per_minute=3))],
    responses={
        409: {"description": "The requested provider differs from the backend process provider."},
        503: {"description": "The backend requires an explicit provider for LLM simulations."},
    },
)
def simulate(req: SimulateRequest):
    """Stream per-lap strategy decisions as Server-Sent Events.

    Each event is a JSON blob in the ``data: ...\\n\\n`` SSE frame format. The
    stream begins with a single ``start`` event, then emits one ``lap`` (or
    ``error``) event per processed lap, and closes with a ``summary``. A
    heartbeat comment is sent every 15 lap events so long runs survive proxy
    idle timeouts.
    """
    try:
        provider = resolve_simulation_provider(req.provider, no_llm=req.no_llm)
        _resolve_race_dir(req.year, req.gp)
        validate_radio_paths(req.year, req.gp)
        from backend.services.simulation import SimConfig, simulate_race

        config = SimConfig(**req.model_dump(exclude={"provider"}), provider=provider)
        simulation = simulate_race(config)
    except ProviderConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ProviderConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InvalidGPError as exc:
        raise HTTPException(400, detail="Unknown GP or unavailable race path.") from exc

    def event_stream():
        lap_count = 0
        try:
            for event in simulation:
                yield f"data: {json.dumps(event, default=str)}\n\n"
                if event.get("type") == "lap":
                    lap_count += 1
                    if lap_count % 15 == 0:
                        yield ":\n\n"
        except Exception as exc:
            logger.error("Simulation stream failed (%s)", type(exc).__name__)
            err = {"type": "error", "data": {"lap": 0, "message": INTERNAL_ERROR}}
            yield f"data: {json.dumps(err)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")
