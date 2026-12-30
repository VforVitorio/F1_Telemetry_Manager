"""Lap-by-lap race simulation generator for the SSE backend endpoint.

This module expresses the lap decision loop as a ``Generator[dict]`` so the backend
can stream ``start``, ``lap``, ``error`` and ``summary`` events to any SSE consumer
(``curl``, Arcade, future dashboards).

**It no longer carries its own copy of the decision logic.** ``_run_no_llm_path``
delegates to the shared engine (``src.strategy.inference.engine.run_lap``, ``no-llm``
profile) and only adapts the result into the dict shape the SSE event builder expects.

It used to be a hand-synced duplicate of the CLI's ``_run_no_llm`` body, alongside a
``guard_rails`` module duplicating the CLI's guard-rail block, both carrying "keep
these in sync by hand" breadcrumbs. They drifted, exactly as #166 proved they would:
the copy unpacked two values from a three-value helper (so every routed lap raised,
and N28/N30 were paid for and then discarded), it dropped the ``sc_currently_active``
routing argument, and its fallback stubs invented readings when a provider was
unreachable. Deleting the copy is what makes this surface inherit engine fixes
instead of missing every one of them.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from importlib import import_module
from inspect import signature
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Any, Callable, Generator, Literal, Optional

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Repo-root injection \u2014 ``src.agents.*`` imports must work even when this
# module is loaded standalone (smoke tests, MCP tools) without the FastAPI
# startup path having injected ``_REPO_ROOT`` first.
# ---------------------------------------------------------------------------
from backend.core.config import ProviderConfigurationError, resolve_simulation_provider
from backend.core.gp_paths import resolve_race_dir, validate_gp_name, validate_radio_paths
from backend.core.paths import get_data_root, get_repo_root
from backend.core.public_errors import INTERNAL_ERROR

_REPO_ROOT = get_repo_root()
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.services.strategy_data import _scheduled_laps  # noqa: E402
from backend.utils.laps_cache import get_laps_df  # noqa: E402
from src.f1_strat_manager.gp_slugs import resolve_gp_key  # noqa: E402
from src.simulation.replay_engine import RaceReplayEngine  # noqa: E402
from src.strategy.inference.decision_memory import DecisionMemory  # noqa: E402

if TYPE_CHECKING:
    from src.agents.strategy_orchestrator import RaceState

logger = logging.getLogger(__name__)

ACTION_LITERALS = ("STAY_OUT", "PIT_NOW", "UNDERCUT", "OVERCUT", "ALERT", "DNF", "ERROR")


# ---------------------------------------------------------------------------
# Configuration + event schemas
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SimConfig:
    """Inputs required to drive one simulation run end-to-end.

    ``driver2`` is accepted for compatibility and ignored by the simulator.

    ``interval_s`` is the artificial pause between ``lap`` events. The CLI
    uses this to give Rich panels enough wall-clock time to render; for SSE
    it is useful to demo Arcade's animation without running the race in
    real-time. Zero means batch as fast as the CPU allows.
    """

    year: int
    gp: str
    driver: str
    team: str
    driver2: Optional[str] = None
    lap_range: Optional[tuple[int, int]] = None
    risk_tolerance: float = 0.5
    no_llm: bool = False
    provider: Optional[str] = None
    interval_s: float = 0.0
    profile: Literal["rich", "fast"] = "rich"


class StartEvent(BaseModel):
    """First event of the stream — lets the consumer lock the layout before
    any lap arrives. ``total_laps`` is authoritative (from metadata), while
    ``lap_start`` / ``lap_end`` reflect the effective window after applying
    ``lap_range`` if provided."""

    model_config = ConfigDict(extra="forbid")

    gp: str
    year: int
    driver: str
    team: str
    lap_start: int
    lap_end: int
    total_laps: int
    no_llm: bool
    provider: str | None
    timestamp: str


class LapDecision(BaseModel):
    """Per-lap decision payload \u2014 the contract Arcade (and curl probes) rely on.

    Fields mirror what the CLI's detail panel shows plus the strategic planning
    columns added for the orchestrator v2 schema. Optional fields stay ``None``
    for the no-LLM path where pace mode, risk posture and multi-lap planning
    are not produced.
    """

    model_config = ConfigDict(extra="forbid")

    lap_number: int
    compound: str
    tyre_life: int
    position: int
    lap_time_s: Optional[float]
    gap_ahead_s: float
    action: str
    confidence: float
    reasoning: str
    scenario_scores: dict[str, float] = Field(default_factory=dict)
    pace_mode: Optional[str] = None
    risk_posture: Optional[str] = None
    pit_lap_target: Optional[int] = None
    compound_next: Optional[str] = None
    undercut_target: Optional[str] = None
    guardrail_reason: Optional[str] = None
    # What the orchestrator was told about its own previous calls on THIS lap, and
    # whether the call it then made differs from the one before it.
    #
    # These exist because the memory block changes decisions and leaves no trace in
    # `reasoning`: under a Safety Car it flipped the call on 8 of 8 runs and none of
    # the 8 mentioned the prior plan. Asking the model to narrate it was measured and
    # made things worse (8/8 -> 0/8), so the explanation has to be the deterministic
    # INPUT, carried here. `None` on the no-llm branch and on the first lap of a race,
    # which are the two cases where there is genuinely no block.
    memory_block: Optional[str] = None
    plan_changed: bool = False


class ErrorEvent(BaseModel):
    """Emitted in place of a ``lap`` when a single lap blows up. The stream
    does not stop — subsequent laps keep flowing so the consumer can show a
    partial race instead of a hard failure."""

    model_config = ConfigDict(extra="forbid")

    lap: int
    message: str


class RunSummary(BaseModel):
    """Post-run aggregates \u2014 the six blocks the CLI prints plus five extras
    from the Streamlit post-run backlog that Arcade's final panel will reuse.

    ``mc_confidence_series`` is the lap-indexed list of confidences (0 for
    no-LLM, orchestrator confidence for LLM). ``reasoning_tokens`` is a
    coarse top-N token frequency over the concatenated reasoning strings,
    intended as a cheap keyword cloud (no tokenisation beyond whitespace).
    """

    model_config = ConfigDict(extra="forbid")

    status: dict[str, int]
    positions: dict[str, int]
    actions: dict[str, int]
    agents_fired: dict[str, Any]
    stint: dict[str, Any]
    timing: dict[str, float]
    gap_ahead: dict[str, float]
    mc_confidence_series: list[float]
    best_decision: dict[str, Any]
    worst_decision: dict[str, Any]
    time_compression: float
    reasoning_tokens: dict[str, int]


# ---------------------------------------------------------------------------
# Path / environment helpers
# ---------------------------------------------------------------------------


def _data_root() -> Path:
    """Return the data root used by the CLI and every backend component.

    Routes through the shared resolver (``backend.core.paths.get_data_root``),
    which honours ``$F1_STRAT_DATA_ROOT`` and walks for a ``.git`` *directory*
    so the ``src/telemetry`` submodule gitlink no longer misresolves it (#27).
    """
    return get_data_root()


def _load_laps_df(year: int) -> pd.DataFrame:
    """Load the featured laps frame for ``year``, augmented and memoised.

    Routes through ``backend.utils.laps_cache``, which memoises per year AND restores
    ``Time_s`` / ``TrackStatus`` from the raw per-race parquet (#447). This used to be
    a module-local ``read_parquet`` cache kept deliberately separate from that loader,
    which meant every #447-style repair reached the API and skipped ``/simulate``:
    without ``Time_s``, N11's overtake gap silently degrades to a lap-time delta (#465).

    ``get_laps_df`` returns ``None`` when the parquet is missing; the simulator wants a
    hard failure with a message that says what to run, and it is also driven outside
    HTTP (MCP tools, smoke tests), so ``require_laps_df``'s ``HTTPException`` is the
    wrong shape here. Hence the local raise rather than the local cache.
    """
    df = get_laps_df(year)
    if df is None:
        path = _data_root() / "processed" / f"laps_featured_{year}.parquet"
        raise FileNotFoundError(
            f"Featured laps parquet not found: {path}. "
            "Run the build pipeline or populate data/processed/."
        )
    return df


def _resolve_race_dir(year: int, gp: str) -> Path:
    """Locate the per-race folder that ``RaceReplayEngine`` consumes."""
    return resolve_race_dir(year, gp)


def _lap_skip_reason(driver_st: dict[str, Any]) -> Optional[str]:
    """Reason this lap must skip the pipeline, or None when it is safe to build.

    Mirrors the two guards the CLI PMV applies before building a RaceState
    (scripts/run_simulation_cli.py L1551-1584):

    - DNF: ``RaceStateManager.get_driver_state`` returns an empty dict once the
      driver retires, so an empty ``driver`` state means the car is out.
    - Incomplete lap: FastF1 lands a NaN position / tyre_life / lap_time on some
      opening laps (RSM emits them as None). A None position would be coerced
      into a searchable number and a None lap_time into a physically impossible
      pace delta.

    Without this guard ``_local_build_race_state`` fabricates a P10 MEDIUM car
    for a retired driver and the loop emits a lap event (and pays for the
    pipeline) every remaining lap (#441).
    """
    if not driver_st:
        return "DNF"
    if driver_st.get("position") is None:
        return "incomplete lap (position is None)"
    if driver_st.get("tyre_life") is None:
        return "incomplete lap (tyre_life is None)"
    if driver_st.get("lap_time_s") is None:
        return "incomplete lap (lap_time is None)"
    return None


# ---------------------------------------------------------------------------
# Race state + decision pipeline
# ---------------------------------------------------------------------------


def _build_rcm_feed(year: int, gp: str, laps_df: pd.DataFrame):
    """Build the (RadioPipelineRunner, RaceControlStateTracker) pair for the SC override.

    RCM only: ``disable_transcription`` keeps Whisper out of the streaming path, since the
    Safety Car override reads the pre-parsed rcm.parquet, not radio transcripts. Returns
    ``(None, None)`` when the corpus is unavailable, so the caller degrades to no RCM
    rather than failing the stream (the pre-#459 behaviour).
    """
    try:
        from src.nlp.radio_runner import RadioPipelineRunner
        from src.nlp.rcm_state import RaceControlStateTracker
    except Exception as exc:  # noqa: BLE001 - radio deps optional; degrade to no RCM
        logger.warning(
            "Radio/RCM deps unavailable (%s): SSE runs without the SC override",
            type(exc).__name__,
        )
        return None, None
    try:
        runner = RadioPipelineRunner(
            year=year,
            gp_name=gp,
            laps_df=laps_df,
            data_root=_data_root(),
            disable_transcription=True,
        )
    except Exception as exc:  # noqa: BLE001 - corpus optional; degrade to no RCM
        logger.warning("Radio/RCM corpus unavailable for %s %d (%s)", gp, year, type(exc).__name__)
        return None, None
    return runner, RaceControlStateTracker()


def _rcm_events_for_lap(runner, tracker, lap: int) -> list[dict]:
    """RCM events in force at *lap*, feeding the stateful tracker one lap forward.

    Appends a synthetic SAFETY CAR DEPLOYED when a neutralisation is still in force but
    the lap carried no fresh message (the tracker owns that rule; do not re-derive it
    from TrackStatus here). Empty list when the corpus is missing.
    """
    if runner is None or tracker is None:
        return []
    try:
        _radios, rcm = runner.radios_for_lap(lap)
    except Exception as exc:  # noqa: BLE001 - a bad lap just means no RCM this lap
        logger.warning("radios_for_lap(%d) failed (%s)", lap, type(exc).__name__)
        return []
    tracker.ingest(lap, rcm)
    events = list(rcm)
    if tracker.should_inject(lap):
        events.append(tracker.synthetic_event())
    return events


def _local_build_race_state(
    lap_state: dict[str, Any],
    prev_lap_time: float,
    risk_tolerance: float,
    rcm_events: list[dict] | None = None,
) -> RaceState:
    """Thin wrapper over the canonical ``build_race_state`` (#784/#786).

    ``gap_ahead_s`` is deliberately NOT passed: ``None``-means-compute lets the
    canonical builder derive the positional car-ahead gap itself, which is what
    absorbed this module's ``_compute_gap_ahead`` copy — the fourth duplicate of
    the same rivals-list lookup, including the #633 unknown-vs-zero distinction.

    ``pace_delta_s`` stays pinned at 0.0, the schema's documented neutral (#750),
    to keep this lap's behaviour unchanged by #786. The canonical builder CAN now
    derive the rival-relative delta when passed ``None``; switching this surface
    to that is a real behavioural change to the prompt and belongs to its own
    decision, not to the gap-copy deletion.

    ``rcm_events`` carries the lap's Race Control messages so N27 can see a
    deployed Safety Car. Without it the stream returned STAY_OUT on every SC lap
    even with the bunching plain in the lap times, because the RaceState reached
    the agents with an empty ``rcm_events`` (#459).
    """
    from backend.utils.race_state_builder import build_race_state

    return build_race_state(
        lap_state,
        pace_delta_s=0.0,
        risk_tolerance=risk_tolerance,
        rcm_events=rcm_events,
    )


def _run_no_llm_path(
    race_state: RaceState,
    lap_state: dict[str, Any],
    laps_df: pd.DataFrame,
) -> dict[str, Any]:
    """ML-only decision path — a thin adapter over the shared engine.

    This used to be a hand-maintained copy of the CLI's ``_run_no_llm`` body, and it
    had drifted in three ways that all silently degraded the stream:

    * It unpacked two values from ``_run_conditional_agents``, which returns three. The
      ValueError fired on EVERY routed lap and was swallowed by a bare ``except``, so
      N28 and N30 ran (paying for LLM and Qdrant calls) and their results were thrown
      away. On a path whose whole point is not to use an LLM.
    * It called ``_decide_agents_to_call`` without ``sc_currently_active``, so the SC
      routing added for the Qatar fix never reached this surface.
    * Its ``_safe_call`` stubs substituted invented readings (a 90.0 s lap, a 20-lap
      cliff) when the provider was unreachable and presented them as a decision. The
      engine's no-LLM profile builds no LLM clients at all, so there is nothing to
      degrade from and nothing to invent.

    Delegating means ``/simulate`` finally inherits the engine's fixes instead of
    skipping every one of them: the per-GP scoping, the SC coherence rail, the pit
    sentinels, the fuel baseline. The dict shape is kept because the SSE event builder
    branches on it; only the body is gone.

    Returns the same keys as before, so ``_result_to_decision`` is untouched.
    """
    from src.strategy.inference.engine import run_lap

    rec, agent_outputs, _timings = run_lap(
        race_state, laps_df, lap_state, profile="no-llm", return_agent_outputs=True
    )
    outputs = agent_outputs or {}

    return {
        "action": rec.action,
        "reasoning": rec.reasoning,
        "confidence": rec.confidence,
        # The engine hands back the raw MC dict ({scenario: {"score": ..., ...}}), the
        # same shape the old body flattened here. _coerce_scenario_scores downstream
        # accepts either, but flatten anyway to keep the emitted contract unchanged.
        #
        # A null score means the candidate was not offered at all — the projection MC
        # marks a candidate ineligible when it has no valid target, rather than handing
        # it a number it did not earn. Such a candidate is OMITTED here: an absent key
        # cannot be mistaken for a score, whereas coercing it would either crash on
        # float(None) or, worse, quietly render as 0.0 and look like a real result.
        "scenario_scores": _coerce_scenario_scores(rec.scenario_scores),
        "regulation_context": rec.regulation_context or "",
        "guardrail_reason": outputs.get("guardrail_reason"),
        "_pit_out": outputs.get("pit_out"),
        "_tire_out": outputs.get("tire_out"),
        "_sit_out": outputs.get("situation_out"),
        "_pace_out": outputs.get("pace_out"),
        "_radio_out": outputs.get("radio_out"),
        "_rag_text": outputs.get("rag") or "",
        "_active_agents": set(outputs.get("active") or []),
    }


def _coerce_scenario_scores(raw: Any) -> dict[str, float]:
    """Flatten ``{scenario: {score: float, ...}}`` or ``{scenario: float}`` to
    a simple ``{scenario: float}`` dict. Both shapes show up in the wild:
    ``_run_mc_simulation`` returns the nested form, while the orchestrator
    re-attaches it post-synthesis and other code paths sometimes pre-flatten.

    A candidate whose score is ``None`` is dropped rather than defaulted. The
    projection MC emits that for a candidate it refused to score — an undercut
    with no reachable target, an overcut with nobody in the pit lane — and the
    one thing that must never happen is for it to reach a chart as 0.0, which
    reads as a real, merely unattractive option.
    """
    if not isinstance(raw, dict):
        return {}
    flat: dict[str, float] = {}
    for key, val in raw.items():
        if isinstance(val, dict):
            score = val.get("score")
            if score is not None:
                flat[key] = round(float(score), 3)
        else:
            try:
                flat[key] = round(float(val), 3)
            except (TypeError, ValueError):
                continue
    return flat


def _parse_lap_decision(
    result: Any,
    race_state: RaceState,
    lap_state: dict[str, Any],
    lap_time_s: Optional[float],
    memory_block: Optional[str] = None,
    plan_changed: bool = False,
) -> LapDecision:
    """Normalise the heterogeneous result shape into a ``LapDecision``.

    The no-LLM path returns a dict with ``_pit_out`` and friends, while the
    LLM path returns a ``StrategyRecommendation`` Pydantic object. We branch
    on ``isinstance(result, dict)`` \u2014 the same pattern the CLI uses \u2014 to pull
    the 15 common fields without assuming either shape.

    ``memory_block`` and ``plan_changed`` are passed in rather than derived here:
    the block is what the orchestrator was shown BEFORE it decided, so it cannot
    be recovered from the result, and the caller is the only place that holds it.
    Both default to the no-memory case, which keeps the no-llm branch unchanged.
    """
    guardrail_reason: Optional[str] = None

    if isinstance(result, dict):
        action = str(result.get("action", "ERROR"))
        confidence = float(result.get("confidence", 0.0))
        reasoning = str(result.get("reasoning", ""))
        scenario_scores = _coerce_scenario_scores(result.get("scenario_scores"))
        pace_mode = None
        risk_posture = None
        pit_out = result.get("_pit_out")
        pit_lap_target = getattr(pit_out, "recommended_lap", None)
        compound_next = getattr(pit_out, "compound_recommendation", None)
        undercut_target = getattr(pit_out, "undercut_target", None)
        guardrail_reason = result.get("guardrail_reason")
    else:
        action = str(getattr(result, "action", "ERROR"))
        confidence = float(getattr(result, "confidence", 0.0))
        reasoning = str(getattr(result, "reasoning", ""))
        scenario_scores = _coerce_scenario_scores(getattr(result, "scenario_scores", {}))
        pace_mode = getattr(result, "pace_mode", None)
        risk_posture = getattr(result, "risk_posture", None)
        pit_lap_target = getattr(result, "pit_lap_target", None)
        compound_next = getattr(result, "compound_next", None)
        undercut_target = getattr(result, "undercut_target", None)

    return LapDecision(
        lap_number=race_state.lap,
        compound=race_state.compound,
        tyre_life=race_state.tyre_life,
        position=race_state.position,
        lap_time_s=lap_time_s,
        # The SSE wire keeps float: Arcade consumes this stream and its
        # renderers are mid-audit, so 0.0 stays the wire's absent-marker -
        # applied AT THE BOUNDARY only. The RaceState underneath, and the
        # prompt built from it, carry the honest None (#878). A no-op until
        # the builder starts emitting None; without it, that day every
        # leader lap raises ValidationError here.
        gap_ahead_s=race_state.gap_ahead_s if race_state.gap_ahead_s is not None else 0.0,
        action=action,
        confidence=confidence,
        reasoning=reasoning,
        scenario_scores=scenario_scores,
        pace_mode=pace_mode,
        risk_posture=risk_posture,
        pit_lap_target=pit_lap_target,
        compound_next=compound_next,
        undercut_target=undercut_target,
        guardrail_reason=guardrail_reason,
        memory_block=memory_block,
        plan_changed=plan_changed,
    )


# ---------------------------------------------------------------------------
# Summary aggregation
# ---------------------------------------------------------------------------


@dataclass
class _SummaryState:
    """Mutable accumulator owned by ``simulate_race`` \u2014 one instance per run.

    Kept as a plain dataclass (not a Pydantic model) because the generator
    mutates it on every lap; Pydantic's revalidation would be wasteful here.
    """

    ok_laps: int = 0
    error_laps: int = 0
    start_position: Optional[int] = None
    last_position: Optional[int] = None
    action_counts: dict[str, int] = field(default_factory=dict)
    pit_agent_calls: int = 0
    rag_agent_calls: int = 0
    radio_alert_total: int = 0
    last_compound: Optional[str] = None
    last_tyre_life: int = 0
    compound_switches: int = 0
    lap_times_s: list[float] = field(default_factory=list)
    best_lap_s: float = 0.0
    worst_lap_s: float = 0.0
    gap_values: list[float] = field(default_factory=list)
    confidences: list[float] = field(default_factory=list)
    best_decision: dict[str, Any] = field(
        default_factory=lambda: {"lap": 0, "score": float("-inf"), "action": ""}
    )
    worst_decision: dict[str, Any] = field(
        default_factory=lambda: {"lap": 0, "score": float("inf"), "action": ""}
    )
    reasoning_blob: list[str] = field(default_factory=list)


def _accumulate(
    state: _SummaryState,
    decision: LapDecision,
    result: Any,
) -> None:
    """Fold a lap decision into the running summary aggregates.

    Call order matters for ``compound_switches``: we compare against the
    previous compound before overwriting it, mirroring the CLI at L2068-2072.
    """
    state.ok_laps += 1
    state.action_counts[decision.action] = state.action_counts.get(decision.action, 0) + 1

    if state.start_position is None:
        state.start_position = decision.position
    state.last_position = decision.position

    if state.last_compound is not None and decision.compound != state.last_compound:
        state.compound_switches += 1
    state.last_compound = decision.compound
    state.last_tyre_life = decision.tyre_life

    if decision.lap_time_s:
        lt = float(decision.lap_time_s)
        state.lap_times_s.append(lt)
        state.best_lap_s = min(state.best_lap_s, lt) if state.best_lap_s else lt
        state.worst_lap_s = max(state.worst_lap_s, lt)

    state.gap_values.append(float(decision.gap_ahead_s))
    state.confidences.append(float(decision.confidence))
    state.reasoning_blob.append(decision.reasoning)

    # Use the winning scenario's score when available; otherwise fall back to
    # confidence so best/worst still track something meaningful.
    score = decision.scenario_scores.get(decision.action, decision.confidence)
    if score > state.best_decision["score"]:
        state.best_decision = {
            "lap": decision.lap_number,
            "score": float(score),
            "action": decision.action,
        }
    if score < state.worst_decision["score"]:
        state.worst_decision = {
            "lap": decision.lap_number,
            "score": float(score),
            "action": decision.action,
        }

    if isinstance(result, dict):
        if result.get("_pit_out") is not None:
            state.pit_agent_calls += 1
        if result.get("_rag_text"):
            state.rag_agent_calls += 1
        radio_out = result.get("_radio_out")
        if radio_out is not None:
            state.radio_alert_total += len(getattr(radio_out, "alerts", []) or [])
    else:
        if getattr(result, "regulation_context", "") or "":
            state.rag_agent_calls += 1


def _top_tokens(blob: list[str], top_n: int = 10) -> dict[str, int]:
    """Coarse whitespace tokeniser returning the top-N most frequent words.

    Stop-list is intentionally tiny — this is a keyword cloud, not NLP. The
    goal is to give Arcade a cheap "what did the model talk about" chip.
    """
    from collections import Counter

    stop = {
        "the",
        "a",
        "an",
        "of",
        "to",
        "in",
        "on",
        "is",
        "and",
        "for",
        "with",
        "this",
        "that",
        "it",
        "as",
        "by",
        "at",
        "be",
        "or",
        "are",
        "was",
        "were",
        "but",
        "not",
        "our",
        "we",
        "you",
    }
    counter: Counter[str] = Counter()
    for line in blob:
        for tok in line.lower().split():
            stripped = "".join(ch for ch in tok if ch.isalpha())
            if len(stripped) < 3 or stripped in stop:
                continue
            counter[stripped] += 1
    return dict(counter.most_common(top_n))


def _finalize_summary(
    state: _SummaryState,
    wallclock_s: float,
    total_race_laps_seen: int,
) -> RunSummary:
    """Collapse the mutable accumulator into the immutable ``RunSummary``.

    ``time_compression`` approximates how much faster the simulation ran than
    the real race would have (real F1 laps take ~90s each). For batch runs
    this is a very large number; for ``interval_s>0`` runs it tends toward 1.
    """
    race_lap_times = [t for t in state.lap_times_s if t > 0]
    avg_lap = sum(race_lap_times) / len(race_lap_times) if race_lap_times else 0.0
    real_race_s = total_race_laps_seen * 90.0
    compression = real_race_s / wallclock_s if wallclock_s > 0 else 0.0

    start_pos = state.start_position or 0
    last_pos = state.last_position or 0

    gaps = [g for g in state.gap_values if g > 0]
    gap_stats = {
        "avg": sum(gaps) / len(gaps) if gaps else 0.0,
        "min": min(gaps) if gaps else 0.0,
        "max": max(gaps) if gaps else 0.0,
    }

    best = (
        state.best_decision
        if state.best_decision["action"]
        else {"lap": 0, "score": 0.0, "action": ""}
    )
    worst = (
        state.worst_decision
        if state.worst_decision["action"]
        else {"lap": 0, "score": 0.0, "action": ""}
    )

    return RunSummary(
        status={"ok_laps": state.ok_laps, "error_laps": state.error_laps},
        positions={"start": start_pos, "end": last_pos, "delta": start_pos - last_pos},
        actions=dict(state.action_counts),
        agents_fired={
            "pit": state.pit_agent_calls,
            "rag": state.rag_agent_calls,
            "radio": state.radio_alert_total,
            "radio_source": "none",  # radio corpus loader not wired in this module yet
        },
        stint={
            "final_compound": state.last_compound or "",
            "final_tyre_life": state.last_tyre_life,
            "compound_switches": state.compound_switches,
        },
        timing={
            "wallclock_s": round(wallclock_s, 2),
            "avg_lap_s": round(avg_lap, 3),
            "best_lap_s": round(state.best_lap_s, 3),
            "worst_lap_s": round(state.worst_lap_s, 3),
        },
        gap_ahead={
            "avg": round(gap_stats["avg"], 3),
            "min": round(gap_stats["min"], 3),
            "max": round(gap_stats["max"], 3),
        },
        mc_confidence_series=[round(c, 3) for c in state.confidences],
        best_decision=best,
        worst_decision=worst,
        time_compression=round(compression, 2),
        reasoning_tokens=_top_tokens(state.reasoning_blob),
    )


# ---------------------------------------------------------------------------
# Public generator
# ---------------------------------------------------------------------------


class SimulationNotFound(LookupError):
    """A known GP, or its requested driver, is absent from the replay data."""


class SimulationDataUnavailable(RuntimeError):
    """Required data could not be loaded or is unusable."""


class InvalidLapRange(ValueError):
    """The requested window is outside the recorded race."""


@dataclass(frozen=True)
class _PreparedReplay:
    engine: RaceReplayEngine
    laps_df: pd.DataFrame
    lap_start: int
    lap_end: int


def _prepare_replay(config: SimConfig) -> _PreparedReplay:
    race_dir = _resolve_race_dir(config.year, config.gp)
    validate_radio_paths(config.year, config.gp)
    try:
        laps_df = _load_laps_df(config.year)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise SimulationDataUnavailable from exc

    if laps_df.empty or "GP_Name" not in laps_df.columns:
        raise SimulationDataUnavailable
    gp_keys = set(laps_df["GP_Name"].dropna().unique())
    if resolve_gp_key(gp_keys, config.gp) not in gp_keys or not (race_dir / "laps.parquet").is_file():
        raise SimulationNotFound("No replay data for the requested race.")

    try:
        # Telemetry CI also runs against a parent without this constructor option.
        schedule_kwargs: dict[str, Any] = {}
        if "scheduled_laps" in signature(RaceReplayEngine).parameters:
            schedule_kwargs["scheduled_laps"] = _scheduled_laps(race_dir, config.year, config.gp)
        engine = RaceReplayEngine(
            race_dir,
            driver_code=config.driver,
            team=config.team,
            interval_seconds=0.0,
            **schedule_kwargs,
        )
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise SimulationDataUnavailable from exc

    # Both the current and CI-pinned replay engines keep the selected driver's
    # rows here. A missing driver otherwise yields only skip states.
    if engine.rsm._driver.empty:
        raise SimulationNotFound("Driver not found in the requested race.")

    lap_start, lap_end = config.lap_range or (1, engine.total_laps)
    if not 1 <= lap_start <= lap_end <= engine.total_laps:
        raise InvalidLapRange("Lap range must be ordered and within the recorded race.")
    return _PreparedReplay(engine, laps_df, lap_start, lap_end)


def _load_plan_error_classifier() -> Callable[[Exception], bool]:
    """Require the native adapter and its terminal error handler before streaming."""
    try:
        # Importing the adapter also loads the plan selection and transport.
        import_module("src.f1_strat_manager.plan_model")
        from src.agents.strategy_orchestrator import is_terminal_plan_error
    except ImportError as exc:
        raise ProviderConfigurationError(
            "Update the strategy engine to enable native ChatGPT simulation."
        ) from exc
    return is_terminal_plan_error


def simulate_race(
    config: SimConfig, *, stop: Event | None = None
) -> Generator[dict[str, Any], None, None]:
    """Validate the provider and race data before returning the event stream."""
    provider = resolve_simulation_provider(config.provider, no_llm=config.no_llm)
    is_terminal_plan_error = _load_plan_error_classifier() if provider == "chatgpt" else None
    if not config.no_llm and config.profile == "fast":
        from importlib.util import find_spec

        if find_spec("src.strategy.inference.fast") is None:
            raise ProviderConfigurationError("Update the strategy engine to enable fast inference.")
    config = replace(config, gp=validate_gp_name(config.gp, year=config.year))
    replay = _prepare_replay(config)
    return _simulate_race(
        config,
        provider,
        replay,
        stop if stop is not None else Event(),
        is_terminal_plan_error=is_terminal_plan_error,
    )


def _simulate_race(
    config: SimConfig,
    provider: str | None,
    replay: _PreparedReplay,
    stop: Event,
    *,
    is_terminal_plan_error: Callable[[Exception], bool] | None,
) -> Generator[dict[str, Any], None, None]:
    """Yield a ``start`` event, one ``lap`` per lap, and a closing ``summary``.

    A per-lap failure emits an ``error`` event. A terminal ChatGPT plan error
    ends the lap loop and emits the summary for the run so far. Other lap
    failures allow the simulation to continue. Runtime failures outside the
    lap loop propagate to the endpoint for a terminal error frame.
    """
    engine, laps_df = replay.engine, replay.laps_df
    lap_start, lap_end = replay.lap_start, replay.lap_end
    yield {
        "type": "start",
        "data": StartEvent(
            gp=config.gp,
            year=config.year,
            driver=config.driver,
            team=config.team,
            lap_start=lap_start,
            lap_end=lap_end,
            total_laps=engine.total_laps,
            no_llm=config.no_llm,
            provider=provider,
            timestamp=datetime.now(timezone.utc).isoformat(),
        ).model_dump(),
    }

    if stop.is_set():
        return
    if not config.no_llm and os.getenv("F1_STRAT_COMPUTE_WARMUP") == "1":
        try:
            from src.strategy.startup import prewarm_models

            prewarm_models(config.profile, warm_nlp=False, compute=True)
        except Exception as exc:
            logger.warning("Compute warmup failed (%s), retrying on demand", type(exc).__name__)
    if stop.is_set():
        return

    state = _SummaryState()
    prev_lap_time = 0.0
    laps_processed = 0
    sim_start = time.monotonic()

    # Race Control feed for the Safety Car override (#459). RCM only, no Whisper: the
    # override needs the pre-parsed rcm.parquet, not radio transcription, and this is a
    # streaming path. A stateful tracker is fed each lap in order (O(n), unlike the
    # endpoint's replay-from-lap-1 helper) and re-asserts an active SC on laps whose RCM
    # window carries no fresh deploy message, mirroring the arcade's SimConnector. A
    # missing corpus degrades to no RCM, exactly the pre-fix behaviour.
    rcm_runner, sc_tracker = _build_rcm_feed(config.year, config.gp, laps_df)
    if stop.is_set():
        return

    # One DecisionMemory per race, same lifetime and shape as sc_tracker above.
    # A new stream starts with empty history and no previous synthesis.
    decision_memory = DecisionMemory()

    for lap_state in engine.replay():
        if stop.is_set():
            return
        lap_num = lap_state.get("lap_number", 0)
        if lap_num > lap_end:
            break
        if lap_num < lap_start:
            continue

        # DNF + incomplete-lap guard (mirrors the CLI, run_simulation_cli.py
        # L1551-1584). Without it _local_build_race_state defaults an empty
        # driver state to a P10 MEDIUM car and the loop keeps emitting lap
        # events (paying for the pipeline) for a car that retired (#441).
        skip_reason = _lap_skip_reason(lap_state.get("driver", {}))
        if skip_reason is not None:
            logger.info("Lap %s skipped (%s): no strategy pipeline call", lap_num, skip_reason)
            continue

        try:
            rcm_events = _rcm_events_for_lap(rcm_runner, sc_tracker, lap_num)
            race_state = _local_build_race_state(
                lap_state, prev_lap_time, config.risk_tolerance, rcm_events=rcm_events
            )
            if stop.is_set():
                return
            memory_block: Optional[str] = None
            plan_changed = False
            if config.no_llm:
                result = _run_no_llm_path(race_state, lap_state, laps_df)
            else:
                # Capture history before the engine advances this simulation's cadence.
                memory_block = decision_memory.block()
                from src.strategy.inference.engine import run_lap

                result, _agent_outputs, _timings = run_lap(
                    race_state, laps_df, lap_state, profile=config.profile, memory=decision_memory
                )
                # Recorded from the StrategyRecommendation itself, not from the
                # LapDecision built below: the DTO drops contingencies entirely and
                # this is the branch where pit_lap_target comes from the LLM rather
                # than N28, so a DTO-sourced record would mean something different
                # than the same field on the no-llm branch (see DecisionMemory's
                # docstring). The no-llm branch above never reaches this call, so
                # only online profiles record this history.
                decision_memory.record(lap_num, result)
                plan_changed = decision_memory.last_call_changed()

            if stop.is_set():
                return
            lap_time_s = lap_state.get("driver", {}).get("lap_time_s")
            decision = _parse_lap_decision(
                result,
                race_state,
                lap_state,
                lap_time_s,
                memory_block=memory_block,
                plan_changed=plan_changed,
            )
            _accumulate(state, decision, result)

            yield {"type": "lap", "data": decision.model_dump()}

            if lap_time_s:
                prev_lap_time = float(lap_time_s)
            laps_processed += 1
        except Exception as exc:
            logger.error("Simulation failed on lap %s (%s)", lap_num, type(exc).__name__)
            state.error_laps += 1
            yield {
                "type": "error",
                "data": ErrorEvent(lap=lap_num, message=INTERNAL_ERROR).model_dump(),
            }
            if is_terminal_plan_error is not None and is_terminal_plan_error(exc):
                break

        if config.interval_s > 0 and stop.wait(config.interval_s):
            return

    if stop.is_set():
        return

    wallclock_s = time.monotonic() - sim_start
    yield {
        "type": "summary",
        "data": _finalize_summary(state, wallclock_s, laps_processed).model_dump(),
    }
