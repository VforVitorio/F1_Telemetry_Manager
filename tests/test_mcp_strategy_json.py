"""Strict JSON for strategy tools, including real first-lap pace."""

import json

import pytest

pytest.importorskip("fastmcp")

from backend.mcp_tools import _format_result, mcp  # noqa: E402


def _reject_json_constant(value):
    pytest.fail(f"Non-finite constant in JSON: {value}")


def test_tool_json_normalizes_nested_nonfinite_floats():
    data = {"values": [float("nan"), (float("inf"), {"low": float("-inf"), "zero": 0.0})]}

    assert json.loads(_format_result(data), parse_constant=_reject_json_constant) == {
        "values": [None, [None, {"low": None, "zero": 0.0}]],
    }


def test_tool_json_keeps_serialization_errors_visible():
    with pytest.raises(TypeError):
        _format_result({"values": [float("nan"), {object(): 1}]})


def test_legacy_parent_projection_drops_retrospective_inputs(monkeypatch):
    pd = pytest.importorskip("pandas")
    laps_augment = pytest.importorskip("src.f1_strat_manager.laps_augment")

    from backend.api.v1.endpoints.strategy import _decision_weather_frame

    monkeypatch.delattr(laps_augment, "decision_weather_at", raising=False)
    historical = pd.DataFrame(
        {"Driver": ["NOR"], "LapNumber": [10], "lap_time_pct_of_race_fastest": [1.08]}
    )
    historical.attrs["decision_weather"] = {"races": {"Austin": {}, "Lusail": {}}}

    projection = _decision_weather_frame(historical, "NOR", 10, 2025)

    assert projection.attrs == {}
    assert "lap_time_pct_of_race_fastest" not in projection.columns
    assert projection["LapNumber"].tolist() == [10]
    assert projection["TrackTemp"].isna().all()
    assert historical.attrs["decision_weather"]["races"] == {"Austin": {}, "Lusail": {}}
    assert historical["lap_time_pct_of_race_fastest"].tolist() == [1.08]


@pytest.mark.asyncio
async def test_mounted_predict_pace_matches_http_on_real_lap_one(monkeypatch):
    laps_augment = pytest.importorskip("src.f1_strat_manager.laps_augment")

    import httpx
    from backend.api.v1.endpoints import strategy
    from backend.core.paths import get_data_root
    from fastapi import FastAPI
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    monkeypatch.setenv("F1_STRAT_OFFLINE", "1")
    monkeypatch.setenv("F1_STRAT_NO_FIRST_RUN", "1")
    data_root = get_data_root()
    required_assets = (
        "processed/laps_featured_2025.parquet",
        "raw/2025/Lusail/laps.parquet",
        "models/lap_time/xgb_laptime_delta_final.json",
        "models/lap_time/xgb_laptime_delta_feature_names.json",
    )
    for asset in required_assets:
        if not (data_root / asset).is_file():
            pytest.skip(f"Local Lusail pace asset unavailable: {asset}")

    mcp_app = mcp.http_app(path="/")
    app = FastAPI(lifespan=mcp_app.lifespan)
    app.include_router(strategy.router, prefix="/api/v1")
    app.mount("/mcp", mcp_app)

    def asgi_client(**kwargs):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), **kwargs)

    transport = StreamableHttpTransport("http://localhost/mcp/", httpx_client_factory=asgi_client)
    args = {"gp": "Lusail", "driver": "NOR", "lap": 1, "year": 2025}
    async with (
        app.router.lifespan_context(app),
        asgi_client(base_url="http://localhost") as http,
        Client(transport, timeout=30) as mcp_client,
    ):
        state = await http.get("/api/v1/strategy/lap-state", params=args)
        state.raise_for_status()
        pace = await http.post("/api/v1/strategy/pace", json={"lap_state": state.json()})
        pace.raise_for_status()
        result = await mcp_client.call_tool("predict_pace", args)

    http_pace = json.loads(pace.text, parse_constant=_reject_json_constant)["result"]
    mcp_pace = json.loads(result.content[0].text, parse_constant=_reject_json_constant)
    assert mcp_pace == http_pace
    assert mcp_pace["lap_time_pred"] > 0
    # The pinned older parent can still supply its historical median.
    if hasattr(laps_augment, "decision_laps_at"):
        assert mcp_pace["delta_vs_median"] is None
