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
import math
import sys
from collections.abc import AsyncGenerator, Callable
from copy import copy
from pathlib import Path, PureWindowsPath
from threading import Event
from typing import Any, Dict, Generic, List, Literal, Optional, TypeVar

import pandas as pd
from anyio import CancelScope

# ---------------------------------------------------------------------------
# Repo-root injection — `src/agents/` must be importable from here
# ---------------------------------------------------------------------------
from backend.core.config import (
    ProviderConfigurationError,
    ProviderConflictError,
    configured_strategy_provider,
)
from backend.core.gp_paths import (
    InvalidGPError,
    contained_data_path,
    resolve_race_dir,
    resolve_radio_slug,
    validate_gp_name,
    validate_radio_paths,
)
from backend.core.paths import get_repo_root
from backend.core.public_errors import (
    DATA_ERROR,
    INTERNAL_ERROR,
    StrategySelectionNotFound,
    StrategySelectionUnavailable,
)
from backend.core.rate_limit import rate_limit
from backend.core.streaming import DisconnectAwareStreamingResponse, sse_frame
from backend.models.http_responses import ValidationFailure, ValidationIssue, public_errors, streaming_content
from backend.models.strategy_responses import (
    DriverCodesResponse,
    LapRangeResponse,
    LapStateResponse,
    PacePoint,
    RadioLapsResponse,
    RadioTranscriptsResponse,
    RangeResponse,
    RecommendationResult,
    TirePoint,
)
from backend.models.telemetry_responses import GPsResponse
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from starlette.concurrency import iterate_in_threadpool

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
    if request.method != "POST":
        year_value = request.query_params.get("year", 2025)
        year_location = ("query", "year")
    elif "year" in payload:
        year_value = payload["year"]
        year_location = ("body", "year")
    else:
        year_value = session_meta.get("year", 2025)
        year_location = ("body", "lap_state", "session_meta", "year")

    try:
        year = _SEASON_YEAR.validate_python(year_value)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        raise RequestValidationError(
            [{**error, "loc": (*year_location, *error["loc"])} for error in errors]
        ) from exc

    try:
        for gp in supplied_gps:
            resolve_race_dir(year, gp)
            validate_radio_paths(year, gp)
    except (InvalidGPError, TypeError, ValueError) as exc:
        raise HTTPException(400, detail="Unknown GP or unavailable race path.") from exc


router = APIRouter(
    prefix="/strategy",
    tags=["strategy"],
    dependencies=[Depends(_validate_gp_boundary)],
    responses=public_errors(400),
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


_SEASON_YEAR = TypeAdapter(int)


class LapStateRequest(BaseModel):
    """Request containing the lap and, optionally, its source season."""

    lap_state: Dict[str, Any]

    @field_validator("lap_state")
    @classmethod
    def _validate_season(cls, lap_state: dict[str, Any]) -> dict[str, Any]:
        cls._state_year(lap_state)
        return lap_state

    @staticmethod
    def _state_year(lap_state: dict[str, Any]) -> int:
        metadata = lap_state.get("session_meta") or {}
        if not isinstance(metadata, dict):
            raise ValueError("session_meta must be an object")
        return _SEASON_YEAR.validate_python(metadata.get("year", 2025))

    @property
    def season_year(self) -> int:
        """Return the validated historical season for lookups."""
        return self._state_year(self.lap_state)


class PaceRequest(LapStateRequest):
    """Request body for the /pace endpoint (N25 XGBoost lap-time prediction)."""


class TireRequest(LapStateRequest):
    """Request body for the /tire endpoint (N26 TireDegTCN cliff estimation)."""


class SituationRequest(LapStateRequest):
    """Request body for the /situation endpoint (N27 overtake + SC probability)."""


class PitRequest(LapStateRequest):
    """Request body for the /pit endpoint (N28 stop duration + N16 undercut)."""


class RadioRequest(LapStateRequest):
    """
    Request body for the /radio endpoint (N29 NLP pipeline + RCM parser).

    radio_msgs and rcm_events must be lists of plain dicts matching the
    RadioMessage / RCMEvent field names respectively.
    """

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


class RecommendRequest(LapStateRequest):
    """
    Request body for the full orchestrator endpoint (/recommend).

    Accepts the raw lap_state dict produced by RaceStateManager.  The
    endpoint derives RaceState from it internally so the caller does not
    need to know the RaceState schema.
    """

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

    @property
    def season_year(self) -> int:
        """Keep an explicitly supplied season authoritative for legacy callers."""
        if "year" in self.model_fields_set:
            return self.year
        return self._state_year(self.lap_state)


# ---------------------------------------------------------------------------
# Typed result models — self-documenting Swagger schemas per agent
# ---------------------------------------------------------------------------


class AgentResult(BaseModel):
    """A public agent result that preserves additional producer fields."""

    model_config = ConfigDict(extra="allow")


class PaceResult(AgentResult):
    """N25 Pace Agent output."""

    lap_time_pred: float
    delta_vs_prev: float
    delta_vs_median: float | None
    ci_p10: float
    ci_p90: float
    reasoning: str = ""

    @field_validator("delta_vs_median")
    @classmethod
    def _missing_median_as_null(cls, value: float | None) -> float | None:
        """The pace model uses NaN when a historical comparison is unavailable."""
        return value if value is not None and math.isfinite(value) else None


class TireResult(AgentResult):
    """N26 Tire Agent output."""

    compound: str
    current_tyre_life: int
    deg_rate: float
    laps_to_cliff_p10: float
    laps_to_cliff_p50: float
    laps_to_cliff_p90: float
    warning_level: str
    reasoning: str = ""
    gp_name: str = ""
    cumulative_deg_s: float | None = None
    deg_cost_s: float | None = None


class SituationResult(AgentResult):
    """N27 Race Situation Agent output."""

    # Nullable because N11 has a domain and N27 now says so: the model was trained only on
    # pairs within 2.5 s and returns None beyond it, which is 43.1% of real
    # position-adjacent pairs in 2025.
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
    sc_currently_active: bool = False
    vsc_active: bool = False


class PitResult(AgentResult):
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


class RadioResult(AgentResult):
    """N29 Radio Agent output."""

    radio_events: list = Field(default_factory=list)
    rcm_events: list = Field(default_factory=list)
    alerts: list = Field(default_factory=list)
    reasoning: str = ""
    corrections: list = Field(default_factory=list)


class RagResult(AgentResult):
    """N30 RAG Agent output."""

    question: str = ""
    answer: str = ""
    articles: List[str] = Field(default_factory=list)
    chunks: list[dict[str, Any]] = Field(default_factory=list)
    citation_violations: list[str] = Field(default_factory=list)


Result = TypeVar("Result", bound=BaseModel)


class StrategyResponse(BaseModel, Generic[Result]):
    """Typed envelope returned by the strategy agent endpoints."""

    agent: str
    result: Result


# ---------------------------------------------------------------------------
# Structured error helper
# ---------------------------------------------------------------------------


class StrategyError(BaseModel):
    """Structured error payload for strategy endpoints."""

    error: str
    agent: str
    detail: str


class StrategyValidationFailure(BaseModel):
    """Either invalid HTTP request fields or an agent input error."""

    detail: list[ValidationIssue] | StrategyError


class StrategyExecutionFailure(BaseModel):
    """A safe execution failure in a strategy agent."""

    detail: StrategyError | str


def _strategy_errors(*codes: int) -> dict:
    return public_errors(*codes) | {
        422: {"model": StrategyValidationFailure, "description": "Invalid strategy input."},
        500: {"model": StrategyExecutionFailure, "description": "The strategy agent failed."},
    }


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
# Shared strategy data and serialization
# ---------------------------------------------------------------------------

from backend.services import strategy_data  # noqa: E402
from backend.services.radio_context import _rcm_events_for_lap  # noqa: E402
from backend.services.strategy_data import (  # noqa: E402
    _decision_weather_frame,
    _fuel_fraction,
    _int_or_none,
    _lap_weather,
    _observed_laps,
    _prev_lap_time_for_row,
    _race_frame,
    _read_weather,
    _resolve_race_dir,
    _safe_none,
    _scheduled_laps,
    _scope_to_race,
    _stint_baseline_tyre_life,
)
from backend.utils.laps_cache import get_laps_df  # noqa: E402
from backend.utils.laps_cache import require_laps_df as _require_laps_df  # noqa: E402
from backend.utils.serialization import agent_output_to_dict as _to_dict  # noqa: E402

from src.f1_strat_manager.gp_slugs import COUNTRY_SLUG_BY_GP  # noqa: E402

# ---------------------------------------------------------------------------
# Helper GET endpoints — parquet metadata for frontend selectors
# ---------------------------------------------------------------------------


def _strategy_selection(selector: Callable[..., dict], *args: Any) -> dict:
    try:
        return selector(*args)
    except StrategySelectionUnavailable as exc:
        raise HTTPException(503, detail=str(exc)) from exc
    except StrategySelectionNotFound as exc:
        raise HTTPException(404, detail=str(exc)) from exc


@router.get(
    "/available-gps", operation_id="available_strategy_gps", response_model=GPsResponse,
    responses=public_errors(503, 500),
)
def available_gps(year: int = 2025):
    return _strategy_selection(strategy_data.available_gps, year)


@router.get(
    "/available-drivers", operation_id="available_strategy_drivers", response_model=DriverCodesResponse,
    responses=public_errors(400, 404, 503, 500),
)
def available_drivers(gp: str, year: int = 2025):
    return _strategy_selection(strategy_data.available_drivers, gp, year)


@router.get(
    "/lap-range", operation_id="get_strategy_lap_range", response_model=LapRangeResponse,
    responses=public_errors(400, 404, 503, 500),
)
def lap_range(gp: str, driver: str, year: int = 2025):
    return _strategy_selection(strategy_data.lap_range, gp, driver, year)


@router.get(
    "/lap-state", operation_id="get_strategy_lap_state", response_model=LapStateResponse,
    responses=public_errors(400, 404, 503, 500),
    response_model_exclude_unset=True,
)
def get_lap_state(
    gp: str,
    driver: str,
    lap: int,
    year: int = 2025,
):
    """Return the shared historical lap snapshot used for strategy inference."""
    try:
        return strategy_data.get_lap_state(gp, driver, lap, year)
    except InvalidGPError as exc:
        raise HTTPException(400, detail="Unknown GP or unavailable race path.") from exc
    except strategy_data.LapStateUnavailable as exc:
        raise HTTPException(503, detail=str(exc)) from exc
    except strategy_data.LapStateNotFound as exc:
        raise HTTPException(404, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# /pace — N25 XGBoost lap-time prediction + bootstrap CI
# ---------------------------------------------------------------------------


@router.post(
    "/pace",
    operation_id="predict_pace",
    response_model=StrategyResponse[PaceResult],
    response_model_exclude_unset=True,
    responses=_strategy_errors(429),
    dependencies=[Depends(rate_limit("pace", capacity=20, per_minute=60))],
)
def predict_pace(request: PaceRequest):
    """Run the Pace Agent (N25) for a single lap."""
    try:
        from src.agents.pace_agent import run_pace_agent_from_state

        result = run_pace_agent_from_state(request.lap_state)
        return {"agent": "pace", "result": _to_dict(result)}
    except (KeyError, TypeError, ValueError) as exc:
        raise _agent_error("pace", exc, status=422)
    except Exception as exc:
        raise _agent_error("pace", exc)


# ---------------------------------------------------------------------------
# /pace-range — batch pace predictions for a lap range (Model Lab chart)
# ---------------------------------------------------------------------------


@router.post(
    "/pace-range",
    operation_id="predict_pace_range",
    response_model=RangeResponse[PacePoint],
    responses=public_errors(400, 404, 429, 503, 500),
    dependencies=[Depends(rate_limit("pace-range", capacity=5, per_minute=10))],
)
def predict_pace_range(request: PaceRangeRequest):
    """Run Pace Agent across a lap range and return actual vs predicted."""

    from src.agents.pace_agent import run_pace_agent_from_state

    df = get_laps_df(request.year)
    if df is None:
        raise HTTPException(503, detail=f"No parquet for {request.year}")

    gp = validate_gp_name(request.gp, year=request.year)
    gp_df = _race_frame(df, gp)
    if gp_df.empty:
        raise HTTPException(404, detail=f"GP '{request.gp}' not found")

    driver_history = gp_df.loc[gp_df["Driver"] == request.driver]
    if driver_history.empty:
        raise HTTPException(404, detail=f"Driver '{request.driver}' not found")

    drv_df = driver_history.loc[
        driver_history["LapNumber"].between(request.lap_start, request.lap_end)
    ].sort_values("LapNumber")

    race_dir = _resolve_race_dir(request.year, gp)
    scheduled_laps = _scheduled_laps(race_dir, request.year, gp)
    weather_samples = _read_weather(race_dir)
    results = []

    for _, row in drv_df.iterrows():
        lap_num = int(row["LapNumber"])
        actual = float(row["LapTime_s"]) if not pd.isna(row.get("LapTime_s")) else None

        # Skip laps without a valid previous lap time (lap 1 of each stint)
        prev_lt = row.get("Prev_LapTime")
        if pd.isna(prev_lt) or (prev_lt is not None and prev_lt < 60):
            observed = _observed_laps(driver_history, lap_num, request.year)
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

        # Pace only uses the selected driver's history. Keep its full prefix for
        # the previous-lap anchor and stint baseline at each decision cutoff.
        lap_state = _build_lap_state_from_row(
            row,
            driver_history,
            gp,
            request.year,
            scheduled_laps or lap_num,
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


def _range_season_laps(request: PaceRangeRequest) -> pd.DataFrame:
    """Load the range request's validated season once."""
    return _require_laps_df(request.year)


@router.post(
    "/tire-range",
    operation_id="predict_tire_range",
    response_model=RangeResponse[TirePoint],
    responses=public_errors(400, 404, 429, 503, 500),
    dependencies=[Depends(rate_limit("tire-range", capacity=5, per_minute=10))],
)
def predict_tire_range(
    request: PaceRangeRequest,
    laps_df: pd.DataFrame = Depends(_range_season_laps),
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

    gp = validate_gp_name(request.gp, year=request.year)
    gp_df = _race_frame(laps_df, gp)
    if gp_df.empty:
        raise HTTPException(404, detail=f"GP '{request.gp}' not found")
    drv_df = gp_df[gp_df["Driver"] == request.driver].sort_values("LapNumber")
    if drv_df.empty:
        raise HTTPException(404, detail=f"Driver '{request.driver}' not found")
    drv_df = drv_df[
        (drv_df["LapNumber"] >= request.lap_start) & (drv_df["LapNumber"] <= request.lap_end)
    ]

    scheduled_laps = _scheduled_laps(_resolve_race_dir(request.year, gp), request.year, gp)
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
        "cluster_mean_lap_s": TireAgentConfig._TRAINED_CLUSTER_MEAN_LAP_S.get(
            agent.cfg.cluster_for(gp, 0), 0.0
        ),
        "cluster_id": agent.cfg.cluster_for(gp, 0),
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
                else _compound_name_to_id(compound, gp, request.year)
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
            agent.session_meta["total_laps"] = scheduled_laps or lap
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
    operation_id="predict_tire",
    response_model=StrategyResponse[TireResult],
    response_model_exclude_unset=True,
    responses=_strategy_errors(400, 404, 429, 503),
    dependencies=[
        Depends(rate_limit("tire", capacity=20, per_minute=60)),
        Depends(_require_strategy_provider),
    ],
)
def predict_tire(request: TireRequest):
    """Run the Tire Agent (N26) for a single lap."""
    laps_df = _require_laps_df(request.season_year)
    try:
        from src.agents.tire_agent import run_tire_agent_from_state

        result = run_tire_agent_from_state(
            request.lap_state, _scope_to_race(laps_df, request.lap_state)
        )
        return {"agent": "tire", "result": _to_dict(result)}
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
    operation_id="predict_situation",
    response_model=StrategyResponse[SituationResult],
    response_model_exclude_unset=True,
    responses=_strategy_errors(400, 404, 429, 503),
    dependencies=[
        Depends(rate_limit("situation", capacity=20, per_minute=60)),
        Depends(_require_strategy_provider),
    ],
)
def predict_situation(request: SituationRequest):
    """Run the Race Situation Agent (N27) for a single lap."""
    laps_df = _require_laps_df(request.season_year)
    try:
        from src.agents.race_situation_agent import run_race_situation_agent_from_state

        result = run_race_situation_agent_from_state(
            request.lap_state, _scope_to_race(laps_df, request.lap_state)
        )
        return {"agent": "situation", "result": _to_dict(result)}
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
    operation_id="predict_pit",
    response_model=StrategyResponse[PitResult],
    response_model_exclude_unset=True,
    responses=_strategy_errors(400, 404, 429, 503),
    dependencies=[
        Depends(rate_limit("pit", capacity=20, per_minute=60)),
        Depends(_require_strategy_provider),
    ],
)
def predict_pit(request: PitRequest):
    """Run the Pit Strategy Agent (N28) for a single lap."""
    laps_df = _require_laps_df(request.season_year)
    try:
        from src.agents.pit_strategy_agent import run_pit_strategy_agent_from_state

        result = run_pit_strategy_agent_from_state(
            request.lap_state, _scope_to_race(laps_df, request.lap_state)
        )
        return {"agent": "pit", "result": _to_dict(result)}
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
    operation_id="analyze_radio",
    response_model=StrategyResponse[RadioResult],
    response_model_exclude_unset=True,
    responses=_strategy_errors(400, 404, 429, 503),
    dependencies=[
        Depends(rate_limit("radio", capacity=20, per_minute=60)),
        Depends(_require_strategy_provider),
    ],
)
def analyze_radio(request: RadioRequest):
    """Run the Radio Agent (N29) for a single lap."""
    laps_df = _require_laps_df(request.season_year)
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
        return {"agent": "radio", "result": _to_dict(result)}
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
    operation_id="query_regulations",
    response_model=StrategyResponse[RagResult],
    response_model_exclude_unset=True,
    responses=_strategy_errors(429, 503),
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
        return {"agent": "rag", "result": _to_dict(result)}
    except (KeyError, TypeError, ValueError) as exc:
        raise _agent_error("rag", exc, status=422)
    except Exception as exc:
        raise _agent_error("rag", exc)


# ---------------------------------------------------------------------------
# Safety-Car context — RCM events for the analysed lap
# ---------------------------------------------------------------------------
# /recommend — N31 full orchestrator (all sub-agents + MC simulation + LLM)
# ---------------------------------------------------------------------------


@router.post(
    "/recommend",
    operation_id="recommend_strategy",
    response_model=StrategyResponse[RecommendationResult],
    response_model_exclude_unset=True,
    responses=_strategy_errors(400, 404, 429, 503),
    dependencies=[
        Depends(rate_limit("recommend", capacity=5, per_minute=10)),
        Depends(_require_strategy_provider),
    ],
)
def recommend_strategy(request: RecommendRequest):
    """Run the full Strategy Orchestrator (N31) for a single lap."""
    laps_df = _require_laps_df(request.season_year)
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
                rcm_events = _rcm_events_for_lap(request.season_year, gp, laps_df, lap)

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
        return {"agent": "orchestrator", "result": _to_dict(result)}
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


@router.get(
    "/radio-available-gps", operation_id="get_radio_gps", response_model=GPsResponse,
    responses=public_errors(400, 500),
)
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


@router.get(
    "/radio-laps", operation_id="get_radio_laps", response_model=RadioLapsResponse,
    responses=public_errors(400, 500),
)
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


@router.get(
    "/radio-transcript", operation_id="get_radio_transcripts", response_model=RadioTranscriptsResponse,
    responses=public_errors(400, 404, 500),
)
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
    operation_id="simulate_strategy",
    response_class=StreamingResponse,
    dependencies=[Depends(rate_limit("simulate", capacity=3, per_minute=3))],
    responses=(
        streaming_content("text/event-stream")
        | public_errors(400, 404, 409, 429, 503, 500)
        | {422: {"model": ValidationFailure, "description": "Invalid simulation request or lap range."}}
    ),
)
def simulate(req: SimulateRequest):
    """Stream per-lap strategy decisions as Server-Sent Events.

    Each event is a JSON blob in the ``data: ...\\n\\n`` SSE frame format. The
    stream starts with ``start``, emits one ``lap`` (or ``error``) per processed
    lap, and closes with a ``summary`` on completion. Idle streams send SSE
    comments every 15 seconds. A fatal runtime failure closes the stream
    with an ``error`` frame whose lap is 0.
    """
    from backend.services.simulation import (
        InvalidLapRange,
        SimConfig,
        SimulationDataUnavailable,
        SimulationNotFound,
        simulate_race,
    )

    stop = Event()
    try:
        simulation = simulate_race(SimConfig(**req.model_dump()), stop=stop)
    except ProviderConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ProviderConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InvalidGPError as exc:
        raise HTTPException(400, detail="Unknown GP or unavailable race path.") from exc
    except SimulationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidLapRange as exc:
        raise RequestValidationError(
            [{"type": "value_error", "loc": ("body", "lap_range"), "msg": str(exc)}]
        ) from exc
    except SimulationDataUnavailable as exc:
        cause = exc.__cause__ or exc
        logger.warning("Simulation data unavailable (%s)", type(cause).__name__)
        raise HTTPException(status_code=503, detail=DATA_ERROR) from exc

    async def event_stream() -> AsyncGenerator[str, None]:
        try:
            async for event in iterate_in_threadpool(simulation):
                yield sse_frame(event)
        except Exception as exc:
            logger.error("Simulation stream failed (%s)", type(exc).__name__)
            err = {"type": "error", "data": {"lap": 0, "message": INTERNAL_ERROR}}
            yield sse_frame(err)
        finally:
            with CancelScope(shield=True):
                await run_in_threadpool(simulation.close)

    return DisconnectAwareStreamingResponse(
        event_stream(), media_type="text/event-stream", stop=stop.set
    )
