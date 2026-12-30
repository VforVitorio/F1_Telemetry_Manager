"""Response contracts for telemetry, circuit domination and comparison."""

from typing import Any

from pydantic import BaseModel


class GPsResponse(BaseModel):
    """Names of events in the requested selection."""

    gps: list[str]


class SessionsResponse(BaseModel):
    """Session codes for the selected event."""

    sessions: list[str]


class DriverOption(BaseModel):
    """A driver's abbreviation and display name."""

    code: str
    name: str


class DriversResponse(BaseModel):
    """Drivers observed in the selected session."""

    drivers: list[DriverOption]


class SessionSelection(BaseModel):
    """Identity of a FastF1 session."""

    year: int
    gp: str
    session: str


class PrewarmResponse(SessionSelection):
    """Acknowledgement that the cache warmup was scheduled."""

    status: str


class RawTelemetryResponse(SessionSelection):
    """Rows with the original FastF1 columns for the selected drivers."""

    drivers: list[str]
    laps: list[dict[str, Any]]


class LapTime(BaseModel):
    """Timed lap with independent validity and personal-best flags."""

    driver: str
    lap_number: int
    lap_time: float
    is_valid: bool
    is_personal_best: bool
    compound: str


class LapTimesResponse(BaseModel):
    """Timed laps for the selected drivers."""

    lap_times: list[LapTime]


class LapTelemetryResponse(BaseModel):
    """Sampled channels for the selected driver and lap."""

    driver: str
    lap_number: int
    distance: list[float]
    time: list[float]
    speed: list[float]
    throttle: list[float]
    brake: list[bool | int]
    rpm: list[float]
    gear: list[int]
    drs: list[int]


class CircuitLine(BaseModel):
    """Track coordinates and dominance colours."""

    x: list[float]
    y: list[float]
    colors: list[str]


class DriverLegend(BaseModel):
    """A driver's colour in the dominance chart."""

    driver: str
    color: str


class CircuitDominationResponse(CircuitLine):
    """Circuit dominance line and its driver legend."""

    drivers: list[DriverLegend]


class ComparisonPilot(BaseModel):
    """Driver telemetry adjusted to the comparison distance grid."""

    distance: list[float]
    x: list[float]
    y: list[float]
    speed: list[float]
    throttle: list[float]
    brake: list[int]
    lap_time: float | None
    color: str
    name: str
    lap: int


class ComparisonMetadata(BaseModel):
    """Layout dimensions and, for qualifying, the selected phase."""

    rotation: int | float
    aspect_ratio: float
    qualifying_phase: str | None = None
    warning: str | None = None


class ComparisonResponse(BaseModel):
    """Synchronized driver traces and the signed time delta."""

    circuit: CircuitLine
    pilot1: ComparisonPilot
    pilot2: ComparisonPilot
    delta: list[float]
    metadata: ComparisonMetadata


class RaceDataRow(BaseModel):
    """Featured race row. Older parquets may omit some columns."""

    Driver: str | None = None
    DriverNumber: int | str | None = None
    LapNumber: int | None = None
    Stint: int | None = None
    SpeedI1: float | None = None
    SpeedI2: float | None = None
    SpeedFL: float | None = None
    SpeedST: float | None = None
    Compound: str | None = None
    TyreLife: float | None = None
    TyreAge: float | None = None
    FreshTyre: bool | None = None
    Team: str | None = None
    Position: float | None = None
    CompoundID: int | None = None
    LapTime_s: float | None = None
    FuelLoad: float | None = None
    FuelAdjustedLapTime: float | None = None
    FuelAdjustedDegAbsolute: float | None = None
    FuelAdjustedDegPercent: float | None = None
    DegradationRate: float | None = None
    AirTemp: float | None = None
    TrackTemp: float | None = None
    GP_Name: str | None = None
    GapToCarAhead: float | None = None
    GapToCarBehind: float | None = None
    consistent_gap_ahead_laps: int | None = None
    consistent_gap_behind_laps: int | None = None


class RaceDataResponse(BaseModel):
    """Featured laps with the number of serialized rows."""

    race_data: list[RaceDataRow]
    count: int
