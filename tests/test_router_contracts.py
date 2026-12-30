"""Representative HTTP and SSE contracts on the production REST app."""

import asyncio
import json
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pandas as pd
import pytest

from tests.sse_utils import parse_sse

API = "/api/v1"
WARMUP = f"{API}/strategy/warmup"

if not os.getenv("F1_BOUNDARY_FULL"):
    parent = Path(os.environ.get("F1_PARENT_SOURCE", Path(__file__).resolve().parents[3]))
    if not (parent / "src" / "f1_strat_manager" / "gp_slugs.py").is_file():
        pytest.skip(
            "Run F1_BOUNDARY_FULL=1 with parent source for mounted router contracts",
            allow_module_level=True,
        )


@pytest.fixture
def offline_data(tmp_path, monkeypatch):
    """Keep local parquet reads and the season cache isolated from other tests."""
    from backend.utils import laps_cache

    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("F1_STRAT_OFFLINE", "1")
    monkeypatch.setattr(laps_cache, "_cache", {})
    (tmp_path / "processed").mkdir()
    return tmp_path


@pytest.fixture
def synthetic_race(offline_data):
    """Write one recorded lap and its featured row for replay and telemetry."""
    lap_time = pd.to_timedelta([91.5], unit="s")
    laps = pd.DataFrame(
        {
            "Driver": ["NOR"],
            "DriverNumber": [4],
            "LapNumber": [1],
            "Position": [1],
            "LapTime": lap_time,
            "Time": lap_time,
            "TyreLife": [1],
            "Compound": ["MEDIUM"],
            "Stint": [1],
            "TrackStatus": ["1"],
            "IsAccurate": [True],
            "Deleted": [False],
            "Sector1Time": pd.to_timedelta([30], unit="s"),
            "Sector2Time": pd.to_timedelta([30], unit="s"),
            "Sector3Time": pd.to_timedelta([31.5], unit="s"),
        }
    )
    race_dir = offline_data / "raw" / "2025" / "Melbourne"
    race_dir.mkdir(parents=True)
    laps.to_parquet(race_dir / "laps.parquet", index=False)
    (race_dir / "metadata.json").write_text(
        json.dumps({"gp_name": "Melbourne", "year": 2025}), encoding="utf-8"
    )
    laps.assign(GP_Name="Melbourne", LapTime_s=[91.5], Time_s=[91.5]).to_parquet(
        offline_data / "processed" / "laps_featured_2025.parquet", index=False
    )
    return race_dir


def test_telemetry_data_serializes_raw_lap_durations_in_seconds(mounted_client, monkeypatch):
    from backend.services.telemetry import fastf1_client
    from fastf1.core import Laps

    laps = Laps(
        {
            "Driver": ["VER", "NOR"],
            "DriverNumber": ["1", "4"],
            "LapTime": pd.to_timedelta([108.815, 109.2], unit="s"),
            "Sector1Time": pd.to_timedelta([31.25, 32], unit="s"),
        }
    )
    monkeypatch.setattr(fastf1_client, "get_loaded_session", lambda *_: SimpleNamespace(laps=laps))

    response = mounted_client.get(
        f"{API}/telemetry/data",
        params={"year": 2025, "gp": "Monaco", "session": "R", "drivers": "VER"},
    )

    assert response.status_code == 200
    assert response.json()["laps"] == [
        {"Driver": "VER", "DriverNumber": "1", "LapTime": 108.815, "Sector1Time": 31.25}
    ]


def test_telemetry_race_data_serializes_featured_laps(mounted_client, synthetic_race):
    response = mounted_client.get(f"{API}/telemetry/race-data", params={"gp": "Melbourne"})

    assert response.status_code == 200
    body = response.json()
    assert type(body["count"]) is int
    assert body["count"] == 1
    (lap,) = body["race_data"]
    assert lap["Driver"] == "NOR"
    assert type(lap["LapNumber"]) is int
    assert lap["LapNumber"] == 1
    assert lap["LapTime_s"] == 91.5
    assert type(lap["TyreAge"]) is int
    assert lap["TyreAge"] == 1
    assert lap["GapToCarAhead"] is None


def test_telemetry_race_data_reports_missing_season(mounted_client, offline_data):
    response = mounted_client.get(f"{API}/telemetry/race-data", params={"gp": "Melbourne"})

    assert response.status_code == 404
    assert response.json() == {"detail": "No parquet data for 2025"}


def test_circuit_domination_serializes_segments_and_legend(mounted_client, monkeypatch):
    from backend.services import telemetry_service

    def pick_drivers(drivers):
        (driver,) = drivers
        speeds = {"NOR": [120, 110, 150], "PIA": [110, 120, 150]}
        trace = pd.DataFrame({"X": [0, 1000, 2000], "Y": [0, 1000, 1000], "Speed": speeds[driver]})
        lap = SimpleNamespace(get_telemetry=lambda: trace)
        return SimpleNamespace(empty=False, pick_fastest=lambda: lap)

    session = SimpleNamespace(
        laps=SimpleNamespace(pick_drivers=pick_drivers),
        get_circuit_info=lambda: SimpleNamespace(rotation=0),
    )
    monkeypatch.setattr(telemetry_service, "get_loaded_session", lambda *_args: session)
    response = mounted_client.get(
        f"{API}/circuit-domination",
        params={"year": 2025, "gp": "Australia", "session": "R", "drivers": "nor, pia"},
    )

    assert response.status_code == 200
    body = response.json()
    for axis in ("x", "y"):
        assert all(type(coordinate) is float for coordinate in body[axis]), axis
    assert body["x"] == [0.0, 1.0, 2.0]
    assert body["y"] == [0.0, 1.0, 1.0]
    norris, piastri = body["drivers"]
    assert norris["driver"] == "NOR"
    assert piastri["driver"] == "PIA"
    assert body["colors"] == [norris["color"], piastri["color"]]
    assert all(isinstance(color, str) and color.startswith("#") for color in body["colors"])
    assert norris["color"] != piastri["color"]


def test_comparison_serializes_delta_and_driver_identity(mounted_client, monkeypatch):
    from backend.api.v1.endpoints import comparison

    def fetch_lap(_year, _gp, _session, driver, *, use_fastest_lap):
        lap_times = {"NOR": 90.5, "PIA": 92.0}
        return {
            "name": driver,
            "lap": {"NOR": 3, "PIA": 4}[driver],
            "lap_time": lap_times[driver],
            "distance": [0.0, 100.0, 200.0],
            "x": [0.0, 80.0, 170.0],
            "y": [0.0, 45.0, 20.0],
            "speed": [120, 130, 145],
            "throttle": [85, 100, 100],
            "brake": [0, 0, 0],
        }

    monkeypatch.setattr(comparison, "fetch_lap_telemetry", fetch_lap)
    response = mounted_client.get(
        f"{API}/comparison/compare",
        params={
            "year": 2025,
            "gp": "Australia",
            "session": "R",
            "driver1": "NOR",
            "driver2": "PIA",
        },
    )

    assert response.status_code == 200
    body = response.json()
    for key, driver, lap, lap_time in (
        ("pilot1", "NOR", 3, 90.5),
        ("pilot2", "PIA", 4, 92.0),
    ):
        pilot = body[key]
        assert (pilot["name"], pilot["lap"], pilot["lap_time"]) == (driver, lap, lap_time)
    circuit = body["circuit"]
    delta = body["delta"]
    assert len(circuit["x"]) == len(circuit["y"]) == len(circuit["colors"]) == len(delta) > 1
    assert type(delta[0]) is float
    assert delta[0] == 0.0
    assert delta[-1] == pytest.approx(-1.5)
    assert type(body["metadata"]["rotation"]) is int
    assert isinstance(body["metadata"]["aspect_ratio"], float)


def test_chat_message_serializes_provider_metadata(mounted_client, fake_openai):
    reply = "The next lap is ready."
    fake_openai.push_text(reply, model="contract-model", total_tokens=17)

    response = mounted_client.post(f"{API}/chat/message", json={"text": "Is the lap ready?"})

    assert response.status_code == 200
    assert response.json() == {
        "response": reply,
        "llm_model": "contract-model",
        "tokens_used": 17,
    }


def test_chat_sse_closes_after_done(mounted_client, fake_openai):
    reply = "The next lap is ready."
    fake_openai.push_text(reply, model="contract-stream", total_tokens=19)

    response = mounted_client.post(
        f"{API}/chat/tool-message-stream", json={"text": "Is the lap ready?"}
    )

    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == "text/event-stream"
    assert response.text.endswith("\n\n")
    lines = response.text.splitlines()
    assert "event: error" not in lines
    assert "event:error" not in lines
    assert lines.count("event: done") == 1
    events = parse_sse(response.text)
    blocks = response.text.removesuffix("\n\n").split("\n\n")
    for block, (name, _) in zip(blocks, events, strict=True):
        lines = block.split("\n")
        event_lines = [line for line in lines if line.partition(":")[0].strip() == "event"]
        assert event_lines == [f"event: {name}"]
        data_lines = [line for line in lines if line.partition(":")[0].strip() == "data"]
        assert len(data_lines) == 1
        assert data_lines[0].startswith("data: ")
    assert [data for name, data in events if name == "token"] == [{"token": reply}]
    assert events[-1] == ("done", {"llm_model": "contract-stream", "tokens_used": 19})


def test_simulation_sse_closes_after_completed_replay(mounted_client, synthetic_race, monkeypatch):
    from backend.services.simulation import simulator

    def build_state(lap_state, *_args, **_kwargs):
        driver = lap_state["driver"]
        return SimpleNamespace(
            lap=lap_state["lap_number"],
            compound=driver["compound"],
            tyre_life=driver["tyre_life"],
            position=driver["position"],
            gap_ahead_s=None,
        )

    # The parent state class imports the model-backed agents. Keep replay,
    # decision serialization, and summary aggregation real.
    monkeypatch.setattr(simulator, "_local_build_race_state", build_state)
    monkeypatch.setattr(
        simulator,
        "_run_no_llm_path",
        lambda *_args: {
            "action": "STAY_OUT",
            "confidence": 0.75,
            "reasoning": "Synthetic decision",
        },
    )
    response = mounted_client.post(
        f"{API}/strategy/simulate",
        json={"gp": "Melbourne", "driver": "NOR", "team": "McLaren", "no_llm": True},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == "text/event-stream"
    assert response.text.endswith("\n\n")
    blocks = response.text.removesuffix("\n\n").split("\n\n")
    assert len(blocks) == 3
    for block in blocks:
        lines = block.split("\n")
        assert len(lines) == 1
        assert lines[0].startswith("data: {") and lines[0].endswith("}")
    frames = parse_sse(response.text)
    assert [name for name, _ in frames] == [None, None, None]
    events = [data for _, data in frames]
    assert [event["type"] for event in events] == ["start", "lap", "summary"]
    start, lap, summary = [event["data"] for event in events]
    assert type(start["total_laps"]) is int
    assert (start["driver"], start["total_laps"], start["provider"]) == ("NOR", 1, None)
    assert type(lap["lap_number"]) is int
    assert (lap["lap_number"], lap["lap_time_s"], lap["action"]) == (1, 91.5, "STAY_OUT")
    assert summary["status"] == {"ok_laps": 1, "error_laps": 0}
    assert summary["actions"] == {"STAY_OUT": 1}
    assert summary["positions"] == {"start": 1, "end": 1, "delta": 0}
    for field in ("status", "actions", "positions"):
        assert all(type(value) is int for value in summary[field].values()), field


@pytest.mark.parametrize(
    ("params", "status", "detail"),
    [
        ({"gp": "Lusail"}, 404, "No replay data for the requested race."),
        ({"driver": "NOT"}, 404, "Driver not found in the requested race."),
        ({"lap_range": [1, 2]}, 422, "Lap range must be ordered and within the recorded race."),
        ({"year": 2024}, 503, "data_unavailable: Requested telemetry data is unavailable."),
    ],
)
def test_simulation_rejects_bad_requests_before_sse(
    mounted_client, synthetic_race, params, status, detail
):
    payload = {"gp": "Melbourne", "driver": "NOR", "team": "McLaren", "no_llm": True}
    response = mounted_client.post(f"{API}/strategy/simulate", json=payload | params)

    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    if status == 422:
        (issue,) = response.json()["detail"]
        assert issue["loc"] == ["body", "lap_range"]
        assert issue["msg"] == detail
    else:
        assert response.json() == {"detail": detail}


def test_simulation_rejects_unreadable_raw_laps(mounted_client, synthetic_race):
    from backend.core.public_errors import DATA_ERROR

    (synthetic_race / "laps.parquet").write_text("invalid parquet", encoding="utf-8")
    response = mounted_client.post(
        f"{API}/strategy/simulate",
        json={"gp": "Melbourne", "driver": "NOR", "team": "McLaren", "no_llm": True},
    )
    assert response.status_code == 503
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"detail": DATA_ERROR}


def test_simulation_reports_fatal_runtime_failure_on_stream(mounted_client, synthetic_race, monkeypatch):
    from backend.core.public_errors import INTERNAL_ERROR
    from backend.services.simulation import simulator

    def fail(*_args):
        raise RuntimeError("private setup detail")

    monkeypatch.setattr(simulator, "_build_rcm_feed", fail)
    response = mounted_client.post(
        f"{API}/strategy/simulate",
        json={"gp": "Melbourne", "driver": "NOR", "team": "McLaren", "no_llm": True},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == "text/event-stream"
    start, error = parse_sse(response.text)
    assert start[0] is None and start[1]["type"] == "start"
    assert error == (None, {"type": "error", "data": {"lap": 0, "message": INTERNAL_ERROR}})
    assert "private setup detail" not in response.text


@pytest.mark.asyncio
async def test_simulation_heartbeats_during_first_lap_and_cancels_on_disconnect(
    synthetic_race, monkeypatch
):
    from backend.api.v1.endpoints.strategy import SimulateRequest, simulate
    from backend.core import streaming
    from backend.services.simulation import simulator

    laps_path = synthetic_race / "laps.parquet"
    first = pd.read_parquet(laps_path)
    second = first.assign(LapNumber=2, Time=2 * first["Time"], TyreLife=2)
    pd.concat([first, second], ignore_index=True).to_parquet(laps_path, index=False)
    entered, release = Event(), Event()
    attempted = []

    def hold_first_lap(_race_state, lap_state, _laps_df):
        attempted.append(lap_state["lap_number"])
        entered.set()
        assert release.wait(5), "the test did not release first-lap inference"
        return {"action": "STAY_OUT"}

    monkeypatch.setattr(streaming, "SSE_HEARTBEAT_SECONDS", 0.05)
    state = SimpleNamespace(lap=1, position=1, tyre_life=1, compound="MEDIUM", gap_ahead_s=None)
    monkeypatch.setattr(simulator, "_local_build_race_state", lambda *_, **_kw: state)
    monkeypatch.setattr(simulator, "_run_no_llm_path", hold_first_lap)
    request = SimulateRequest(gp="Melbourne", driver="NOR", team="McLaren", no_llm=True)
    response = await asyncio.to_thread(simulate, request)
    messages = asyncio.Queue()
    disconnect, disconnected = asyncio.Event(), asyncio.Event()

    async def receive():
        await disconnect.wait()
        disconnected.set()
        return {"type": "http.disconnect"}

    serving = asyncio.create_task(response({"type": "http"}, receive, messages.put))
    try:
        async with asyncio.timeout(3):
            assert (await messages.get())["status"] == 200
            start = (await messages.get())["body"].decode()
            assert parse_sse(start)[0][1]["type"] == "start"
            assert await asyncio.to_thread(entered.wait, 2)
            for _ in range(2):
                assert (await messages.get())["body"] == b": heartbeat\n\n"
            disconnect.set()
            await disconnected.wait()
    finally:
        disconnect.set()
        release.set()
        await asyncio.wait_for(serving, 5)

    assert attempted == [1]
    assert messages.empty()


def test_warmup_serializes_prepared_resources(mounted_client, monkeypatch):
    from backend.api.v1.endpoints import strategy_warmup

    def prepare(year, gp):
        return strategy_warmup.WarmupResult(
            year=year,
            gp=gp,
            ready=True,
            models=("pace", "situation", "pit", "tire"),
            rcm_ready=False,
        )

    # The CI parent pin lacks strategy startup helpers and local model assets.
    monkeypatch.setattr(strategy_warmup, "_prepare_strategy", prepare)
    response = mounted_client.post(WARMUP, json={"gp": "Australian Grand Prix"})

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "year": 2025,
        "gp": "Melbourne",
        "ready": True,
        "models": ["pace", "situation", "pit", "tire"],
        "rcm_ready": False,
    }
    assert body["ready"] is True and body["rcm_ready"] is False


def test_warmup_rejects_unknown_request_field(mounted_client):
    payload = {"gp": "Melbourne", "unexpected": True}
    denied = mounted_client.post(WARMUP, json=payload, headers={"X-API-Key": "wrong"})
    assert denied.status_code == 401
    assert denied.json() == {"detail": "Missing or invalid API key."}

    response = mounted_client.post(WARMUP, json=payload)
    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert error["loc"] == ["body", "unexpected"]
    assert error["type"] == "extra_forbidden"
