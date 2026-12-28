"""A gap is a relation between cars, so it cannot be measured on one car (#193).

``/telemetry/race-data`` applied the driver filter before computing gaps, which
left a single-driver request diffing a frame containing only that driver: every
``GapToCarAhead`` came back null. The fix computes over the whole field first,
which also makes the result a pure function of ``(year, gp)`` and therefore
cacheable — the consistency pass is a nested Python loop over every driver and
every lap, and it was being paid on every request.
"""

from __future__ import annotations

import pytest

# These exercise backend modules whose own imports reach into the parent F1-StratLab
# checkout (``src.agents``). The submodule's CI clones this repository standalone, so
# there is no ``src`` there and collection ERRORED, turning the test job red on every
# pull request regardless of its contents. Skipping is the honest outcome: the code
# under test genuinely needs the parent, and it is exercised there.
pytest.importorskip(
    "src.f1_strat_manager.laps_augment", reason="needs the parent F1-StratLab checkout"
)

# The lite CI installs neither numpy nor pandas, yet the endpoint below imports
# both at module load time. Skip gracefully there rather than erroring during
# collection, matching how the other dep-heavy suites behave.
pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")

from backend.api.v1.endpoints import telemetry  # noqa: E402
from backend.api.v1.endpoints.strategy import get_lap_state  # noqa: E402
from backend.api.v1.endpoints.telemetry import get_race_data  # noqa: E402
from backend.utils import laps_cache  # noqa: E402
from backend.utils.laps_cache import get_laps_df  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

YEAR = 2025


def _gp_with_gaps() -> str:
    """A GP present in the featured parquet, or skip when data is absent."""
    df = get_laps_df(YEAR)
    if df is None:
        pytest.skip(f"featured parquet for {YEAR} not available in this environment")
    if "LapTime_s" not in df.columns or "Position" not in df.columns:
        pytest.skip("featured parquet carries no lap times or positions here")
    return str(df["GP_Name"].dropna().iloc[0])


def _gaps_for(payload: dict, driver: str) -> list:
    return [row.get("GapToCarAhead") for row in payload["race_data"] if row["Driver"] == driver]


def test_a_driver_filtered_request_reports_the_same_gaps_as_the_full_field():
    """The filter narrows which rows come back, never what the numbers mean."""
    gp = _gp_with_gaps()
    full = get_race_data(year=YEAR, gp=gp, driver=None)

    drivers = [row["Driver"] for row in full["race_data"]]
    assert drivers, f"no rows returned for {gp} {YEAR}"
    driver = max(set(drivers), key=drivers.count)

    filtered = get_race_data(year=YEAR, gp=gp, driver=driver)
    assert _gaps_for(filtered, driver) == _gaps_for(full, driver)


def test_a_single_driver_request_still_has_real_gaps():
    """The regression itself: not merely equal to the full field, but populated.

    Asserting equality alone would pass on a version that returned null in both
    cases, which is exactly what a future refactor of _compute_gaps could
    reintroduce.
    """
    gp = _gp_with_gaps()
    full = get_race_data(year=YEAR, gp=gp, driver=None)
    drivers = [row["Driver"] for row in full["race_data"]]
    driver = max(set(drivers), key=drivers.count)

    gaps = _gaps_for(get_race_data(year=YEAR, gp=gp, driver=driver), driver)
    assert any(gap is not None for gap in gaps), (
        f"every gap for {driver} at {gp} is null: the gaps are being computed after "
        f"the driver filter, on a frame with no other car in it"
    )


@pytest.mark.parametrize("raw_state", ["missing", "empty", "partial", "untimed", "corrupt"])
def test_race_data_with_incomplete_raw_laps(raw_state, tmp_path, monkeypatch):
    """Only session-time pairs with a verifiable neighbour survive sparse raw timing."""
    gp = "Lusail"
    drivers = ["PIA", "VER", "NOR", "HAM", "BEA"]
    race_order = [1, 2, 3, 5, 6]
    featured = pd.DataFrame(
        {
            "GP_Name": [gp] * 10,
            "Driver": drivers * 2,
            "LapNumber": [1] * 5 + [2] * 5,
            "Position": race_order * 2,
            "LapTime_s": [90.0, 91.0, 92.0, 94.0, 95.0] * 2,
            "TyreLife": [1] * 5 + [2] * 5,
        }
    )
    raw = featured.assign(
        Time=pd.to_timedelta([90, 92, 94, 97, 98, 180, 182.5, 185, 189, 191], unit="s"),
        TrackStatus="1",
        Stint=1,
        Compound="MEDIUM",
        PitInTime=pd.to_timedelta([None] * 10),
    )
    processed = tmp_path / "processed"
    processed.mkdir()
    featured.iloc[::-1].to_parquet(processed / f"laps_featured_{YEAR}.parquet")
    race = tmp_path / "raw" / str(YEAR) / gp
    race.mkdir(parents=True)
    path = race / "laps.parquet"
    if raw_state == "empty":
        raw.iloc[:0].to_parquet(path)
    elif raw_state == "partial":
        raw.iloc[5:9].to_parquet(path)
    elif raw_state == "untimed":
        raw.assign(Time=pd.to_timedelta([None] * len(raw))).to_parquet(path)
    elif raw_state == "corrupt":
        path.write_bytes(b"not a parquet file")

    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(laps_cache, "_cache", {})
    monkeypatch.setattr(telemetry, "_RACE_GAPS_CACHE", {})
    app = FastAPI()
    app.include_router(telemetry.router)
    params = {"year": YEAR, "gp": gp}
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/telemetry/race-data", params=params)
        if raw_state == "corrupt":
            assert response.status_code == 500
        else:
            assert response.status_code == 200
            rows = response.json()["race_data"]
            assert [(row["LapNumber"], row["Driver"]) for row in rows] == list(
                zip(featured["LapNumber"], featured["Driver"])
            )
            ahead = [row["GapToCarAhead"] for row in rows]
            behind = [row["GapToCarBehind"] for row in rows]
            if raw_state in {"missing", "empty"}:
                assert ahead == [None, 1, 1, 2, 1, None, 2, 2, 4, 2]
                assert behind == [1, 1, 2, 1, None, 2, 2, 4, 2, None]
            elif raw_state == "partial":
                assert ahead == [None] * 6 + [2.5, 2.5, None, None]
                assert behind == [None] * 5 + [2.5, 2.5, None, None, None]
            else:
                assert ahead == behind == [None] * 10
            filtered = client.get("/telemetry/race-data", params={**params, "driver": "VER"})
            assert filtered.status_code == 200
            assert filtered.json()["race_data"] == [row for row in rows if row["Driver"] == "VER"]

        raw.to_parquet(path)
        get_laps_df(YEAR, refresh=True)
        telemetry.invalidate_race_frames(YEAR)
        recovered = client.get("/telemetry/race-data", params={**params, "driver": "VER"})
        assert recovered.status_code == 200
        assert _gaps_for(recovered.json(), "VER") == [2.0, 2.5]


def test_the_cached_race_frame_is_not_mutated_between_requests(monkeypatch):
    """TyreAge belongs in the response, and must stay out of the shared frame."""
    gp = "Austin"
    frame = pd.DataFrame(
        {
            "GP_Name": [gp, gp],
            "Driver": ["VER", "LEC"],
            "LapNumber": [1, 1],
            "Position": [1, 2],
            "LapTime_s": [95.0, 96.0],
            "TyreLife": [2, 3],
        }
    )
    monkeypatch.setitem(laps_cache._cache, YEAR, frame)
    # Use the real cache logic while isolating the synthetic race from other tests.
    race_cache = {}
    monkeypatch.setattr(telemetry, "_RACE_GAPS_CACHE", race_cache)
    before = telemetry._race_frame_with_gaps(YEAR, gp, frame).copy(deep=True)

    first = get_race_data(year=YEAR, gp=gp, driver=None)
    second = get_race_data(year=YEAR, gp=gp, driver=None)

    assert first == second
    assert {row["Driver"]: row["TyreAge"] for row in first["race_data"]} == {"VER": 2, "LEC": 3}
    pd.testing.assert_frame_equal(race_cache[(YEAR, gp)], before)


def test_race_data_preserves_wire_json_and_direct_dict(monkeypatch):
    """Keep Starlette UTF-8 escaping and pandas' precision and missing values."""
    gp = "Lusail"
    team = 'Écurie 🏎 / "quoted" \\ line\n\t\u0000'
    frame = pd.DataFrame(
        [
            {
                "Driver": "VER",
                "GP_Name": gp,
                "TyreLife": 2,
                "SpeedI1": float("nan"),
                "SpeedI2": float("inf"),
                "SpeedFL": float("-inf"),
                "SpeedST": 301.123456789123,
                "Team": team,
            }
        ]
    )
    monkeypatch.setattr(laps_cache, "_cache", {YEAR: frame})
    monkeypatch.setattr(telemetry, "_RACE_GAPS_CACHE", {})
    monkeypatch.setattr(telemetry, "_RACE_SOURCES", {})
    app = FastAPI()
    app.include_router(telemetry.router)

    with TestClient(app) as client:
        response = client.get("/telemetry/race-data", params={"year": YEAR, "gp": gp})

    expected = (
        r'{"race_data":[{"Driver":"VER","SpeedI1":null,"SpeedI2":null,"SpeedFL":null,'
        r'"SpeedST":301.1234567891,"TyreLife":2,"Team":"Écurie 🏎 / \"quoted\" \\ line\n\t\u0000",'
        r'"GP_Name":"Lusail","TyreAge":2}],"count":1}'
    ).encode("utf-8")
    assert response.status_code == 200
    assert response.content == expected
    assert response.headers["content-type"] == "application/json"
    assert response.headers["content-length"] == str(len(expected))
    payload = get_race_data(year=YEAR, gp=gp, driver=None)
    assert isinstance(payload, dict)
    assert payload == response.json()


# ---------------------------------------------------------------------------
# An overcut needs to know who is in the pit lane
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw_fallback", [True, False], ids=["raw-pit-lap", "featured"])
def test_lap_state_says_whether_each_rival_is_in_the_pit_lane(raw_fallback, tmp_path, monkeypatch):
    """Raw laps distinguish pitting from staying out. Featured laps lack that field."""
    gp = "Austin"
    frame = pd.DataFrame(
        {
            "Driver": ["VER", "LEC", "NOR"],
            "LapNumber": [3, 3, 3],
            "Position": [1, 2, 3],
            "LapTime_s": [95.0, 115.0, 96.0],
            "Time_s": [285.0, 305.0, 288.0],
            "GP_Name": [gp] * 3,
        }
    )
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setitem(laps_cache._cache, YEAR, frame.iloc[:0] if raw_fallback else frame)
    if raw_fallback:
        race_dir = tmp_path / "raw" / str(YEAR) / gp
        race_dir.mkdir(parents=True)
        raw = frame.assign(
            LapTime=pd.to_timedelta(frame["LapTime_s"], unit="s"),
            Time=pd.to_timedelta(frame["Time_s"], unit="s"),
            Sector1Time=pd.Timedelta(seconds=30),
            Sector2Time=pd.Timedelta(seconds=35),
            Sector3Time=pd.Timedelta(seconds=30),
            PitInTime=pd.to_timedelta([None, 305, None], unit="s"),
        ).drop(columns=["LapTime_s", "Time_s", "GP_Name"])
        raw.to_parquet(race_dir / "laps.parquet")

    state = get_lap_state(gp=gp, driver="VER", lap=3, year=YEAR)

    rivals = {rival["driver"]: rival["is_pitting"] for rival in state["rivals"]}
    assert rivals.keys() == {"LEC", "NOR"}
    assert rivals["LEC"] is (True if raw_fallback else None)
    assert rivals["NOR"] is (False if raw_fallback else None)
