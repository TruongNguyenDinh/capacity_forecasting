"""Verify every production checkpoint and its training encoders load on CPU."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from webapp.live_forecast import forecast_lstm_10m, lstm_resources
from webapp.service import tft_live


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
    lstm_resources()
    now = pd.Timestamp.now().floor("10min")
    ten_minute_history = make_history(pd.date_range(end=now, periods=144, freq="10min"))
    result = forecast_lstm_10m(ten_minute_history)
    if len(result) != 16:
        raise RuntimeError(f"LSTM 10m returned {len(result)}/16 turbines")
    print("LSTM 10m: checkpoint and inference OK", flush=True)

    one_hour_model, _, _ = tft_live._runtime("1h")
    hourly = tft_live.forecast_1h(ten_minute_history)
    if one_hour_model is None or len(hourly) != 16 * 6:
        raise RuntimeError(f"TFT 1h returned {len(hourly)}/96 predictions")
    print("TFT 1h: checkpoint and inference OK", flush=True)

    first_day = now.normalize() - pd.Timedelta(days=6)
    daily_timestamps = pd.date_range(first_day, periods=7, freq="1D")
    ten_minute_daily_timestamps = pd.date_range(first_day, periods=7 * 144, freq="10min")
    daily_history = make_history(ten_minute_daily_timestamps)
    daily = tft_live.complete_daily_history(daily_history)
    one_day_model, _, _ = tft_live._runtime("1d")
    day_forecast = tft_live.forecast_1d(daily)
    if one_day_model is None or len(day_forecast) != 16:
        raise RuntimeError(f"TFT 1d returned {len(day_forecast)}/16 predictions")
    print("TFT 1d: checkpoint and inference OK", flush=True)

    one_week_model, _, _ = tft_live._runtime("1w")
    weather = pd.DataFrame({
        "timestamp": pd.date_range(daily_timestamps[-1] + pd.Timedelta(days=1), periods=7, freq="1D"),
        "temperature_c": [27.0] * 7, "wind_speed_m_s": [8.5] * 7,
        "wind_direction_deg": [135.0] * 7,
    })
    week_forecast = tft_live.forecast_1w(daily, weather)
    if one_week_model is None or len(week_forecast) != 16 * 7:
        raise RuntimeError(f"TFT 1w returned {len(week_forecast)}/112 predictions")
    print("TFT 1w: checkpoint and inference OK", flush=True)


if __name__ == "__main__":
    main()
