"""
FastMCP Tool Server — Exposes the N25-N31 strategy agents as MCP tools.

Each tool accepts simple scalar parameters (gp, driver, lap, year) so an LLM
can reason about them easily.  Internally every tool builds a canonical
``lap_state`` via the shared helper in ``strategy.py`` and then calls the
agent's ``run_*_from_state`` entry point in-process (no HTTP round-trip).

The server is mounted on the FastAPI app at ``/mcp`` via ``http_app()``
(Streamable HTTP transport, FastMCP 3.x) so external MCP clients
(Claude Desktop, Cursor, etc.) can connect, while the chat pipeline
calls the underlying Python functions directly.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import sys
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from backend.core.config import (
    ProviderConfigurationError,
    api_key,
    backend_internal_host,
    backend_port,
    configured_strategy_provider,
)
from backend.core.gp_paths import (
    InvalidGPError,
    resolve_race_dir,
    validate_gp_name,
    validate_radio_paths,
)
from backend.core.mcp_audit import ToolDispatchAudit

# ---------------------------------------------------------------------------
# Repo-root injection (same pattern as strategy.py)
# ---------------------------------------------------------------------------
from backend.core.paths import get_repo_root
from backend.core.public_errors import TOOL_ERROR

_REPO = get_repo_root()
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Server instance
# ---------------------------------------------------------------------------
mcp = FastMCP(
    "F1 Strategy Tools",
    mask_error_details=True,
    instructions=(
        "Tools for real-time F1 race strategy analysis.  Each tool wraps a "
        "production ML agent (XGBoost, LightGBM, TCN, RoBERTa, LLM-RAG).  "
        "Pass a Grand Prix name, driver code, and lap number to get predictions."
    ),
)
mcp.add_middleware(ToolDispatchAudit())


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


class ToolInputError(ValueError):
    """Raised by a `_normalize_*` helper when an LLM argument can't be resolved.

    Before #442 an unparseable year/lap/driver silently substituted a wrong
    default (2025 / lap 1 / whichever real driver code happened to share the
    first three letters), so a garbled argument produced a confident-looking
    WRONG prediction instead of a visible failure. Every `@mcp.tool` wrapper
    that normalizes user input is decorated with `_catch_tool_input_error`
    (defined below, near `_build_lap_state`), which turns this into the
    tool's own string result -- the same plain-text refusal shape
    `pit_strategy_agent.py::score_undercut_tool` already uses for a bad rival
    argument -- instead of a raw traceback or a silent wrong answer.
    """


# Country / alias → canonical GP name mapping (matches the GP_Name column
# in the featured parquet, which uses circuit / city names).  An LLM with
# only the schema "Grand Prix name" defaults to the country form
# ("Australia", "Italy", "Bahrain"), so we normalise here before hitting
# the data layer.  Keeping it as one map means every MCP tool — and any
# external MCP client (Claude Desktop, Cursor) — gets the same handling.
_GP_ALIASES: dict[str, str] = {
    # Bahrain
    "bahrain": "Sakhir",
    "sakhir": "Sakhir",
    "bahrein": "Sakhir",
    "baréin": "Sakhir",
    "barein": "Sakhir",
    # Saudi Arabia
    "jeddah": "Jeddah",
    "saudi": "Jeddah",
    "saudi arabia": "Jeddah",
    "arabia saudita": "Jeddah",
    "arabia": "Jeddah",
    "yeda": "Jeddah",
    # Australia
    "australia": "Melbourne",
    "melbourne": "Melbourne",
    # Japan
    "japan": "Suzuka",
    "japón": "Suzuka",
    "japon": "Suzuka",
    "suzuka": "Suzuka",
    # China
    "china": "Shanghai",
    "shanghai": "Shanghai",
    # Miami
    "miami": "Miami",
    # Imola
    "imola": "Imola",
    "emilia": "Imola",
    "emilia romagna": "Imola",
    # Monaco
    "monaco": "Monaco",
    "mónaco": "Monaco",
    # Canada
    "canada": "Montréal",
    "canadá": "Montréal",
    "montreal": "Montréal",
    "montréal": "Montréal",
    # Spain
    "spain": "Barcelona",
    "españa": "Barcelona",
    "espana": "Barcelona",
    "barcelona": "Barcelona",
    "cataluña": "Barcelona",
    "catalunya": "Barcelona",
    # Austria
    "austria": "Spielberg",
    "spielberg": "Spielberg",
    "red bull ring": "Spielberg",
    # Britain
    "britain": "Silverstone",
    "great britain": "Silverstone",
    "gran bretaña": "Silverstone",
    "gran bretana": "Silverstone",
    "uk": "Silverstone",
    "reino unido": "Silverstone",
    "silverstone": "Silverstone",
    # Hungary
    "hungary": "Budapest",
    "hungría": "Budapest",
    "hungria": "Budapest",
    "budapest": "Budapest",
    # Belgium
    "belgium": "Spa-Francorchamps",
    "bélgica": "Spa-Francorchamps",
    "belgica": "Spa-Francorchamps",
    "spa": "Spa-Francorchamps",
    "spa-francorchamps": "Spa-Francorchamps",
    "francorchamps": "Spa-Francorchamps",
    # Netherlands
    "netherlands": "Zandvoort",
    "países bajos": "Zandvoort",
    "paises bajos": "Zandvoort",
    "holanda": "Zandvoort",
    "zandvoort": "Zandvoort",
    # Italy
    "italy": "Monza",
    "italia": "Monza",
    "monza": "Monza",
    # Azerbaijan
    "azerbaijan": "Baku",
    "azerbaiyán": "Baku",
    "azerbaiyan": "Baku",
    "baku": "Baku",
    "bakú": "Baku",
    # Singapore
    "singapore": "Marina Bay",
    "singapur": "Marina Bay",
    "marina bay": "Marina Bay",
    # United States
    "united states": "Austin",
    "austin": "Austin",
    "cota": "Austin",
    "estados unidos": "Austin",
    "usa": "Austin",
    "us gp": "Austin",
    # Mexico
    "mexico": "Mexico City",
    "méxico": "Mexico City",
    "mexico city": "Mexico City",
    "ciudad de méxico": "Mexico City",
    # Brazil
    "brazil": "São Paulo",
    "brasil": "São Paulo",
    "interlagos": "São Paulo",
    "sao paulo": "São Paulo",
    "são paulo": "São Paulo",
    # Las Vegas
    "las vegas": "Las Vegas",
    "vegas": "Las Vegas",
    # Qatar
    "qatar": "Lusail",
    "lusail": "Lusail",
    "catar": "Lusail",
    # Abu Dhabi
    "abu dhabi": "Yas Island",
    "yas marina": "Yas Island",
    "yas island": "Yas Island",
    "uae": "Yas Island",
}


def _normalize_gp_name(gp: str) -> str:
    """Map a free-form GP name (country / alias) to its canonical city form.

    Exact supported aliases remain valid. Unknown names and path syntax are
    refused rather than matched by substrings that could erase traversal.
    """
    # Reject path syntax before friendly alias normalization can erase it.
    if not gp or any(char in gp for char in ("/", "\\", ":", "\x00")):
        raise ToolInputError("Unknown or invalid Grand Prix")
    lower = gp.strip().lower()
    if lower in _GP_ALIASES:
        return _GP_ALIASES[lower]
    try:
        return validate_gp_name(gp)
    except InvalidGPError as exc:
        raise ToolInputError("Unknown or invalid Grand Prix") from exc


# 3-letter driver codes for the 2023-2025 grids — matches the Driver
# column in the featured parquet, which is the only form the agents
# expect.
_DRIVER_CODES: set[str] = {
    "VER",
    "PER",
    "LEC",
    "SAI",
    "HAM",
    "RUS",
    "ANT",
    "NOR",
    "PIA",
    "ALO",
    "STR",
    "GAS",
    "OCO",
    "DOO",
    "COL",
    "ALB",
    "SAR",
    "TSU",
    "RIC",
    "LAW",
    "HAD",
    "BOT",
    "ZHO",
    "HUL",
    "BOR",
    "MAG",
    "BEA",
}

# Surname (lowercase, no diacritics) → 3-letter code.  Lets an LLM that
# defaults to natural names ("Verstappen", "Max Verstappen", "leclerc")
# still hit the agents without us forcing it to memorise codes.
_DRIVER_SURNAMES: dict[str, str] = {
    "verstappen": "VER",
    "perez": "PER",
    "leclerc": "LEC",
    "sainz": "SAI",
    "hamilton": "HAM",
    "russell": "RUS",
    "antonelli": "ANT",
    "norris": "NOR",
    "piastri": "PIA",
    "alonso": "ALO",
    "stroll": "STR",
    "gasly": "GAS",
    "ocon": "OCO",
    "doohan": "DOO",
    "colapinto": "COL",
    "albon": "ALB",
    "sargeant": "SAR",
    "tsunoda": "TSU",
    "ricciardo": "RIC",
    "lawson": "LAW",
    "hadjar": "HAD",
    "bottas": "BOT",
    "zhou": "ZHO",
    "hulkenberg": "HUL",
    "bortoleto": "BOR",
    "magnussen": "MAG",
    "bearman": "BEA",
}


def _normalize_driver_code(driver: str) -> str:
    """Map a free-form driver name to its canonical 3-letter code.

    Accepts 3-letter codes ("VER", "ver"), surnames ("Verstappen",
    "leclerc") and full names ("Max Verstappen") — the LLM doesn't have
    to remember the F1 abbreviation system. Raises :class:`ToolInputError`
    when nothing matches, instead of guessing.

    The previous fallback took the input's first three letters and matched
    them against `_DRIVER_CODES` (e.g. "Pereira"[:3] == "PER"), so an LLM
    typo or an unlisted surname silently resolved to a real but unrelated
    driver — "Pereira" (nobody on the 2023-2025 grid) became Sergio Perez's
    code (#442). A driver code that can't be resolved must say so, not guess.
    """
    if not driver:
        raise ToolInputError(
            "Driver REFUSED — no driver was provided. "
            f"Valid codes: {', '.join(sorted(_DRIVER_CODES))}."
        )
    raw = str(driver).strip()
    upper = raw.upper()
    if upper in _DRIVER_CODES:
        return upper
    lower = raw.lower()
    if lower in _DRIVER_SURNAMES:
        return _DRIVER_SURNAMES[lower]
    for token in lower.split():
        if token in _DRIVER_SURNAMES:
            return _DRIVER_SURNAMES[token]
    raise ToolInputError(
        f"Driver REFUSED — {driver!r} is not a recognized 3-letter code or "
        f"surname. Valid codes: {', '.join(sorted(_DRIVER_CODES))}."
    )


def _normalize_year(year: Any) -> int:
    """Coerce year to int; raise :class:`ToolInputError` when unparseable.

    The LLM sometimes emits ``"2024"`` (string) instead of ``2024`` even
    though the schema says integer, so a simple ``int()`` coercion is still
    attempted first. Before #442 a genuinely unparseable value (e.g.
    ``"banana"``) silently became 2025 — a confident, WRONG season for a
    query the LLM meant to ask about something else entirely.
    """
    try:
        return int(year)
    except (TypeError, ValueError):
        raise ToolInputError(
            f"Year REFUSED — {year!r} is not a valid season year. "
            "Provide an integer year, e.g. 2023, 2025, or 2026."
        ) from None


def _normalize_lap(lap: Any) -> int:
    """Coerce lap to int; raise :class:`ToolInputError` when unparseable.

    Range validation still lives in the agents (they know how many laps a
    particular GP has) — this only protects the ``int()`` coercion itself.
    Before #442 an unparseable value (e.g. ``"twenty-five"``) silently
    became lap 1, so a garbled lap argument analysed the wrong point in the
    race instead of surfacing a visible failure.
    """
    try:
        return int(lap)
    except (TypeError, ValueError):
        raise ToolInputError(
            f"Lap REFUSED — {lap!r} is not a valid lap number. "
            "Provide an integer lap count, e.g. 12."
        ) from None


def _normalize_risk_tolerance(risk: Any) -> float:
    """Coerce risk tolerance to a float in [0.0, 1.0].

    The orchestrator's scenario weighting reads this directly so a value
    outside the unit interval would silently bias the recommendation.
    """
    try:
        value = float(risk)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, value))


def _catch_tool_input_error(fn):
    """Turn a :class:`ToolInputError` into the tool's own string return value.

    Every tool wrapped with this decorator eventually normalizes gp/driver/
    lap/year through the `_normalize_*` helpers above. Those helpers now
    raise instead of silently substituting a wrong value (#442); this
    wrapper is what turns that raise into a normal-looking tool result — the
    LLM sees a plain "X is invalid, here are the valid options" string, the
    same REFUSED shape `pit_strategy_agent.py::score_undercut_tool` already
    returns for a bad rival argument, instead of a raw traceback.

    Must sit BELOW ``@mcp.tool`` (closer to the function) so FastMCP wraps
    the already-guarded callable: ``@mcp.tool`` / ``@_catch_tool_input_error``
    / ``def foo(...)``. ``functools.wraps`` preserves the wrapped function's
    signature via ``__wrapped__`` so FastMCP's schema introspection still
    sees the real parameter names and types, not ``(*args, **kwargs)``.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            import inspect

            arguments = inspect.signature(fn).bind(*args, **kwargs).arguments
            if "gp" in arguments:
                gp = _normalize_gp_name(arguments["gp"])
                year = _normalize_year(arguments.get("year", 2025))
                resolve_race_dir(year, gp)
                validate_radio_paths(year, gp)
            return fn(*args, **kwargs)
        except ToolInputError as exc:
            return str(exc)
        except InvalidGPError:
            return "Unknown GP or unavailable race path."
        except ProviderConfigurationError as exc:
            raise ToolError(str(exc)) from None
        except Exception as exc:
            logger.warning("MCP tool %s failed (%s)", fn.__name__, type(exc).__name__)
            raise ToolError(TOOL_ERROR) from None

    return wrapper


def _build_lap_state(gp: str, driver: str, lap: int, year: int = 2025) -> dict[str, Any]:
    """Build a canonical lap_state dict from the featured parquet.

    Delegates to the same logic used by GET /api/v1/strategy/lap-state
    so every tool sees an identical structure.  All four parameters are
    normalised here so every Phase 1 tool (predict_pace / predict_tire /
    predict_situation / predict_pit / analyze_radio / recommend_strategy)
    benefits without having to remember the conversion at the call site.
    """
    from backend.api.v1.endpoints.strategy import get_lap_state

    return get_lap_state(
        gp=_normalize_gp_name(gp),
        driver=_normalize_driver_code(driver),
        lap=_normalize_lap(lap),
        year=_normalize_year(year),
    )


def _get_laps_df(year: int = 2025):
    """Return the cached featured DataFrame for the given season — ALL of its races."""
    from backend.utils.laps_cache import get_laps_df

    return get_laps_df(year)


def _scope_to_race(laps_df, lap_state: dict):
    """Share the HTTP strategy cutoff without importing parent code at MCP startup."""
    from backend.api.v1.endpoints.strategy import _scope_to_race as scope_to_race

    return scope_to_race(laps_df, lap_state)


def _serialize(obj: Any) -> dict[str, Any]:
    """Convert an agent output (dataclass / dict) to a plain dict."""
    from backend.utils.serialization import agent_output_to_dict

    return agent_output_to_dict(obj)


def _normalize_result_floats(value: Any) -> Any:
    """Preserve missing numeric results as null, matching the HTTP response."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _normalize_result_floats(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_result_floats(item) for item in value]
    return value


def _format_result(data: dict[str, Any]) -> str:
    """Encode a tool result as strict JSON inside the MCP text response."""
    return json.dumps(
        _normalize_result_floats(data), indent=2, default=str, ensure_ascii=False, allow_nan=False
    )


# ---------------------------------------------------------------------------
# MCP Tools — Agent wrappers
# ---------------------------------------------------------------------------


@mcp.tool
@_catch_tool_input_error
def predict_pace(gp: str, driver: str, lap: int, year: int = 2025) -> str:
    """Predict lap time for a driver at a specific lap using the N25 XGBoost model.

    Returns predicted lap time, delta vs previous lap, delta vs session
    median, and a 80% confidence interval (P10/P90 via bootstrap).
    """
    from src.agents.pace_agent import run_pace_agent_from_state

    lap_state = _build_lap_state(gp, driver, lap, year)
    result = run_pace_agent_from_state(lap_state)
    return _format_result(_serialize(result))


@mcp.tool
@_catch_tool_input_error
def predict_tire(gp: str, driver: str, lap: int, year: int = 2025) -> str:
    """Analyse tyre degradation and estimate laps to performance cliff.

    Uses the N26 TireDegTCN model with MC Dropout for uncertainty.
    Returns compound, degradation rate, cliff estimates (P10/P50/P90),
    and a warning level (LOW/MEDIUM/HIGH/CRITICAL).
    """
    configured_strategy_provider()
    from src.agents.tire_agent import run_tire_agent_from_state

    lap_state = _build_lap_state(gp, driver, lap, year)
    laps_df = _scope_to_race(_get_laps_df(_normalize_year(year)), lap_state)
    result = run_tire_agent_from_state(lap_state, laps_df)
    return _format_result(_serialize(result))


@mcp.tool
@_catch_tool_input_error
def predict_situation(gp: str, driver: str, lap: int, year: int = 2025) -> str:
    """Estimate overtake probability and safety car likelihood.

    Uses the N27 LightGBM models for overtake (per-pair) and SC (per-lap)
    prediction.  Returns overtake_prob, sc_prob_3lap, threat_level, and
    contextual factors.
    """
    configured_strategy_provider()
    from src.agents.race_situation_agent import run_race_situation_agent_from_state

    lap_state = _build_lap_state(gp, driver, lap, year)
    laps_df = _scope_to_race(_get_laps_df(_normalize_year(year)), lap_state)
    result = run_race_situation_agent_from_state(lap_state, laps_df)
    return _format_result(_serialize(result))


@mcp.tool
@_catch_tool_input_error
def predict_pit(gp: str, driver: str, lap: int, year: int = 2025) -> str:
    """Recommend pit stop strategy — when to pit, which compound, undercut odds.

    Uses N28 HistGBT quantile model for stop duration (P05/P50/P95)
    and N16 LightGBM for undercut success probability.
    """
    configured_strategy_provider()
    from src.agents.pit_strategy_agent import run_pit_strategy_agent_from_state

    lap_state = _build_lap_state(gp, driver, lap, year)
    laps_df = _scope_to_race(_get_laps_df(_normalize_year(year)), lap_state)
    result = run_pit_strategy_agent_from_state(lap_state, laps_df)
    return _format_result(_serialize(result))


@mcp.tool
@_catch_tool_input_error
def analyze_radio(gp: str, driver: str, lap: int, year: int = 2025) -> str:
    """Analyse team radio communications for a driver on a specific lap.

    Runs the N29 NLP pipeline (RoBERTa sentiment, SetFit intent, BERT NER)
    on available radio transcripts and returns alerts, sentiment, and entities.
    """
    configured_strategy_provider()
    from backend.api.v1.endpoints.strategy import _get_radio_runner, _rcm_events_for_lap
    from backend.utils.laps_cache import scope_to_race
    from src.agents.radio_agent import RadioMessage, RCMEvent, run_radio_agent_from_state

    norm_gp = _normalize_gp_name(gp)
    norm_driver = _normalize_driver_code(driver)
    norm_lap = _normalize_lap(lap)
    norm_year = _normalize_year(year)

    base_state = _build_lap_state(norm_gp, norm_driver, norm_lap, norm_year)
    race_laps = scope_to_race(_get_laps_df(norm_year), base_state)
    laps_df = _scope_to_race(race_laps, base_state)

    # Real radio corpus + Safety Car RCM state, mirroring what the /radio and
    # /recommend HTTP endpoints already wire in strategy.py, instead of the
    # empty literals this tool previously hardcoded on every call (#442).
    # `_get_radio_runner` reads the pre-transcribed JSON cache (no live
    # Whisper call on this request path — disable_transcription=True);
    # `_rcm_events_for_lap` replays the stateful SC tracker from lap 1 so a
    # neutralisation still in force reaches N29 even when this lap's own RCM
    # window carries no fresh message. Radios are filtered to this driver's
    # own code — the tool analyses ONE driver's communications, not the
    # whole grid's.
    runner = _get_radio_runner(norm_year, norm_gp, race_laps)
    radios_raw = runner.radios_for_lap(norm_lap)[0] if runner is not None else []
    radio_msgs = [RadioMessage(**msg) for msg in radios_raw if msg.get("driver") == norm_driver]
    rcm_events = [
        RCMEvent(**event) for event in _rcm_events_for_lap(norm_year, norm_gp, race_laps, norm_lap)
    ]

    lap_state = {
        **base_state,
        "lap": base_state.get("lap_number", norm_lap),
        "radio_msgs": radio_msgs,
        "rcm_events": rcm_events,
    }
    result = run_radio_agent_from_state(lap_state, laps_df)
    return _format_result(_serialize(result))


@mcp.tool
@_catch_tool_input_error
def query_regulations(question: str, year: int | None = None) -> str:
    """Look up FIA regulations using the RAG knowledge base.

    Searches the Qdrant vector database of FIA sporting/technical regulations
    and synthesises an answer grounded in the retrieved articles. When ``year``
    is omitted, every indexed season remains eligible; when provided, the
    retriever scopes both its tool call and citation lookup to that season.
    """
    normalized_year = _normalize_year(year) if year is not None else None
    configured_strategy_provider()
    from src.agents.rag_agent import run_rag_agent

    result = run_rag_agent(question, year=normalized_year)
    return _format_result(_serialize(result))


@mcp.tool
@_catch_tool_input_error
def recommend_strategy(
    gp: str,
    driver: str,
    lap: int,
    year: int = 2025,
    risk_tolerance: float = 0.5,
) -> str:
    """Run the full N31 Strategy Orchestrator — calls all sub-agents, runs
    Monte Carlo simulation, and produces a ranked strategy recommendation.

    Returns the recommended action, confidence, scenario scores, and
    per-agent reasoning summaries.
    """
    configured_strategy_provider()
    from backend.utils.race_state_builder import build_race_state
    from src.agents.strategy_orchestrator import run_strategy_orchestrator_from_state

    year = _normalize_year(year)
    lap_state = _build_lap_state(gp, driver, lap, year)
    laps_df = _scope_to_race(_get_laps_df(year), lap_state)

    # pace_delta_s contract is rival-relative (our lap minus the rival's),
    # but we only have the same driver's consecutive-lap times here, a self-delta
    # that produces a false "pace gain" story in the prompt (#750), especially
    # after pit stops. Default to 0.0 (unknown) to report only what is known.
    # The shared build_race_state handles rival-relative recomputation when a
    # rival is selected; the MCP bridge doesn't have that user context.
    pace_delta_s = 0.0

    race_state = build_race_state(
        lap_state,
        # gap_ahead_s is deliberately NOT passed: None-means-compute lets the
        # canonical builder derive the car-ahead gap from this lap_state's own
        # rivals list. Those are the same numbers this bridge used to echo,
        # minus the falsy `or` that rewrote the leader's 0.0 - and any
        # measured 0.0 - into a fabricated 2.0 rival on every lap they led
        # (#878). The builder answers None when no car is directly ahead, and
        # the prompt renders that absence instead of a number.
        pace_delta_s=pace_delta_s,
        risk_tolerance=_normalize_risk_tolerance(risk_tolerance),
        radio_msgs=None,
        rcm_events=None,
    )

    result = run_strategy_orchestrator_from_state(
        race_state=race_state,
        laps_df=laps_df,
        lap_state=lap_state,
    )
    return _format_result(_serialize(result))


# ---------------------------------------------------------------------------
# MCP Tools — Helper / listing tools
# ---------------------------------------------------------------------------


@mcp.tool
@_catch_tool_input_error
def list_available_gps(year: int = 2025) -> str:
    """List all Grand Prix events available in the data for a given season."""
    from backend.api.v1.endpoints.strategy import available_gps

    return _format_result(available_gps(_normalize_year(year)))


@mcp.tool
@_catch_tool_input_error
def list_available_drivers(gp: str, year: int = 2025) -> str:
    """List all drivers that participated in a specific Grand Prix."""
    from backend.api.v1.endpoints.strategy import available_drivers

    return _format_result(available_drivers(_normalize_gp_name(gp), _normalize_year(year)))


@mcp.tool
@_catch_tool_input_error
def get_lap_range(gp: str, driver: str, year: int = 2025) -> str:
    """Get the min and max lap numbers available for a driver in a GP."""
    from backend.api.v1.endpoints.strategy import lap_range

    return _format_result(
        lap_range(
            _normalize_gp_name(gp),
            _normalize_driver_code(driver),
            _normalize_year(year),
        )
    )


# ---------------------------------------------------------------------------
# MCP Tools — Phase 2: Telemetry & Comparison (auto-generated from OpenAPI)
# ---------------------------------------------------------------------------
#
# Phase 1 tools (above) are defined manually because they wrap complex ML
# agents with simplified params (gp, driver, lap) that are easy for the LLM
# to reason about.  The raw FastAPI endpoints accept lap_state dicts, which
# are too complex for direct LLM consumption.
#
# Phase 2 tools cover telemetry and comparison endpoints that already have
# simple query-string params (year, gp, session, driver).  These are
# auto-generated from the FastAPI OpenAPI spec using FastMCP.from_openapi(),
# which reads /openapi.json at startup and converts every GET/POST endpoint
# into an MCP tool — zero manual maintenance.
#
# The auto-generated sub-server is mounted on the main `mcp` instance so
# all tools (Phase 1 manual + Phase 2 auto) are available under one server.

import httpx as _httpx  # noqa: E402


class _InternalApiKeyAuth(_httpx.Auth):
    """Apply the current process key to every generated internal API request."""

    def auth_flow(self, request):
        key = api_key()
        if key:
            request.headers["X-API-Key"] = key
        else:
            request.headers.pop("X-API-Key", None)
        yield request


def _mount_openapi_tools(app: Any | None = None) -> None:
    """Mount auto-generated MCP tools from the FastAPI OpenAPI spec.

    Called from main.py at startup with the live ``FastAPI`` instance, and
    again lazily from the MCP bridge on every request as a safety net.
    The first call wins; subsequent calls are no-ops thanks to
    ``_openapi_mounted``.

    Spec source preference:
    1. ``app.openapi()`` when a FastAPI app reference is passed in — the
       direct in-process call is instant and never hits the network.
    2. ``GET /openapi.json`` over HTTP otherwise.  Useful only when this
       function is invoked from a context that does not have the app
       reference (e.g. the lazy mcp_bridge fallback during the first
       chat request before the startup hook has run).

    Resilience:
    - On HTTP fallback, a 30 s timeout protects against a slow self-fetch
      while the server is still warming up.  The previous 5 s default
      raced the FastAPI startup and silently dropped every Phase 2 tool.
    - The ``_openapi_mounted`` latch is set ONLY on a successful mount.
      If anything errors, the next call retries instead of locking the
      chat into a degraded Phase-1-only mode for the process lifetime.
    """
    global _openapi_mounted
    if _openapi_mounted:
        return

    try:
        spec = _read_openapi_spec(app)
        if spec is None:
            return

        filtered_paths = _filter_phase2_paths(spec)
        if not filtered_paths:
            logger.info("No telemetry/comparison paths found in OpenAPI spec")
            return

        _register_openapi_tools({**spec, "paths": filtered_paths})
        logger.info("Mounted %d telemetry/comparison tools from OpenAPI", len(filtered_paths))
        _openapi_mounted = True
    except Exception as exc:
        logger.warning(
            "Failed to mount OpenAPI tools (%s); will retry on the next request",
            type(exc).__name__,
        )
        # Intentionally do NOT set _openapi_mounted: the next call will retry
        # so a transient bootstrap race does not strand the Phase 2 tools.


def _read_openapi_spec(app: Any | None) -> dict[str, Any] | None:
    """Return the OpenAPI dict either from the FastAPI app or via HTTP."""
    if app is not None:
        try:
            return app.openapi()
        except Exception as exc:
            logger.warning("app.openapi() failed (%s); falling back to HTTP", type(exc).__name__)
    return _fetch_openapi_spec_http()


def _fetch_openapi_spec_http() -> dict[str, Any] | None:
    """Pull the OpenAPI document over HTTP — fallback path only."""
    resp = _httpx.get(
        f"{_internal_api_base_url()}/openapi.json",
        headers=_internal_api_headers(),
        timeout=30.0,
        trust_env=False,
    )
    if resp.status_code != 200:
        logger.warning("Could not fetch OpenAPI spec: HTTP %s", resp.status_code)
        return None
    return resp.json()


def _internal_api_headers() -> dict[str, str]:
    """Authenticate backend-to-backend calls without exposing the key to tools."""
    key = api_key()
    return {"X-API-Key": key} if key else {}


def _internal_api_base_url() -> str:
    """Address this process's own Uvicorn listener without environment proxies."""
    host = backend_internal_host()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{backend_port()}"


# operationId → MCP tool name.  Each chat-facing endpoint sets an
# explicit ``operation_id`` so the OpenAPI spec carries a clean,
# predictable identifier; we list them here so the LLM sees exactly the
# tool names referenced in the system prompt cheat sheet.  Endpoints
# without an entry here are dropped at the spec-filter step below.
_PHASE2_TOOL_NAMES: dict[str, str] = {
    "compare_drivers": "compare_drivers",
    "get_lap_times": "get_lap_times",
    "get_telemetry": "get_telemetry",
    "get_race_data": "get_race_data",
}


def _filter_phase2_paths(spec: dict[str, Any]) -> dict[str, Any]:
    """Keep only the four chat-facing Phase 2 endpoints.

    Filtering by ``operationId`` instead of URL prefix lets us drop the
    listing endpoints (``/telemetry/gps``, ``/telemetry/drivers``, …)
    that already have cleaner Phase 1 equivalents (``list_available_gps``,
    ``list_available_drivers``).  Anything not present in
    ``_PHASE2_TOOL_NAMES`` is excluded.
    """
    kept: dict[str, Any] = {}
    for path, methods in (spec.get("paths") or {}).items():
        for method, operation in (methods or {}).items():
            if not isinstance(operation, dict):
                continue
            if operation.get("operationId") in _PHASE2_TOOL_NAMES:
                kept.setdefault(path, {})[method] = operation
    return kept


def _register_openapi_tools(filtered_spec: dict[str, Any]) -> None:
    """Build and mount the Phase 2 sub-server with clean tool names.

    Three FastMCP gotchas handled here:
    - ``mount(server, namespace=...)`` is the correct call order; the
      previous (positional-string-first) form silently failed because
      FastMCP treated the prefix string as the server argument.
    - ``namespace=None`` keeps the tool names as-is so they match the
      strings used in the system prompt cheat sheet (no ``telemetry_``
      prefix the LLM has to learn about).
    - ``mcp_names`` maps the auto-generated FastAPI operationIds to the
      short names we exposed; even though we already set explicit
      ``operation_id`` on each endpoint, passing the map is belt-and-
      braces in case FastAPI ever changes its derivation rule.

    The httpx client's 300 s timeout matches what the legacy
    ``StrategyHandler._execute_telemetry_tool`` used for the same
    endpoints: a cold FastF1 cache can take ~2 min to populate, and the
    httpx default of 5 s would silently break the first call to any
    telemetry tool against an unseen GP/year.
    """
    client = _httpx.AsyncClient(
        base_url=_internal_api_base_url(),
        headers=_internal_api_headers(),
        auth=_InternalApiKeyAuth(),
        timeout=300.0,
        trust_env=False,
    )
    sub = FastMCP.from_openapi(
        openapi_spec=filtered_spec,
        client=client,
        name="telemetry",
        mcp_names=_PHASE2_TOOL_NAMES,
        mask_error_details=True,
    )
    mcp.mount(sub, namespace=None)


_openapi_mounted = False
