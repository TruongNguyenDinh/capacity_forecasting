"""Out-of-sample check of the production models on data recorded by the live service.

Reads SCADA from the dashboard's SQLite store (read-only) for a period after the
training data ends and replays the live code path (``webapp.service.xgb_live``)
at past origins, using only data and weather forecasts available at each origin.

    python -m evaluation.evaluate_live_period [--db logs/scada_history.sqlite3] [--stride 3]
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

from evaluation.metrics import FARM_CAPACITY_KW, TURBINE_CAPACITY_KW, point_metrics, skill_percent
from webapp.service import xgb_live


def load(db: Path) -> pd.DataFrame:
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as connection:
        data = pd.read_sql("SELECT * FROM scada_history", connection, parse_dates=["timestamp"])
    return data.sort_values(["timestamp", "turbine"]).reset_index(drop=True)


def short_horizon(data: pd.DataFrame, stride: int) -> pd.DataFrame:
    wide = data.pivot(index="timestamp", columns="turbine", values="active_power_kw")
    complete = wide.dropna().index
    records = []
    for origin in complete[143::stride]:
        window = data.loc[data.timestamp.between(origin - pd.Timedelta(minutes=1430), origin)].copy()
        if window.timestamp.nunique() != 144 or len(window) != 144 * 16:
            continue
        window["active_power_kw"] = window.active_power_kw.clip(0, 3100)
        forecast = xgb_live.forecast_1h(window, weather_day=origin.normalize())
        now = window.loc[window.timestamp.eq(origin)].set_index("turbine").active_power_kw
        forecast["persistence_kw"] = forecast.turbine.map(now)
        records.append(forecast)
    frame = pd.concat(records, ignore_index=True)
    actual = data.set_index(["timestamp", "turbine"]).active_power_kw.clip(0, 3100)
    frame["actual_kw"] = [actual.get((t, k), np.nan) for t, k in zip(frame.target_timestamp, frame.turbine)]
    frame["lead"] = ((frame.target_timestamp - frame.timestamp) / pd.Timedelta(minutes=10)).astype(int)
    return frame.dropna(subset=["actual_kw"])


def daily(data: pd.DataFrame) -> pd.DataFrame:
    history = xgb_live.complete_daily_history(data)
    days = xgb_live.complete_farm_days(history)
    actual = history.set_index(["timestamp", "turbine"]).active_power_kw
    records = []
    for origin in days:
        try:
            forecast = xgb_live.forecast_1w(history, origin)
        except ValueError:
            continue
        today = history.loc[history.timestamp.eq(origin)].set_index("turbine").active_power_kw
        forecast["persistence_kw"] = forecast.turbine.map(today)
        records.append(forecast)
    if not records:
        return pd.DataFrame()
    frame = pd.concat(records, ignore_index=True)
    frame["actual_kw"] = [actual.get((t, k), np.nan) for t, k in zip(frame.target_timestamp, frame.turbine)]
    frame["lead"] = (frame.target_timestamp - frame.timestamp).dt.days
    return frame.dropna(subset=["actual_kw"])


def summary(frame: pd.DataFrame, label: str) -> None:
    for lead, rows in frame.groupby("lead"):
        model = point_metrics(rows.actual_kw, rows.forecast_power_kw, TURBINE_CAPACITY_KW)
        base = point_metrics(rows.actual_kw, rows.persistence_kw, TURBINE_CAPACITY_KW)
        inside = ((rows.actual_kw >= rows.forecast_low_kw) & (rows.actual_kw <= rows.forecast_high_kw)).mean()
        print(f"{label} lead {lead}: n={model['samples']:5d} MAE {model['mae_kw']:6.0f} vs persistence "
              f"{base['mae_kw']:6.0f} (skill {skill_percent(model['mae_kw'], base['mae_kw']):+5.1f}%) "
              f"nMAE {model['nmae_percent']:5.2f}% band coverage {inside:.0%}")
    keys = ["timestamp", "target_timestamp"]
    farm = frame.groupby(keys).filter(lambda g: len(g) == 16).groupby(keys)[
        ["actual_kw", "forecast_power_kw", "persistence_kw"]].sum()
    if len(farm):
        model = point_metrics(farm.actual_kw, farm.forecast_power_kw, FARM_CAPACITY_KW)
        base = point_metrics(farm.actual_kw, farm.persistence_kw, FARM_CAPACITY_KW)
        print(f"{label} farm total (all leads): n={model['samples']} MAE {model['mae_kw']:.0f} vs persistence "
              f"{base['mae_kw']:.0f} kW (skill {skill_percent(model['mae_kw'], base['mae_kw']):+.1f}%), "
              f"nMAE {model['nmae_percent']:.2f}%")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("logs/scada_history.sqlite3"))
    parser.add_argument("--stride", type=int, default=3, help="Short-horizon origins every N*10 minutes")
    args = parser.parse_args()
    data = load(args.db)
    print(f"[live-period] SCADA {data.timestamp.min()} .. {data.timestamp.max()} ({len(data):,} rows)")
    summary(short_horizon(data, args.stride), "short")
    frame = daily(data)
    if frame.empty:
        print("daily: not enough complete farm days with weather")
    else:
        summary(frame, "daily")


if __name__ == "__main__":
    main()
