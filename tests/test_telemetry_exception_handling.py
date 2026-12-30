import logging

import pandas as pd
import pytest
from backend.services import telemetry_service as race_telemetry_service
from backend.services.telemetry import fastf1_client, source, telemetry_service
from backend.services.telemetry_service import _get_lap_data, get_circuit_domination_data
from fastf1.core import Laps


def test_gps_fallback_reports_lap_distance_in_metres():
    class Lap(dict):
        def get_telemetry(self):
            return pd.DataFrame({"X": [0, 30], "Y": [0, 40], "Speed": [100, 110]})

    lap = Lap(LapNumber=2, LapTime=pd.Timedelta(seconds=90))
    result = race_telemetry_service.extract_telemetry_from_lap(lap, "NOR")
    assert result["distance"] == [0.0, 5.0]


@pytest.mark.parametrize(
    "record",
    [
        {"Driver": "NOR", "IsPersonalBest": False, "LapTime": pd.Timedelta(seconds=90)},
        {"Driver": "NOR", "IsPersonalBest": True, "LapTime": pd.NaT},
    ],
)
def test_get_lap_data_reports_fastf1_empty_fastest_laps(record):
    laps = Laps(pd.DataFrame([record]))
    with pytest.raises(ValueError, match="No valid fastest lap available"):
        _get_lap_data(laps, "NOR", None, use_fastest_lap=True)

    valid_laps = Laps(
        pd.DataFrame(
            [
                {
                    "Driver": "NOR",
                    "IsPersonalBest": True,
                    "LapTime": pd.Timedelta(seconds=90),
                }
            ]
        )
    )
    fastest_lap = _get_lap_data(valid_laps, "NOR", None, use_fastest_lap=True)
    assert fastest_lap["Driver"] == "NOR"
    assert fastest_lap["LapTime"] == pd.Timedelta(seconds=90)


def test_get_lap_data_propagates_unexpected_fastest_lap_errors():

    class BrokenLaps:
        @staticmethod
        def pick_fastest():
            raise RuntimeError("selection bug")

    with pytest.raises(RuntimeError, match="selection bug"):
        _get_lap_data(BrokenLaps(), "NOR", None, use_fastest_lap=True)


def test_get_lap_telemetry_logs_only_safe_exception_type(monkeypatch, caplog):
    marker = "private-telemetry-exception"

    class BrokenSessionData:
        def __init__(self, **_kwargs):
            raise RuntimeError(marker)

    monkeypatch.setattr(telemetry_service, "SessionData", BrokenSessionData)
    with caplog.at_level(logging.ERROR, logger=telemetry_service.__name__):
        with pytest.raises(RuntimeError):
            telemetry_service.get_lap_telemetry(2025, "Australia", "R", "NOR", 8)

    assert "Telemetry request failed (RuntimeError)" in caplog.text
    assert marker not in caplog.text


def test_empty_fastf1_lap_lookup_does_not_log_requested_driver_names(monkeypatch, caplog):
    marker = "FORGED_DRIVER"

    class EmptyLaps:
        @staticmethod
        def pick_drivers(_drivers):
            return pd.DataFrame()

    class Session:
        laps = EmptyLaps()

    monkeypatch.setattr(fastf1_client, "get_loaded_session", lambda *_args: Session())
    session = fastf1_client.SessionData(2025, "Australia", "R", drivers=[f"NOR\n{marker}"])
    with caplog.at_level(logging.INFO, logger=fastf1_client.__name__):
        assert session.get_driver_lap_times().empty

    assert "No laps found for 1 requested drivers" in caplog.text
    assert marker not in caplog.text


@pytest.mark.parametrize(
    ("exception_type", "category"),
    [(ValueError, "invalid telemetry data"), (RuntimeError, "unexpected error")],
)
def test_circuit_processing_logs_fixed_failure_category(
    monkeypatch, caplog, exception_type, category
):
    driver_marker = "FORGED_DRIVER"
    exception_marker = "FORGED_EXCEPTION"

    class LapCollection:
        empty = False

        @staticmethod
        def pick_fastest():
            raise exception_type(f"lap selection failed\n{exception_marker}")

    class Laps:
        @staticmethod
        def pick_drivers(_drivers):
            return LapCollection()

    class CircuitInfo:
        rotation = 0

    class Session:
        laps = Laps()

        @staticmethod
        def get_circuit_info():
            return CircuitInfo()

    monkeypatch.setattr(race_telemetry_service, "get_loaded_session", lambda *_args: Session())
    with caplog.at_level(logging.ERROR, logger=race_telemetry_service.__name__):
        with pytest.raises(ValueError, match="No valid telemetry data"):
            get_circuit_domination_data(2025, "Australia", "R", [f"NOR\n{driver_marker}", "PIA"])

    assert driver_marker not in caplog.text
    assert exception_marker not in caplog.text
    assert caplog.messages == [f"Telemetry processing failed ({category})"] * 2


@pytest.mark.parametrize("point_count", [24, 30])
def test_circuit_processing_uses_first_successful_driver_as_reference(monkeypatch, point_count):
    telemetry = pd.DataFrame(
        {
            "X": range(point_count),
            "Y": [0.0] * point_count,
            "Speed": [200.0] * point_count,
        }
    )

    class FastestLap:
        @staticmethod
        def get_telemetry():
            return telemetry

    class LapCollection:
        empty = False

        def __init__(self, driver):
            self.driver = driver

        def pick_fastest(self):
            if self.driver == "NOR":
                raise RuntimeError("telemetry unavailable")
            return FastestLap()

    class Laps:
        @staticmethod
        def pick_drivers(drivers):
            return LapCollection(drivers[0])

    class CircuitInfo:
        rotation = 0

    class Session:
        laps = Laps()

        @staticmethod
        def get_circuit_info():
            return CircuitInfo()

    monkeypatch.setattr(race_telemetry_service, "get_loaded_session", lambda *_args: Session())
    result = get_circuit_domination_data(2025, "Australia", "R", ["NOR", "PIA"])

    assert len(result["x"]) == point_count
    assert len(result["y"]) == point_count
    assert len(result["colors"]) == point_count - 1
    assert [driver["driver"] for driver in result["drivers"]] == ["NOR", "PIA"]


def test_get_available_sessions_skips_only_unavailable_session_names(monkeypatch):
    class EventStub:
        def get_session(self, session_name):
            if session_name == "Q":
                return object()
            raise ValueError("session does not exist")

    monkeypatch.setattr(telemetry_service, "find_event", lambda year, gp: EventStub())

    # Exercise FastF1 fallback outside the bundled historical seasons.
    assert telemetry_service.get_available_sessions(2099, "Australia") == ["Q"]


def test_get_available_sessions_propagates_process_interrupts(monkeypatch):
    class EventStub:
        def get_session(self, session_name):
            raise KeyboardInterrupt

    monkeypatch.setattr(telemetry_service, "find_event", lambda year, gp: EventStub())

    with pytest.raises(KeyboardInterrupt):
        telemetry_service.get_available_sessions(2099, "Australia")


def test_get_available_sessions_reports_safe_schedule_error(monkeypatch, caplog):
    def fail_to_get_schedule(year, **kwargs):
        raise RuntimeError("schedule unavailable\nFORGED_EXCEPTION")

    monkeypatch.setattr(source.fastf1, "get_event_schedule", fail_to_get_schedule)

    with pytest.raises(source.TelemetrySourceUnavailable, match="could not load the schedule"):
        telemetry_service.get_available_sessions(2025, "Australia\nFORGED_REQUEST")
    assert caplog.messages == ["Grand Prix schedule lookup failed"]
    record = caplog.records[0]
    assert record.__dict__["error_type"] == "RuntimeError"
    assert "FORGED_EXCEPTION" not in caplog.text
    assert "FORGED_REQUEST" not in caplog.text


def test_get_lap_times_skips_and_logs_invalid_lap_time(monkeypatch, caplog):
    laps = pd.DataFrame(
        [
            {
                "IsAccurate": True,
                "LapTime": pd.Timedelta(seconds=90),
                "PitOutTime": pd.NaT,
                "PitInTime": pd.NaT,
                "Driver": "NOR",
                "LapNumber": 7,
                "Compound": "SOFT",
                "IsPersonalBest": True,
            },
            {
                "IsAccurate": True,
                "LapTime": "not a timedelta",
                "PitOutTime": pd.NaT,
                "PitInTime": pd.NaT,
                "Driver": "PIA\nFORGED_DRIVER",
                "LapNumber": "8\nFORGED_LAP",
                "Compound": "MEDIUM",
                "IsPersonalBest": False,
            },
        ]
    )

    class SessionDataStub:
        def __init__(self, **kwargs):
            pass

        def get_driver_lap_times(self, drivers):
            return laps

    monkeypatch.setattr(telemetry_service, "SessionData", SessionDataStub)

    with caplog.at_level(logging.WARNING, logger=telemetry_service.__name__):
        result = telemetry_service.get_lap_times(2025, "Australia", "R", ["NOR", "PIA"])

    assert result == [
        {
            "driver": "NOR",
            "lap_number": 7,
            "lap_time": 90.0,
            "is_valid": True,
            "is_personal_best": True,
            "compound": "soft",
        }
    ]
    assert "unsupported LapTime type str" in caplog.text
    assert "FORGED_DRIVER" not in caplog.text
    assert "FORGED_LAP" not in caplog.text
