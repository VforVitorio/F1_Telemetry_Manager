"""Public surface of the simulation service used by the SSE endpoint."""

from backend.services.simulation.simulator import (
    ErrorEvent,
    InvalidLapRange,
    LapDecision,
    RunSummary,
    SimConfig,
    SimulationDataUnavailable,
    SimulationNotFound,
    StartEvent,
    simulate_race,
)

__all__ = [
    "ErrorEvent",
    "InvalidLapRange",
    "LapDecision",
    "RunSummary",
    "SimConfig",
    "SimulationDataUnavailable",
    "SimulationNotFound",
    "StartEvent",
    "simulate_race",
]
