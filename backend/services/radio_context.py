"""Recorded radio and race-control context shared by strategy transports."""

import logging
from typing import Any, Dict, List

import pandas as pd

from backend.core.gp_paths import validate_gp_name, validate_radio_paths
from backend.core.paths import get_data_root

logger = logging.getLogger(__name__)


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
    gp = validate_gp_name(gp, year=year)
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
