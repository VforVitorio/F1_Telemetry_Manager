"""Cached loader for the featured laps parquet (multi-year).

The featured parquet is missing three columns the models were trained on, so this
loader restores them from the raw per-race parquets on the way in. See
:func:`_augment_from_raw` for why that happens here rather than in the file.
"""

import logging
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Lock
from typing import Dict, Optional

import pandas as pd

from backend.core.gp_paths import InvalidGPError, contained_data_path
from backend.core.paths import get_data_root

logger = logging.getLogger(__name__)

_cache: Dict[int, pd.DataFrame] = {}
_CACHE_LOCK = Lock()
_MAX_CACHED_SEASONS = 3


@dataclass(frozen=True)
class _SeasonLoad:
    refresh: bool
    completion: Future[Optional[pd.DataFrame]] = field(default_factory=Future)


_loads: dict[int, _SeasonLoad] = {}

# The featured parquet's missing columns are restored by the PARENT package, because the
# parent owns the data layer and every consumer needs the same answer. This module used
# to carry its own copy, which meant the backend was fixed and the CLI — `f1-sim`, the
# TFG's PMV — read the parquet straight from disk and shipped the degraded overtake gap
# on 100% of calls. One implementation, every consumer.
from src.f1_strat_manager.laps_augment import augment_featured_laps  # noqa: E402


def _copy_laps_for_caller(frame: pd.DataFrame) -> pd.DataFrame:
    owned = frame.copy(deep=True)
    owned.index = frame.index.copy(deep=True)
    owned.columns = frame.columns.copy(deep=True)
    # The parent's season dictionaries return themselves on deepcopy. Keep that
    # behavior within each caller's own snapshot, but detach their contents here.
    stints = frame.attrs.get("stint_correction_windows")
    if isinstance(stints, dict) and owned.attrs["stint_correction_windows"] is stints:
        owned.attrs["stint_correction_windows"] = type(stints)(deepcopy(dict(stints)))
    weather = frame.attrs.get("decision_weather")
    if isinstance(weather, dict) and owned.attrs["decision_weather"] is weather:
        owned.attrs["decision_weather"] = _copy_weather_windows(weather)
    return owned


def _copy_weather_windows(windows: dict) -> dict:
    # _weather_by_driver stores each reading as (finish_ns, (numeric readings...)).
    # Only the dictionaries around those scalar tuples need independent storage.
    races = {
        gp: {driver: laps.copy() for driver, laps in drivers.items()}
        for gp, drivers in windows["races"].items()
    }
    return type(windows)(windows, races=races)


def get_laps_df(year: int = 2025, *, refresh: bool = False) -> Optional[pd.DataFrame]:
    """Return caller-owned featured laps, including independent season metadata."""
    frame = _get_laps_snapshot(year, refresh=refresh)
    return _copy_laps_for_caller(frame) if frame is not None else None


def _get_laps_snapshot(year: int, *, refresh: bool = False) -> Optional[pd.DataFrame]:
    """Borrow a read-only snapshot, sharing one load per season and refresh."""
    with _CACHE_LOCK:
        # Keep serving the last good snapshot while a refresh loads its replacement.
        if not refresh and year in _cache:
            return _cache[year]
        pending = _loads.get(year)
        if pending is not None and (not refresh or pending.refresh):
            load = pending
            leader = False
        else:
            # A refresh supersedes a cold load that started before the data changed.
            load = _loads[year] = _SeasonLoad(refresh)
            leader = True

    if not leader:
        return load.completion.result()

    try:
        frame = _load_laps(year)
    except BaseException as exc:
        with _CACHE_LOCK:
            if _loads.get(year) is load:
                del _loads[year]
        load.completion.set_exception(exc)
        raise

    with _CACHE_LOCK:
        if _loads.get(year) is load:
            del _loads[year]
            if frame is not None:
                _cache.pop(year, None)
                _cache[year] = frame
                if len(_cache) > _MAX_CACHED_SEASONS:
                    del _cache[next(iter(_cache))]
    load.completion.set_result(frame)
    return frame


def _load_laps(year: int) -> Optional[pd.DataFrame]:
    try:
        path = contained_data_path("processed", f"laps_featured_{year}.parquet")
    except InvalidGPError:
        logger.warning("Season Parquet path was rejected")
        return None
    if not path.exists():
        logger.warning("Featured season Parquet is not available")
        return None
    df = augment_featured_laps(pd.read_parquet(path), year, data_root=get_data_root())
    logger.info("Loaded featured season Parquet")
    return df


def require_laps_df(year: int = 2025) -> pd.DataFrame:
    """Like get_laps_df but raises HTTPException(503) if unavailable.

    Returns the WHOLE SEASON. Anything that hands this to an agent must narrow it with
    :func:`scope_to_race` first — see that function for what happens otherwise.
    """
    from fastapi import HTTPException

    df = get_laps_df(year)
    if df is None:
        raise HTTPException(
            status_code=503,
            detail=f"Featured race data for {year} is not available.",
        )
    return df


def scope_to_race(
    laps_df: pd.DataFrame, lap_state: dict, gp_name: Optional[str] = None
) -> pd.DataFrame:
    """Narrow a season frame to the one race a ``lap_state`` describes.

    ``gp_name`` wins when given, which is what ``/recommend`` needs: its request carries an
    explicit ``gp_name`` field and the old code read ``request.gp_name or session_meta``.
    Dropping it here would silently ignore a documented input, and a caller that sends the
    race in the field but not in the lap_state would get the whole season back — the very
    bug this function exists to kill.

    THE ONE PLACE THIS IS DONE, and that is the point. Every agent lookup that takes a
    laps frame (``_get_lap_row``, ``_get_position_map``, ``_get_undercut_candidates``,
    ``_get_driver_stint``, the SC and overtake feature builders) filters by Driver and
    LapNumber but never by GP. Handed the whole season, they resolve to whichever race
    sorts first in the file: measured on the augmented 2025 frame, ``(VER, lap 20)``
    matches **21 rows across 21 Grands Prix** and every one of those lookups picks Austin.

    So a Model Lab run for Qatar computed its gap, its DRS window and every N12/N14 feature
    from Austin's telemetry, and the page rendered the answer as Qatar's.

    This is the #429/#480 lesson, which had reached ``run_lap`` and ``/recommend`` and the
    tyre-eval route — each with its own explanatory comment in this very repository — and
    none of the five per-agent POST routes or the five MCP tools the chat calls. Ten sites,
    one rule, so it lives here rather than being written an eleventh time.

    Delegates to the parent's ``_scope_laps_to_gp``: it already resolves the four spellings
    of a GP name and already falls back to the unscoped frame, loudly, rather than handing
    an agent an empty one. Applying it twice is a no-op, so a caller that was already
    scoped upstream loses nothing.
    """
    # From the LEAF module, never from `engine`: importing that one instantiates the radio
    # agent's three transformer models, so the first scoped request used to pay 16.7 s and
    # pull RoBERTa, the NER head, the RAG agent and the orchestrator into a worker that may
    # never serve a radio call. `src/agents/__init__` is lazy for exactly that reason.
    from src.strategy.inference.scoping import _scope_laps_to_gp

    if gp_name:
        lap_state = {
            **(lap_state or {}),
            "session_meta": {**((lap_state or {}).get("session_meta") or {}), "gp_name": gp_name},
        }
    return _scope_laps_to_gp(laps_df, lap_state)
