"""Deterministic simulated measurements and forecasts for dashboard demos."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from webapp.model_registry import ModelOption


TURBINE_IDS = tuple(range(1, 17))
RATED_POWER_KW = 3_100.0
HISTORY_POINTS = 25
HISTORY_CADENCE = pd.Timedelta(minutes=10)


@dataclass(frozen=True)
class DemoForecast:
    """One simulated dashboard snapshot and its history/forecast tables."""

    generated_at: pd.Timestamp
    snapshot_id: str
    history: pd.DataFrame
    forecast: pd.DataFrame


def generate_demo_forecast(
    option: ModelOption,
    now: datetime,
    refresh_seconds: int = 10,
) -> DemoForecast:
    """Generate 16 reproducible turbine series for the current refresh bucket."""
    if refresh_seconds < 1:
        raise ValueError("refresh_seconds must be positive")
    if option.horizon not in {"10m", "15m"}:
        raise ValueError(f"No mock forecast is registered for horizon {option.horizon!r}")

    current = pd.Timestamp(now)
    if current.tzinfo is None:
        current = current.tz_localize("Asia/Ho_Chi_Minh")
    else:
        current = current.tz_convert("Asia/Ho_Chi_Minh")
    bucket_seconds = int(current.timestamp()) // refresh_seconds * refresh_seconds
    generated_at = pd.Timestamp(bucket_seconds, unit="s", tz="UTC").tz_convert("Asia/Ho_Chi_Minh")
    snapshot_id = f"{option.model_id}:{option.horizon}:{bucket_seconds}"
    times = pd.date_range(end=generated_at, periods=HISTORY_POINTS, freq=HISTORY_CADENCE)
    history_rows: list[dict[str, object]] = []
    forecast_rows: list[dict[str, object]] = []

    for turbine in TURBINE_IDS:
        seed_text = f"{snapshot_id}:{turbine}".encode("utf-8")
        seed = int.from_bytes(hashlib.sha256(seed_text).digest()[:8], "big")
        rng = np.random.default_rng(seed)
        hours = np.arange(-(HISTORY_POINTS - 1), 1, dtype=np.float64) / 6
        phase = turbine * 0.37
        wind_speed = np.clip(
            8.0 + 2.4 * np.sin((hours + phase) * 2 * np.pi / 24)
            + 1.3 * np.sin((hours + phase) * 2 * np.pi / 6)
            + rng.normal(0, 0.55, HISTORY_POINTS),
            0.0,
            25.0,
        )
        temperature = np.clip(
            23 + 3 * np.sin((hours + phase) * 2 * np.pi / 24) + rng.normal(0, 0.35, HISTORY_POINTS),
            0.0,
            45.0,
        )
        wind_direction = np.mod(
            185 + turbine * 13 + np.cumsum(rng.normal(0, 7, HISTORY_POINTS)), 360
        )
        power_fraction = np.clip((wind_speed - 2.5) / 10.5, 0.0, 1.0) ** 2.4
        power = np.clip(
            RATED_POWER_KW * power_fraction + rng.normal(0, 45, HISTORY_POINTS),
            0.0,
            RATED_POWER_KW,
        )
        power[wind_speed < 3.0] = 0.0

        for index, timestamp in enumerate(times):
            history_rows.append({
                "timestamp": timestamp,
                "turbine": turbine,
                "active_power_kw": float(power[index]),
                "wind_speed_m_s": float(wind_speed[index]),
                "wind_direction_deg": float(wind_direction[index]),
                "temperature_c": float(temperature[index]),
                "is_simulated": True,
            })

        trend_per_step = (power[-1] - power[-4]) / 3
        forecast_noise = rng.normal(0, 65 if option.horizon == "10m" else 90)
        forecast_power = float(np.clip(
            power[-1] + trend_per_step * option.lead_minutes / 10 + forecast_noise,
            0.0,
            RATED_POWER_KW,
        ))
        forecast_rows.append({
            "snapshot_id": snapshot_id,
            "generated_at": generated_at,
            "target_timestamp": generated_at + pd.Timedelta(minutes=option.lead_minutes),
            "model_id": option.model_id,
            "model_label": option.model_label,
            "horizon": option.horizon,
            "lead_minutes": option.lead_minutes,
            "turbine": turbine,
            "current_power_kw": float(power[-1]),
            "forecast_power_kw": forecast_power,
            "wind_speed_m_s": float(wind_speed[-1]),
            "wind_direction_deg": float(wind_direction[-1]),
            "temperature_c": float(temperature[-1]),
            "is_simulated": True,
        })

    return DemoForecast(
        generated_at=generated_at,
        snapshot_id=snapshot_id,
        history=pd.DataFrame(history_rows),
        forecast=pd.DataFrame(forecast_rows),
    )
