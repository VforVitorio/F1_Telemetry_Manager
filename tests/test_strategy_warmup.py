"""Warmup requests pass through the production routing and auth middleware."""

import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from starlette.testclient import TestClient

data_cache = pytest.importorskip("src.f1_strat_manager.data_cache")
pytest.importorskip("fastmcp")

from backend.api.v1.endpoints import strategy_warmup  # noqa: E402

PATH = "/api/v1/strategy/warmup"
HEADERS = {"X-API-Key": "local-test-key"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("F1_MCP_ENABLED", "true")
    from backend.main import app

    monkeypatch.setenv("F1_API_KEY", HEADERS["X-API-Key"])
    monkeypatch.setenv("F1_RATE_LIMIT_OFF", "1")
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path / "offline-data"))
    monkeypatch.setenv("F1_STRAT_OFFLINE", "1")
    with TestClient(app) as test_client:
        yield test_client


def test_transport_does_not_log_signed_request_urls(client, caplog):
    with caplog.at_level(logging.INFO):
        logging.getLogger("backend.main").info("control-message")
        for name in ("httpx", "httpx2"):
            logging.getLogger(name).info("https://example.test/data?signature=test-marker")
    assert "control-message" in caplog.text
    assert "test-marker" not in caplog.text


def test_current_calendar_folders_and_event_names_resolve_for_warmup():
    from src.f1_strat_manager.gp_slugs import EVENT_NAME_BY_SLUG

    assert len(EVENT_NAME_BY_SLUG) == 24
    for gp, event in EVENT_NAME_BY_SLUG.items():
        assert strategy_warmup._validate_warmup_gp(data_cache.race_folder(2025, gp)) == gp
        assert strategy_warmup._validate_warmup_gp(event) == gp


def test_auth_and_validation_precede_cache_access(client, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A rejected warmup touched the cache")

    monkeypatch.setattr(strategy_warmup, "contained_data_path", forbidden)
    monkeypatch.setattr(data_cache, "ensure_strategy_data", forbidden, raising=False)
    assert client.post(PATH, json={"gp": "Melbourne"}).status_code == 401
    assert (
        client.post(PATH, json={"gp": "Melbourne"}, headers={"X-API-Key": "wrong"}).status_code
        == 401
    )
    for gp in ("../Melbourne", "C:\\Melbourne", "Unknown", "Madrid"):
        assert client.post(PATH, json={"gp": gp}, headers=HEADERS).status_code == 400
    assert (
        client.post(PATH, json={"gp": "Melbourne", "year": 2024}, headers=HEADERS).status_code
        == 422
    )


def test_missing_cache_is_unavailable_and_retryable(client):
    for _ in range(2):
        response = client.post(PATH, json={"gp": "Melbourne"}, headers=HEADERS)
        assert response.status_code == 503
        assert response.json() == {
            "detail": "Strategy data or local models are unavailable. Check the backend logs."
        }


def test_warmup_has_an_independent_rate_limit(client, monkeypatch):
    monkeypatch.delenv("F1_RATE_LIMIT_OFF", raising=False)
    first = client.post(PATH, json={"gp": "Melbourne"}, headers=HEADERS)
    second = client.post(PATH, json={"gp": "Melbourne"}, headers=HEADERS)
    third = client.post(PATH, json={"gp": "Melbourne"}, headers=HEADERS)
    assert [first.status_code, second.status_code, third.status_code] == [503, 503, 429]
    assert int(third.headers["Retry-After"]) > 0


def test_concurrent_warmup_is_rejected_without_waiting(client, monkeypatch):
    pytest.importorskip("src.strategy.startup")
    if not hasattr(data_cache, "ensure_strategy_data"):
        pytest.skip("Concurrent download requires the shared preparation API")

    entered = Event()
    release = Event()

    def blocked_download(year, gp, *, show_progress):
        entered.set()
        assert release.wait(5)
        raise FileNotFoundError("unavailable cache")

    monkeypatch.setattr(data_cache, "ensure_strategy_data", blocked_download)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, PATH, json={"gp": "Melbourne"}, headers=HEADERS)
        try:
            assert entered.wait(5)
            busy = client.post(PATH, json={"gp": "Monza"}, headers=HEADERS)
            assert busy.status_code == 409
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 503


def test_warmup_refreshes_featured_laps_after_raw_restore_without_audio(client, monkeypatch):
    pytest.importorskip("pyarrow")
    startup = pytest.importorskip("src.strategy.startup")
    import pandas as pd

    from backend.api.v1.endpoints import telemetry
    from backend.services import strategy_data
    from backend.utils import laps_cache

    monkeypatch.setattr(laps_cache, "_cache", {})
    monkeypatch.setattr(strategy_data, "_RACE_LAPS_CACHE", {})
    root = data_cache.get_data_root()
    featured = root / "processed/laps_featured_2025.parquet"
    featured.parent.mkdir(parents=True)
    pd.DataFrame(
        {"GP_Name": ["Miami"], "Driver": ["NOR"], "LapNumber": [10], "TrackTemp": [40.0]}
    ).to_parquet(featured, index=False)
    assert "Time_s" not in laps_cache.get_laps_df()
    monkeypatch.setattr(telemetry, "_RACE_GAPS_CACHE", {})
    telemetry._race_frame_with_gaps(2025, "Miami", laps_cache.get_laps_df())
    assert strategy_data._get_race_laps_df(2025, "Miami") is None

    # Restore a real raw parquet at the calendar's Miami folder alias while
    # both backend readers already have seen the missing file.
    race = root / "raw/2025/Miami_Gardens"
    race.mkdir(parents=True)
    elapsed = pd.to_timedelta([930], unit="s")
    lap_time = pd.to_timedelta([93], unit="s")
    pd.DataFrame(
        {
            "Driver": ["NOR"],
            "LapNumber": [10],
            "Time": elapsed,
            "TrackStatus": ["1"],
            "LapTime": lap_time,
            "Sector1Time": lap_time,
            "Sector2Time": lap_time,
            "Sector3Time": lap_time,
        }
    ).to_parquet(race / "laps.parquet", index=False)
    (race / "metadata.json").write_text("{}", encoding="utf-8")

    def cached_preparation(year, gp, *, show_progress):
        assert (year, gp, show_progress) == (2025, "Miami", False)
        return race

    def no_audio(*args, **kwargs):
        pytest.fail("RCM-only warmup requested the audio corpus")

    monkeypatch.setattr(data_cache, "ensure_strategy_data", cached_preparation, raising=False)
    monkeypatch.setattr(data_cache, "ensure_radio_corpus", no_audio)
    monkeypatch.setattr(startup, "prewarm_models", lambda *args, **kwargs: None)
    response = client.post(PATH, json={"gp": "Miami_Gardens"}, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["rcm_ready"] is False
    refreshed = telemetry._race_frame_with_gaps(2025, "Miami", laps_cache.get_laps_df())
    assert refreshed["Time_s"].tolist() == [930.0]
    assert strategy_data._get_race_laps_df(2025, "Miami")["Time_s"].tolist() == [930.0]

    # Removing the timing source must not produce another ready response.
    (race / "laps.parquet").unlink()
    laps_cache._cache.clear()
    response = client.post(PATH, json={"gp": "Miami_Gardens"}, headers=HEADERS)
    assert response.status_code == 503
