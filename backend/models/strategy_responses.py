"""HTTP models for strategy selections, lap states and chart series."""

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict


class DriverCodesResponse(BaseModel):
    """Driver abbreviations available for strategy analysis."""

    drivers: list[str]


class LapRangeResponse(BaseModel):
    """The first and last observed laps for a driver."""

    min_lap: int
    max_lap: int


class LapStateRival(BaseModel):
    """Timing and tyre state visible for a classified car."""

    driver: str
    team: str
    lap_time_s: float
    position: float | None
    compound: str
    tyre_life: float | None
    gap_ahead_s: float | None
    interval_to_driver_s: float | None = None
    is_pitting: bool | None = None


class LapStateDriver(LapStateRival):
    """The selected driver's detailed state used for inference."""

    lap_number: int
    prev_lap_time: float | None
    compound_id: int
    stint: int
    stint_baseline_tyre_life: int | None
    fresh_tyre: bool
    speed_i1: float
    speed_i2: float
    speed_fl: float
    speed_st: float | None
    fuel_load: float
    driver_number: int | None
    sector1_s: float
    sector2_s: float
    sector3_s: float


class LapWeather(BaseModel):
    """Weather readings available at lap completion."""

    air_temp: float | None
    track_temp: float | None
    track_temp_start: float | None
    humidity: float | None
    rainfall: int


class StrategySession(BaseModel):
    """Historical session identity used for strategy analysis."""

    gp_name: str
    year: int
    driver: str
    team: str
    total_laps: int


class StintFlags(BaseModel):
    """Evidence about completed stops and tyre obligations."""

    stops_made: int | None
    compounds_used: list[str]
    mandatory_stop_pending: bool | None


class LapStateResponse(BaseModel):
    """One historical lap state with explicit missing readings."""

    model_config = ConfigDict(extra="allow")
    lap_number: int
    driver: LapStateDriver
    rivals: list[LapStateRival]
    weather: LapWeather
    session_meta: StrategySession
    stint_flags: StintFlags
    rival_stop_pending: dict[str, bool | None]


class RangePoint(BaseModel):
    """One measured lap and its optional model prediction."""

    lap: int
    actual: float | None
    pred: float | None
    compound: str


class PacePoint(RangePoint):
    """Pace prediction and confidence interval at one lap."""

    ci_p10: float | None
    ci_p90: float | None
    stint: int


class TirePoint(RangePoint):
    """Cumulative tyre degradation at one lap."""

    tyre_life: int


Point = TypeVar("Point", bound=RangePoint)


class RangeResponse(BaseModel, Generic[Point]):
    """Chart points and the number returned."""

    predictions: list[Point]
    count: int


class RadioLap(BaseModel):
    """A lap with a radio clip and its transcript preview."""

    lap: int
    text: str
    has_transcript: bool
    audio_path: str | None


class RadioDriver(BaseModel):
    """Radio clips grouped by driver."""

    driver: str
    driver_number: int
    laps: list[RadioLap]


class RadioLapsResponse(BaseModel):
    """Groups of available radio clips."""

    drivers: list[RadioDriver]


class RadioTranscript(BaseModel):
    """One radio clip and the text and duration if transcribed."""

    driver: str
    lap: int
    text: str
    duration_s: float | None
    audio_path: str | None


class RadioTranscriptsResponse(BaseModel):
    """Transcripts found for the requested driver and lap."""

    messages: list[RadioTranscript]


class ScenarioScore(BaseModel):
    """Monte Carlo scores, with null values for ineligible actions."""

    model_config = ConfigDict(extra="allow")
    E: float | None
    P10: float | None
    P90: float | None
    score: float | None
    eligible: bool = True
    target: str | None = None


class StrategyContingency(BaseModel):
    """A conditional driver instruction in a recommendation."""

    trigger: str
    switch_to: str
    priority: str
    rationale: str


class RecommendationResult(BaseModel):
    """Strategy recommendation and the evidence attached by the orchestrator."""

    model_config = ConfigDict(extra="allow")
    action: str
    reasoning: str
    confidence: float
    pit_lap_target: int | None = None
    compound_next: str | None = None
    undercut_target: str | None = None
    pace_mode: str
    target_lap_time_s: float | None = None
    risk_posture: str
    contingencies: list[StrategyContingency]
    key_risks: list[str]
    expected_stint_end: int | None = None
    scenario_scores: dict[str, ScenarioScore]
    regulation_context: str
