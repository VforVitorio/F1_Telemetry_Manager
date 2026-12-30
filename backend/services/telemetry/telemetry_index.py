"""Read the bundled Telemetry index once and resolve known requests."""

import json
import logging
from pathlib import Path
from typing import TypedDict

logger = logging.getLogger(__name__)

_INDEX_PATH = Path(__file__).resolve().parents[2] / "static" / "telemetry_index.json"
_SESSION_LABELS = {
    "practice 1": "FP1",
    "practice 2": "FP2",
    "practice 3": "FP3",
    "qualifying": "Q",
    "sprint shootout": "SS",
    "sprint qualifying": "SQ",
    "sprint": "S",
    "race": "R",
}


class IndexedEvent(TypedDict):
    name: str
    aliases: list[str]
    sessions: list[str]
    drivers: dict[str, list[str]]


def _load_index() -> tuple[dict[int, list[str]], dict[int, dict[str, IndexedEvent]]]:
    """Prepare ordered schedules and exact, unambiguous aliases."""
    try:
        index = json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
        if index["version"] != 1:
            raise ValueError("Unsupported telemetry index version")

        schedules = {}
        events = {}
        for season, schedule in index["seasons"].items():
            year = int(season)
            schedules[year] = list(schedule)
            by_name: dict[str, IndexedEvent] = {}
            ambiguous = set()
            for name, event in schedule.items():
                event = {"name": name, **event}
                for label in (name, *event["aliases"]):
                    key = label.casefold()
                    if key in by_name and by_name[key] is not event:
                        ambiguous.add(key)
                    by_name[key] = event
            for key in ambiguous:
                del by_name[key]
            events[year] = by_name
        return schedules, events
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("Telemetry index unavailable (%s)", type(exc).__name__)
        return {}, {}


_SCHEDULES, _EVENTS = _load_index()


def indexed_gps(year: int) -> list[str] | None:
    """Return a fresh chronological GP list for a bundled season."""
    schedule = _SCHEDULES.get(year)
    return list(schedule) if schedule is not None else None


def indexed_event(year: int, gp: str) -> IndexedEvent | None:
    """Find a GP only by its display name or a published alias."""
    return _EVENTS.get(year, {}).get(gp.strip().casefold())


def indexed_drivers(year: int, gp: str, session: str) -> list[dict[str, str]] | None:
    """Return the existing driver payload for an indexed session."""
    event = indexed_event(year, gp)
    if event is None:
        return None

    code = _SESSION_LABELS.get(session.casefold(), session.upper())
    if year == 2022 and code == "SQ":
        code = "S"
    roster = event["drivers"].get(code)
    if roster is None:
        return None
    # FastF1's Laps records have the abbreviation but no FullName field.
    return [{"code": driver, "name": driver} for driver in roster]
