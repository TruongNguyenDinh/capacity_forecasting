"""Verify every production model loads on CPU and returns complete forecasts.

The daily check performs one real Open-Meteo Previous Runs fetch, which also
confirms the outbound HTTPS access the live service needs.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from webapp.service import worker, xgb_live


def make_history(timestamps: pd.DatetimeIndex) -> pd.DataFrame:
    rows = []
    for index, timestamp in enumerate(timestamps):
        for turbine in range(1, 17):
            rows.append({
                "timestamp": timestamp, "turbine": turbine,
                "active_power_kw": 1200 + turbine * 12 + 40 * np.sin(index / 10),
                "temperature_c": 27.0, "wind_speed_m_s": 8.5,
                "wind_direction_deg": 135.0,
            })
    return pd.DataFrame(rows)


def main() -> None:
    now = pd.Timestamp.now(tz="Asia/Ho_Chi_Minh").tz_localize(None).floor("10min")
    ten_minute_history = make_history(pd.date_range(end=now, periods=144, freq="10min"))
    for horizon in ("10m", "1h", "1d", "1w"):
        if xgb_live.model_version(horizon) == "missing":
            raise RuntimeError(f"XGBoost {horizon} model files are missing")

    ten = worker.forecast_10m(ten_minute_history)
    if len(ten) != 16:
        raise RuntimeError(f"XGBoost 10m returned {len(ten)}/16 turbines")
    print("XGBoost 10m: model and inference OK", flush=True)

    hourly = xgb_live.forecast_1h(ten_minute_history)
    if len(hourly) != 16 * 6:
        raise RuntimeError(f"XGBoost 1h returned {len(hourly)}/96 predictions")
    print("XGBoost 1h: model and inference OK", flush=True)

    # Seven complete days ending yesterday, so live weather covers every lead.
    yesterday = now.normalize() - pd.Timedelta(days=1)
    stamps = pd.date_range(yesterday - pd.Timedelta(days=6), yesterday + pd.Timedelta(hours=23, minutes=50),
                           freq="10min")
    daily = xgb_live.complete_daily_history(make_history(stamps))
    day = xgb_live.forecast_1d(daily, yesterday)
    if len(day) != 16:
        raise RuntimeError(f"XGBoost 1d returned {len(day)}/16 predictions")
    print("XGBoost 1d: model, live weather and inference OK", flush=True)
    week = xgb_live.forecast_1w(daily, yesterday)
    if len(week) != 16 * 7:
        raise RuntimeError(f"XGBoost 1w returned {len(week)}/112 predictions")
    print("XGBoost 1w: model, live weather and inference OK", flush=True)


if __name__ == "__main__":
    main()
