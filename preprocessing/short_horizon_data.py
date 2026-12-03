"""Farm-wide 10-minute table for direct 10m..1h forecasts (leads 1..6).

Each row is (origin timestamp t, turbine, lead k); target is the change in the
turbine's power from t to t + 10*k minutes, so the model learns a correction
on top of persistence. Features include every turbine's current power and
recent changes (upwind turbines see ramps first along the 5.8 km row), the
farm aggregate, calendar terms, and the archived hourly NWP for the target
hour (``previous_day1`` values, issued before t).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from preprocessing.fetch_nwp_history import hourly_path
from preprocessing.forecasting_data import load_measurements

LEADS = 6
TURBINES = range(1, 17)
# Features from the measured wind/direction sensor. Live SCADA publishes a farm-wide
# reading from a different sensor (about 1 m/s lower near rated wind than the
# turbines' anemometers used in training), so feature set v2 excludes them.
MEASURED_WEATHER_FEATURES = ("own_wind", "own_dwind_1", "farm_wind", "farm_dwind_1", "farm_dwind_3",
                             "farm_dir_sin", "farm_dir_cos")
CAPABILITY_FEATURES = ("farm_cap_24h", "farm_mean_24h", "own_cap_24h")


def select_features(columns, feature_set: str) -> list[str]:
    """v1: original features; v2: no measured-weather sensor features, plus capability."""
    columns = list(columns)
    if feature_set == "v1":
        return [c for c in columns if c not in CAPABILITY_FEATURES]
    if feature_set == "v2":
        return [c for c in columns if c not in MEASURED_WEATHER_FEATURES]
    raise ValueError(f"Unknown feature set {feature_set!r}")


@dataclass
class ShortHorizonTable:
    features: pd.DataFrame
    target_delta: pd.Series
    current_power: pd.Series
    keys: pd.DataFrame  # timestamp, target_timestamp, turbine, forecast_lead


def farm_average_weather(measurements: pd.DataFrame) -> pd.DataFrame:
    """Replace each turbine's wind speed/direction/temperature with the farm average.

    The live SCADA sheet only publishes farm-wide weather (one value copied to all
    16 turbines), so models must be trained on the same farm-level inputs.
    Direction is averaged as a unit vector.
    """
    data = measurements.copy()
    if "wind_direction_sin" not in data:
        angle = np.deg2rad(data["wind_direction_deg"].astype(float))
        data["wind_direction_sin"], data["wind_direction_cos"] = np.sin(angle), np.cos(angle)
    grouped = data.groupby("timestamp")
    for column in ("wind_speed_m_s", "temperature_c", "wind_direction_sin", "wind_direction_cos"):
        data[column] = grouped[column].transform("mean")
    norm = np.hypot(data["wind_direction_sin"], data["wind_direction_cos"]).replace(0, np.nan)
    data["wind_direction_sin"] /= norm
    data["wind_direction_cos"] /= norm
    data["wind_direction_deg"] = np.rad2deg(np.arctan2(data["wind_direction_sin"], data["wind_direction_cos"])) % 360
    return data


def _wide(measurements: pd.DataFrame) -> pd.DataFrame:
    """Regular 10-minute grid with one column per turbine and measure."""
    data = measurements.set_index(["timestamp", "turbine"])[
        ["active_power_kw", "wind_speed_m_s", "wind_direction_sin", "wind_direction_cos"]]
    wide = data.unstack("turbine")
    grid = pd.date_range(wide.index.min(), wide.index.max(), freq="10min")
    return wide.reindex(grid)


def _farm_features(wide: pd.DataFrame) -> pd.DataFrame:
    power = wide["active_power_kw"]
    wind = wide["wind_speed_m_s"]
    out = pd.DataFrame(index=wide.index)
    for turbine in TURBINES:
        p = power.get(turbine)
        if p is None:
            p = pd.Series(np.nan, index=wide.index)
        out[f"p{turbine}"] = p
        out[f"dp{turbine}_1"] = p - p.shift(1)
        out[f"dp{turbine}_3"] = p - p.shift(3)
    farm_power = power.mean(axis=1)
    farm_wind = wind.mean(axis=1)
    out["farm_power"] = farm_power
    out["farm_count"] = power.count(axis=1)
    for lag in (1, 2, 3, 6, 12):
        out[f"farm_dp_{lag}"] = farm_power - farm_power.shift(lag)
    out["farm_power_mean_6"] = farm_power.rolling(6, min_periods=3).mean()
    out["farm_power_mean_36"] = farm_power.rolling(36, min_periods=12).mean()
    out["farm_power_std_6"] = farm_power.rolling(6, min_periods=3).std()
    # Current operating capability from power alone (sensor-independent): low during
    # curtailment/outage episodes, near 3,100 kW when the farm runs unconstrained.
    out["farm_cap_24h"] = farm_power.rolling(144, min_periods=72).max()
    out["farm_mean_24h"] = farm_power.rolling(144, min_periods=72).mean()
    out["farm_wind"] = farm_wind
    out["farm_dwind_1"] = farm_wind - farm_wind.shift(1)
    out["farm_dwind_3"] = farm_wind - farm_wind.shift(3)
    out["farm_dir_sin"] = wide["wind_direction_sin"].mean(axis=1)
    out["farm_dir_cos"] = wide["wind_direction_cos"].mean(axis=1)
    hour = out.index.hour + out.index.minute / 60
    out["hour_sin"] = np.sin(2 * np.pi * hour / 24)
    out["hour_cos"] = np.cos(2 * np.pi * hour / 24)
    doy = out.index.dayofyear - 1
    out["doy_sin"] = np.sin(2 * np.pi * doy / 365.25)
    out["doy_cos"] = np.cos(2 * np.pi * doy / 365.25)
    return out


def _nwp_hourly(sources=("gfs", "ecmwf")) -> pd.DataFrame:
    frames = []
    for source in sources:
        hourly = pd.read_csv(hourly_path(source), parse_dates=["time"])
        hourly = hourly.loc[hourly["lead"].eq(1), ["time", "wind_speed_m_s"]]
        frames.append(hourly.set_index("time")["wind_speed_m_s"].rename(f"{source}_wind_h"))
    nwp = pd.concat(frames, axis=1).sort_index()
    nwp["nwp_wind_h_next"] = nwp.iloc[:, 0].shift(-1)
    nwp["nwp_wind_h_trend"] = nwp["nwp_wind_h_next"] - nwp.iloc[:, 0]
    return nwp


def make_short_horizon_table(
    measurements: pd.DataFrame | None = None,
    start: str | pd.Timestamp = "2024-02-20",
    end: str | pd.Timestamp | None = None,
    origin_stride: int = 1,
    leads: int = LEADS,
    farm_weather: bool = False,
) -> ShortHorizonTable:
    """``farm_weather=True`` trains on farm-average weather, matching live SCADA."""
    data = load_measurements() if measurements is None else measurements
    data = data.loc[data["timestamp"] >= pd.Timestamp(start) - pd.Timedelta(hours=12)]
    if end is not None:
        data = data.loc[data["timestamp"] < pd.Timestamp(end) + pd.Timedelta(hours=2)]
    if farm_weather:
        data = farm_average_weather(data)
    wide = _wide(data)
    origins = wide.index[wide.index >= pd.Timestamp(start)]
    if end is not None:
        origins = origins[origins < pd.Timestamp(end)]
    if origin_stride > 1:
        origins = origins[::origin_stride]
    return build_rows(wide, _nwp_hourly(), origins, leads, with_target=True)


def nwp_hourly_from_frames(frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Live counterpart of ``_nwp_hourly``: frames are fetch_hourly outputs per source."""
    columns = []
    for source, hourly in frames.items():
        hourly = hourly.loc[hourly["lead"].eq(1), ["time", "wind_speed_m_s"]]
        columns.append(hourly.set_index("time")["wind_speed_m_s"].rename(f"{source}_wind_h"))
    nwp = pd.concat(columns, axis=1).sort_index()
    nwp["nwp_wind_h_next"] = nwp.iloc[:, 0].shift(-1)
    nwp["nwp_wind_h_trend"] = nwp["nwp_wind_h_next"] - nwp.iloc[:, 0]
    return nwp


def wide_from_window(window: pd.DataFrame) -> pd.DataFrame:
    """Live SCADA rows (timestamp, turbine, power, wind, direction deg) -> wide grid."""
    data = window.copy()
    data["timestamp"] = pd.to_datetime(data["timestamp"])
    angle = np.deg2rad(data["wind_direction_deg"].astype(float))
    data["wind_direction_sin"] = np.sin(angle)
    data["wind_direction_cos"] = np.cos(angle)
    return _wide(data)


def build_rows(
    wide: pd.DataFrame,
    nwp: pd.DataFrame,
    origins: pd.DatetimeIndex,
    leads: int = LEADS,
    with_target: bool = True,
) -> ShortHorizonTable:
    """Rows for the given origins; ``with_target=False`` keeps rows without labels (live)."""
    farm = _farm_features(wide)
    farm = farm.join(nwp.reindex(farm.index.floor("h")).set_index(farm.index))
    farm = farm.loc[farm.index.isin(origins)]

    power = wide["active_power_kw"]
    blocks = []
    for turbine in TURBINES:
        if turbine not in power:
            continue
        own = power[turbine]
        own_wind = wide["wind_speed_m_s"][turbine]
        base = pd.DataFrame(index=farm.index)
        base["own_power"] = own.reindex(farm.index)
        base["own_dp_1"] = (own - own.shift(1)).reindex(farm.index)
        base["own_dp_3"] = (own - own.shift(3)).reindex(farm.index)
        base["own_mean_6"] = own.rolling(6, min_periods=3).mean().reindex(farm.index)
        base["own_std_6"] = own.rolling(6, min_periods=3).std().reindex(farm.index)
        base["own_wind"] = own_wind.reindex(farm.index)
        base["own_dwind_1"] = (own_wind - own_wind.shift(1)).reindex(farm.index)
        base["own_minus_farm"] = base["own_power"] - farm["farm_power"]
        base["own_cap_24h"] = own.rolling(144, min_periods=72).max().reindex(farm.index)
        for lead in range(1, leads + 1):
            target = own.shift(-lead).reindex(farm.index)
            block = base.copy()
            block["forecast_lead"] = lead
            block["turbine"] = turbine
            block["target_delta"] = target - block["own_power"]
            if with_target:
                block = block.loc[block["target_delta"].notna()]
            blocks.append(block)
    table = pd.concat(blocks)
    table.index.name = "timestamp"
    table = table.reset_index()
    table = table.merge(farm, left_on="timestamp", right_index=True, how="left")
    keys = table[["timestamp", "turbine", "forecast_lead"]].copy()
    keys["target_timestamp"] = keys["timestamp"] + pd.to_timedelta(keys["forecast_lead"] * 10, unit="min")
    feature_columns = [c for c in table.columns if c not in {"timestamp", "target_delta"}]
    return ShortHorizonTable(
        features=table[feature_columns].astype(np.float32),
        target_delta=table["target_delta"].astype(np.float32),
        current_power=table["own_power"].astype(np.float32),
        keys=keys,
    )
