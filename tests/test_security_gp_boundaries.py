"""Mounted backend GP and exception boundaries, requiring the parent source tier."""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pandas as pd
import pytest

if not os.getenv("F1_BOUNDARY_FULL"):
    parent_source = Path(
        os.environ.get("F1_PARENT_SOURCE", Path(__file__).resolve().parents[1].parents[1])
    )
    if not (parent_source / "src" / "f1_strat_manager" / "gp_slugs.py").is_file():
        pytest.skip(
            "Run F1_BOUNDARY_FULL=1 with parent source for mounted boundary coverage",
            allow_module_level=True,
        )

from backend.api.v1.endpoints import circuit_domination, comparison, strategy
from backend.core.gp_paths import InvalidGPError, resolve_race_dir, resolve_radio_slug
from backend.core.public_errors import DATA_ERROR, INTERNAL_ERROR, PROVIDER_ERROR
from backend.services import telemetry_service
from backend.services.simulation import simulator

from tests.sse_utils import parse_sse
from tests.test_security_public_errors import MARKER

BAD_GPS = [
    "../../escape",
    r"..\..\escape",
    "/absolute/path",
    r"C:\private",
    "C:relative",
    r"\\host\share",
    "unknown225",
    "../Melbourne",
    "Melbourne/..",
]


@pytest.mark.parametrize("gp", BAD_GPS)
def test_rejected_gp_never_enters_loaders(gp, mounted_client, monkeypatch):
    from backend.core import gp_paths

    entered = []

    def forbidden(*args, **kwargs):
        entered.append(True)
        raise AssertionError("Rejected GP entered a loader")

    for target, name in [
        (strategy, "get_laps_df"),
        (strategy, "_get_radio_corpus"),
        (simulator, "_load_laps_df"),
        (simulator, "RaceReplayEngine"),
    ]:
        monkeypatch.setattr(target, name, forbidden)
    monkeypatch.setattr(gp_paths, "contained_data_path", forbidden)
    requests = [
        mounted_client.post(
            "/api/v1/strategy/simulate",
            json={"gp": gp, "driver": "NOR", "team": "McLaren", "no_llm": True},
        ),
        mounted_client.get(
            "/api/v1/strategy/lap-state", params={"gp": gp, "driver": "NOR", "lap": 1}
        ),
        mounted_client.get("/api/v1/strategy/radio-laps", params={"gp": gp}),
        mounted_client.get(
            "/api/v1/strategy/radio-transcript", params={"gp": gp, "driver": "NOR", "lap": 1}
        ),
    ]
    assert [r.status_code for r in requests] == [400] * 4
    with pytest.raises(InvalidGPError):
        list(simulator.simulate_race(simulator.SimConfig(2025, gp, "NOR", "McLaren", no_llm=True)))
    with pytest.raises(InvalidGPError):
        strategy._get_race_laps_df(2025, gp)
    assert not entered


@pytest.mark.parametrize(
    "alias,folder,slug",
    [
        ("Australia", "Melbourne", "australia"),
        ("Melbourne", "Melbourne", "australia"),
        ("Miami", "Miami_Gardens", "united_states_miami"),
        ("Miami Gardens", "Miami_Gardens", "united_states_miami"),
        ("Marina Bay", "Marina_Bay", "singapore"),
        ("Las_Vegas", "Las_Vegas", "united_states_las_vegas"),
        ("São Paulo", "São_Paulo", "brazil"),
        ("Montréal", "Montréal", "canada"),
        ("Qatar", "Lusail", "qatar"),
        ("Sao Paulo", "São_Paulo", "brazil"),
        ("Montreal", "Montréal", "canada"),
    ],
)
def test_aliases_use_raw_folders_separate_from_radio(alias, folder, slug, tmp_path, monkeypatch):
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    expected = tmp_path / "raw" / "2025" / folder
    expected.mkdir(parents=True)
    assert resolve_race_dir(2025, alias) == expected.resolve()
    assert strategy._resolve_race_dir(2025, alias) == expected.resolve()
    assert simulator._resolve_race_dir(2025, alias) == expected.resolve()
    assert resolve_radio_slug(alias) == slug


@pytest.mark.parametrize(
    "linked", ["folder", "laps.parquet", "weather.parquet", "metadata.json", "year"]
)
def test_link_escape_rejected_before_loader(linked, tmp_path, monkeypatch, mounted_client):
    data = tmp_path / "data"
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(data))
    target = data / "raw" / "2025" / "Melbourne"
    if linked == "year":
        link = target.parent
    elif linked == "folder":
        link = target
    else:
        link = target / linked
        if os.name != "nt":
            outside = outside / linked
            outside.touch()
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True, text=True
        )
        assert completed.returncode == 0, completed.stderr
    else:
        link.symlink_to(outside, target_is_directory=linked in ("folder", "year"))
    with pytest.raises(InvalidGPError):
        resolve_race_dir(2025, "Melbourne")
    response = mounted_client.post(
        "/api/v1/strategy/simulate", json={"gp": "Melbourne", "driver": "NOR", "team": "McLaren"}
    )
    assert response.status_code == 400


def test_season_parquet_link_escape_is_rejected_before_read(tmp_path, monkeypatch):
    from backend.utils import laps_cache

    data_root = tmp_path / "data"
    data_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "laps_featured_2099.parquet").touch()
    processed = data_root / "processed"
    if os.name == "nt":
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(processed), str(outside)],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr
    else:
        processed.symlink_to(outside, target_is_directory=True)

    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(data_root))
    monkeypatch.setattr(
        laps_cache.pd,
        "read_parquet",
        lambda *_args, **_kwargs: pytest.fail("Escaping Parquet target was opened"),
    )
    laps_cache._cache.pop(2099, None)
    try:
        assert laps_cache.get_laps_df(2099) is None
    finally:
        laps_cache._cache.pop(2099, None)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "rmdir", str(processed)], check=True)


@pytest.mark.parametrize(
    "endpoint,target",
    [
        ("comparison/compare", "fetch_lap_telemetry"),
        ("circuit-domination", "get_circuit_domination_data"),
    ],
)
@pytest.mark.parametrize(
    "exception,status,detail", [(ValueError, 404, DATA_ERROR), (RuntimeError, 500, INTERNAL_ERROR)]
)
def test_telemetry_exceptions_sanitized(
    endpoint, target, exception, status, detail, mounted_client, monkeypatch, caplog
):
    module = comparison if endpoint.startswith("comparison") else circuit_domination

    def fail(*args, **kwargs):
        raise exception(MARKER)

    monkeypatch.setattr(module, target, fail)
    response = mounted_client.get(
        f"/api/v1/{endpoint}",
        params={
            "year": 2025,
            "gp": "Melbourne",
            "session": "R",
            "driver1": "NOR",
            "driver2": "PIA",
            "drivers": "NOR,PIA",
        },
    )
    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert MARKER not in caplog.text
    assert exception.__name__ in caplog.text


def test_comparison_log_does_not_echo_request_values(mounted_client, monkeypatch, caplog):
    marker = "Australia\nFORGED_COMPARISON_LOG"

    def fail(*args, **kwargs):
        raise ValueError("comparison failed")

    monkeypatch.setattr(comparison, "fetch_lap_telemetry", fail)
    with caplog.at_level(logging.INFO, logger=comparison.__name__):
        response = mounted_client.get(
            "/api/v1/comparison/compare",
            params={
                "year": 2025,
                "gp": marker,
                "session": "R",
                "driver1": "VER\nFORGED_DRIVER_LOG",
                "driver2": "NOR",
            },
        )

    assert response.status_code == 404
    assert "FORGED_COMPARISON_LOG" not in caplog.text
    assert "FORGED_DRIVER_LOG" not in caplog.text


def test_circuit_domination_log_does_not_echo_request_values(mounted_client, monkeypatch, caplog):
    marker = "Australia\nFORGED_DOMINATION_LOG"

    def fail(*args, **kwargs):
        raise ValueError("domination failed")

    monkeypatch.setattr(circuit_domination, "get_circuit_domination_data", fail)
    with caplog.at_level(logging.INFO, logger=circuit_domination.__name__):
        response = mounted_client.get(
            "/api/v1/circuit-domination",
            params={"year": 2025, "gp": marker, "session": "R", "drivers": "VER,NOR"},
        )

    assert response.status_code == 404
    assert "FORGED_DOMINATION_LOG" not in caplog.text


def test_circuit_service_log_does_not_echo_exception_or_request_values(monkeypatch, caplog):
    marker = "private-path\nFORGED_SERVICE_LOG"

    def fail(*args, **kwargs):
        raise RuntimeError(marker)

    monkeypatch.setattr(telemetry_service, "get_loaded_session", fail)
    with caplog.at_level(logging.INFO, logger=telemetry_service.__name__):
        with pytest.raises(ValueError, match="Session not found or failed to load"):
            telemetry_service.get_circuit_domination_data(2025, marker, "R", ["VER"])

    assert "FastF1 session load failed (RuntimeError)" in caplog.text
    assert "FORGED_SERVICE_LOG" not in caplog.text
    assert "private-path" not in caplog.text


@pytest.mark.parametrize(
    "path,status",
    [("message", 503), ("stream", 200), ("tool-message", 503), ("tool-message-stream", 200)],
)
def test_mounted_chat_provider_failure(
    path, status, mounted_client, fake_openai, monkeypatch, caplog
):
    from backend.services.chatbot import chat_engine

    async def no_tools():
        return []

    monkeypatch.setattr(chat_engine, "list_openai_tools", no_tools)
    fake_openai.push_error(500, MARKER)
    response = mounted_client.post(f"/api/v1/chat/{path}", json={"text": "hello"})
    assert response.status_code == status
    if path == "tool-message-stream":
        assert response.headers["content-type"].split(";")[0] == "text/event-stream"
        assert response.text.endswith("\n\n")
        events = parse_sse(response.text)
        blocks = response.text.removesuffix("\n\n").split("\n\n")
        for block, (name, _) in zip(blocks, events, strict=True):
            lines = block.split("\n")
            event_lines = [line for line in lines if line.partition(":")[0].strip() == "event"]
            assert event_lines == [f"event: {name}"]
            data_lines = [line for line in lines if line.partition(":")[0].strip() == "data"]
            assert len(data_lines) == 1
            assert data_lines[0].startswith("data: ")
        assert events[-1] == (
            "done",
            {"llm_model": None, "tokens_used": None, "error": PROVIDER_ERROR, "fallback": True},
        )
        assert [name for name, _ in events].count("done") == 1
    elif path == "stream":
        assert response.headers["content-type"].split(";")[0] == "text/plain"
        assert response.text == f"\n\nError: {PROVIDER_ERROR}"
    else:
        assert response.json() == {"detail": PROVIDER_ERROR}
    assert MARKER.split()[0] not in response.text
    assert MARKER not in caplog.text
    expected = (
        "Provider stream returned HTTP 500" if path == "stream" else "Provider returned HTTP 500"
    )
    assert expected in caplog.text


@pytest.mark.parametrize("mcp_path", ["/mcp/", "/mcp/mcp"])
def test_mounted_mcp_errors(mcp_path, mounted_client, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="backend.core.mcp_audit")

    def fail(*args, **kwargs):
        raise FileNotFoundError(MARKER)

    monkeypatch.setattr(strategy, "get_lap_state", fail)
    headers = {"Accept": "application/json, text/event-stream"}
    response = mounted_client.post(
        mcp_path,
        headers=headers,
        follow_redirects=False,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "offline225", "version": "1"},
            },
        },
    )
    assert response.status_code == 200, response.text
    headers["mcp-session-id"] = response.headers["mcp-session-id"]
    mounted_client.post(
        mcp_path,
        headers=headers,
        follow_redirects=False,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    response = mounted_client.post(
        mcp_path,
        headers=headers,
        follow_redirects=False,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "predict_pace",
                "arguments": {"gp": "Melbourne", "driver": "NOR", "lap": 2},
            },
        },
    )
    assert response.status_code == 200
    assert '"isError":true' in response.text.replace(" ", "")
    assert MARKER.split()[0] not in response.text
    assert MARKER not in caplog.text
    events = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "backend.core.mcp_audit"
    ]
    assert any(event["tool"] == "predict_pace" and event["outcome"] == "error" for event in events)


def test_simulation_profile_selection(mounted_client, monkeypatch):
    from importlib import util

    seen = []

    def observe(config, provider):
        seen.append((config.profile, config.no_llm, provider))
        return iter(())

    monkeypatch.setenv("F1_LLM_PROVIDER", "lmstudio")
    monkeypatch.setattr(simulator, "_simulate_race", observe)
    url = "/api/v1/strategy/simulate"
    args = {"gp": "Melbourne", "driver": "NOR", "team": "McLaren"}
    assert mounted_client.post(url, json=dict(args, profile="turbo")).status_code == 422
    assert mounted_client.post(url, json=args).status_code == 200
    assert mounted_client.post(url, json=dict(args, profile="fast", no_llm=True)).status_code == 200
    assert seen == [("rich", False, "lmstudio"), ("fast", True, None)]
    original = util.find_spec
    for available, status in ((False, 503), (True, 200)):
        def find_engine(name, *args, **kwargs):
            if name == "src.strategy.inference.fast":
                return object() if available else None
            return original(name, *args, **kwargs)

        monkeypatch.setattr(util, "find_spec", find_engine)
        assert mounted_client.post(url, json=dict(args, profile="fast")).status_code == status
    assert seen[2:] == [("fast", False, "lmstudio")]


def test_simulation_setup_failure_safe(mounted_client, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise FileNotFoundError(MARKER)

    monkeypatch.setattr(simulator, "_load_laps_df", fail)
    response = mounted_client.post(
        "/api/v1/strategy/simulate",
        json={"gp": "Melbourne", "driver": "NOR", "team": "McLaren", "no_llm": True},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == "text/event-stream"
    assert response.text.endswith("\n\n")
    lines = response.text.removesuffix("\n\n").split("\n")
    assert len(lines) == 1
    assert lines[0].startswith("data: {") and lines[0].endswith("}")
    frames = parse_sse(response.text)
    assert frames == [(None, {"type": "error", "data": {"lap": 0, "message": INTERNAL_ERROR}})]
    assert type(frames[0][1]["data"]["lap"]) is int
    assert MARKER.split()[0] not in response.text
    assert MARKER not in caplog.text
    assert "FileNotFoundError" in caplog.text


@pytest.mark.parametrize(
    ("route", "payload"),
    [
        ("tire", {"lap_state": {}}),
        ("situation", {"lap_state": {}}),
        ("pit", {"lap_state": {}}),
        ("radio", {"lap_state": {}}),
        ("rag", {"question": "pit rules"}),
        ("recommend", {"lap_state": {}}),
    ],
)
def test_llm_strategy_routes_reject_missing_configuration_before_data_load(
    route, payload, mounted_client, monkeypatch
):
    def forbidden():
        pytest.fail("A provider-gated request entered the data dependency")

    monkeypatch.delenv("F1_LLM_PROVIDER", raising=False)
    monkeypatch.setitem(mounted_client.app.dependency_overrides, strategy._require_laps_df, forbidden)

    response = mounted_client.post(f"/api/v1/strategy/{route}", json=payload)

    assert response.status_code == 503
    assert "Set F1_LLM_PROVIDER" in response.json()["detail"]
    assert mounted_client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("configured", "expected_status", "detail"),
    [
        (None, 503, "no_llm=true"),
        ("", 503, "Set F1_LLM_PROVIDER"),
        ("invalid-private-setting", 503, "Set F1_LLM_PROVIDER"),
        ("lmstudio", 409, "conflicts with backend process provider"),
    ],
)
def test_llm_simulation_rejects_configuration_before_setup(
    configured, expected_status, detail, mounted_client, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail("A rejected simulation entered setup")

    if configured is None:
        monkeypatch.delenv("F1_LLM_PROVIDER", raising=False)
    else:
        monkeypatch.setenv("F1_LLM_PROVIDER", configured)
    monkeypatch.setattr(strategy, "_resolve_race_dir", forbidden)
    payload = {"gp": "Melbourne", "driver": "NOR", "team": "McLaren", "provider": "openai"}

    response = mounted_client.post("/api/v1/strategy/simulate", json=payload)

    assert response.status_code == expected_status
    assert detail in response.json()["detail"]
    assert "private-setting" not in response.text
    config = simulator.SimConfig(2025, "Melbourne", "NOR", "McLaren", provider="openai")
    monkeypatch.setattr(simulator, "_simulate_race", forbidden)
    with pytest.raises(ValueError, match=detail):
        simulator.simulate_race(config)
    assert os.getenv("F1_LLM_PROVIDER") == configured


def test_agent_validation_failure_safe(mounted_client, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise ValueError(MARKER)

    pace_agent = ModuleType("src.agents.pace_agent")
    pace_agent.run_pace_agent_from_state = fail
    monkeypatch.setitem(sys.modules, "src.agents.pace_agent", pace_agent)
    response = mounted_client.post("/api/v1/strategy/pace", json={"lap_state": {}})
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "invalid_request"
    assert MARKER.split()[0] not in response.text
    assert MARKER not in caplog.text
    assert "ValueError" in caplog.text


def test_per_lap_failure_on_real_replay(mounted_client, tmp_path, monkeypatch, caplog):
    """Read a real temporary parquet through replay, injecting only the failing agent."""
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("F1_LLM_PROVIDER", "invalid")
    race = tmp_path / "raw" / "2025" / "Melbourne"
    race.mkdir(parents=True)
    frame = pd.DataFrame(
        {
            "Driver": ["NOR", "NOR"],
            "LapNumber": [1, 2],
            "Position": [1, 1],
            "LapTime": pd.to_timedelta([90, 91], unit="s"),
            "Time": pd.to_timedelta([90, 181], unit="s"),
            "TyreLife": [1, 2],
            "Compound": ["MEDIUM", "MEDIUM"],
            "Stint": [1, 1],
            "TrackStatus": ["1", "1"],
            "DriverNumber": [4, 4],
            "IsAccurate": [True, True],
            "Deleted": [False, False],
            "Sector1Time": pd.to_timedelta([30, 30], unit="s"),
            "Sector2Time": pd.to_timedelta([30, 30], unit="s"),
            "Sector3Time": pd.to_timedelta([30, 31], unit="s"),
        }
    )
    frame.to_parquet(race / "laps.parquet")
    (race / "metadata.json").write_text(
        json.dumps({"gp_name": "Melbourne", "year": 2025}), encoding="utf-8"
    )
    processed = tmp_path / "processed"
    processed.mkdir()
    featured = frame.copy()
    featured["GP_Name"] = "Melbourne"
    featured.to_parquet(processed / "laps_featured_2025.parquet")
    from backend.utils import laps_cache

    monkeypatch.setattr(laps_cache, "_cache", {})
    monkeypatch.setattr(simulator, "_local_build_race_state", lambda *args, **kwargs: None)

    def fail(*args, **kwargs):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(simulator, "_run_no_llm_path", fail)
    response = mounted_client.post(
        "/api/v1/strategy/simulate",
        json={
            "gp": "Melbourne",
            "driver": "NOR",
            "team": "McLaren",
            "no_llm": True,
            "provider": "invalid",
        },
    )
    events = [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]
    assert [event["type"] for event in events] == ["start", "error", "error", "summary"], (
        response.text
    )
    assert events[0]["data"]["provider"] is None
    assert [event["data"]["lap"] for event in events if event["type"] == "error"] == [1, 2]
    assert events[-1]["data"]["status"]["error_laps"] == 2
    assert MARKER.split()[0] not in response.text
    assert MARKER not in caplog.text
    assert "RuntimeError" in caplog.text


@pytest.mark.parametrize("gp", BAD_GPS)
def test_mcp_gp_rejected_before_agent_or_data(gp, monkeypatch):
    from backend import mcp_tools

    def forbidden(*args, **kwargs):
        pytest.fail("A rejected MCP call entered the lap-state builder")

    monkeypatch.setattr(mcp_tools, "_build_lap_state", forbidden)
    assert mcp_tools.predict_pace(gp, "NOR", 1) == "Unknown or invalid Grand Prix"


def test_recommend_rejects_gp_before_data_dependency(mounted_client, monkeypatch):
    entered = []

    def forbidden(*args, **kwargs):
        entered.append(True)
        raise AssertionError("Rejected GP entered featured loader")

    from backend.utils import laps_cache

    monkeypatch.setattr(laps_cache, "get_laps_df", forbidden)
    response = mounted_client.post(
        "/api/v1/strategy/recommend",
        json={"gp_name": "Melbourne", "lap_state": {"session_meta": {"gp_name": "../../escape"}}},
    )
    assert response.status_code == 400
    assert not entered


@pytest.mark.parametrize(
    "corpus,filename",
    [
        ("race_radios", "radios.parquet"),
        ("race_radios", "rcm.parquet"),
        ("radio_nlp", "transcripts.json"),
    ],
)
def test_radio_link_escape_before_any_loader(
    corpus, filename, mounted_client, tmp_path, monkeypatch
):
    data = tmp_path / "data"
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(data))
    link = data / "processed" / corpus / "2025" / "australia" / filename
    link.parent.mkdir(parents=True)
    if os.name == "nt":
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True, text=True
        )
        assert completed.returncode == 0, completed.stderr
    else:
        outside = outside / filename
        outside.touch()
        link.symlink_to(outside)
    entered = []

    def forbidden(*args, **kwargs):
        entered.append(True)
        raise AssertionError("Escaped radio path entered a loader")

    monkeypatch.setattr(strategy, "get_laps_df", forbidden)
    monkeypatch.setattr(strategy, "_get_radio_corpus", forbidden)
    response = mounted_client.get("/api/v1/strategy/radio-laps", params={"gp": "Australia"})
    assert response.status_code == 400
    with pytest.raises(InvalidGPError):
        strategy._get_radio_runner(2025, "Australia", pd.DataFrame())
    assert not entered


def test_radio_available_gps_rejects_escaped_year_directory(mounted_client, tmp_path, monkeypatch):
    data = tmp_path / "data"
    outside = tmp_path / "outside"
    (outside / "canada").mkdir(parents=True)
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(data))
    year_dir = data / "processed" / "race_radios" / "2025"
    year_dir.parent.mkdir(parents=True)
    if os.name == "nt":
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(year_dir), str(outside)],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr
    else:
        year_dir.symlink_to(outside, target_is_directory=True)

    response = mounted_client.get("/api/v1/strategy/radio-available-gps", params={"year": 2025})

    assert response.status_code == 400
    assert "canada" not in response.text.casefold()


def test_radio_available_gps_ignores_child_link_escape(mounted_client, tmp_path, monkeypatch):
    data = tmp_path / "data"
    outside = tmp_path / "outside"
    (outside / "hidden-gp").mkdir(parents=True)
    year_dir = data / "processed" / "race_radios" / "2025"
    year_dir.mkdir(parents=True)
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(data))
    link = year_dir / "canada"
    if os.name == "nt":
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr
    else:
        link.symlink_to(outside, target_is_directory=True)

    try:
        response = mounted_client.get("/api/v1/strategy/radio-available-gps", params={"year": 2025})
        assert response.status_code == 200
        assert response.json() == {"gps": []}
    finally:
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "rmdir", str(link)], check=True)
