"""Verify the public errors, generated-client inputs and lap validity over HTTP."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from fastf1.core import Laps

if not os.getenv("F1_BOUNDARY_FULL"):
    parent = Path(os.environ.get("F1_PARENT_SOURCE", Path(__file__).resolve().parents[3]))
    if not (parent / "src" / "f1_strat_manager" / "gp_slugs.py").is_file():
        pytest.skip(
            "Run F1_BOUNDARY_FULL=1 with parent source for mounted API contracts",
            allow_module_level=True,
        )


def test_all_mounted_operations_have_unique_ids_and_typed_success(mounted_client):
    schema = mounted_client.get("/openapi.json").json()
    operations = {
        (method, path): operation
        for path, methods in schema["paths"].items()
        for method, operation in methods.items()
    }
    ids = {operation["operationId"] for operation in operations.values()}
    assert len(operations) == len(ids)
    for operation in operations.values():
        response = operation["responses"].get("200") or operation["responses"]["202"]
        (media,) = response["content"].values()
        assert media["schema"]

    tools = {
        "/telemetry/lap-times": "get_lap_times",
        "/telemetry/lap-telemetry": "get_telemetry",
        "/telemetry/race-data": "get_race_data",
        "/comparison/compare": "compare_drivers",
    }
    for path, expected in tools.items():
        assert operations["get", f"/api/v1{path}"]["operationId"] == expected

    for path in ("message", "stream", "status", "tool-message", "tool-message-stream"):
        assert any(route == f"/api/v1/chat/{path}" for _, route in operations)
    for path in ("tire", "tire-range", "situation", "pit", "radio", "recommend"):
        operation = operations["post", f"/api/v1/strategy/{path}"]
        assert all(param["name"] != "year" for param in operation.get("parameters", []))
        assert operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]


@pytest.mark.parametrize(
    ("method", "route", "arguments"),
    [
        ("GET", "available-gps", {"params": {"gp": "unknown225"}}),
        ("POST", "pace", {"json": {"lap_state": {"session_meta": {"gp_name": "unknown225"}}}}),
        ("POST", "rag", {"params": {"gp": "unknown225"}, "json": {"question": "What is DRS?"}}),
    ],
)
def test_strategy_gp_boundary_documents_its_bad_request(mounted_client, method, route, arguments):
    path = f"/api/v1/strategy/{route}"
    response = mounted_client.request(method, path, **arguments)
    assert response.status_code == 400
    assert response.json() == {"detail": "Unknown GP or unavailable race path."}

    schema = mounted_client.get("/openapi.json").json()
    documented = schema["paths"][path][method.lower()]["responses"]["400"]
    assert documented["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PublicError",
    }


def test_lap_times_separates_validity_from_personal_best(mounted_client, monkeypatch):
    from backend.services.telemetry import fastf1_client

    laps = Laps(
        {
            "Driver": ["NOR"] * 4,
            "DriverNumber": ["4"] * 4,
            "LapNumber": [2, 3, 4, 5],
            "LapTime": pd.to_timedelta([89.0, 91.0, 88.0, 119.0], unit="s"),
            "IsAccurate": [True, True, True, False],
            "IsPersonalBest": [True, False, False, pd.NA],
            "Deleted": [False, False, True, False],
            "PitInTime": [pd.NaT] * 4,
            "PitOutTime": [pd.NaT] * 4,
            "Compound": ["SOFT"] * 4,
        }
    )
    monkeypatch.setattr(fastf1_client, "get_loaded_session", lambda *_args: SimpleNamespace(laps=laps))
    url = "/api/v1/telemetry/lap-times"
    response = mounted_client.get(
        url, params={"year": 2025, "gp": "Australia", "session": "R", "drivers": "NOR"}
    )
    assert response.status_code == 200
    flags = [
        (lap["lap_number"], lap["is_valid"], lap["is_personal_best"])
        for lap in response.json()["lap_times"]
    ]
    assert flags == [(2, True, True), (3, True, False), (4, False, False), (5, False, False)]


@pytest.mark.parametrize(
    ("route", "body"),
    [
        ("tire-range", {"year": 2024, "gp": "Monaco", "driver": "LEC", "lap_start": 2, "lap_end": 3}),
        ("situation", {"lap_state": {"session_meta": {"year": 2024, "gp_name": "Monaco"}}}),
        ("recommend", {"year": 2024, "lap_state": {"session_meta": {"gp_name": "Monaco"}}}),
    ],
)
def test_strategy_loads_season_from_body(mounted_client, monkeypatch, route, body):
    from fastapi import HTTPException

    from backend.api.v1.endpoints import strategy

    seen = []

    def missing_season(year):
        seen.append(year)
        raise HTTPException(503, detail=f"Data unavailable for {year}")

    monkeypatch.setattr(strategy, "_require_laps_df", missing_season)
    response = mounted_client.post(f"/api/v1/strategy/{route}?year=2023", json=body)
    assert response.status_code == 503
    assert response.json() == {"detail": "Data unavailable for 2024"}
    assert seen == [2024]


def test_invalid_season_is_rejected_before_loading_strategy_data(mounted_client, monkeypatch):
    from backend.api.v1.endpoints import strategy

    def unexpected_load(_year):
        pytest.fail("A malformed season reached the data loader")

    monkeypatch.setattr(strategy, "_require_laps_df", unexpected_load)
    response = mounted_client.post(
        "/api/v1/strategy/situation",
        json={"lap_state": {"session_meta": {"year": "banana"}}},
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "lap_state"]


@pytest.mark.parametrize(
    ("method", "route", "arguments", "location"),
    [
        (
            "POST",
            "situation",
            {"json": {"lap_state": {"session_meta": {"gp_name": "Monaco", "year": "banana"}}}},
            ["body", "lap_state", "session_meta", "year"],
        ),
        (
            "POST",
            "tire-range",
            {"json": {"year": "banana", "gp": "Monaco", "driver": "LEC", "lap_start": 2, "lap_end": 3}},
            ["body", "year"],
        ),
        (
            "GET",
            "lap-range",
            {"params": {"year": "banana", "gp": "Monaco", "driver": "LEC"}},
            ["query", "year"],
        ),
    ],
)
def test_invalid_season_with_a_gp_returns_field_error(
    mounted_client, monkeypatch, method, route, arguments, location,
):
    from backend.api.v1.endpoints import strategy

    def unexpected_path(*_args):
        pytest.fail("A malformed season reached GP path validation")

    monkeypatch.setattr(strategy, "resolve_race_dir", unexpected_path)
    response = mounted_client.request(method, f"/api/v1/strategy/{route}", **arguments)
    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert error["loc"] == location
    assert error["type"] == "int_parsing"


@pytest.mark.parametrize(
    ("route", "tool", "arguments", "status", "expected"),
    [
        ("available-gps", "list_available_gps", {"year": 2024}, 503,
         "Featured race data for 2024 is not available."),
        ("available-drivers", "list_available_drivers", {"year": 2024, "gp": "Monaco"}, 503,
         "Featured race data for 2024 is not available."),
        ("lap-range", "get_lap_range", {"year": 2024, "gp": "Monaco", "driver": "LEC"}, 503,
         "Featured race data for 2024 is not available."),
        ("available-drivers", "list_available_drivers", {"gp": "Monaco"}, 404,
         "No featured lap data for the requested Grand Prix."),
        ("lap-range", "get_lap_range", {"gp": "Monza", "driver": "LEC"}, 404,
         "No featured laps for the requested driver."),
        ("available-gps", "list_available_gps", {"year": 2023}, 200, {"gps": []}),
        ("available-drivers", "list_available_drivers", {"gp": "Monza"}, 200, {"drivers": ["VER"]}),
        ("lap-range", "get_lap_range", {"gp": "Monza", "driver": "VER"}, 200,
         {"min_lap": 1, "max_lap": 1}),
    ],
)
async def test_strategy_selectors_agree_over_rest_and_mcp(
    mounted_client, monkeypatch, route, tool, arguments, status, expected
):
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from backend.mcp_tools import mcp
    from backend.services import strategy_data

    laps = pd.DataFrame([{"GP_Name": "Monza", "Driver": "VER", "LapNumber": 1}])
    seasons = {2025: laps, 2023: laps.iloc[:0]}
    monkeypatch.setattr(strategy_data, "get_laps_df", seasons.get)

    response = mounted_client.get(f"/api/v1/strategy/{route}", params=arguments)
    assert response.status_code == status
    async with Client(mcp) as client:
        if status == 200:
            assert response.json() == expected
            result = await client.call_tool(tool, arguments)
            assert json.loads(result.data) == expected
        else:
            assert response.json() == {"detail": expected}
            with pytest.raises(ToolError) as error:
                await client.call_tool(tool, arguments)
            assert str(error.value) == expected


def test_pace_without_a_reference_median_serializes_as_null(mounted_client, monkeypatch):
    from src.agents import pace_agent

    result = pace_agent.PaceOutput(
        lap_time_pred=90.2,
        delta_vs_prev=-0.3,
        delta_vs_median=float("nan"),
        ci_p10=90.0,
        ci_p90=90.5,
    )
    monkeypatch.setattr(pace_agent, "run_pace_agent_from_state", lambda _state: result)
    response = mounted_client.post("/api/v1/strategy/pace", json={"lap_state": {}})
    assert response.status_code == 200
    assert response.json()["result"]["delta_vs_median"] is None


@pytest.mark.parametrize(
    ("route", "query"),
    [
        ("gps", ""),
        ("sessions", "&gp=Monaco"),
        ("drivers", "&gp=Monaco&session=R"),
        ("lap-times", "&gp=Monaco&session=R&drivers=LEC"),
        ("lap-telemetry", "&gp=Monaco&session=R&driver=LEC&lap_number=3"),
    ],
)
def test_telemetry_reports_source_failure_instead_of_empty(
    mounted_client, monkeypatch, route, query,
):
    from backend.services.telemetry import source

    def failed_schedule(*_args, **_kwargs):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(source.fastf1, "get_event_schedule", failed_schedule)
    response = mounted_client.get(f"/api/v1/telemetry/{route}?year=2099{query}")
    assert response.status_code == 503
    assert response.json() == {"detail": "The telemetry source could not load the schedule."}
    operation = mounted_client.get("/openapi.json").json()["paths"][f"/api/v1/telemetry/{route}"]["get"]
    assert {"422", "503", "500"} <= operation["responses"].keys()


@pytest.mark.parametrize(("route", "query"), [
    ("sessions", "&gp=Silverstone"),
    ("drivers", "&gp=Silverstone&session=R"),
    ("lap-times", "&gp=Silverstone&session=R&drivers=LEC"),
])
def test_telemetry_reports_missing_event_in_an_available_calendar(
    mounted_client, monkeypatch, route, query,
):
    from backend.services.telemetry import source

    calendar = pd.DataFrame([{"EventName": "Monaco Grand Prix", "Location": "Monaco"}])
    monkeypatch.setattr(source.fastf1, "get_event_schedule", lambda *_args, **_kwargs: calendar)
    response = mounted_client.get(f"/api/v1/telemetry/{route}?year=2099{query}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Grand Prix not found in the requested season."}


def test_empty_loaded_telemetry_selections_are_successful(mounted_client, monkeypatch):
    from backend.services.telemetry import fastf1_client, telemetry_service

    event = SimpleNamespace(get_session=lambda _session: None)
    monkeypatch.setattr(telemetry_service, "find_event", lambda *_args: event)
    empty_laps = Laps({"Driver": [], "DriverNumber": []})
    session = SimpleNamespace(laps=empty_laps)
    monkeypatch.setattr(fastf1_client, "get_loaded_session", lambda *_args: session)
    for route, query, field in (
        ("sessions", "", "sessions"),
        ("drivers", "&session=R", "drivers"),
        ("lap-times", "&session=R&drivers=LEC", "lap_times"),
    ):
        response = mounted_client.get(f"/api/v1/telemetry/{route}?year=2099&gp=Monaco{query}")
        assert response.status_code == 200
        assert response.json() == {field: []}


def test_failed_fastf1_laps_are_not_cached_as_empty(mounted_client, monkeypatch):
    from collections import OrderedDict

    from fastf1.core import DataNotLoadedError

    from backend.services.telemetry import session_cache

    class FailedSession:
        def load(self, **_kwargs):
            pass

        @property
        def laps(self):
            raise DataNotLoadedError("private diagnostic")

    event = SimpleNamespace(get_session=lambda _session: FailedSession())
    monkeypatch.setattr(session_cache, "find_event", lambda *_args: event)
    monkeypatch.setattr(session_cache, "_cache", OrderedDict())
    response = mounted_client.get("/api/v1/telemetry/lap-times?year=2099&gp=Monaco&session=R&drivers=LEC")
    assert response.status_code == 503
    assert response.json() == {"detail": "The telemetry source could not load the session."}
    assert not session_cache._cache


@pytest.mark.parametrize("route", ["circuit-domination", "comparison/compare"])
def test_telemetry_comparisons_keep_source_failures_distinct(mounted_client, monkeypatch, route):
    from backend.services.telemetry import source

    def failed_schedule(*_args, **_kwargs):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(source.fastf1, "get_event_schedule", failed_schedule)
    response = mounted_client.get(
        f"/api/v1/{route}?year=2030&gp=Monaco&session=R&drivers=LEC,NOR&driver1=LEC&driver2=NOR"
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "The telemetry source could not load the schedule."}


def test_telemetry_validation_and_internal_errors_are_public_json(mounted_client, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.api.v1.endpoints import telemetry
    from backend.core.public_errors import INTERNAL_ERROR

    def unexpected_failure(*_args):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(telemetry, "get_lap_times", unexpected_failure)
    url = "/api/v1/telemetry/lap-times?gp=Monaco&session=R&drivers=LEC"
    assert mounted_client.get(f"{url}&year=invalid").status_code == 422
    client = TestClient(mounted_client.app, headers=mounted_client.headers, raise_server_exceptions=False)
    response = client.get(f"{url}&year=2025")
    assert response.status_code == 500
    assert response.json() == {"detail": INTERNAL_ERROR}
