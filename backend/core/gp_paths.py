"""Allowlisted GP names and contained race/corpus paths for backend callers."""

import sys
from pathlib import Path, PureWindowsPath

from backend.core.paths import get_data_root, get_repo_root

# The backend also runs from the submodule working directory.
if str(get_repo_root()) not in sys.path:
    sys.path.insert(0, str(get_repo_root()))


class InvalidGPError(ValueError):
    """Refuse unknown identifiers or paths outside the configured data root."""


# Localized names and nicknames accepted by earlier MCP clients.
_FRIENDLY_ALIASES = {
    "bahrein": "Sakhir", "baréin": "Sakhir", "barein": "Sakhir",
    "saudi": "Jeddah", "arabia saudita": "Jeddah", "arabia": "Jeddah", "yeda": "Jeddah",
    "japón": "Suzuka", "japon": "Suzuka",
    "emilia": "Imola", "emilia romagna": "Imola",
    "mónaco": "Monaco", "canadá": "Montréal",
    "españa": "Barcelona", "espana": "Barcelona", "cataluña": "Barcelona", "catalunya": "Barcelona",
    "red bull ring": "Spielberg",
    "great britain": "Silverstone", "united kingdom": "Silverstone",
    "gran bretaña": "Silverstone", "gran bretana": "Silverstone",
    "uk": "Silverstone", "reino unido": "Silverstone",
    "hungría": "Budapest", "hungria": "Budapest",
    "bélgica": "Spa-Francorchamps", "belgica": "Spa-Francorchamps",
    "spa": "Spa-Francorchamps", "francorchamps": "Spa-Francorchamps",
    "países bajos": "Zandvoort", "paises bajos": "Zandvoort", "holanda": "Zandvoort",
    "italia": "Monza", "azerbaiyán": "Baku", "azerbaiyan": "Baku", "bakú": "Baku",
    "singapur": "Marina Bay", "united states": "Austin", "cota": "Austin",
    "estados unidos": "Austin", "us gp": "Austin",
    "méxico": "Mexico City", "ciudad de méxico": "Mexico City",
    "brasil": "São Paulo", "interlagos": "São Paulo",
    "vegas": "Las Vegas", "catar": "Lusail",
    "abu dhabi": "Yas Island", "yas marina": "Yas Island", "uae": "Yas Island",
}


def validate_gp_name(gp: str, *, year: int | None = None) -> str:
    """Return a canonical friendly GP name, refusing path syntax before any I/O."""
    if not isinstance(gp, str) or not gp.strip():
        raise InvalidGPError("Unknown or invalid Grand Prix")
    name = gp.strip()
    if any(char in name for char in ("/", "\\", ":", "\x00")) or PureWindowsPath(name).drive:
        raise InvalidGPError("Unknown or invalid Grand Prix")
    from src.arcade.config import GP_TO_LOCATION
    from src.f1_strat_manager.gp_slugs import (
        COUNTRY_SLUG_BY_GP,
        canonical_gp_name,
        slug_from_event_name,
    )

    if year is not None:
        from backend.services.telemetry.telemetry_index import indexed_event

        event = indexed_event(year, name.replace("_", " "))
        if event is not None and (slug := slug_from_event_name(event["name"])):
            return slug
    name = _FRIENDLY_ALIASES.get(name.casefold(), name)
    candidates = {**GP_TO_LOCATION, **COUNTRY_SLUG_BY_GP}
    for alias, value in candidates.items():
        if name.casefold() == alias.casefold():
            name = canonical_gp_name(value if alias in GP_TO_LOCATION else alias)
            break
    name = slug_from_event_name(name) or canonical_gp_name(name.replace(" ", "_"))
    for friendly, slug in COUNTRY_SLUG_BY_GP.items():
        if name.casefold() in {friendly.casefold(), slug.casefold()}:
            return next(key for key, value in COUNTRY_SLUG_BY_GP.items() if value == slug)
    raise InvalidGPError("Unknown or invalid Grand Prix")


def contained_data_path(*parts: str) -> Path:
    """Resolve a data path and reject links escaping its root or year directory.

    Each prefix must stay under its resolved parent. This includes existing
    symlinks and Windows junctions, even when the final file does not exist.
    """
    parent = get_data_root().resolve()
    for part in parts:
        try:
            candidate = (parent / part).resolve()
        except (OSError, RuntimeError) as exc:
            raise InvalidGPError("Race data path is unavailable") from exc
        if candidate == parent or not candidate.is_relative_to(parent):
            raise InvalidGPError("Race data path is unavailable")
        parent = candidate
    return parent


def resolve_race_dir(year: int, gp: str) -> Path:
    """Return an allowlisted raw race folder, checking replay files for escapes."""
    friendly = validate_gp_name(gp, year=year)
    from src.arcade.config import GP_TO_LOCATION
    from src.f1_strat_manager.data_cache import race_folder

    folder = GP_TO_LOCATION.get(friendly, friendly)
    canonical = race_folder(year, friendly)
    names = dict.fromkeys((canonical, canonical.replace("_", " "), folder, friendly))
    existing = None
    for name in names:
        candidate = contained_data_path("raw", str(year), name)
        laps = contained_data_path("raw", str(year), name, "laps.parquet")
        metadata = contained_data_path("raw", str(year), name, "metadata.json")
        contained_data_path("raw", str(year), name, "weather.parquet")
        if laps.is_file() and metadata.is_file():
            return candidate
        if candidate.is_dir():
            existing = existing or candidate
    return existing or contained_data_path("raw", str(year), canonical)


def resolve_radio_slug(gp: str, *, year: int | None = None) -> str:
    """Return the radio corpus slug, independently of the raw folder spelling."""
    friendly = validate_gp_name(gp, year=year)
    from src.f1_strat_manager.gp_slugs import COUNTRY_SLUG_BY_GP

    return COUNTRY_SLUG_BY_GP[friendly]


def validate_radio_paths(year: int, gp: str) -> str:
    """Validate corpus files before a radio runner or loader receives a GP."""
    slug = resolve_radio_slug(gp, year=year)
    for filename in ("radios.parquet", "rcm.parquet"):
        contained_data_path("processed", "race_radios", str(year), slug, filename)
    contained_data_path("processed", "radio_nlp", str(year), slug, "transcripts.json")
    return slug
