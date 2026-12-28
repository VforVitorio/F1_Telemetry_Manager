import pandas as pd
import pytest
from backend.services.telemetry import telemetry_service as service


def unexpected_fallback(*args, **kwargs):
    raise AssertionError("Indexed request reached FastF1")


def test_gp_calendar_order_and_return_value_isolation(monkeypatch):
    monkeypatch.setattr(service.fastf1, "get_event_schedule", unexpected_fallback)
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
    monkeypatch.setattr(service.fastf1, "get_event", unexpected_fallback)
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
