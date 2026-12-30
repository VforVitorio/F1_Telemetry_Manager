"""Resolve FastF1 events without confusing missing data with source failures."""

import logging

import fastf1
from fastf1.events import Event, EventSchedule

from .telemetry_index import indexed_event

logger = logging.getLogger(__name__)


class TelemetryNotFound(ValueError):
    """The source lists no event or session matching this request."""


class TelemetrySourceUnavailable(Exception):
    """The source could not load usable schedule or session data."""


def load_schedule(year: int) -> EventSchedule:
    """Load the season's schedule, including valid calendars with no races."""
    try:
        return fastf1.get_event_schedule(year, include_testing=False)
    except Exception as exc:
        logger.warning("Grand Prix schedule lookup failed", extra={"error_type": type(exc).__name__})
        raise TelemetrySourceUnavailable("The telemetry source could not load the schedule.") from exc


def _event_key(name: str) -> str:
    return " ".join(name.casefold().replace("_", " ").split())


def find_event(year: int, gp: str) -> Event:
    """Find an indexed alias or an unambiguous FastF1 calendar match."""
    schedule = load_schedule(year)
    indexed = indexed_event(year, gp)
    name = indexed["name"] if indexed is not None else gp
    requested = _event_key(name)
    for column in ("EventName", "OfficialEventName", "Location", "Country"):
        if column not in schedule:
            continue
        matching = schedule.loc[schedule[column].fillna("").map(_event_key).eq(requested)]
        if len(matching) == 1:
            return matching.iloc[0]
    raise TelemetryNotFound("Grand Prix not found in the requested season.")
