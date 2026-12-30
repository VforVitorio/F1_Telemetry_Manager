"""Build the bundled historical Telemetry index from the pinned F1DB CSV zip."""

import argparse
import csv
import hashlib
import io
import json
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

YEARS = range(2022, 2026)
SHA256 = "4507ecb6ccdaba59a65432bcf2645bee9473a5d7ee04e70295c420a57a353780"
OUTPUT = Path(__file__).resolve().parents[1] / "static" / "telemetry_index.json"
METADATA_OUTPUT = OUTPUT.with_name("historical_metadata.json")
SESSION_TABLES = {
    "FP1": "free-practice-1",
    "FP2": "free-practice-2",
    "FP3": "free-practice-3",
    "SQ": "sprint-qualifying",
    "Q": "qualifying",
    "S": "sprint-race",
    "R": "race",
}
# Circuit names already used by the Telemetry and replay callers, checked
# against FastF1. F1DB supplies the remaining display and short event names.
GP_ALIASES = {
    "abu-dhabi": ("Yas Island",),
    "australia": ("Melbourne",),
    "austria": ("Spielberg",),
    "azerbaijan": ("Baku",),
    "bahrain": ("Sakhir",),
    "belgium": ("Spa-Francorchamps",),
    "canada": ("Montréal", "Montreal"),
    "china": ("Shanghai",),
    "emilia-romagna": ("Imola",),
    "france": ("Le Castellet",),
    "great-britain": ("Silverstone",),
    "hungary": ("Budapest",),
    "italy": ("Monza",),
    "japan": ("Suzuka",),
    "mexico": ("Mexico City", "Mexican Grand Prix"),
    "miami": ("Miami Gardens",),
    "netherlands": ("Zandvoort",),
    "qatar": ("Lusail",),
    "sao-paulo": ("Brazil", "Sao Paulo", "Sao Paulo Grand Prix"),
    "saudi-arabia": ("Jeddah",),
    "singapore": ("Marina Bay",),
    "spain": ("Barcelona",),
    "united-states": ("Austin",),
}
# These F1DB entries are absent from the corresponding local FastF1 race laps.
# The other 2023–2025 race rosters, including generated laps, matched.
RACE_EXCLUSIONS = {
    (2023, "singapore"): "STR",
    (2023, "qatar"): "SAI",
    (2024, "sao-paulo"): "ALB",
    (2025, "spain"): "STR",
}
# The short result tables below agree with the locally cached FastF1 laps.
VERIFIED_SHORT_ROSTERS = {
    (2025, "australia", "FP2"),
    (2025, "sao-paulo", "Q"),
}


def read_rows(archive, table):
    """Read an F1DB table from the archive without extracting it."""
    with archive.open(f"f1db-{table}.csv") as stream:
        return list(csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig")))


def read_session_results(archive, race_ids):
    """Group each actual session's results by F1DB race ID."""
    results = {}
    for code, table in SESSION_TABLES.items():
        by_race = defaultdict(list)
        for row in read_rows(archive, f"races-{table}-results"):
            if row["raceId"] in race_ids:
                by_race[row["raceId"]].append(row)
        results[code] = by_race
    return results


def event_sessions(year, race_id, results):
    """Use the session order and abbreviations exposed by the telemetry API."""
    sprint_qualifying = (year == 2022 and race_id in results["S"]) or (
        year >= 2024 and race_id in results["SQ"]
    )
    sessions = []
    for code in SESSION_TABLES:
        if code == "SQ":
            if sprint_qualifying:
                sessions.append(code)
        elif race_id in results[code]:
            sessions.append(code)
    return sessions


def driver_roster(rows, driver_codes, year, gp_id, code):
    """Translate a result table when it can establish a FastF1 lap roster."""
    codes = {driver_codes[row["driverId"]] for row in rows}
    invalid_code = any(
        len(driver) != 3 or not driver.isascii() or not driver.isalpha() for driver in codes
    )
    if not codes or invalid_code or len(codes) != len(rows):
        return None

    if code == "R" and year >= 2023:
        exclusion = RACE_EXCLUSIONS.get((year, gp_id))
        if exclusion is not None:
            codes.remove(exclusion)
    elif (year, gp_id, code) not in VERIFIED_SHORT_ROSTERS:
        # FastF1 can add generated laps to race-like sessions. Some partial
        # result tables miss entries, and a zero does not establish a presence
        # or absence in FastF1 laps.
        if len(codes) != 20 or any(not row["laps"] or int(row["laps"]) == 0 for row in rows):
            return None

    return sorted(codes)


def event_aliases(year, gp_id, gp, country_count):
    """Select published names and circuit aliases that identify one event."""
    aliases = set(GP_ALIASES.get(gp_id, ()))
    if gp_id == "great-britain":
        aliases.add("Great Britain" if year < 2024 else "United Kingdom")
    elif country_count == 1 or gp_id not in {"italy", "united-states"}:
        aliases.add(gp["name"])
    return sorted(aliases)


def build_metadata(archive):
    """Keep driver identities, circuit configurations and scheduled race lengths."""
    grand_prix = {row["id"]: row for row in read_rows(archive, "grands-prix")}
    races = [row for row in read_rows(archive, "races") if int(row["year"]) in YEARS]
    drivers = {row["id"]: row for row in read_rows(archive, "drivers")}
    race_years = {race["id"]: race["year"] for race in races}
    entrants = {str(year): set() for year in YEARS}
    for results in read_session_results(archive, race_years).values():
        for race_id, rows in results.items():
            entrants[race_years[race_id]].update(row["driverId"] for row in rows)

    rosters = {}
    for year, driver_ids in entrants.items():
        roster = defaultdict(set)
        for driver_id in driver_ids:
            row = drivers[driver_id]
            code = row["abbreviation"]
            if len(code) == 3 and code.isascii() and code.isalpha():
                roster[code].update(row[key] for key in ("name", "lastName", "fullName") if row[key])
        rosters[year] = {code: sorted(names) for code, names in roster.items()}

    events = {str(year): {} for year in YEARS}
    scheduled_laps = {str(year): {} for year in YEARS}
    lengths = defaultdict(dict)
    for race in races:
        gp_id = race["grandPrixId"]
        event = "Mexico City Grand Prix" if gp_id == "mexico" else grand_prix[gp_id]["fullName"]
        layout = race["circuitLayoutId"]
        length = round(float(race["courseLength"]) * 1000)
        if lengths[layout].setdefault(race["year"], length) != length:
            raise ValueError(f"Inconsistent length for circuit layout {layout} in {race['year']}")
        events[race["year"]][event] = layout
        # F1DB records scheduledLaps separately when a race ran short. For the
        # other events use the minimum race distance and the circuit length.
        # Recheck counts against Formula 1's event pages when extending YEARS.
        minimum_distance_m = 260_000 if gp_id == "monaco" else 305_000
        scheduled_laps[race["year"]][event] = (
            int(race["scheduledLaps"]) if race["scheduledLaps"] else minimum_distance_m // length + 1
        )
    return {
        "drivers": rosters,
        "events": events,
        "circuit_lengths_m": lengths,
        "scheduled_laps": scheduled_laps,
    }


def build_index(archive):
    """Reduce F1DB rows to chronological events and code-sorted session rosters."""
    grand_prix = {row["id"]: row for row in read_rows(archive, "grands-prix")}
    driver_codes = {row["id"]: row["abbreviation"] for row in read_rows(archive, "drivers")}
    races = sorted(
        (row for row in read_rows(archive, "races") if int(row["year"]) in YEARS),
        key=lambda row: (int(row["year"]), int(row["round"])),
    )
    sessions = read_session_results(archive, {race["id"] for race in races})
    seasons = {str(year): {} for year in YEARS}
    countries = Counter((row["year"], grand_prix[row["grandPrixId"]]["countryId"]) for row in races)
    for race in races:
        year = int(race["year"])
        race_id = race["id"]
        gp_id = race["grandPrixId"]
        gp = grand_prix[gp_id]
        name = "Mexico City Grand Prix" if gp_id == "mexico" else gp["fullName"]

        rosters = {}
        for code, results in sessions.items():
            rows = results.get(race_id)
            if rows is None:
                continue
            roster = driver_roster(rows, driver_codes, year, gp_id, code)
            if roster:
                key = "SS" if code == "SQ" and year == 2023 else code
                rosters[key] = roster

        country_count = countries[race["year"], gp["countryId"]]
        seasons[race["year"]][name] = {
            "aliases": event_aliases(year, gp_id, gp, country_count),
            "sessions": event_sessions(year, race_id, sessions),
            "drivers": rosters,
        }

    return {
        "version": 1,
        "source": {
            "name": "F1DB",
            "attribution": "F1DB and its contributors",
            "release": "v2026.23.0",
            "url": "https://github.com/f1db/f1db/releases/tag/v2026.23.0",
            "license": "CC BY 4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "archive_sha256": SHA256,
            "changes": (
                "Selected the 2022–2025 Grand Prix and session results, joined driver "
                "abbreviations, added Telemetry aliases, and sorted rosters by code. "
                "Adjusted event and session display names for FastF1 compatibility. "
                "Excluded four F1DB race entries absent from local FastF1 laps and "
                "omitted rosters with unresolved partial or zero-lap results."
            ),
        },
        "seasons": seasons,
    }


def main():
    """Verify the release archive and write reproducible UTF-8 JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="F1DB v2026.23.0 CSV zip")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--metadata-output", type=Path)
    args = parser.parse_args()
    with args.archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            parser.error("F1DB archive SHA-256 does not match the pinned release")

    with ZipFile(args.archive) as archive:
        if args.output or not args.metadata_output:
            with (args.output or OUTPUT).open("w", encoding="utf-8", newline="\n") as stream:
                json.dump(build_index(archive), stream, ensure_ascii=False, separators=(",", ":"))
                stream.write("\n")
        if args.metadata_output or not args.output:
            metadata = build_metadata(archive)
            metadata["source"] = {
                "attribution": "F1DB and its contributors",
                "release": "v2026.23.0",
                "license": "https://creativecommons.org/licenses/by/4.0/",
                "archive_sha256": SHA256,
                "changes": "Selected 2022–2025 entrants, layout lengths and scheduled race laps.",
                "schedule_verification_url": "https://www.formula1.com/en/racing",
            }
            path = args.metadata_output or METADATA_OUTPUT
            path.write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
                newline="\n",
            )


if __name__ == "__main__":
    main()
