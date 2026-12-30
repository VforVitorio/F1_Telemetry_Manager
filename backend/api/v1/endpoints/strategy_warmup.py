"""Prepare replay data and local strategy models through a bounded HTTP route."""

import logging
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.core.gp_paths import InvalidGPError, contained_data_path, resolve_race_dir
from backend.core.rate_limit import rate_limit
from backend.models.http_responses import PublicError, public_errors

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/strategy", tags=["strategy"])
_warmup_lock = Lock()


class WarmupRequest(BaseModel):
    """Pick a race from the 2025 strategy calendar before opening the cache."""

    model_config = ConfigDict(extra="forbid")

    year: Literal[2025] = 2025
    gp: str = Field(min_length=1, max_length=80)


class WarmupResult(BaseModel):
    """Readiness of the required strategy resources and the optional RCM feed."""

    year: int
    gp: str
    ready: bool
    models: tuple[str, ...]
    rcm_ready: bool


def _validate_warmup_gp(gp: str) -> str:
    from src.f1_strat_manager.gp_slugs import (
        COUNTRY_SLUG_BY_GP,
        EVENT_NAME_BY_SLUG,
        resolve_gp_key,
    )

    name = resolve_gp_key(EVENT_NAME_BY_SLUG, gp.strip())
    alias = COUNTRY_SLUG_BY_GP.get(name, name.casefold())
    for canonical, event in EVENT_NAME_BY_SLUG.items():
        if name.casefold() in {canonical.casefold(), event.casefold()} or (
            alias == COUNTRY_SLUG_BY_GP[canonical]
        ):
            return canonical
    raise HTTPException(400, detail="Choose a supported 2025 Grand Prix.")


@router.post(
    "/warmup",
    operation_id="warmup_strategy",
    response_model=WarmupResult,
    dependencies=[Depends(rate_limit("strategy-warmup", capacity=2, per_minute=2))],
    responses={
        **public_errors(400, 429),
        409: {"model": PublicError, "description": "Strategy warmup is already running on this backend."},
        503: {"model": PublicError, "description": "The strategy cache or local models could not be prepared."},
    },
)
def warmup(request: WarmupRequest) -> WarmupResult:
    """Prepare a replay and load local weights in the worker thread."""
    gp = _validate_warmup_gp(request.gp)
    if not _warmup_lock.acquire(blocking=False):
        raise HTTPException(409, detail="Strategy warmup is in progress. Retry shortly.")
    try:
        return _prepare_strategy(request.year, gp)
    except InvalidGPError as exc:
        raise HTTPException(400, detail="Race data path is unavailable.") from exc
    except Exception as exc:
        logger.error("Strategy warmup failed (%s)", type(exc).__name__)
        raise HTTPException(
            503, detail="Strategy data or local models are unavailable. Check the backend logs."
        ) from exc
    finally:
        _warmup_lock.release()


def _prepare_strategy(year: int, gp: str) -> WarmupResult:
    # The API-boundary CI job mounts an earlier parent revision. Import these
    # capabilities only when warmup is actually requested.
    from backend.utils.laps_cache import get_laps_df

    from src.f1_strat_manager.data_cache import ensure_strategy_data, race_folder
    from src.strategy.startup import prewarm_models

    race_folder_name = race_folder(year, gp)
    raw_parts = ("raw", str(year), race_folder_name)
    for filename in ("laps.parquet", "metadata.json", "weather.parquet"):
        contained_data_path(*raw_parts, filename)
    resolve_race_dir(year, gp)
    contained_data_path("models")
    contained_data_path("processed", f"laps_featured_{year}.parquet")
    rcm_path = _validate_rcm_paths(year, gp)

    logger.info("Preparing strategy data")
    race_dir = ensure_strategy_data(year, gp, show_progress=False)
    if resolve_race_dir(year, gp) != race_dir.resolve():
        raise InvalidGPError("Prepared race directory does not match the replay directory")
    laps = get_laps_df(year)

    def has_timing(frame):
        return (
            frame is not None
            and "Time_s" in frame
            and frame.loc[frame["GP_Name"].eq(gp), "Time_s"].notna().any()
        )

    if not has_timing(laps):
        laps = get_laps_df(year, refresh=True)
        if not has_timing(laps):
            raise FileNotFoundError("Selected race has no usable session timing")

    logger.info("Loading local strategy models")
    prewarm_models("rich", warm_nlp=False)
    logger.info("Strategy warmup ready")
    return WarmupResult(
        year=year,
        gp=gp,
        ready=True,
        models=("pace", "situation", "pit", "tire"),
        rcm_ready=rcm_path.is_file(),
    )


def _validate_rcm_paths(year: int, gp: str) -> Path:
    from src.f1_strat_manager.gp_slugs import resolve_gp_slug

    slug = resolve_gp_slug(gp)
    contained_data_path("processed", "race_radios", str(year), slug, "radios.parquet")
    return contained_data_path("processed", "race_radios", str(year), slug, "rcm.parquet")
