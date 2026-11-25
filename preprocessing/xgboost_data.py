"""Lag-feature tables for horizon-specific XGBoost regressors."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from preprocessing.forecasting_data import (
    BASE_FEATURES,
    DEFAULT_DATA_PATH,
    DEFAULT_DAILY_DATA_PATH,
    add_calendar_features,
    add_forecast_targets,
    get_horizon,
    load_measurements,
    make_regular_panel,
)


@dataclass
class XGBoostTable:
    features: pd.DataFrame
    target: pd.Series
    keys: pd.DataFrame


def make_xgboost_table(
    horizon: str,
    data: pd.DataFrame | None = None,
    data_path=DEFAULT_DATA_PATH,
    include_future_observed_weather: bool = False,
    hourly_origins_only: bool = True,
) -> XGBoostTable:
    """Build one supervised row per turbine, forecast origin and future lead.

    For 1w/15d, ``forecast_lead`` identifies each daily point in the requested
    trajectory. Train/validation splitting must remain chronological by keys.
    """
    spec = get_horizon(horizon)
    if include_future_observed_weather and horizon != "1d":
        raise ValueError("Future observed-weather features are supported only for horizon 1d")
    if include_future_observed_weather:
        panel = _load_complete_daily_panel(data_path)
    else:
        measurements = load_measurements(data_path) if data is None else data.copy()
        panel = make_regular_panel(measurements, horizon)
    panel = add_forecast_targets(panel, horizon)

    lag_steps = [1, 2, 3, 6, 12, 24, 72, 144] if spec.cadence == "10min" else [1, 2, 3, 7, 14, 30]
    lag_sources = ["active_power_kw", "wind_speed_m_s", "temperature_c"]
    for source in lag_sources:
        grouped = panel.groupby("turbine", sort=False)[source]
        for lag in lag_steps:
            panel[f"{source}_lag_{lag}"] = grouped.shift(lag)

    rolling_windows = [3, 6, 12, 24, 72, 144] if spec.cadence == "10min" else [3, 7, 14, 30]
    for window in rolling_windows:
        panel[f"power_rolling_mean_{window}"] = panel.groupby("turbine", sort=False)[
            "active_power_kw"
        ].transform(lambda values: values.rolling(window, min_periods=max(1, window // 2)).mean())

    future_weather_features: list[str] = []
    if include_future_observed_weather:
        for column in (
            "temperature_c", "wind_speed_m_s", "wind_direction_sin", "wind_direction_cos"
        ):
            name = f"future_{column}"
            panel[name] = panel.groupby("turbine", sort=False)[column].shift(-1)
            future_weather_features.append(name)

    # The 1h model predicts six 10-minute-spaced leads but uses hourly origins
    # to keep the training table bounded. Lags were computed at 10-minute cadence.
    if horizon == "1h" and hourly_origins_only:
        panel = panel.loc[pd.to_datetime(panel["timestamp"]).dt.minute.eq(0)].copy()

    output_frames: list[pd.DataFrame] = []
    for lead in range(1, spec.prediction_length + 1):
        block = panel[["timestamp", "turbine", *BASE_FEATURES, *future_weather_features, f"target_{lead}"]].copy()
        block = block.rename(columns={f"target_{lead}": "target"})
        block["forecast_lead"] = lead
        if horizon == "15m":
            block["forecast_lead_minutes"] = 15
            block["target_timestamp"] = block["timestamp"] + pd.Timedelta(minutes=15)
        else:
            block["forecast_lead_minutes"] = lead * pd.Timedelta(spec.cadence).total_seconds() / 60
            block["target_timestamp"] = block["timestamp"] + pd.Timedelta(spec.cadence) * lead
        output_frames.append(block)

    supervised = pd.concat(output_frames, ignore_index=True)
    # One-hot turbine identity avoids imposing an artificial numeric order.
    turbine_codes = pd.get_dummies(supervised["turbine"].astype(str), prefix="turbine", dtype=np.float32)
    for turbine in range(1, 17):
        column = f"turbine_{turbine}"
        if column not in turbine_codes:
            turbine_codes[column] = 0.0
    future_calendar = _future_calendar(supervised["target_timestamp"])
    features = pd.concat(
        [
            supervised[[*BASE_FEATURES, *future_weather_features]].reset_index(drop=True),
            supervised[["forecast_lead_minutes"]].reset_index(drop=True),
            turbine_codes.reindex(columns=[f"turbine_{i}" for i in range(1, 17)]).reset_index(drop=True),
            _select_lags(panel, spec.prediction_length),
            future_calendar.reset_index(drop=True),
        ],
        axis=1,
    )
    labels = supervised["target"].reset_index(drop=True)
    valid = labels.notna()
    if include_future_observed_weather:
        valid &= supervised[future_weather_features].notna().all(axis=1)
    keys = supervised[["timestamp", "target_timestamp", "turbine", "forecast_lead"]].loc[valid]
    return XGBoostTable(
        features=features.loc[valid].replace([np.inf, -np.inf], np.nan).astype(np.float32).reset_index(drop=True),
        target=labels.loc[valid].astype(np.float32).reset_index(drop=True),
        keys=keys.reset_index(drop=True),
    )


def _load_complete_daily_panel(path: str | Path) -> pd.DataFrame:
    """Load complete daily aggregates and reinsert dates missing from the source."""
    path = Path(path)
    if path.resolve() == DEFAULT_DATA_PATH.resolve():
        path = DEFAULT_DAILY_DATA_PATH
    frame = pd.read_csv(path, compression="infer", parse_dates=["timestamp"])
    required = {
        "timestamp", "turbine", "active_power_kw", "temperature_c",
        "wind_speed_m_s", "wind_direction_deg", "sample_count",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"Daily dataset is missing columns: {sorted(missing)}")
    frame = frame.loc[frame["sample_count"].eq(144)].copy()
    if frame.duplicated(["timestamp", "turbine"]).any():
        raise ValueError("Daily dataset contains duplicate timestamp/turbine keys")
    angle = np.deg2rad(pd.to_numeric(frame["wind_direction_deg"], errors="coerce"))
    frame["wind_direction_sin"] = np.sin(angle)
    frame["wind_direction_cos"] = np.cos(angle)
    frame["turbine"] = pd.to_numeric(frame["turbine"], errors="raise").astype("int16")
    frames: list[pd.DataFrame] = []
    for turbine, group in frame.groupby("turbine", sort=True):
        indexed = group.set_index("timestamp").sort_index()
        index = pd.date_range(indexed.index.min(), indexed.index.max(), freq="1D")
        regular = indexed.reindex(index)
        regular.index.name = "timestamp"
        regular["turbine"] = int(turbine)
        frames.append(regular.reset_index())
    return add_calendar_features(pd.concat(frames, ignore_index=True)).sort_values(
        ["turbine", "timestamp"], kind="stable"
    ).reset_index(drop=True)


def _select_lags(panel: pd.DataFrame, output_length: int) -> pd.DataFrame:
    lag_columns = [
        column for column in panel.columns
        if "_lag_" in column or column.startswith("power_rolling_mean_")
    ]
    repeated = pd.concat([panel[lag_columns]] * output_length, ignore_index=True)
    return repeated.reset_index(drop=True)


def _future_calendar(target_timestamp: pd.Series) -> pd.DataFrame:
    ts = pd.to_datetime(target_timestamp)
    hour = ts.dt.hour + ts.dt.minute / 60
    weekday = ts.dt.dayofweek
    dayofyear = ts.dt.dayofyear - 1
    return pd.DataFrame(
        {
            "future_hour_sin": np.sin(2 * np.pi * hour / 24),
            "future_hour_cos": np.cos(2 * np.pi * hour / 24),
            "future_weekday_sin": np.sin(2 * np.pi * weekday / 7),
            "future_weekday_cos": np.cos(2 * np.pi * weekday / 7),
            "future_dayofyear_sin": np.sin(2 * np.pi * dayofyear / 365.25),
            "future_dayofyear_cos": np.cos(2 * np.pi * dayofyear / 365.25),
        }
    )
