import logging
import pandas as pd
from typing import List, Optional

from backend.services.telemetry.session_cache import get_loaded_session

logger = logging.getLogger(__name__)


class SessionData:
    def __init__(self, year, circuit, current_session, drivers: Optional[List[str]] = None):
        self.year: int = year
        self.circuit: str = circuit
        self.current_session: str = current_session
        self.drivers: List[str] = drivers or []
        self.telemetry = True
        self.laps = True
        self.weather = True
        self.session_data = self._load_session()

    def _load_session(self):
        # Delegates to the process-wide session cache: the same FastF1 session is
        # parsed once and reused across the 4-6 SessionData objects a single
        # dashboard interaction builds (see session_cache.py). Read-only after
        # load, so sharing one object across requests is safe.
        return get_loaded_session(self.year, self.circuit, self.current_session)

    def get_driver_lap_times(self, drivers: Optional[List[str]] = None):
        """
        Gets lap times for multiple drivers

        Args:
            drivers: List of driver codes/numbers. Uses constructor drivers if not specified.

        Returns:
            pandas.DataFrame: Combined lap data for all drivers
        """
        target_drivers = drivers if drivers is not None else self.drivers

        if not target_drivers:
            raise ValueError("Drivers list cannot be empty")

        driver_laps = self.session_data.laps.pick_drivers(target_drivers)

        if driver_laps.empty:
            logger.info("No laps found for %d requested drivers", len(target_drivers))
            return pd.DataFrame()

        return driver_laps
