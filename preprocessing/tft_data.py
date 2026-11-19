"""Leakage-aware TimeSeriesDataSet construction for TFT experiments."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import numpy as np
from pytorch_forecasting import TimeSeriesDataSet
from pytorch_forecasting.data import GroupNormalizer
from pytorch_forecasting.data.encoders import NaNLabelEncoder

from preprocessing.forecasting_data import (
    BASE_FEATURES,
    add_calendar_features,
    DEFAULT_DATA_PATH,
    DEFAULT_DAILY_DATA_PATH,
    get_horizon,
    load_measurements,
    make_regular_panel,
    chronological_cutoff,
)


KNOWN_REALS = [
    "time_idx", "hour_sin", "hour_cos", "weekday_sin", "weekday_cos",
    "dayofyear_sin", "dayofyear_cos",
]
BASE_UNKNOWN_REALS = [
    "active_power_kw", "temperature_c", "wind_speed_m_s",
    "wind_direction_sin", "wind_direction_cos",
]
FARM_CONTEXT_REALS = [
    "farm_mean_power_kw", "farm_mean_temperature_c", "farm_mean_wind_speed_m_s",
    "farm_mean_wind_direction_sin", "farm_mean_wind_direction_cos", "farm_turbine_count",
]


@dataclass
class TFTPreparedData:
    training: TimeSeriesDataSet
    frame: pd.DataFrame
    validation_start: pd.Timestamp
    horizon: str
    encoder_length: int
    feature_set: str
    data_path: Path


def prepare_tft_data(
    horizon: str,
    training_cutoff: str | pd.Timestamp | None = None,
    *,
    training_fraction: float = 0.8,
    data_path: str | Path | None = None,
    min_encoder_length: int | None = None,
    encoder_length: int | None = None,
    include_farm_context: bool = False,
    include_future_observed_weather: bool = False,
) -> TFTPreparedData:
    """Create a TFT training dataset with encoders fit before the validation date.

    The 15-minute horizon is excluded because its 10-minute-spaced, interpolated
    labels do not satisfy TFT's fixed 15-minute decoder cadence. Use XGBoost or
    LSTM for that horizon.
    """
    spec = get_horizon(horizon)
    if horizon == "15m":
        raise ValueError("TFT uses regular decoder steps; use LSTM/XGBoost for interpolated 15m targets")
    if include_future_observed_weather and horizon not in {"1d", "1w"}:
        raise ValueError("Future observed-weather inputs are supported only for horizons 1d and 1w")

    resolved_data_path = Path(data_path) if data_path is not None else (
        DEFAULT_DAILY_DATA_PATH
        if horizon == "1d" or (horizon == "1w" and include_future_observed_weather)
        else DEFAULT_DATA_PATH
    )
    if horizon in {"1d", "1w"} and resolved_data_path.resolve() == DEFAULT_DAILY_DATA_PATH.resolve():
        frame = _load_complete_daily_panel(resolved_data_path)
        cutoff_source = frame["timestamp"]
        feature_set = (
            "daily_complete_144_future_observed_weather"
            if include_future_observed_weather else "daily_complete_144"
        )
        use_gap_segments = True
    else:
        measurements = load_measurements(resolved_data_path)
        frame = make_regular_panel(measurements, horizon)
        cutoff_source = measurements["timestamp"]
        feature_set = "legacy"
        use_gap_segments = False
    cutoff = (
        pd.Timestamp(training_cutoff)
        if training_cutoff is not None
        else chronological_cutoff(cutoff_source, training_fraction)
    )
    frame = frame.copy()
    observed_features = [column for column in BASE_UNKNOWN_REALS if column != "active_power_kw"]
    frame[observed_features] = frame.groupby("turbine", sort=False)[observed_features].ffill(limit=2)
    known_reals = list(KNOWN_REALS)
    if include_future_observed_weather:
        weather_reals = [
            "temperature_c", "wind_speed_m_s", "wind_direction_sin", "wind_direction_cos"
        ]
        unknown_reals = ["active_power_kw"]
        known_reals.extend(weather_reals)
    else:
        weather_reals = []
        unknown_reals = list(BASE_UNKNOWN_REALS)
    if include_farm_context:
        farm_context = frame.groupby("timestamp", as_index=False, sort=False).agg(
            farm_mean_power_kw=("active_power_kw", "mean"),
            farm_mean_temperature_c=("temperature_c", "mean"),
            farm_mean_wind_speed_m_s=("wind_speed_m_s", "mean"),
            farm_mean_wind_direction_sin=("wind_direction_sin", "mean"),
            farm_mean_wind_direction_cos=("wind_direction_cos", "mean"),
            farm_turbine_count=("active_power_kw", "count"),
        )
        frame = frame.merge(farm_context, on="timestamp", how="left", validate="many_to_one")
        if include_future_observed_weather:
            known_reals.extend([
                "farm_mean_temperature_c", "farm_mean_wind_speed_m_s",
                "farm_mean_wind_direction_sin", "farm_mean_wind_direction_cos",
            ])
            unknown_reals.extend(["farm_mean_power_kw", "farm_turbine_count"])
        else:
            unknown_reals.extend(FARM_CONTEXT_REALS)
        feature_set = f"{feature_set}_farm_context_v1"
    frame = frame.dropna(subset=[*unknown_reals, *weather_reals]).copy()
    frame["turbine_id"] = frame["turbine"].map(lambda value: f"WT{int(value):02d}").astype("category")

    cadence_ns = pd.Timedelta(spec.cadence).value
    origin_ns = frame["timestamp"].min().value
    frame["time_idx"] = ((frame["timestamp"].astype("int64") - origin_ns) // cadence_ns).astype("int64")
    # Give each uninterrupted run its own sequence group. This prevents the
    # forecasting library from fabricating target days across discarded dates.
    if use_gap_segments:
        frame["segment_id"] = 0
        for _, indices in frame.groupby("turbine_id", sort=False, observed=True).groups.items():
            turbine_rows = frame.loc[indices].sort_values("time_idx")
            segment = turbine_rows["time_idx"].diff().gt(1).cumsum()
            frame.loc[turbine_rows.index, "segment_id"] = segment.to_numpy(dtype="int32")
    frame = frame.sort_values(["turbine_id", "time_idx"], kind="stable").reset_index(drop=True)
    training_frame = frame.loc[frame["timestamp"].lt(cutoff)].copy()
    if training_frame.empty:
        raise ValueError("training_cutoff leaves no TFT training data")

    if spec.cadence == "10min":
        default_encoder_length = 144
    elif feature_set.startswith("daily_complete_144"):
        # Full-coverage days are sparse; a 7-day lookback retains enough
        # contiguous training windows without synthesizing missing days.
        default_encoder_length = 7
    else:
        default_encoder_length = 90
    if encoder_length is None:
        encoder_length = max(default_encoder_length, min_encoder_length or 1)
    elif min_encoder_length is not None and min_encoder_length > encoder_length:
        raise ValueError("min_encoder_length cannot exceed encoder_length")
    if min_encoder_length is None:
        min_encoder_length = encoder_length
    max_encoder_length = encoder_length

    training = TimeSeriesDataSet(
        training_frame,
        time_idx="time_idx",
        target="active_power_kw",
        group_ids=["turbine_id", "segment_id"] if use_gap_segments else ["turbine_id"],
        min_encoder_length=min_encoder_length,
        max_encoder_length=max_encoder_length,
        min_prediction_length=spec.prediction_length,
        max_prediction_length=spec.prediction_length,
        static_categoricals=["turbine_id"],
        time_varying_known_reals=known_reals,
        time_varying_unknown_reals=unknown_reals,
        target_normalizer=GroupNormalizer(groups=["turbine_id"], method="standard"),
        categorical_encoders=(
            {"segment_id": NaNLabelEncoder(add_nan=True).fit(frame["segment_id"])}
            if use_gap_segments else None
        ),
        add_relative_time_idx=True,
        add_target_scales=True,
        add_encoder_length=True,
        allow_missing_timesteps=not use_gap_segments,
    )
    return TFTPreparedData(
        training=training,
        frame=frame,
        validation_start=cutoff,
        horizon=horizon,
        encoder_length=encoder_length,
        feature_set=feature_set,
        data_path=resolved_data_path.resolve(),
    )


def _load_complete_daily_panel(path: Path) -> pd.DataFrame:
    """Load the explicitly aggregated dataset, containing only 144-sample days."""
    frame = pd.read_csv(path, compression="infer", parse_dates=["timestamp"])
    required = {
        "timestamp", "turbine", "active_power_kw", "temperature_c",
        "wind_speed_m_s", "wind_direction_deg", "sample_count",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"Daily dataset is missing columns: {sorted(missing)}")
    if frame.duplicated(["timestamp", "turbine"]).any():
        raise ValueError("Daily dataset contains duplicate timestamp/turbine keys")
    if not frame["sample_count"].eq(144).all():
        raise ValueError("TFT daily forecasts require complete rows with sample_count=144")

    radians = pd.to_numeric(frame["wind_direction_deg"], errors="coerce") * (3.141592653589793 / 180)
    frame["wind_direction_sin"] = np.sin(radians)
    frame["wind_direction_cos"] = np.cos(radians)
    frame["turbine"] = pd.to_numeric(frame["turbine"], errors="raise").astype("int16")
    return add_calendar_features(frame)


def make_tft_validation_dataset(prepared: TFTPreparedData) -> TimeSeriesDataSet:
    """Reuse training encoders/scalers and select forecast origins after cutoff."""
    cutoff_idx = int(
        prepared.frame.loc[prepared.frame["timestamp"] >= prepared.validation_start, "time_idx"].min()
    )
    return TimeSeriesDataSet.from_dataset(
        prepared.training,
        prepared.frame,
        min_prediction_idx=cutoff_idx,
        stop_randomization=True,
    )
