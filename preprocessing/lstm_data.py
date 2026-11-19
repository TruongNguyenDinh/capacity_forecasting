"""Leakage-aware sliding windows for the LSTM forecaster."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd
import torch
from sklearn.preprocessing import StandardScaler
from torch.utils.data import Dataset

from preprocessing.forecasting_data import (
    BASE_FEATURES,
    DEFAULT_DATA_PATH,
    DEFAULT_DAILY_DATA_PATH,
    add_calendar_features,
    add_forecast_targets,
    get_horizon,
    load_measurements,
    make_regular_panel,
    chronological_cutoff,
)


class LSTMWindowDataset(Dataset):
    """Memory-conscious sliding windows; each item is ``(encoder, future_y)``."""

    def __init__(
        self,
        series: Sequence[tuple[np.ndarray, np.ndarray]],
        windows: np.ndarray,
        encoder_length: int,
        timestamps: Sequence[np.ndarray],
        turbine_ids: Sequence[int],
        future_weather: Sequence[np.ndarray] | None = None,
    ):
        self.series = series
        self.windows = np.asarray(windows, dtype=np.int32).reshape(-1, 2)
        self.encoder_length = encoder_length
        self.timestamps = timestamps
        self.turbine_ids = np.asarray(turbine_ids, dtype=np.int16)
        self.future_weather = future_weather

    def __len__(self) -> int:
        return len(self.windows)

    def __getitem__(self, index: int) -> tuple[torch.Tensor, torch.Tensor]:
        series_idx, end_idx = self.windows[index]
        series_idx = int(series_idx)
        end_idx = int(end_idx)
        features, targets = self.series[series_idx]
        encoder = torch.from_numpy(features[end_idx - self.encoder_length + 1 : end_idx + 1])
        if self.future_weather is not None:
            weather = torch.from_numpy(self.future_weather[series_idx][end_idx + 1])
            weather = weather.unsqueeze(0).expand(self.encoder_length, -1)
            encoder = torch.cat((encoder, weather), dim=1)
        future = torch.from_numpy(targets[end_idx])
        if future.numel() == 1:
            future = future.squeeze(0)
        return encoder, future


@dataclass
class LSTMPreparedData:
    train: LSTMWindowDataset
    validation: LSTMWindowDataset
    feature_scaler: StandardScaler
    target_scaler: StandardScaler
    feature_names: list[str]
    horizon: str
    encoder_length: int
    training_cutoff: pd.Timestamp
    future_observed_weather: bool
    complete_daily_data: bool
    data_path: Path


def prepare_lstm_data(
    horizon: str,
    training_cutoff: str | pd.Timestamp | None = None,
    *,
    training_fraction: float = 0.8,
    encoder_length: int | None = None,
    feature_scaler: StandardScaler | None = None,
    target_scaler: StandardScaler | None = None,
    data_path: str | Path = DEFAULT_DATA_PATH,
    future_observed_weather: bool = False,
    complete_daily_data: bool = False,
    nonnegative_keep_high_power: bool = False,
) -> LSTMPreparedData:
    """Build chronological LSTM windows and fit scalers on training data only.

    If no cutoff is supplied, the latest ``1 - training_fraction`` portion of
    unique timestamps is reserved for validation. Scalers use training rows only.
    """
    spec = get_horizon(horizon)
    if future_observed_weather and horizon != "1d":
        raise ValueError("Future observed-weather inputs are supported only for horizon 1d")
    complete_daily_data = complete_daily_data or future_observed_weather
    if complete_daily_data and horizon != "1d":
        raise ValueError("Complete daily data is supported only for horizon 1d")
    if nonnegative_keep_high_power and (horizon != "10m" or complete_daily_data):
        raise ValueError("nonnegative_keep_high_power is supported only for the 10m raw dataset")
    resolved_data_path = Path(data_path)
    if complete_daily_data and resolved_data_path.resolve() == DEFAULT_DATA_PATH.resolve():
        resolved_data_path = DEFAULT_DAILY_DATA_PATH
    if complete_daily_data:
        panel = _load_complete_daily_panel(resolved_data_path)
        measurements = None
    else:
        measurements = load_measurements(
            resolved_data_path, nonnegative_keep_high_power=nonnegative_keep_high_power
        )
    cutoff = (
        pd.Timestamp(training_cutoff)
        if training_cutoff is not None
        else chronological_cutoff(
            panel["timestamp"] if future_observed_weather else measurements["timestamp"],
            training_fraction,
        )
    )
    if encoder_length is None:
        encoder_length = 144 if spec.cadence == "10min" else (7 if complete_daily_data else 30)
    if encoder_length < 1:
        raise ValueError("encoder_length must be positive")

    if not complete_daily_data:
        panel = make_regular_panel(measurements, horizon)
    panel = add_forecast_targets(panel, horizon)
    panel[BASE_FEATURES] = panel.groupby("turbine", sort=False)[BASE_FEATURES].ffill(limit=2)
    target_columns = [f"target_{i}" for i in range(1, spec.prediction_length + 1)]
    label_end = panel["timestamp"] + _target_span(horizon, spec.cadence, spec.prediction_length)
    panel["_label_end"] = label_end
    future_columns = ["temperature_c", "wind_speed_m_s", "wind_direction_sin", "wind_direction_cos"]
    scaler_columns = list(BASE_FEATURES)
    if future_observed_weather:
        future_feature_columns = [f"future_{name}" for name in future_columns]
        for source, destination in zip(future_columns, future_feature_columns):
            panel[destination] = panel[source]
        scaler_columns.extend(future_feature_columns)

    train_rows = panel["timestamp"].lt(cutoff)
    x_fit = panel.loc[train_rows, scaler_columns].dropna()
    y_fit_mask = train_rows & panel["_label_end"].le(cutoff) & panel[target_columns].notna().all(axis=1)
    y_fit = panel.loc[y_fit_mask, target_columns].to_numpy(dtype=np.float64).reshape(-1, 1)
    if x_fit.empty or y_fit.size == 0:
        raise ValueError("The training_cutoff leaves no complete LSTM training rows")

    if (feature_scaler is None) != (target_scaler is None):
        raise ValueError("feature_scaler and target_scaler must be supplied together")
    if feature_scaler is None:
        feature_scaler = StandardScaler().fit(x_fit)
        target_scaler = StandardScaler().fit(y_fit)
    series: list[tuple[np.ndarray, np.ndarray]] = []
    series_future_weather: list[np.ndarray] | None = [] if future_observed_weather else None
    series_timestamps: list[np.ndarray] = []
    turbine_ids: list[int] = []
    train_windows: list[np.ndarray] = []
    validation_windows: list[np.ndarray] = []

    for _, group in panel.groupby("turbine", sort=True):
        group = group.reset_index(drop=True)
        raw_x = group[BASE_FEATURES].to_numpy(dtype=np.float64)
        raw_future_weather = group[future_columns].to_numpy(dtype=np.float64) if complete_daily_data else None
        raw_y = group[target_columns].to_numpy(dtype=np.float64)
        valid_x = np.isfinite(raw_x).all(axis=1)
        valid_y = np.isfinite(raw_y).all(axis=1)
        # Keep the fitted DataFrame column names to avoid sklearn feature-name warnings.
        scale_frame = group[scaler_columns]
        scaled_all = feature_scaler.transform(scale_frame).astype(np.float32)
        scaled_x = scaled_all[:, : len(BASE_FEATURES)]
        if series_future_weather is not None:
            scaled_future_weather = scaled_all[:, len(BASE_FEATURES):]
            series_future_weather.append(scaled_future_weather)
        # StandardScaler preserves NaNs; those rows are excluded from windows below.
        scaled_y = target_scaler.transform(raw_y.reshape(-1, 1)).reshape(raw_y.shape).astype(np.float32)
        series_idx = len(series)
        series.append((scaled_x, scaled_y))
        series_timestamps.append(group["timestamp"].to_numpy(dtype="datetime64[ns]"))
        turbine_ids.append(int(group["turbine"].iloc[0]))

        candidate_ends = np.arange(encoder_length - 1, len(group), dtype=np.int32)
        invalid_prefix = np.r_[0, np.cumsum(~valid_x)]
        starts = candidate_ends + 1 - encoder_length
        complete_x = invalid_prefix[candidate_ends + 1] - invalid_prefix[starts] == 0
        timestamp_ns = group["timestamp"].to_numpy(dtype="datetime64[ns]").astype("int64")
        expected_step = pd.Timedelta(spec.cadence).value
        discontinuities = np.r_[False, np.diff(timestamp_ns) != expected_step]
        gap_prefix = np.r_[0, np.cumsum(discontinuities)]
        complete_x &= (gap_prefix[candidate_ends + 1] - gap_prefix[starts + 1]) == 0
        if complete_daily_data:
            weather_valid = np.isfinite(raw_future_weather).all(axis=1)
            target_indices = np.minimum(candidate_ends + 1, len(group) - 1)
            complete_x &= (candidate_ends + 1 < len(group)) & weather_valid[target_indices]
            complete_x &= timestamp_ns[target_indices] - timestamp_ns[candidate_ends] == expected_step
        valid_ends = candidate_ends[complete_x & valid_y[candidate_ends]]
        if valid_ends.size:
            train_mask = group["_label_end"].to_numpy()[valid_ends] <= np.datetime64(cutoff)
            validation_mask = (
                group["_label_end"].to_numpy()[valid_ends] > np.datetime64(cutoff)
                if complete_daily_data
                else group["timestamp"].to_numpy()[valid_ends] >= np.datetime64(cutoff)
            )
            if train_mask.any():
                train_windows.append(
                    np.column_stack((np.full(train_mask.sum(), series_idx), valid_ends[train_mask]))
                )
            if validation_mask.any():
                validation_windows.append(
                    np.column_stack((np.full(validation_mask.sum(), series_idx), valid_ends[validation_mask]))
                )

    train_index = np.concatenate(train_windows) if train_windows else np.empty((0, 2), dtype=np.int32)
    validation_index = (
        np.concatenate(validation_windows) if validation_windows else np.empty((0, 2), dtype=np.int32)
    )
    train_data = LSTMWindowDataset(
        series, train_index, encoder_length, series_timestamps, turbine_ids, series_future_weather
    )
    validation_data = LSTMWindowDataset(
        series, validation_index, encoder_length, series_timestamps, turbine_ids, series_future_weather
    )
    if not len(train_data):
        raise ValueError("No valid training windows; reduce encoder_length or move training_cutoff later")
    return LSTMPreparedData(
        train=train_data,
        validation=validation_data,
        feature_scaler=feature_scaler,
        target_scaler=target_scaler,
        feature_names=list(BASE_FEATURES) + (future_feature_columns if future_observed_weather else []),
        horizon=horizon,
        encoder_length=encoder_length,
        training_cutoff=cutoff,
        future_observed_weather=future_observed_weather,
        complete_daily_data=complete_daily_data,
        data_path=resolved_data_path.resolve(),
    )


def _load_complete_daily_panel(path: Path) -> pd.DataFrame:
    """Use only daily rows backed by all 144 source measurements."""
    frame = pd.read_csv(path, compression="infer", parse_dates=["timestamp"])
    required = {
        "timestamp", "turbine", "active_power_kw", "temperature_c",
        "wind_speed_m_s", "wind_direction_deg", "sample_count",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"Daily dataset is missing columns: {sorted(missing)}")
    frame = frame.loc[frame["sample_count"].eq(144)].copy()
    radians = np.deg2rad(pd.to_numeric(frame["wind_direction_deg"], errors="coerce"))
    frame["wind_direction_sin"] = np.sin(radians)
    frame["wind_direction_cos"] = np.cos(radians)
    frame["turbine"] = pd.to_numeric(frame["turbine"], errors="raise").astype("int16")
    frame = add_calendar_features(frame)
    return frame.sort_values(["turbine", "timestamp"], kind="stable").reset_index(drop=True)


def _target_span(horizon: str, cadence: str, prediction_length: int) -> pd.Timedelta:
    if horizon == "15m":
        return pd.Timedelta(minutes=15)
    return pd.Timedelta(cadence) * prediction_length
