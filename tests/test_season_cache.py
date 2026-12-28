"""Verify ownership and overlapping requests through the featured-laps caches."""

import asyncio
from collections import Counter
from threading import Event

import pytest

pd = pytest.importorskip("pandas")
augment = pytest.importorskip("src.f1_strat_manager.laps_augment")
pytest.importorskip("pyarrow")
httpx = pytest.importorskip("httpx")

from backend.api.v1.endpoints import telemetry  # noqa: E402
from backend.utils import laps_cache  # noqa: E402
from fastapi import FastAPI  # noqa: E402

YEAR = 2025
GP = "Lusail"
URL = "/telemetry/race-data"
TIMEOUT = 8


@pytest.fixture
def season(tmp_path, monkeypatch):
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    for module, name in (
        (laps_cache, "_cache"),
        (laps_cache, "_loads"),
        (telemetry, "_RACE_GAPS_CACHE"),
        (telemetry, "_RACE_SOURCES"),
        (telemetry, "_RACE_LOADS"),
    ):
        monkeypatch.setattr(module, name, {})
    processed = tmp_path / "processed"
    processed.mkdir()

    def write(year=YEAR, tyre_age=2):
        frame = pd.DataFrame(
            {
                "GP_Name": [GP, GP],
                "Driver": ["VER", "LEC"],
                "LapNumber": [2, 2],
                "Position": [1, 2],
                "LapTime_s": [87.0, 88.5],
                "Time_s": [180.0, 181.5],
                "TyreLife": [tyre_age, 3],
            }
        )
        frame.to_parquet(processed / f"laps_featured_{year}.parquet")

    write()
    return write


def _client(**transport_options):
    app = FastAPI()
    app.include_router(telemetry.router)
    transport = httpx.ASGITransport(app=app, **transport_options)
    return httpx.AsyncClient(transport=transport, base_url="http://local")


async def _race(client, year=YEAR, **params):
    return await client.get(URL, params={"year": year, "gp": GP, **params})


async def _wait(event):
    assert await asyncio.wait_for(asyncio.to_thread(event.wait, TIMEOUT), TIMEOUT + 1)


def _ver(response):
    assert response.status_code == 200
    return next(row for row in response.json()["race_data"] if row["Driver"] == "VER")


def _watch_join(monkeypatch, future):
    entered = Event()
    result = future.result

    def observe():
        entered.set()
        return result(TIMEOUT)

    monkeypatch.setattr(future, "result", observe)
    return entered


@pytest.mark.parametrize("module", [laps_cache, telemetry], ids=["cache", "endpoint"])
def test_owned_frames_and_nested_windows_cannot_change_http_results(season, monkeypatch, module):
    load = laps_cache.augment_featured_laps

    def with_metadata(frame, *args, **kwargs):
        frame = load(frame, *args, **kwargs)
        frame.attrs["stint_correction_windows"] = augment._SeasonWindows(
            year=YEAR, races={GP: [(4, {"TyreLife": [2]})]}
        )
        frame.attrs["decision_weather"] = augment._SeasonWindows(
            year=YEAR, races={GP: {"VER": {"2": (180, (25.0,))}}}
        )
        return frame

    monkeypatch.setattr(laps_cache, "augment_featured_laps", with_metadata)

    async def scenario():
        async with _client() as client:
            before = await _race(client)
            first = module.get_laps_df(YEAR)
            first.loc[first["Driver"].eq("VER"), "TyreLife"] = 999
            first.attrs["stint_correction_windows"]["races"][GP][0][1]["TyreLife"][0] = 999
            first.attrs["decision_weather"]["races"][GP]["VER"]["2"] = (180, (999.0,))

            assert (await _race(client)).content == before.content
            telemetry.invalidate_race_frames(YEAR)
            after = await _race(client)
            assert _ver(after)["TyreAge"] == 2
            assert after.content == before.content
            assert _ver(after)["GapToCarBehind"] == 1.5

            second = laps_cache.require_laps_df(YEAR)
            assert second["TyreLife"].tolist() == [2, 3]
            assert second.attrs["stint_correction_windows"]["races"][GP][0][1]["TyreLife"] == [2]
            assert second.attrs["decision_weather"]["races"][GP]["VER"]["2"] == (180, (25.0,))

    asyncio.run(scenario())


def test_cold_full_and_filtered_share_load_and_gaps_while_other_season_runs(season, monkeypatch):
    season(year=2024, tyre_age=4)
    reading, allow_read = Event(), Event()
    deriving, allow_derive = Event(), Event()
    read, build = pd.read_parquet, telemetry._build_race_frame
    reads, builds = Counter(), Counter()

    def gated_read(path, *args, **kwargs):
        reads[path.name] += 1
        if str(YEAR) in path.name:
            reading.set()
            assert allow_read.wait(TIMEOUT)
        return read(path, *args, **kwargs)

    def gated_build(frame, gp):
        age = frame["TyreLife"].iloc[0]
        builds[age] += 1
        if age == 2:
            deriving.set()
            assert allow_derive.wait(TIMEOUT)
        return build(frame, gp)

    monkeypatch.setattr(pd, "read_parquet", gated_read)
    monkeypatch.setattr(telemetry, "_build_race_frame", gated_build)

    async def scenario():
        async with _client() as client:
            full = asyncio.create_task(_race(client))
            try:
                await _wait(reading)
                load_join = _watch_join(monkeypatch, laps_cache._loads[YEAR].completion)
                filtered = asyncio.create_task(_race(client, driver="VER"))
                await _wait(load_join)
                assert _ver(await asyncio.wait_for(_race(client, 2024), TIMEOUT))["TyreAge"] == 4
                allow_read.set()
                await _wait(deriving)
            finally:
                allow_read.set()
                allow_derive.set()
            a, b = await asyncio.wait_for(asyncio.gather(full, filtered), TIMEOUT)
            assert a.content == (await _race(client, gp="Qatar Grand Prix")).content
            assert b.content == (await _race(client, driver="VER")).content
            assert b.json() == {"race_data": [_ver(a)], "count": 1}
            assert _ver(b)["GapToCarBehind"] == 1.5

    asyncio.run(scenario())
    assert reads == {"laps_featured_2024.parquet": 1, "laps_featured_2025.parquet": 1}
    assert builds == {2: 1, 4: 1}


@pytest.mark.parametrize("stage", ["read", "derive"])
def test_refresh_wins_when_an_older_request_finishes_last(season, monkeypatch, stage):
    entered, release = Event(), Event()
    read, build = pd.read_parquet, telemetry._build_race_frame

    def gate_old(frame):
        if frame["TyreLife"].iloc[0] == 2:
            entered.set()
            assert release.wait(TIMEOUT)

    def read_old(path, *args, **kwargs):
        frame = read(path, *args, **kwargs)
        gate_old(frame)
        return frame

    def build_old(frame, gp):
        gate_old(frame)
        return build(frame, gp)

    if stage == "read":
        monkeypatch.setattr(pd, "read_parquet", read_old)
    else:
        monkeypatch.setattr(telemetry, "_build_race_frame", build_old)

    async def scenario():
        async with _client() as client:
            old = asyncio.create_task(_race(client))
            try:
                await _wait(entered)
                season(tyre_age=7)
                refreshed = await asyncio.wait_for(
                    asyncio.to_thread(laps_cache.get_laps_df, YEAR, refresh=True), TIMEOUT
                )
                assert refreshed["TyreLife"].tolist() == [7, 3]
                fresh = await _race(client)
                assert _ver(fresh)["TyreAge"] == 7
            finally:
                release.set()
            assert _ver(await asyncio.wait_for(old, TIMEOUT))["TyreAge"] == 2
            assert (await _race(client)).content == fresh.content

    asyncio.run(scenario())
    assert not laps_cache._loads and not telemetry._RACE_LOADS


def test_invalidation_detaches_a_stale_derived_build(season, monkeypatch):
    entered, release = Event(), Event()
    build = telemetry._build_race_frame
    builds = 0

    def stale_first(*args):
        nonlocal builds
        builds += 1
        frame = build(*args)
        if builds == 1:
            frame["TyreLife"] = 999
            entered.set()
            assert release.wait(TIMEOUT)
        return frame

    monkeypatch.setattr(telemetry, "_build_race_frame", stale_first)

    async def scenario():
        async with _client() as client:
            old = asyncio.create_task(_race(client))
            try:
                await _wait(entered)
                telemetry.invalidate_race_frames(YEAR)
                fresh = await asyncio.wait_for(_race(client), TIMEOUT)
                assert _ver(fresh)["TyreAge"] == 2
            finally:
                release.set()
            assert _ver(await asyncio.wait_for(old, TIMEOUT))["TyreAge"] == 999
            assert (await _race(client)).content == fresh.content

    asyncio.run(scenario())
    assert builds == 2
    assert not telemetry._RACE_LOADS


@pytest.mark.parametrize("stage", ["read", "derive"])
def test_failure_releases_waiters_and_allows_retry(season, monkeypatch, stage):
    entered, release = Event(), Event()
    read, build = pd.read_parquet, telemetry._build_race_frame
    attempts = 0

    def fail_once():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            entered.set()
            assert release.wait(TIMEOUT)
            raise OSError("injected first load failure")

    def maybe_read(*args, **kwargs):
        fail_once()
        return read(*args, **kwargs)

    def maybe_build(*args):
        fail_once()
        return build(*args)

    if stage == "read":
        monkeypatch.setattr(pd, "read_parquet", maybe_read)
    else:
        monkeypatch.setattr(telemetry, "_build_race_frame", maybe_build)

    async def scenario():
        async with _client(raise_app_exceptions=False) as client:
            first = asyncio.create_task(_race(client))
            try:
                await _wait(entered)
                if stage == "read":
                    future = laps_cache._loads[YEAR].completion
                else:
                    future = next(iter(telemetry._RACE_LOADS.values()))
                joined = _watch_join(monkeypatch, future)
                follower = asyncio.create_task(_race(client, driver="VER"))
                await _wait(joined)
            finally:
                release.set()
            failures = await asyncio.wait_for(asyncio.gather(first, follower), TIMEOUT)
            assert [response.status_code for response in failures] == [500, 500]
            assert _ver(await _race(client))["TyreAge"] == 2
            assert _ver(await _race(client, driver="VER"))["TyreAge"] == 2

    asyncio.run(scenario())
    assert attempts == 2
    assert not laps_cache._loads and not telemetry._RACE_LOADS


@pytest.mark.parametrize(("failure", "cold_status"), [("missing", 404), ("unreadable", 500)])
@pytest.mark.parametrize("warm", [True, False], ids=["warm", "cold"])
def test_failed_refresh_leaves_normal_readers_on_the_last_good_snapshot(
    season, tmp_path, monkeypatch, failure, cold_status, warm
):
    entered, release = Event(), Event()
    load = laps_cache._load_laps

    def rejected_load(year):
        entered.set()
        assert release.wait(TIMEOUT)
        if failure == "unreadable":
            raise OSError("injected refresh read failure")
        return load(year)

    async def scenario():
        async with _client(raise_app_exceptions=False) as client:
            before = await _race(client) if warm else None
            if failure == "missing":
                (tmp_path / "processed" / f"laps_featured_{YEAR}.parquet").unlink()

            with monkeypatch.context() as refresh_patch:
                refresh_patch.setattr(laps_cache, "_load_laps", rejected_load)
                refresh = asyncio.create_task(
                    asyncio.to_thread(laps_cache.get_laps_df, YEAR, refresh=True)
                )
                try:
                    await _wait(entered)
                    completion = laps_cache._loads[YEAR].completion
                    result = completion.result

                    def join_refresh():
                        # Let cold readers finish and expose an accidental warm join.
                        release.set()
                        return result(TIMEOUT)

                    refresh_patch.setattr(completion, "result", join_refresh)
                    during = await asyncio.wait_for(_race(client), TIMEOUT)
                    joined_refresh = release.is_set()
                finally:
                    release.set()
                    if failure == "unreadable":
                        with pytest.raises(OSError, match="injected refresh read failure"):
                            await asyncio.wait_for(refresh, TIMEOUT)
                    else:
                        assert await asyncio.wait_for(refresh, TIMEOUT) is None

            if before is None:
                assert during.status_code == cold_status
                assert joined_refresh
            else:
                assert _ver(during)["TyreAge"] == 2
                assert during.content == before.content
                assert not joined_refresh
                assert (await _race(client)).content == before.content

            for tyre_age in (7, 9):
                season(tyre_age=tyre_age)
                refreshed = laps_cache.get_laps_df(YEAR, refresh=True)
                assert refreshed["TyreLife"].tolist() == [tyre_age, 3]
                after = await _race(client)
                assert _ver(after)["TyreAge"] == tyre_age
                assert (await _race(client)).content == after.content

    asyncio.run(scenario())
    assert not laps_cache._loads and not telemetry._RACE_LOADS


def test_cancelling_asgi_leader_leaves_follower_and_cache_usable(season, monkeypatch):
    entered, release = Event(), Event()
    read = pd.read_parquet
    reads = 0

    def gated(*args, **kwargs):
        nonlocal reads
        reads += 1
        entered.set()
        assert release.wait(TIMEOUT)
        return read(*args, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", gated)

    async def scenario():
        async with _client() as client:
            first = asyncio.create_task(_race(client))
            try:
                await _wait(entered)
                joined = _watch_join(monkeypatch, laps_cache._loads[YEAR].completion)
                follower = asyncio.create_task(_race(client, driver="VER"))
                await _wait(joined)
                first.cancel()
                done, _ = await asyncio.wait({first}, timeout=2)
                assert first in done and first.cancelled()
                assert not follower.done()
                assert YEAR not in laps_cache._cache
            finally:
                release.set()
            resumed = await asyncio.wait_for(follower, TIMEOUT)
            assert _ver(resumed)["TyreAge"] == 2
            assert resumed.content == (await _race(client, driver="VER")).content

    asyncio.run(scenario())
    assert reads == 1
