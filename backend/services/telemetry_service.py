"""Telemetry service entry point for session metadata, raw traces and comparisons."""

import logging
import warnings
from typing import Dict, List, Optional, Tuple

import fastf1
import numpy as np
import pandas as pd

from backend.core.driver_colors import get_driver_color
from backend.core.paths import get_data_root
from backend.services.telemetry.historical_metadata import circuit_length_m
from backend.services.telemetry.samples import cumulative_distance, gps_mask, sample_distance
from backend.services.telemetry.session_cache import get_loaded_session
from backend.services.telemetry.source import TelemetryNotFound, TelemetrySourceUnavailable
from backend.services.telemetry.telemetry_service import (
    get_available_drivers,
    get_available_gps,
    get_available_sessions,
    get_lap_telemetry,
    get_lap_times,
    get_telemetry_data_from_db,
)

__all__ = [
    "extract_telemetry_from_lap",
    "fetch_lap_telemetry",
    "get_available_drivers",
    "get_available_gps",
    "get_available_sessions",
    "get_circuit_domination_data",
    "get_driver_qualifying_phases",
    "get_fastest_lap_in_q_phase",
    "get_highest_common_q_phase",
    "get_lap_telemetry",
    "get_lap_times",
    "get_telemetry_data_from_db",
]

# Suppress specific FastF1/pandas warnings
warnings.filterwarnings('ignore', message='.*fill_value.*')

logger = logging.getLogger(__name__)

# Enable FastF1 cache to avoid re-downloading data.
#
# Resolved through get_data_root() rather than relative to this file, which put
# it at src/telemetry/cache: a second, independent cache of the same FastF1
# sessions the arcade already had under data/cache/fastf1. Both were live and
# both were being written, so whichever surface opened a given race first paid
# the full parse cost and the other paid it again from scratch, for about 4 GB
# of duplicated seasons. One directory, and it follows $F1_STRAT_DATA_ROOT the
# way every other path in the project does.
cache_dir = get_data_root() / "cache" / "fastf1"
cache_dir.mkdir(parents=True, exist_ok=True)
fastf1.Cache.enable_cache(str(cache_dir))
logger.info("FastF1 cache enabled", extra={"cache_path": str(cache_dir)})



def get_circuit_domination_data(
    year: int,
    gp: str,
    session_type: str,
    drivers: List[str]
) -> Dict:
    """
    Get circuit domination data for the specified session and drivers.

    This function loads FastF1 telemetry data, processes GPS coordinates,
    divides the circuit into microsectors, and determines which driver
    was fastest in each microsector.

    Args:
        year: Racing season year (e.g., 2024)
        gp: Grand Prix name (e.g., 'Spain', 'Belgium')
        session_type: Session type ('FP1', 'FP2', 'FP3', 'Q', 'R')
        drivers: List of driver codes (e.g., ['VER', 'LEC', 'HAM'])

    Returns:
        Dictionary containing:
            - x: Horizontal plot coordinates
            - y: Vertical plot coordinates
            - colors: List of hex colors for each segment (one per point pair)
            - drivers: List of driver metadata dicts with 'driver' code and 'color' hex

    Raises:
        ValueError: If session not found, no laps available, or invalid GP
        Exception: For other FastF1 errors
    """
    logger.info("Loading telemetry session")

    # Load session
    try:
        logger.info("Requesting session from FastF1")
        # Reuse the process-wide session cache (parse once, shared with the
        # telemetry endpoints) instead of a fresh load per request.
        session = get_loaded_session(year, gp, session_type)
        logger.info("Session loaded successfully")
    except (TelemetryNotFound, TelemetrySourceUnavailable):
        raise
    except Exception as exc:
        logger.error("FastF1 session load failed (%s)", type(exc).__name__)
        raise ValueError("Session not found or failed to load") from None

    # Get circuit info for rotation
    circuit_info = session.get_circuit_info()
    rotation_angle = getattr(circuit_info, 'rotation', 0)
    logger.debug("Circuit rotation resolved", extra={"rotation_degrees": rotation_angle})

    # Prefer the event that FastF1 actually loaded, including for country aliases.
    event = getattr(session, "event", None)
    event_name = event.get("EventName", gp) if event is not None else gp
    track_length = circuit_length_m(year, event_name)
    if not track_length:
        logger.warning("No official track length; using calculated length")

    # Process telemetry for each driver
    driver_telemetry = {}

    for driver in drivers:
        try:
            # Get fastest lap for this driver
            driver_laps = session.laps.pick_drivers([driver])
            if driver_laps.empty:
                logger.warning("No laps found for a requested driver")
                continue

            fastest_lap = driver_laps.pick_fastest()
            logger.info("Fastest lap loaded")

            telemetry = fastest_lap.get_telemetry()
            logger.info("Telemetry points loaded: %d", len(telemetry))

            # Extract and clean GPS data
            if 'X' not in telemetry.columns or 'Y' not in telemetry.columns:
                logger.error("GPS data is not available in the telemetry response")
                continue

            mask = gps_mask(telemetry)
            x_orig = telemetry['X'][mask].to_numpy()
            y_orig = telemetry['Y'][mask].to_numpy()
            speed = telemetry['Speed'][mask].to_numpy()

            if len(x_orig) == 0:
                logger.warning("No valid GPS data in the telemetry response")
                continue

            logger.info("Valid GPS points loaded: %d", len(x_orig))

            # Apply rotation
            x_rot, y_rot = _apply_rotation(x_orig, y_orig, rotation_angle)

            # Keep the historical plot scale. Distance is normalized separately.
            plot_x = x_rot / 1000
            plot_y = y_rot / 1000

            # Calculate cumulative distance
            distance = cumulative_distance(x_rot / 10, y_rot / 10)

            # Scale to official track length if available
            if track_length and distance[-1] > 0:
                distance *= track_length / distance[-1]

            driver_telemetry[driver] = {
                'x': plot_x,
                'y': plot_y,
                'speed': speed,
                'distance': distance
            }

            logger.info("Processed telemetry points: %d", len(plot_x))

        except Exception as exc:
            if isinstance(exc, (KeyError, ValueError)):
                logger.error("Telemetry processing failed (invalid telemetry data)")
            else:
                logger.error("Telemetry processing failed (unexpected error)")
            continue

    if not driver_telemetry:
        raise ValueError("No valid telemetry data found for any driver")

    # Use the first driver's coordinates as reference (all circuits should align)
    reference_driver = next(iter(driver_telemetry))
    x_circuit = driver_telemetry[reference_driver]['x']
    y_circuit = driver_telemetry[reference_driver]['y']

    # Create driver metadata and color palette using official F1 2024 team colors
    color_palette = {}
    driver_legend = []

    for i, driver in enumerate(drivers):
        color = get_driver_color(driver)
        color_palette[i] = color
        driver_legend.append({'driver': driver, 'color': color})

    # Calculate microsector dominance using driver's team colors
    num_microsectors = 25
    segment_colors = _calculate_microsector_dominance(
        driver_telemetry,
        drivers,
        num_microsectors,
        len(x_circuit),
        color_palette
    )

    return {
        'x': x_circuit.tolist(),
        'y': y_circuit.tolist(),
        'colors': segment_colors,
        'drivers': driver_legend
    }


def _apply_rotation(x: np.ndarray, y: np.ndarray, angle_deg: float) -> Tuple[np.ndarray, np.ndarray]:
    """
    Apply rotation transformation to coordinates.

    Args:
        x: X coordinates
        y: Y coordinates
        angle_deg: Rotation angle in degrees

    Returns:
        Tuple of (rotated_x, rotated_y)
    """
    angle_rad = np.radians(angle_deg)
    cos_a = np.cos(angle_rad)
    sin_a = np.sin(angle_rad)

    x_rot = x * cos_a - y * sin_a
    y_rot = x * sin_a + y * cos_a

    return x_rot, y_rot


def _calculate_microsector_dominance(
    driver_telemetry: Dict,
    drivers: List[str],
    num_microsectors: int,
    num_points: int,
    color_palette: Dict[int, str]
) -> List[str]:
    """
    Calculate which driver was fastest in each microsector.

    Divides the circuit into microsectors and determines which driver
    had the highest average speed in each sector. All points in a microsector
    get the same color.

    Args:
        driver_telemetry: Dictionary of telemetry data per driver
        drivers: List of driver codes
        num_microsectors: Number of microsectors to divide circuit into
        num_points: Total number of GPS points
        color_palette: Dictionary mapping driver index to hex color

    Returns:
        List of hex color strings for each segment (length: num_points - 1)
    """

    points_per_sector = max(num_points // num_microsectors, 1)
    logger.info(
        f"Calculating dominance: {num_microsectors} microsectors, {points_per_sector} points per sector")

    # First, calculate which driver dominated each microsector
    microsector_colors = []

    for sector_idx in range(num_microsectors):
        start_idx = sector_idx * points_per_sector
        end_idx = min(start_idx + points_per_sector, num_points)

        # Calculate average speed for each driver in this microsector
        driver_avg_speeds = {}

        for driver_idx, driver in enumerate(drivers):
            if driver not in driver_telemetry:
                continue

            tel = driver_telemetry[driver]
            sector_speeds = tel['speed'][start_idx:end_idx]

            if len(sector_speeds) > 0:
                avg_speed = np.mean(sector_speeds)
                driver_avg_speeds[driver_idx] = avg_speed

        # Find driver with highest average speed in this microsector
        if driver_avg_speeds:
            fastest_driver_idx = max(
                driver_avg_speeds, key=driver_avg_speeds.get)
            microsector_colors.append(color_palette[fastest_driver_idx])
        else:
            microsector_colors.append(color_palette[0])

    logger.info(
        f"Microsector colors calculated: {len(microsector_colors)} sectors")

    # Now assign the microsector color to all points in that microsector
    colors = []
    for i in range(num_points - 1):
        microsector_idx = min(i // points_per_sector, num_microsectors - 1)
        colors.append(microsector_colors[microsector_idx])

    return colors


def _get_lap_data(driver_laps, driver: str, lap_number: int, use_fastest_lap: bool):
    """
    Extract specific lap or fastest lap from driver's laps dataframe.

    Args:
        driver_laps: FastF1 laps dataframe for the driver
        driver: Driver code for error messages
        lap_number: Specific lap number to fetch (ignored if use_fastest_lap=True)
        use_fastest_lap: If True, return fastest lap

    Returns:
        Single lap row from dataframe

    Raises:
        ValueError: If lap not found
    """
    if use_fastest_lap:
        lap = driver_laps.pick_fastest()
        lap_time = lap.get("LapTime") if lap is not None else None
        if lap is None or lap.empty or pd.isna(lap_time):
            raise ValueError("No valid fastest lap available")
        return lap
    else:
        # Get specific lap by number
        if lap_number is None:
            raise ValueError(
                "lap_number must be provided when use_fastest_lap=False")

        specific_lap = driver_laps[driver_laps['LapNumber'] == lap_number]
        if specific_lap.empty:
            raise ValueError(f"Lap {lap_number} not found for driver {driver}")

        return specific_lap.iloc[0]


def fetch_lap_telemetry(
    year: int,
    gp: str,
    session_type: str,
    driver: str,
    lap_number: int = None,
    use_fastest_lap: bool = False
) -> Dict:
    """
    Fetch telemetry data for a specific driver's lap.

    Args:
        year: Racing season year (e.g., 2024)
        gp: Grand Prix name (e.g., 'Spain', 'Bahrain')
        session_type: Session type ('FP1', 'FP2', 'FP3', 'Q', 'R')
        driver: Driver code (e.g., 'VER', 'HAM')
        lap_number: Lap number to fetch (ignored if use_fastest_lap=True)
        use_fastest_lap: If True, fetch the fastest lap instead of specific lap number

    Returns:
        Dictionary containing:
            - name: Driver code
            - lap: Lap number
            - distance: Cumulative distance along track (meters)
            - x: Horizontal plot coordinates
            - y: Vertical plot coordinates
            - speed: Speed in km/h
            - throttle: Throttle percentage (0-100)
            - brake: Brake pressure (0-100)

    Raises:
        ValueError: If session not found, no laps available, or lap not found
    """
    logger.info("Fetching lap telemetry")

    # Load session (reuse the process-wide session cache)
    try:
        session = get_loaded_session(year, gp, session_type)
        logger.info("Telemetry session loaded")
    except (TelemetryNotFound, TelemetrySourceUnavailable):
        raise
    except Exception as exc:
        logger.error("FastF1 session load failed (%s)", type(exc).__name__)
        raise ValueError("Session not found") from None

    # Get driver laps
    driver_laps = session.laps.pick_drivers([driver])
    if driver_laps.empty:
        raise ValueError("No laps found for the requested driver")

    # Get the lap based on mode
    lap = _get_lap_data(driver_laps, driver, lap_number, use_fastest_lap)
    logger.info("Requested lap loaded")

    return _gps_lap_payload(lap, driver)


# ============ QUALIFYING PHASE FUNCTIONS ============

def get_driver_qualifying_phases(driver: str, session) -> List[str]:
    """
    Get which qualifying phases a driver participated in.

    Args:
        driver: Driver code (e.g., 'VER', 'HAM')
        session: FastF1 session object (must be loaded)

    Returns:
        List of phase names (e.g., ['Q3', 'Q2', 'Q1']) in descending order
    """
    try:
        results = session.results
        driver_result = results[results['Abbreviation'] == driver]

        if driver_result.empty:
            logger.warning("Requested driver is not present in session results")
            return []

        phases = []
        for phase in ['Q3', 'Q2', 'Q1']:
            if phase in driver_result.columns:
                phase_time = driver_result[phase].values[0]
                if pd.notna(phase_time):
                    phases.append(phase)

        return phases

    except Exception as exc:
        logger.error("Qualifying phase lookup failed (%s)", type(exc).__name__)
        return []


def get_highest_common_q_phase(driver1: str, driver2: str, session) -> Optional[str]:
    """
    Find the highest qualifying phase both drivers participated in.

    Args:
        driver1: First driver code
        driver2: Second driver code
        session: FastF1 session object (must be loaded)

    Returns:
        'Q3', 'Q2', 'Q1', or None if they don't share any phase
    """
    driver1_phases = get_driver_qualifying_phases(driver1, session)
    driver2_phases = get_driver_qualifying_phases(driver2, session)

    logger.info("Qualifying phase lookup completed")

    # Find highest common phase
    for phase in ['Q3', 'Q2', 'Q1']:
        if phase in driver1_phases and phase in driver2_phases:
            logger.info("Highest common qualifying phase found")
            return phase

    logger.warning("No common qualifying phase found")
    return None


def get_fastest_lap_in_q_phase(driver: str, phase: str, session):
    """
    Get the fastest lap of a driver in a specific qualifying phase.

    Uses the session results Q1/Q2/Q3 time data to determine phase boundaries.

    Args:
        driver: Driver code (e.g., 'VER', 'HAM')
        phase: Qualifying phase ('Q1', 'Q2', or 'Q3')
        session: FastF1 session object (must be loaded)

    Returns:
        FastF1 Lap object (fastest lap in that phase)

    Raises:
        ValueError: If no laps found in the specified phase
    """
    try:
        # Get all laps for this driver
        driver_laps = session.laps.pick_drivers([driver])

        if driver_laps.empty:
            raise ValueError("No laps found for the requested driver")

        # Use results data to get the best time in this phase
        results = session.results
        driver_result = results[results['Abbreviation'] == driver]

        if driver_result.empty:
            raise ValueError("Requested driver is not present in session results")

        # Get the time for this phase
        if phase not in driver_result.columns:
            raise ValueError("Requested qualifying phase is not available")

        phase_time = driver_result[phase].values[0]

        if pd.isna(phase_time):
            raise ValueError("Requested driver did not participate in qualifying")

        logger.info("Qualifying target time loaded")

        # Find the lap that matches this time
        # Allow small tolerance for time matching (10ms)
        tolerance = pd.Timedelta(milliseconds=10)

        matching_laps = driver_laps[
            (driver_laps['LapTime'] >= phase_time - tolerance) &
            (driver_laps['LapTime'] <= phase_time + tolerance)
        ]

        if matching_laps.empty:
            # Fallback: just get the fastest lap from all laps
            # This might not be perfect but better than failing
            logger.warning("Exact qualifying lap not found; using the fastest lap")
            fastest_lap = driver_laps.pick_fastest()
        else:
            fastest_lap = matching_laps.iloc[0]

        logger.info("Fastest qualifying lap selected")

        return fastest_lap

    except Exception as exc:
        logger.error("Qualifying lap lookup failed (%s)", type(exc).__name__)
        raise ValueError("Could not get the requested qualifying lap") from None


def extract_telemetry_from_lap(lap, driver: str) -> Dict:
    """
    Extract telemetry data from a FastF1 Lap object.

    Similar to fetch_lap_telemetry but works with an existing lap object
    instead of fetching by lap number.

    Args:
        lap: FastF1 Lap object
        driver: Driver code for metadata

    Returns:
        Dictionary with telemetry data (same format as fetch_lap_telemetry)
    """
    try:
        return _gps_lap_payload(lap, driver)
    except Exception as exc:
        logger.error("Telemetry extraction failed", extra={"error_type": type(exc).__name__})
        raise ValueError("Failed to extract telemetry") from None


def _gps_lap_payload(lap, driver: str) -> Dict:
    """Extract aligned GPS and car channels for the comparison payload."""
    telemetry = lap.get_telemetry()
    if not {"X", "Y"} <= set(telemetry.columns):
        raise ValueError("GPS data is not available for the requested lap")
    samples = telemetry.loc[gps_mask(telemetry) & telemetry["Speed"].notna()]
    if samples.empty:
        raise ValueError("No valid GPS data for the requested lap")

    speed = samples["Speed"].to_numpy()
    throttle = samples["Throttle"].to_numpy() if "Throttle" in samples else np.zeros_like(speed)
    brake = samples["Brake"].to_numpy() * 100 if "Brake" in samples else np.zeros_like(speed)
    lap_time = lap["LapTime"]
    logger.debug("Extracted lap samples", extra={"sample_count": len(samples)})

    return {
        "name": driver,
        "lap": int(lap["LapNumber"]),
        "lap_time": lap_time.total_seconds() if pd.notna(lap_time) else None,
        "distance": sample_distance(samples).tolist(),
        "x": (samples["X"] / 1000).tolist(),
        "y": (samples["Y"] / 1000).tolist(),
        "speed": speed.tolist(),
        "throttle": throttle.tolist(),
        "brake": brake.tolist(),
    }
