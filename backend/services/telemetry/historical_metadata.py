"""Season driver identities and circuit layouts from the bundled F1DB data."""

import json
import logging
import unicodedata
from pathlib import Path

from .telemetry_index import indexed_event

logger = logging.getLogger(__name__)
_METADATA_PATH = Path(__file__).resolve().parents[2] / "static" / "historical_metadata.json"


def _read_metadata() -> dict:
    try:
        return json.loads(_METADATA_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Historical metadata unavailable", extra={"error_type": type(exc).__name__})
        return {}


_METADATA = _read_metadata()


def _name_key(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    normalized = " ".join("".join(c for c in decomposed if not unicodedata.combining(c)).split())
    return normalized.removesuffix(".") if normalized.endswith(" jr.") else normalized


def season_driver_codes(year: int) -> list[str]:
    """Return codes for drivers recorded in sessions in the selected season."""
    return sorted(_METADATA.get("drivers", {}).get(str(year), {}))


def resolve_driver_code(driver: str, year: int, *, gp: str | None = None) -> str | None:
    """Resolve a season identity, using the indexed race roster to break name ties."""
    roster = _METADATA.get("drivers", {}).get(str(year), {})
    code = driver.strip().upper()
    if code in roster:
        return code
    key = _name_key(driver)
    matches = []
    for code, names in roster.items():
        name_keys = {_name_key(name) for name in names}
        if key in name_keys or f"{key} jr" in name_keys:
            matches.append(code)
    if len(matches) > 1 and gp is not None:
        event = indexed_event(year, gp)
        race_roster = event["drivers"].get("R") if event is not None else None
        if race_roster is not None:
            matches = [code for code in matches if code in race_roster]
    return matches[0] if len(matches) == 1 else None


def circuit_length_m(year: int, gp: str) -> int | None:
    """Return the layout length recorded for this event and season."""
    event = indexed_event(year, gp)
    if event is None:
        return None
    layout = _METADATA.get("events", {}).get(str(year), {}).get(event["name"])
    return _METADATA.get("circuit_lengths_m", {}).get(layout, {}).get(str(year))


def scheduled_race_laps(year: int, gp: str) -> int | None:
    """Return the published race distance, independent of the recorded finish."""
    event = indexed_event(year, gp)
    if event is None:
        return None
    return _METADATA.get("scheduled_laps", {}).get(str(year), {}).get(event["name"])
