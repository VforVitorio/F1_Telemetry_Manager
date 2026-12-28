import numpy as np
import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient


def _lap(distance, brake):
    return {
        "distance": distance,
        "x": distance,
        "y": [value * 0.5 for value in distance],
        "speed": [100 + value for value in distance],
        "throttle": distance,
        "brake": brake,
    }


def test_comparison_endpoint_samples_each_brake_trace(monkeypatch, tmp_path):
    import fastf1

    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(fastf1.Cache, "enable_cache", lambda *args, **kwargs: None)
    from backend.api.v1.endpoints import comparison

    laps = {
        "VER": _lap([2, 6, 10, 14, 14], [0, 100, 0, 100, 0]),
        "NOR": _lap([0, 4, 4, 8, 499], [100, 0, 100, 100, 100]),
    }

    def fetch_lap(year, gp, session, driver, *, use_fastest_lap):
        assert (year, gp, session, use_fastest_lap) == (2025, "Synthetic", "R", True)
        return laps[driver]

    monkeypatch.setattr(comparison, "fetch_lap_telemetry", fetch_lap)
    app = FastAPI()
    app.include_router(comparison.router, prefix="/api/v1")
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/comparison/compare",
            params={"year": 2025, "gp": "Synthetic", "session": "R", "driver1": "VER", "driver2": "NOR"},
        )

    assert response.status_code == 200
    result = response.json()
    for key, driver in (("pilot1", "VER"), ("pilot2", "NOR")):
        pilot = result[key]
        assert pilot["distance"] == list(range(500))
        for channel in ("speed", "throttle"):
            expected = np.interp(pilot["distance"], laps[driver]["distance"], laps[driver][channel])
            assert pilot[channel] == expected.tolist()
    assert result["pilot1"]["brake"] == [0] * 5 + [100] * 4 + [0] * 4 + [100] * 487
    assert result["pilot2"]["brake"] == [100] * 3 + [0] * 4 + [100] * 493


@pytest.mark.parametrize("driver_index", [0, 1])
def test_comparison_synchronizes_singleton_brake_trace(driver_index):
    from backend.services.comparison_service import synchronize_telemetry

    laps = [_lap([0, 4], [0, 100]), _lap([0, 4], [100, 0])]
    laps[driver_index] = _lap([2], [100])

    synchronized = synchronize_telemetry(*laps, num_points=5)

    assert synchronized[driver_index]["distance"] == [0, 1, 2, 3, 4]
    assert synchronized[driver_index]["brake"] == [100] * 5
