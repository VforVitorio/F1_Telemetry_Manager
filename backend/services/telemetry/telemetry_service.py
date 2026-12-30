import logging
from datetime import timedelta
from typing import Dict, List

import pandas as pd
from fastf1.core import DataNotLoadedError

from .fastf1_client import SessionData
from .samples import sample_distance
from .source import TelemetryNotFound, TelemetrySourceUnavailable, find_event, load_schedule
from .telemetry_index import indexed_drivers, indexed_event, indexed_gps

logger = logging.getLogger(__name__)


def get_telemetry_data_from_db(year: int, gp: str, session: str, drivers: list):
    session_data = SessionData(
        year=year,
        circuit=gp,
        current_session=session,
        drivers=drivers
    )

    laps_data = session_data.get_driver_lap_times()

    # Reemplazar NaN y valores infinitos antes de serializar
    if not laps_data.empty:
        laps_data = laps_data.fillna(0)
        laps_data = laps_data.replace([float('inf'), float('-inf')], 0)

    # Keep the raw API's numeric seconds for FastF1 duration columns.
    laps = [
        {
            column: value.total_seconds() if isinstance(value, timedelta) else value
            for column, value in lap.items()
        }
        for lap in laps_data.to_dict("records")
    ]
    return {
        "year": year,
        "gp": gp,
        "session": session,
        "drivers": drivers,
        "laps": laps
    }


def get_available_gps(year: int) -> List[str]:
    """
    Get the Grand Prix calendar from the bundled index or FastF1.

    Args:
        year: Season year (e.g., 2024)

    Returns:
        List of GP names
    """
    indexed = indexed_gps(year)
    if indexed is not None:
        return indexed

    schedule = load_schedule(year)
    gp_names = schedule['EventName'].dropna().unique().tolist()
    logger.debug("Grand Prix schedule found", extra={"event_count": len(gp_names)})
    return gp_names


def get_available_sessions(year: int, gp: str) -> List[str]:
    """
    Get available sessions for a specific GP.

    Args:
        year: Season year
        gp: GP name

    Returns:
        List of available session names
    """
    indexed = indexed_event(year, gp)
    if indexed is not None:
        return list(indexed["sessions"])

    # Standard F1 sessions including Sprint format
    # FP1, FP2, FP3: Free Practice sessions
    # Q: Qualifying
    # SQ: Sprint Qualifying (only for Sprint weekends)
    # S: Sprint Race (only for Sprint weekends)
    # R: Main Race
    session_names = ['FP1', 'FP2', 'FP3', 'SQ', 'Q', 'S', 'R']

    event = find_event(year, gp)
    sessions = []
    for session_name in session_names:
        try:
            session = event.get_session(session_name)
            if session is not None:
                sessions.append(session_name)
        except ValueError:
            continue

    logger.debug("Available sessions found", extra={"session_count": len(sessions)})
    return sessions


def get_available_drivers(year: int, gp: str, session: str) -> List[Dict[str, str]]:
    """
    Get drivers that participated in a specific session.

    Args:
        year: Season year
        gp: GP name
        session: Session name

    Returns:
        List of dicts with 'code' and 'name' for each driver
    """
    indexed = indexed_drivers(year, gp, session)
    if indexed is not None:
        return indexed

    session_data = SessionData(year=year, circuit=gp, current_session=session)
    laps = session_data.session_data.laps

    if laps.empty:
        logger.debug("No lap data found")
        return []

    # Get unique drivers
    drivers = []
    unique_drivers = laps['Driver'].unique()

    for driver_code in unique_drivers:
        # Try to get full driver name
        driver_info = laps[laps['Driver'] == driver_code].iloc[0]
        full_name = driver_info.get('FullName', driver_code)

        # Extract last name if available
        if isinstance(full_name, str) and ' ' in full_name:
            last_name = full_name.split()[-1]
        else:
            last_name = driver_code

        drivers.append({
            'code': driver_code,
            'name': last_name
        })

    # Sort alphabetically by code
    drivers.sort(key=lambda x: x['code'])

    logger.debug("Drivers found", extra={"driver_count": len(drivers)})
    return drivers


def _lap_flag(lap: pd.Series, name: str) -> bool:
    value = lap.get(name)
    return bool(value) if pd.notna(value) else False


def _lap_is_valid(lap: pd.Series) -> bool:
    """Keep the clean-lap criteria independent of FastF1's personal best."""
    return (
        _lap_flag(lap, "IsAccurate")
        and not _lap_flag(lap, "Deleted")
        and pd.isna(lap.get("PitInTime"))
        and pd.isna(lap.get("PitOutTime"))
    )


def get_lap_times(year: int, gp: str, session: str, drivers: List[str]) -> List[Dict]:
    """
    Get lap times for specified drivers in a session.

    Args:
        year: Season year
        gp: GP name
        session: Session name
        drivers: List of driver codes

    Returns:
        List of dicts with lap time data for each driver
    """
    # Use SessionData class with drivers parameter
    session_data = SessionData(year=year, circuit=gp, current_session=session, drivers=drivers)

    # Use the get_driver_lap_times method to get filtered laps
    laps = session_data.get_driver_lap_times(drivers=drivers)

    if laps.empty:
        if not session_data.session_data.laps.empty:
            raise TelemetryNotFound("No laps for the requested drivers in this session.")
        logger.debug("No lap data found for the requested drivers")
        return []

    logger.debug("Lap data found", extra={"lap_count": len(laps), "driver_count": len(drivers)})

    # Retain timed invalid laps for the chart toggle. Telemetry availability
    # is checked only when the user requests the actual trace.
    result = []

    for _, lap in laps.loc[laps["LapTime"].notna()].iterrows():
        # Convert LapTime to seconds
        lap_time_seconds = None
        if pd.notna(lap.get('LapTime')):
            try:
                lap_time_td = lap['LapTime']
                lap_time_seconds = lap_time_td.total_seconds()
            except AttributeError:
                logger.warning(
                    "Skipping lap with unsupported LapTime type %s",
                    type(lap['LapTime']).__name__,
                )

        if lap_time_seconds:
            # Get compound (tyre type) - convert to lowercase for consistency
            compound = lap.get('Compound', 'UNKNOWN')
            if pd.notna(compound):
                compound = str(compound).lower()
            else:
                compound = 'unknown'

            result.append({
                'driver': lap['Driver'],
                'lap_number': int(lap['LapNumber']),
                'lap_time': lap_time_seconds,
                'is_valid': _lap_is_valid(lap),
                'is_personal_best': _lap_flag(lap, 'IsPersonalBest'),
                'compound': compound
            })

    logger.debug("Lap times found", extra={"lap_count": len(result)})
    return result


def get_lap_telemetry(year: int, gp: str, session: str, driver: str, lap_number: int) -> Dict:
    """
    Get telemetry data for a specific lap.

    Args:
        year: Season year
        gp: GP name
        session: Session name
        driver: Driver code
        lap_number: Lap number to get telemetry for

    Returns:
        Dict with telemetry data (distance, speed, throttle, brake, rpm, gear, drs)
    """
    try:
        # Load session data
        session_data = SessionData(year=year, circuit=gp, current_session=session, drivers=[driver])

        # Get the specific lap
        laps = session_data.get_driver_lap_times(drivers=[driver])

        if laps.empty:
            logger.debug("No lap data found for the requested driver")
            return {}

        # Filter for the specific lap number
        lap = laps[laps['LapNumber'] == lap_number]

        if lap.empty:
            logger.debug("Requested lap was not found")
            return {}

        # Get the lap data
        lap_data = lap.iloc[0]

        # Check if this is a valid lap (not in/out lap)
        # Skip laps that are pit laps or out laps as they often don't have complete telemetry
        if pd.notna(lap_data.get('PitInTime')) or pd.notna(lap_data.get('PitOutTime')):
            logger.debug("Requested lap is a pit lap; telemetry may be incomplete")
            # Continue anyway but user should be aware

        # Try to get telemetry for the lap with error handling
        # Use get_car_data() instead of get_telemetry() to avoid pandas interpolate issues
        telemetry = None
        try:
            # get_car_data() returns car telemetry without interpolation issues
            telemetry = lap_data.get_car_data()
        except DataNotLoadedError as exc:
            logger.warning("Car telemetry retrieval failed", extra={"error_type": type(exc).__name__})
            raise TelemetrySourceUnavailable("The telemetry source could not load car samples.") from exc
        except KeyError:
            # FastF1 has car data for the session, but no trace for this car.
            return {}

        if telemetry is None or telemetry.empty:
            logger.debug("No telemetry data found for the requested lap")
            return {}

        if "Speed" not in telemetry:
            logger.warning("Missing speed channel")
            return {}
        # Assign to a new frame because FastF1 sessions are shared across requests.
        telemetry = telemetry.assign(Distance=sample_distance(telemetry, speed_fallback=True))

        # Convert telemetry to dict format
        # Clean NaN and inf values
        telemetry_clean = telemetry.fillna(0)
        telemetry_clean = telemetry_clean.replace([float('inf'), float('-inf')], 0)

        # Convert Time to seconds for delta calculation
        time_seconds = []
        if 'Time' in telemetry_clean.columns:
            try:
                # Time is a timedelta, convert to seconds
                time_seconds = telemetry_clean['Time'].dt.total_seconds().tolist()
            except Exception as exc:
                logger.warning("Time conversion failed (%s)", type(exc).__name__)
                time_seconds = []

        result = {
            'driver': driver,
            'lap_number': lap_number,
            'distance': telemetry_clean['Distance'].tolist() if 'Distance' in telemetry_clean.columns else [],
            'time': time_seconds,
            'speed': telemetry_clean['Speed'].tolist() if 'Speed' in telemetry_clean.columns else [],
            'throttle': telemetry_clean['Throttle'].tolist() if 'Throttle' in telemetry_clean.columns else [],
            'brake': telemetry_clean['Brake'].tolist() if 'Brake' in telemetry_clean.columns else [],
            'rpm': telemetry_clean['RPM'].tolist() if 'RPM' in telemetry_clean.columns else [],
            'gear': telemetry_clean['nGear'].tolist() if 'nGear' in telemetry_clean.columns else [],
            'drs': telemetry_clean['DRS'].tolist() if 'DRS' in telemetry_clean.columns else [],
        }

        # Verify we actually got data
        if not result['distance'] or not result['speed']:
            logger.debug("Telemetry data is empty after processing")
            return {}

        logger.debug("Telemetry samples retrieved", extra={"sample_count": len(result["distance"])})
        return result

    except (TelemetryNotFound, TelemetrySourceUnavailable):
        raise
    except Exception as exc:
        logger.error("Telemetry request failed (%s)", type(exc).__name__)
        raise
