"""Shared telemetry channel extraction for merged GPS and car-only samples."""

import numpy as np
import pandas as pd


def cumulative_distance(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Measure cumulative distance along GPS coordinates given in meters."""
    steps = np.sqrt(np.diff(x) ** 2 + np.diff(y) ** 2)
    return np.insert(np.cumsum(steps), 0, 0)


def gps_mask(samples: pd.DataFrame) -> pd.Series:
    """Select samples with both GPS coordinates."""
    if not {"X", "Y"} <= set(samples.columns):
        return pd.Series(False, index=samples.index)
    return samples["X"].notna() & samples["Y"].notna()


def sample_distance(samples: pd.DataFrame, *, speed_fallback: bool = False) -> pd.Series:
    """Use FastF1 distance, then GPS, then optionally integrate speed over time."""
    if "Distance" in samples and samples["Distance"].notna().any():
        return samples["Distance"]
    mask = gps_mask(samples)
    if mask.any():
        # FastF1 position channels are in tenths of a metre.
        x_m = samples.loc[mask, "X"].to_numpy() / 10
        y_m = samples.loc[mask, "Y"].to_numpy() / 10
        distance = pd.Series(np.nan, index=samples.index)
        distance.loc[mask] = cumulative_distance(x_m, y_m)
        return distance
    if speed_fallback and {"Speed", "Time"} <= set(samples.columns):
        seconds = samples["Time"]
        if pd.api.types.is_timedelta64_dtype(seconds):
            seconds = seconds.dt.total_seconds()
        return ((samples["Speed"] / 3.6) * seconds.diff().fillna(0)).cumsum()
    raise ValueError("No distance, GPS, or speed and time available")
