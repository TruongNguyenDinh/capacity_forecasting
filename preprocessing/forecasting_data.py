"""Shared data preparation for horizon-specific forecasting experiments."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_PATH = ROOT / "dataset" / "final" / "wind_turbine_10min.csv.gz"
DEFAULT_DAILY_DATA_PATH = ROOT / "dataset" / "final" / "wind_turbine_daily.csv.gz"
BASE_FEATURES = [
    "active_power_kw",
    "temperature_c",
    "wind_speed_m_s",
    "wind_direction_sin",
    "wind_direction_cos",
    "hour_sin",
    "hour_cos",
    "weekday_sin",
    "weekday_cos",
    "dayofyear_sin",
    "dayofyear_cos",
]


@dataclass(frozen=True)
class HorizonSpec:
    key: str
    cadence: str
    prediction_length: int
    target_mode: str = "sequence"


HORIZONS = {
    "10m": HorizonSpec("10m", "10min", 1),
    "15m": HorizonSpec("15m", "10min", 1, "interpolated"),
    "1h": HorizonSpec("1h", "10min", 6),
    "1d": HorizonSpec("1d", "1D", 1),
    "1w": HorizonSpec("1w", "1D", 7),
    "15d": HorizonSpec("15d", "1D", 15),
}


def get_horizon(horizon: str) -> HorizonSpec:
    try:
        return HORIZONS[horizon]
    except KeyError as exc:
        raise ValueError(f"Unsupported horizon {horizon!r}; choose from {', '.join(HORIZONS)}") from exc


def chronological_cutoff(timestamps: pd.Series, training_fraction: float = 0.8) -> pd.Timestamp:
    """Return the timestamp boundary for an ordered train/validation split."""
    if not 0 < training_fraction < 1:
        raise ValueError("training_fraction must be strictly between 0 and 1")
    unique = pd.Series(pd.to_datetime(timestamps, errors="coerce").dropna().unique()).sort_values()
    if len(unique) < 2:
        raise ValueError("At least two distinct timestamps are required for a chronological split")
    boundary = min(max(int(len(unique) * training_fraction), 1), len(unique) - 1)
    return pd.Timestamp(unique.iloc[boundary])


def load_measurements(
    path: str | Path = DEFAULT_DATA_PATH, *, nonnegative_keep_high_power: bool = False
) -> pd.DataFrame:
    """Load canonical rows and mask flagged readings without altering the source file."""
    data = pd.read_csv(path, compression="infer", parse_dates=["timestamp"])
    required = {
        "timestamp", "turbine", "temperature_c", "wind_speed_m_s",
        "wind_direction_deg", "active_power_kw",
    }
    missing = required.difference(data.columns)
    if missing:
        raise ValueError(f"Canonical dataset is missing columns: {sorted(missing)}")
    if data.duplicated(["timestamp", "turbine"]).any():
        raise ValueError("Canonical dataset contains duplicate timestamp/turbine keys")

    if nonnegative_keep_high_power:
        bad_power = pd.Series(False, index=data.index)
    elif "flag_power_out_of_range" in data.columns:
        bad_power = data["flag_power_out_of_range"].astype(bool)
    else:
        bad_power = pd.Series(False, index=data.index)
    data = data[
        [
            "timestamp", "turbine", "temperature_c", "wind_speed_m_s",
            "wind_direction_deg", "active_power_kw",
        ]
    ].copy()
    data["timestamp"] = pd.to_datetime(data["timestamp"], errors="coerce")
    data = data.dropna(subset=["timestamp", "turbine"])
    data["turbine"] = data["turbine"].astype("int16")

    # Preserve the source; this explicit experiment policy floors negatives and
    # bypasses the historical 3,100 kW flag/cutoff for power only.
    if nonnegative_keep_high_power:
        data.loc[data["active_power_kw"].lt(0), "active_power_kw"] = 0
    else:
        data.loc[bad_power.loc[data.index].to_numpy(), "active_power_kw"] = np.nan
        data.loc[data["active_power_kw"].lt(0) | data["active_power_kw"].gt(3100), "active_power_kw"] = np.nan
    data.loc[data["temperature_c"].lt(0) | data["temperature_c"].gt(60), "temperature_c"] = np.nan
    data.loc[data["wind_speed_m_s"].lt(0), "wind_speed_m_s"] = np.nan
    data.loc[~data["wind_direction_deg"].between(0, 360, inclusive="left"), "wind_direction_deg"] = np.nan

    radians = np.deg2rad(data["wind_direction_deg"])
    data["wind_direction_sin"] = np.sin(radians)
    data["wind_direction_cos"] = np.cos(radians)
    data = add_calendar_features(data)
    return data.sort_values(["turbine", "timestamp"], kind="stable").reset_index(drop=True)


def add_calendar_features(data: pd.DataFrame) -> pd.DataFrame:
    result = data.copy()
    timestamp = pd.to_datetime(result["timestamp"])
    hour = timestamp.dt.hour + timestamp.dt.minute / 60
    weekday = timestamp.dt.dayofweek
    dayofyear = timestamp.dt.dayofyear - 1
    result["hour_sin"] = np.sin(2 * np.pi * hour / 24)
    result["hour_cos"] = np.cos(2 * np.pi * hour / 24)
    result["weekday_sin"] = np.sin(2 * np.pi * weekday / 7)
    result["weekday_cos"] = np.cos(2 * np.pi * weekday / 7)
    result["dayofyear_sin"] = np.sin(2 * np.pi * dayofyear / 365.25)
    result["dayofyear_cos"] = np.cos(2 * np.pi * dayofyear / 365.25)
    return result


def make_regular_panel(
    data: pd.DataFrame,
    horizon: str,
    *,
    daily_min_coverage: float = 0.8,
) -> pd.DataFrame:
    """Create an aligned per-turbine panel; long horizons use daily mean power."""
    spec = get_horizon(horizon)
    cadence = spec.cadence
    output: list[pd.DataFrame] = []
    raw_measure_columns = [
        "active_power_kw", "temperature_c", "wind_speed_m_s",
        "wind_direction_sin", "wind_direction_cos",
    ]

    for turbine, group in data.groupby("turbine", sort=True):
        indexed = group.set_index("timestamp").sort_index()
        regular = indexed[raw_measure_columns].resample(cadence).mean()
        if cadence == "1D":
            expected = 144
            counts = indexed["active_power_kw"].resample("1D").count()
            regular.loc[counts < expected * daily_min_coverage, "active_power_kw"] = np.nan
            for column in raw_measure_columns[1:]:
                valid_counts = indexed[column].resample("1D").count()
                regular.loc[valid_counts < expected * daily_min_coverage, column] = np.nan
        regular = regular.reset_index()
        regular["turbine"] = int(turbine)
        regular = add_calendar_features(regular)
        output.append(regular)

    if not output:
        raise ValueError("No turbine measurements found")
    return pd.concat(output, ignore_index=True).sort_values(
        ["turbine", "timestamp"], kind="stable"
    ).reset_index(drop=True)


def add_forecast_targets(panel: pd.DataFrame, horizon: str) -> pd.DataFrame:
    """Attach aligned future labels; 15-minute labels are linear midpoint estimates."""
    spec = get_horizon(horizon)
    result = panel.sort_values(["turbine", "timestamp"], kind="stable").copy()
    grouped = result.groupby("turbine", sort=False)["active_power_kw"]
    for lead in range(1, spec.prediction_length + 1):
        if spec.target_mode == "interpolated":
            future_10m = grouped.shift(-1)
            future_20m = grouped.shift(-2)
            result[f"target_{lead}"] = (future_10m + future_20m) / 2
        else:
            result[f"target_{lead}"] = grouped.shift(-lead)
    return result


def target_timestamps(frame: pd.DataFrame, horizon: str, lead: int) -> pd.Series:
    spec = get_horizon(horizon)
    if spec.target_mode == "interpolated":
        return frame["timestamp"] + pd.Timedelta(minutes=15)
    offset = pd.Timedelta(spec.cadence) * lead
    return frame["timestamp"] + offset
