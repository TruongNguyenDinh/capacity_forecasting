"""CPU inference adapters for the trained TFT 1h, 1d and 1w checkpoints."""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from pytorch_forecasting import TemporalFusionTransformer, TimeSeriesDataSet

from preprocessing.forecasting_data import (
    DEFAULT_DAILY_DATA_PATH, DEFAULT_DATA_PATH, add_calendar_features,
)
from preprocessing.tft_data import prepare_tft_data
from preprocessing.prepare_daily_dataset import make_daily_dataset

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIRS = {"1h": ROOT / "models" / "tft_1h", "1d": ROOT / "models" / "tft_1d",
              "1w": ROOT / "models" / "tft_1w_future_weather"}


def checkpoint_path(horizon: str) -> Path | None:
    directory = MODEL_DIRS.get(horizon)
    if not directory:
        return None
    try:
        run = json.loads((directory / "run.json").read_text(encoding="utf-8"))
        candidate = Path(run.get("best_checkpoint", ""))
        if candidate.is_file():
            return candidate
        candidate = directory / candidate.name
        if candidate.is_file():
            return candidate
    except (OSError, ValueError):
        pass
    matches = sorted(directory.glob("best-*.ckpt"))
    return matches[0] if len(matches) == 1 else None


def model_version(horizon: str) -> str:
    path = checkpoint_path(horizon)
    if path is None:
        return "missing"
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


@lru_cache(maxsize=3)
def _runtime(horizon: str):
    directory = MODEL_DIRS[horizon]
    info = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    checkpoint = checkpoint_path(horizon)
    if checkpoint is None:
        raise FileNotFoundError(f"No trained TFT checkpoint for {horizon}")
    feature_set = str(info.get("feature_set", ""))
    configured_path = Path(info.get("data_path", "")) if info.get("data_path") else None
    if configured_path is not None and not configured_path.is_file():
        configured_path = None
    data_path = configured_path or (DEFAULT_DAILY_DATA_PATH if horizon in {"1d", "1w"} else DEFAULT_DATA_PATH)
    prepared = prepare_tft_data(
        horizon,
        training_cutoff=info["training_cutoff"],
        data_path=data_path,
        encoder_length=int(info["encoder_length"]),
        include_farm_context="farm_context_v1" in feature_set,
        include_future_observed_weather="future_observed_weather" in feature_set,
    )
    parameters = prepared.training.get_parameters()
    time_origin = pd.Timestamp(prepared.frame["timestamp"].min())
    del prepared
    model = TemporalFusionTransformer.load_from_checkpoint(checkpoint, map_location="cpu")
    model.eval()
    return model, parameters, time_origin


def _features(frame: pd.DataFrame, horizon: str, time_origin: pd.Timestamp) -> pd.DataFrame:
    result = frame.copy()
    result["timestamp"] = pd.to_datetime(result["timestamp"])
    direction = np.deg2rad(result["wind_direction_deg"].astype(float))
    result["wind_direction_sin"] = np.sin(direction)
    result["wind_direction_cos"] = np.cos(direction)
    result = add_calendar_features(result)
    farm = result.groupby("timestamp", as_index=False, sort=False).agg(
        farm_mean_power_kw=("active_power_kw", "mean"),
        farm_mean_temperature_c=("temperature_c", "mean"),
        farm_mean_wind_speed_m_s=("wind_speed_m_s", "mean"),
        farm_mean_wind_direction_sin=("wind_direction_sin", "mean"),
        farm_mean_wind_direction_cos=("wind_direction_cos", "mean"),
        farm_turbine_count=("active_power_kw", "count"),
    )
    result = result.merge(farm, on="timestamp", how="left", validate="many_to_one")
    cadence = pd.Timedelta(minutes=10) if horizon == "1h" else pd.Timedelta(days=1)
    result["time_idx"] = ((result["timestamp"] - time_origin) // cadence).astype("int64")
    result["turbine_id"] = result["turbine"].map(lambda value: f"WT{int(value):02d}").astype("category")
    if horizon in {"1d", "1w"}:
        result["segment_id"] = np.int32(0)
    return result.sort_values(["turbine_id", "time_idx"], kind="stable").reset_index(drop=True)


def _with_decoder(frame: pd.DataFrame, horizon: str, steps: int,
                  future_weather: pd.DataFrame | None = None) -> pd.DataFrame:
    cadence = pd.Timedelta(minutes=10) if horizon == "1h" else pd.Timedelta(days=1)
    latest = frame.sort_values("time_idx").groupby("turbine", sort=True).tail(1)
    future = []
    for step in range(1, steps + 1):
        rows = latest.copy()
        rows["timestamp"] = rows["timestamp"] + cadence * step
        rows["time_idx"] = rows["time_idx"] + step
        rows["active_power_kw"] = rows["active_power_kw"].fillna(0)
        if future_weather is not None:
            weather = future_weather.loc[future_weather.timestamp.eq(rows.timestamp.iloc[0])]
            if len(weather) != 1:
                raise ValueError(f"Missing future weather for {rows.timestamp.iloc[0]}")
            item = weather.iloc[0]
            angle = np.deg2rad(float(item.wind_direction_deg))
            rows["temperature_c"] = rows["farm_mean_temperature_c"] = float(item.temperature_c)
            rows["wind_speed_m_s"] = rows["farm_mean_wind_speed_m_s"] = float(item.wind_speed_m_s)
            rows["wind_direction_deg"] = float(item.wind_direction_deg)
            rows["wind_direction_sin"] = rows["farm_mean_wind_direction_sin"] = np.sin(angle)
            rows["wind_direction_cos"] = rows["farm_mean_wind_direction_cos"] = np.cos(angle)
        future.append(rows)
    decoder = pd.concat(future, ignore_index=True)
    decoder = add_calendar_features(decoder)
    return pd.concat([frame, decoder], ignore_index=True).sort_values(
        ["turbine_id", "time_idx"], kind="stable"
    ).reset_index(drop=True)


def _predict(frame: pd.DataFrame, horizon: str, origin: pd.Timestamp,
             future_weather: pd.DataFrame | None = None) -> pd.DataFrame:
    model, parameters, time_origin = _runtime(horizon)
    steps = 6 if horizon == "1h" else 7 if horizon == "1w" else 1
    prepared = _features(frame, horizon, time_origin)
    prepared = _with_decoder(prepared, horizon, steps, future_weather)
    dataset = TimeSeriesDataSet.from_parameters(
        parameters, prepared, predict=True, stop_randomization=True
    )
    loader = dataset.to_dataloader(train=False, batch_size=16, num_workers=0)
    records = []
    cadence = pd.Timedelta(minutes=10) if horizon == "1h" else pd.Timedelta(days=1)
    with torch.inference_mode():
        for x, _ in loader:
            output = model(x).prediction.detach().cpu().numpy()
            if output.ndim == 3 and output.shape[-1] == 1:
                output = output[..., 0]
            index = dataset.x_to_index(x)
            for batch, item in enumerate(index.itertuples(index=False)):
                match = re.search(r"(\d+)$", str(getattr(item, "turbine_id")))
                if not match:
                    raise ValueError("TFT prediction index contains an unknown turbine id")
                turbine = int(match.group(1))
                for step in range(steps):
                    target = origin + cadence * (step + 1)
                    records.append({
                        "timestamp": origin,
                        "target_timestamp": target,
                        "turbine": turbine,
                        "forecast_power_kw": max(0.0, float(output[batch, step])),
                    })
    result = pd.DataFrame.from_records(records)
    if len(result) != 16 * steps:
        raise ValueError(f"TFT {horizon} expected {16 * steps} forecasts; got {len(result)}")
    return result


def forecast_1h(window: pd.DataFrame) -> pd.DataFrame:
    if len(window) != 16 * 144:
        raise ValueError("TFT 1h requires 144 recent 10-minute samples for every turbine")
    origin = pd.Timestamp(window["timestamp"].max())
    return _predict(window, "1h", origin)


def complete_daily_history(window: pd.DataFrame) -> pd.DataFrame:
    source = window.copy()
    source["active_power_kw"] = source["active_power_kw"].clip(0, 3100)
    direction = np.deg2rad(source["wind_direction_deg"].astype(float))
    source["wind_direction_sin"] = np.sin(direction)
    source["wind_direction_cos"] = np.cos(direction)
    daily = make_daily_dataset(source, minimum_samples=144)
    valid_dates = []
    for date, group in daily.groupby(daily.timestamp.dt.normalize()):
        if set(group.turbine.astype(int)) == set(range(1, 17)) and group.sample_count.eq(144).all():
            valid_dates.append(pd.Timestamp(date))
    if not valid_dates:
        return daily.iloc[0:0].copy()
    latest = max(valid_dates)
    consecutive = [latest]
    for date in sorted(valid_dates, reverse=True)[1:]:
        if consecutive[-1] - date != pd.Timedelta(days=1):
            break
        consecutive.append(date)
        if len(consecutive) == 7:
            break
    selected = pd.DatetimeIndex(sorted(consecutive))
    return daily[daily.timestamp.dt.normalize().isin(selected)].copy()


def forecast_1d(daily_window: pd.DataFrame) -> pd.DataFrame:
    if len(daily_window) != 7 * 16:
        raise ValueError("TFT 1d requires seven consecutive complete days for every turbine")
    origin = pd.Timestamp(daily_window["timestamp"].max()).normalize()
    return _predict(daily_window, "1d", origin)


def forecast_1w(daily_window: pd.DataFrame, future_weather: pd.DataFrame) -> pd.DataFrame:
    if len(daily_window) != 7 * 16:
        raise ValueError("TFT 1w requires seven consecutive complete days for every turbine")
    origin = pd.Timestamp(daily_window["timestamp"].max()).normalize()
    expected = pd.date_range(origin + pd.Timedelta(days=1), periods=7, freq="1D")
    if len(future_weather) != 7 or not future_weather.timestamp.reset_index(drop=True).eq(expected).all():
        raise ValueError("TFT 1w requires seven daily weather forecasts after the origin")
    return _predict(daily_window, "1w", origin, future_weather)
