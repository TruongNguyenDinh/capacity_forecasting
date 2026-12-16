"""Live XGBoost inference for 1h (farm-wide delta model) and 1d/1w (daily NWP model).

Features are built by the same functions used in training
(``preprocessing.short_horizon_data`` / ``preprocessing.daily_nwp_data``), and the
weather inputs come from the same Open-Meteo Previous Runs endpoint
(``*_previous_day{k}``), so live inputs match what the models were trained on.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
from xgboost import XGBRegressor

from preprocessing.daily_nwp_data import build_daily_table, daily_max_power, regularize_daily
from preprocessing.fetch_nwp_history import SOURCES, daily_features, fetch_hourly
from preprocessing.prepare_daily_dataset import make_daily_dataset
from preprocessing.short_horizon_data import build_rows, nwp_hourly_from_frames, wide_from_window

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIRS = {"10m": ROOT / "models" / "xgboost_short_horizon",
              "1h": ROOT / "models" / "xgboost_short_horizon",
              "1d": ROOT / "models" / "xgboost_daily_nwp",
              "1w": ROOT / "models" / "xgboost_daily_nwp"}
DAILY_SOURCES = ("gfs", "ecmwf", "icon")
RATED_GATE_KW = 3000.0
HOURLY_SOURCES = ("gfs", "ecmwf")
WEATHER_LOCK = threading.Lock()
_WEATHER_CACHE: dict[tuple[str, pd.Timestamp, pd.Timestamp], pd.DataFrame] = {}


def model_version(horizon: str) -> str:
    path = MODEL_DIRS.get(horizon, Path()) / "model.json"
    if not path.is_file():
        return "missing"
    return "xgb-" + hashlib.sha256(path.read_bytes()).hexdigest()[:12]


@lru_cache(maxsize=2)
def _model(directory: Path):
    model = XGBRegressor()
    model.load_model(directory / "model.json")
    names = json.loads((directory / "feature_names.json").read_text(encoding="utf-8"))
    return model, names


@lru_cache(maxsize=2)
def _band(directory: Path):
    """Calibrated ~80% band model (``training.train_bands``), or None if absent."""
    from models.xgboost.quantile_band import load_band
    return load_band(directory)


def _with_band(result: pd.DataFrame, directory: Path, features: pd.DataFrame, lead) -> pd.DataFrame:
    band = _band(directory)
    if band is None:
        result["forecast_low_kw"] = np.nan
        result["forecast_high_kw"] = np.nan
        return result
    from models.xgboost.quantile_band import predict_band
    low, high = predict_band(band[0], band[1], features, np.asarray(lead), result["forecast_power_kw"].to_numpy())
    result["forecast_low_kw"] = low.astype(float)
    result["forecast_high_kw"] = high.astype(float)
    return result


def _features(frame: pd.DataFrame, names: list[str]) -> pd.DataFrame:
    missing = [name for name in names if name not in frame]
    if missing:
        raise ValueError(f"Live features missing columns: {missing[:5]}")
    return frame[names].astype(np.float32)


def weather_hourly(source: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Archived-run hourly forecasts (all leads) for [start, end] local days.

    Cached for the current hour: ``previous_day{k}`` values are fixed once
    issued, and an hourly refresh picks up newly available runs.
    """
    hour = pd.Timestamp.now(tz="Asia/Ho_Chi_Minh").floor("h").tz_localize(None)
    key = (source, pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize())
    with WEATHER_LOCK:
        cached = _WEATHER_CACHE.get(key)
        if cached is not None and cached.attrs.get("hour") == hour:
            return cached
    frame = fetch_hourly(SOURCES[source], key[1], key[2], chunk_days=400)
    frame.attrs["hour"] = hour
    with WEATHER_LOCK:
        for stale in [k for k, v in _WEATHER_CACHE.items() if v.attrs.get("hour") != hour]:
            del _WEATHER_CACHE[stale]
        _WEATHER_CACHE[key] = frame
    return frame


def _weather_window(origin_day: pd.Timestamp) -> tuple[pd.Timestamp, pd.Timestamp]:
    """One fetch window per day serves live, replays and the 1h model."""
    return origin_day - pd.Timedelta(days=16), origin_day + pd.Timedelta(days=9)


# ---------------------------------------------------------------- 1 hour
def forecast_1h(window: pd.DataFrame, weather_day: pd.Timestamp | None = None) -> pd.DataFrame:
    """Six 10-minute steps for all 16 turbines from >= 144 contiguous samples."""
    origin = pd.Timestamp(window["timestamp"].max())
    if window.loc[window.timestamp.eq(origin), "turbine"].nunique() != 16:
        raise ValueError("1h forecast requires all 16 turbines at the origin")
    today = pd.Timestamp.now(tz="Asia/Ho_Chi_Minh").tz_localize(None).normalize()
    start, end = _weather_window(pd.Timestamp(weather_day or today).normalize())
    try:
        nwp = nwp_hourly_from_frames({s: weather_hourly(s, start, end) for s in HOURLY_SOURCES})
    except Exception:
        # Weather is a minor input at this horizon; XGBoost handles NaN features.
        nwp = pd.DataFrame(columns=[f"{s}_wind_h" for s in HOURLY_SOURCES]
                           + ["nwp_wind_h_next", "nwp_wind_h_trend"], dtype=float)
        nwp.index = pd.DatetimeIndex([])
    table = build_rows(wide_from_window(window), nwp, pd.DatetimeIndex([origin]), with_target=False)
    model, names = _model(MODEL_DIRS["1h"])
    features = _features(table.features, names)
    delta = model.predict(features)
    current = table.current_power.to_numpy()
    # Rated-output gate: at >= RATED_GATE_KW a turbine is capped and holds while the wind
    # stays strong; the model saw few such spells (3% of training rows) and over-predicts
    # drops there. Holdout skill +4.04% -> +3.62%; live Nov 2026 -3.63% -> +2.73%.
    delta = np.where(current >= RATED_GATE_KW, 0.0, delta)
    power = np.clip(current + delta, 0, 3100)
    result = pd.DataFrame({
        "timestamp": origin,
        "target_timestamp": table.keys["target_timestamp"].to_numpy(),
        "turbine": table.keys["turbine"].astype(int).to_numpy(),
        "forecast_power_kw": power.astype(float),
    })
    result = _with_band(result, MODEL_DIRS["1h"], features, table.keys["forecast_lead"])
    if len(result) != 16 * 6 or result.forecast_power_kw.isna().any():
        raise ValueError(f"1h expected 96 forecasts; got {len(result)}")
    return result.sort_values(["target_timestamp", "turbine"]).reset_index(drop=True)


# ---------------------------------------------------------------- 1 day / 1 week
def complete_daily_history(data: pd.DataFrame) -> pd.DataFrame:
    """Complete (144-sample) turbine-day means from live 10-minute SCADA."""
    source = data.copy()
    source["timestamp"] = pd.to_datetime(source["timestamp"])
    source["active_power_kw"] = source["active_power_kw"].clip(0, 3100)
    direction = np.deg2rad(source["wind_direction_deg"].astype(float))
    source["wind_direction_sin"] = np.sin(direction)
    source["wind_direction_cos"] = np.cos(direction)
    try:
        daily = make_daily_dataset(source, minimum_samples=144)
    except ValueError:
        return pd.DataFrame(columns=["timestamp", "turbine", "active_power_kw", "sample_count", "max_power_kw"])
    # Highest 10-minute power per turbine-day feeds the capability features (v2 models).
    return daily.merge(daily_max_power(source), on=["turbine", "timestamp"], how="left")


def complete_farm_days(daily: pd.DataFrame) -> list[pd.Timestamp]:
    if daily.empty:
        return []
    counts = daily.groupby(daily.timestamp.dt.normalize()).turbine.nunique()
    return sorted(pd.Timestamp(day) for day in counts[counts == 16].index)


def _daily_weather_window(origin: pd.Timestamp) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Recent origins share one cached window anchored on today; older origins share
    10-day blocks. Both reach back 30 days for the regime and adaptive-scale inputs."""
    today = pd.Timestamp.now(tz="Asia/Ho_Chi_Minh").tz_localize(None).normalize()
    if pd.Timedelta(0) <= today - origin <= pd.Timedelta(days=21):
        return today - pd.Timedelta(days=30), today + pd.Timedelta(days=9)
    anchor = origin - pd.Timedelta(days=int(origin.dayofyear % 10))
    return anchor - pd.Timedelta(days=30), anchor + pd.Timedelta(days=20)


def _daily_nwp(origin: pd.Timestamp) -> pd.DataFrame:
    start, end = _daily_weather_window(origin)
    nwp = None
    for source in DAILY_SOURCES:
        frame = daily_features(weather_hourly(source, start, end), SOURCES[source].prefix)
        nwp = frame if nwp is None else nwp.merge(frame, on=["timestamp", "lead"], how="left")
    return nwp


def _daily_raw(daily: pd.DataFrame, origin: pd.Timestamp, steps: int):
    """Uncorrected model output for one origin: (table, features, prediction)."""
    history = regularize_daily(daily.loc[daily.timestamp.le(origin)])
    if "max_power_kw" in daily:
        history = history.merge(daily.loc[daily.timestamp.le(origin), ["turbine", "timestamp", "max_power_kw"]],
                                on=["turbine", "timestamp"], how="left")
    table = build_daily_table(history, _daily_nwp(origin), max_lead=steps, origins=[origin], with_target=False)
    model, names = _model(MODEL_DIRS["1d"])
    features = _features(table.features, names)
    return table, features, np.clip(model.predict(features), 0, 3100)


_RAW_LEAD1: dict[tuple, float] = {}


def recent_scale(daily: pd.DataFrame, origin: pd.Timestamp) -> float:
    """Adaptive scale from the model's own uncorrected lead-1 errors (models/xgboost/adaptive.py)."""
    from models.xgboost import adaptive

    days = set(complete_farm_days(daily))
    version = model_version("1d")
    forecast_total = actual_total = 0.0
    used = 0
    for back in range(adaptive.WINDOW):
        target = origin - pd.Timedelta(days=back)
        source = target - pd.Timedelta(days=1)
        if target not in days or source not in days:
            continue
        before = daily.loc[daily.timestamp.le(source)]
        key = (version, source, len(before), round(float(before.active_power_kw.sum()), 1))
        if key not in _RAW_LEAD1:
            _RAW_LEAD1[key] = float(_daily_raw(daily, source, 1)[2].sum())
        forecast_total += _RAW_LEAD1[key]
        actual_total += float(daily.loc[daily.timestamp.eq(target), "active_power_kw"].sum())
        used += 1
    if len(_RAW_LEAD1) > 2000:
        _RAW_LEAD1.clear()
    return adaptive.scale_from_totals(forecast_total, actual_total, used)


def _daily_forecast(daily: pd.DataFrame, origin: pd.Timestamp, steps: int, adaptive: bool = True) -> pd.DataFrame:
    origin = pd.Timestamp(origin).normalize()
    if origin not in complete_farm_days(daily):
        raise ValueError("Daily forecasts require a complete origin day for all 16 turbines")
    table, features, prediction = _daily_raw(daily, origin, steps)
    result = pd.DataFrame({
        "timestamp": origin,
        "target_timestamp": table.keys["target_timestamp"].to_numpy(),
        "turbine": table.keys["turbine"].astype(int).to_numpy(),
        "forecast_power_kw": prediction.astype(float),
        # GFS 100 m daily-mean wind for the target day (same for all turbines).
        "weather_wind_m_s": table.features["nwp_wind_speed_mean"].astype(float).to_numpy(),
    })
    result = _with_band(result, MODEL_DIRS["1d"], features, table.keys["forecast_lead"])
    scale = recent_scale(daily, origin) if adaptive else 1.0
    if scale != 1.0:
        for column in ("forecast_power_kw", "forecast_low_kw", "forecast_high_kw"):
            result[column] = (result[column] * scale).clip(0, 3100)
    result["adaptive_scale"] = scale
    if len(result) != 16 * steps:
        raise ValueError(f"Daily forecast expected {16 * steps} rows; got {len(result)} "
                         "(weather forecast incomplete?)")
    return result.sort_values(["target_timestamp", "turbine"]).reset_index(drop=True)


def forecast_1d(daily: pd.DataFrame, origin: pd.Timestamp) -> pd.DataFrame:
    return _daily_forecast(daily, origin, 1)


def forecast_1w(daily: pd.DataFrame, origin: pd.Timestamp) -> pd.DataFrame:
    return _daily_forecast(daily, origin, 7)


# Published 1-day forecast. Unset: the lead-1 forecast for D+1 computed right after day D
# closes (~23:50). DAILY_FORECAST_ISSUE_TIME=HH:MM: issued at that time on day D for D+1,
# i.e. lead 2 from the last complete day D-1 (same model, no retraining). Stored under its
# own version ("<model>-l2") so it never mixes with the lead-1 history, which keeps being
# computed alongside; removing the variable switches back without a gap.
def one_day_issue_time() -> pd.Timedelta | None:
    value = os.environ.get("DAILY_FORECAST_ISSUE_TIME", "").strip()
    if not value:
        return None
    hours, _, minutes = value.partition(":")
    if not (hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60):
        raise ValueError("DAILY_FORECAST_ISSUE_TIME must be HH:MM")
    return pd.Timedelta(hours=int(hours), minutes=int(minutes))


def one_day_lead() -> int:
    return 2 if one_day_issue_time() is not None else 1


def one_day_version() -> str:
    base = model_version("1d")
    return base if base == "missing" or one_day_lead() == 1 else f"{base}-l2"


def one_day_issued_origin(latest_day: pd.Timestamp, now: pd.Timestamp) -> pd.Timestamp:
    """Origin of the newest published 1-day forecast given the last complete day."""
    latest_day = pd.Timestamp(latest_day).normalize()
    issue = one_day_issue_time()
    if issue is None or now >= latest_day + pd.Timedelta(days=1) + issue:
        return latest_day
    return latest_day - pd.Timedelta(days=1)


def forecast_1d_ahead(daily: pd.DataFrame, origin: pd.Timestamp, lead: int) -> pd.DataFrame:
    """Only the target day origin + lead (bands and adaptive scale as in forecast_1w)."""
    result = _daily_forecast(daily, origin, lead)
    target = pd.Timestamp(origin).normalize() + pd.Timedelta(days=lead)
    return result[result.target_timestamp.eq(target)].reset_index(drop=True)
