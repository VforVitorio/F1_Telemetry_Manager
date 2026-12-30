"""Exercise the native launcher and generated MCP client against the local ASGI host."""

import sys
from pathlib import Path

import httpx
import pandas as pd
import pytest
from fastapi import FastAPI
from fastmcp import FastMCP

plan_web = pytest.importorskip("src.f1_strat_manager.plan_web")
run_webapp = pytest.importorskip("scripts.run_webapp")


def _launch(monkeypatch, tmp_path):
    root = tmp_path
    (root / "docker-compose.yml").touch()
    telemetry = root / "src/telemetry"
    for relative in (".venv/Scripts/python.exe", ".venv/bin/python", "webapp/dist/index.html"):
        artifact = telemetry / relative
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.touch()

    def launch(command, *, cwd, env):
        assert command[1:] == ["-m", "src.f1_strat_manager.plan_web"]
        assert Path(cwd) == root
        for key in ("F1_HOST", "F1_PORT", "F1_COMPOSE", "F1_CHATGPT_LOCAL", "F1_LLM_PROVIDER"):
            monkeypatch.setenv(key, env[key])
        return 0

    monkeypatch.setenv("F1_PORT", "8123")
    monkeypatch.delenv("F1_API_KEY", raising=False)
    monkeypatch.setattr(run_webapp, "__file__", str(root / "scripts/run_webapp.py"))
    monkeypatch.setattr(sys, "argv", ["f1-webapp", "--provider", "chatgpt"])
    monkeypatch.setattr(sys, "path", sys.path.copy())
    with monkeypatch.context() as child:
        child.setattr(run_webapp.subprocess, "call", launch)
        assert run_webapp.main() == 0


async def test_native_mcp_tools_reach_the_guarded_telemetry_routes(monkeypatch, tmp_path):
    from backend import mcp_tools
    from backend.api.v1.endpoints import comparison, telemetry
    from backend.services.chatbot.mcp_bridge import call_mcp_tool

    _launch(monkeypatch, tmp_path)
    timed_laps = [
        {
            "driver": "VER",
            "lap_number": lap,
            "lap_time": seconds,
            "is_valid": valid,
            "is_personal_best": personal_best,
            "compound": "medium",
        }
        for lap, seconds, valid, personal_best in (
            (2, 91.3, True, False),
            (3, 90.5, True, True),
            (4, 109.2, False, False),
        )
    ]
    monkeypatch.setattr(telemetry, "get_lap_times", lambda *_args: timed_laps)
    sample_trace = {
        "driver": "VER",
        "lap_number": 2,
        "distance": [0.0, 100.0, 200.0],
        "time": [0.0, 1.25, 2.45],
        "speed": [285, 290, 300],
        "throttle": [100, 100, 100],
        "brake": [False, False, False],
        "rpm": [11200, 11500, 11800],
        "gear": [7, 7, 8],
        "drs": [0, 0, 12],
    }
    monkeypatch.setattr(telemetry, "get_lap_telemetry", lambda *_args: sample_trace)
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(telemetry.laps_cache, "_cache", {})
    monkeypatch.setattr(telemetry, "_RACE_GAPS_CACHE", {})
    monkeypatch.setattr(telemetry, "_RACE_SOURCES", {})
    processed = tmp_path / "processed"
    processed.mkdir()
    laps = pd.DataFrame(
        [
            {"GP_Name": "Monza", "Driver": "VER", "LapNumber": 2, "TyreLife": 2,
             "Position": 1, "LapTime_s": 91.3, "Time_s": 183.5},
            {"GP_Name": "Monza", "Driver": "LEC", "LapNumber": 2, "TyreLife": 2,
             "Position": 2, "LapTime_s": 92.1, "Time_s": 184.8},
        ],
    )
    laps.to_parquet(processed / "laps_featured_2025.parquet")

    def fetch_fastest(_year, _gp, _session, driver, *, use_fastest_lap):
        assert use_fastest_lap
        return {
            "name": driver,
            "lap": 3,
            "lap_time": 90.5 if driver == "VER" else 92.1,
            "distance": sample_trace["distance"],
            "x": [0.0, 100.0, 170.0],
            "y": [0.0, 0.0, 60.0],
            "speed": sample_trace["speed"],
            "throttle": sample_trace["throttle"],
            "brake": [0, 0, 0],
        }

    monkeypatch.setattr(comparison, "fetch_lap_telemetry", fetch_fastest)

    backend = FastAPI()
    backend.include_router(telemetry.router, prefix="/api/v1")
    backend.include_router(comparison.router, prefix="/api/v1")
    local = httpx.ASGITransport(app=plan_web.create_app(backend), client=("127.0.0.1", 50000))
    observed = []

    async def dispatch(self, request):
        response = await local.handle_async_request(request)
        observed.append((request.method, str(request.url).split("?")[0], response.status_code))
        return response

    # Replace only the socket layer. HTTPX builds the URL and Host header itself.
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", dispatch)
    monkeypatch.setattr(mcp_tools, "mcp", FastMCP("native-test"))
    monkeypatch.setattr(mcp_tools, "_openapi_mounted", False)
    mcp_tools._mount_openapi_tools(backend)
    assert mcp_tools._openapi_mounted
    race = {"year": 2025, "gp": "Monza"}
    session = {**race, "session": "R"}
    cases = [
        ("get_lap_times", {**session, "drivers": "VER"}, "telemetry/lap-times"),
        (
            "get_telemetry",
            {**session, "driver": "VER", "lap_number": 2},
            "telemetry/lap-telemetry",
        ),
        (
            "compare_drivers",
            {**session, "driver1": "VER", "driver2": "LEC"},
            "comparison/compare",
        ),
        ("get_race_data", race, "telemetry/race-data"),
    ]
    results = {}
    for name, arguments, path in cases:
        results[name] = await call_mcp_tool(name, arguments)
        assert observed == [("GET", f"http://127.0.0.1:5188/api/v1/{path}", 200)]
        observed.clear()

    assert results["get_lap_times"]["lap_times"] == timed_laps
    assert results["get_telemetry"] == sample_trace
    compared = results["compare_drivers"]
    assert compared["pilot1"]["name"] == "VER"
    assert compared["pilot2"]["name"] == "LEC"
    assert len(compared["circuit"]["x"]) == len(compared["delta"])
    assert compared["delta"][-1] == pytest.approx(-1.6)
    race_data = results["get_race_data"]
    assert race_data["count"] == 2
    assert race_data["race_data"][0]["TyreAge"] == 2
    assert race_data["race_data"][1]["GapToCarAhead"] == pytest.approx(1.3)
