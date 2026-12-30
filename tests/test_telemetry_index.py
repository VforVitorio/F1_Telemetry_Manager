import pandas as pd
import pytest
from backend.services.telemetry import telemetry_service as service
from backend.services.telemetry import source
from backend.services.telemetry.historical_metadata import circuit_length_m, resolve_driver_code


def unexpected_fallback(*args, **kwargs):
    raise AssertionError("Indexed request reached FastF1")


def test_gp_calendar_order_and_return_value_isolation(monkeypatch):
    monkeypatch.setattr(source.fastf1, "get_event_schedule", unexpected_fallback)
    calendars = {year: service.get_available_gps(year) for year in range(2022, 2026)}
    assert [len(gps) for gps in calendars.values()] == [22, 22, 24, 24]
    assert calendars[2025][:3] == [
        "Australian Grand Prix", "Chinese Grand Prix", "Japanese Grand Prix",
    ]
    assert calendars[2025][-4:] == [
        "São Paulo Grand Prix", "Las Vegas Grand Prix", "Qatar Grand Prix", "Abu Dhabi Grand Prix",
    ]
    assert "Mexico City Grand Prix" in calendars[2025]
    calendars[2025].clear()
    assert len(service.get_available_gps(2025)) == 24


def test_sprint_session_lists_keep_fastf1_abbreviation_behavior(monkeypatch):
    monkeypatch.setattr(source.fastf1, "get_event_schedule", unexpected_fallback)
    assert service.get_available_sessions(2022, "Spielberg") == ["FP1", "FP2", "SQ", "Q", "S", "R"]
    assert service.get_available_sessions(2023, "Lusail") == ["FP1", "Q", "S", "R"]
    sessions = service.get_available_sessions(2025, "Lusail")
    assert sessions == ["FP1", "SQ", "Q", "S", "R"]
    sessions.clear()
    assert service.get_available_sessions(2025, "Qatar") == ["FP1", "SQ", "Q", "S", "R"]


def test_known_race_aliases_preserve_sorted_payload_and_do_not_load(monkeypatch):
    monkeypatch.setattr(service, "SessionData", unexpected_fallback)
    codes = "ALB ALO ANT BEA BOR COL GAS HAD HAM HUL LAW LEC NOR OCO PIA RUS SAI STR TSU VER"
    expected = [{"code": code, "name": code} for code in codes.split()]
    for gp in ("Qatar Grand Prix", "Qatar", "Lusail"):
        assert service.get_available_drivers(2025, gp, "Race") == expected

    roster = service.get_available_drivers(2025, "Lusail", "R")
    roster[0]["name"] = "modified"
    assert service.get_available_drivers(2025, "Lusail", "r") == expected


def test_practice_replacements_and_2023_shootout_use_their_own_rosters(monkeypatch):
    monkeypatch.setattr(service, "SessionData", unexpected_fallback)
    practice = service.get_available_drivers(2025, "Sakhir", "Practice 1")
    qualifying = service.get_available_drivers(2025, "Sakhir", "Q")
    assert {"code": "IWA", "name": "IWA"} in practice
    assert {"code": "IWA", "name": "IWA"} not in qualifying
    assert {"code": "VER", "name": "VER"} not in practice
    assert {"code": "VER", "name": "VER"} in qualifying

    shootout = service.get_available_drivers(2023, "Qatar", "SS")
    assert shootout == service.get_available_drivers(2023, "Qatar", "Sprint Shootout")
    assert {"code": "SAI", "name": "SAI"} in shootout
    assert {"code": "SAI", "name": "SAI"} not in service.get_available_drivers(2023, "Qatar", "R")


@pytest.mark.parametrize(
    ("year", "gp", "session"),
    [
        (2099, "Qatar Grand Prix", "R"),
        (2025, "United States", "R"),
        (2025, "Italy", "R"),
        (2025, "Qatr", "R"),
        (2025, "Qatar", "1"),
        (2023, "Qatar", "SQ"),
        (2024, "Suzuka", "FP2"),
    ],
)
def test_unindexed_driver_requests_keep_the_fastf1_path(monkeypatch, year, gp, session):
    class SessionStub:
        def __init__(self, *, year, circuit, current_session):
            calls.append((year, circuit, current_session))
            self.session_data = self
            self.laps = pd.DataFrame([
                {"Driver": "VER", "FullName": "Max Verstappen"},
                {"Driver": "ALO", "FullName": "Fernando Alonso"},
                {"Driver": "VER", "FullName": "Duplicate Record"},
            ])

    calls = []
    monkeypatch.setattr(service, "SessionData", SessionStub)
    assert service.get_available_drivers(year, gp, session) == [
        {"code": "ALO", "name": "Alonso"},
        {"code": "VER", "name": "Verstappen"},
    ]
    assert calls == [(year, gp, session)]


@pytest.mark.parametrize(
    ("year", "gp", "meters"),
    [
        (2022, "Singapore", 5063),
        (2023, "Singapore Grand Prix", 4940),
        (2024, "Marina Bay", 4940),
        (2025, "Marina Bay", 4927),
        (2025, "Monza", 5793),
        (2025, "Emilia Romagna Grand Prix", 4909),
        (2025, "Miami Gardens", 5412),
        (2025, "Austin", 5513),
        (2025, "Las Vegas", 6201),
        (2025, "Italy", None),
        (2023, "Imola", None),
        (2026, "Miami", None),
    ],
)
def test_track_lengths_follow_season_and_layout(year, gp, meters):
    assert circuit_length_m(year, gp) == meters


def test_driver_names_and_codes_follow_the_season_roster():
    assert resolve_driver_code("Nyck de Vries", 2023) == "DEV"
    assert resolve_driver_code("De Vries", 2023) == "DEV"
    assert resolve_driver_code("DEV", 2025) is None
    assert resolve_driver_code("GABRIEL BORTOLETO", 2025) == "BOR"
    assert resolve_driver_code("Nico Hülkenberg", 2024) == "HUL"
    assert resolve_driver_code("Pereira", 2024) is None


@pytest.mark.parametrize("year", [2023, 2024, 2025])
@pytest.mark.parametrize("name", ["Sainz", "Carlos Sainz", "Carlos Sainz Jr", "Carlos Sainz Jr."])
def test_sainz_name_with_optional_suffix(year, name):
    assert resolve_driver_code(name, year) == "SAI"


@pytest.mark.parametrize("year", [2024, 2025])
def test_shared_surname_uses_the_race_roster(year):
    assert resolve_driver_code("Charles Leclerc", year) == "LEC"
    assert resolve_driver_code("Arthur Leclerc", year) == "LEL"
    assert resolve_driver_code("Leclerc", year) is None
    assert resolve_driver_code("Leclerc", year, gp="Yas Island") == "LEC"
    assert resolve_driver_code("Leclerc Jr", year, gp="Yas Island") is None
    assert resolve_driver_code("Leclerc", year, gp="Unindexed GP") is None


def test_shared_surname_is_refused_when_both_drivers_are_in_the_race(monkeypatch):
    from backend.services.telemetry import historical_metadata

    monkeypatch.setattr(
        historical_metadata, "indexed_event", lambda *_: {"drivers": {"R": ["LEC", "LEL"]}}
    )
    assert resolve_driver_code("Leclerc", 2025, gp="Yas Island") is None
