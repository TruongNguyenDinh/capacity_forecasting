"""Out-of-sample test of the trial NSMO bulletins on SCADA recorded by the live service.

Uses the fitted curves (models/nsmo_trial/curves.json), the deployed weekly XGBoost
(levels from origin D-1, as live at 08:30) and archived weather runs, all issued before
each origin. Writes models/nsmo_trial/backtest.json for the developer log.

    python -m evaluation.backtest_nsmo_trial [--db logs/scada_history.sqlite3]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

from training.fit_nsmo_trial import load_weather, score
from webapp.service import nsmo_trial as trial
from webapp.service import xgb_live


def nsmo_day_row(day, predicted, actual, reference, key) -> dict:
    on_time = np.ones(len(predicted), bool)
    trial_score = trial.day_score(predicted, actual, on_time)
    ref_score = trial.day_score(reference, actual, on_time)
    return {"day": day.date().isoformat(), "mape": trial_score.get("mape"), "reference_mape": ref_score.get("mape"),
            "measured": trial_score["measured"], "threshold": trial.THRESHOLDS[key]}


def summarize_days(rows, reference_name) -> dict:
    judged = [r for r in rows if r["measured"] >= 0.8 * 96 and r["mape"] is not None]
    if not judged:
        return {"days": 0}
    threshold = judged[0]["threshold"]
    return {"days": len(judged), "threshold": threshold, "reference": reference_name,
            "passed": sum(r["mape"] <= threshold for r in judged),
            "reference_passed": sum(r["reference_mape"] <= threshold for r in judged),
            "mape": float(np.mean([r["mape"] for r in judged])),
            "reference_mape": float(np.mean([r["reference_mape"] for r in judged])),
            "worst_day": max(judged, key=lambda r: r["mape"]), "rows": judged}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("logs/scada_history.sqlite3"))
    args = parser.parse_args()
    with sqlite3.connect(f"file:{args.db}?mode=ro", uri=True) as connection:
        data = pd.read_sql("SELECT * FROM scada_history", connection, parse_dates=["timestamp"])
    model = trial.load_curves()
    weather = load_weather()
    farm = trial.farm_power(data)
    weather_end = min(w.time.max() for w in weather.values()).normalize()
    history = xgb_live.complete_daily_history(data)
    complete = set(xgb_live.complete_farm_days(history))
    first = min(complete) + pd.Timedelta(days=8)
    last = min(farm.index.max().normalize(), weather_end) - pd.Timedelta(days=2)
    days = pd.date_range(first, last, freq="D")
    window = [days[0].date().isoformat(), last.date().isoformat()]
    print(f"[backtest] live SCADA {farm.index.min()}..{farm.index.max()}; issues {window[0]}..{window[1]}")

    day = {1: ([], [], []), 2: ([], [], [])}
    daily_day = []
    for issue_day in days:
        source = issue_day - pd.Timedelta(days=1)
        if source not in complete:
            continue
        weekly = xgb_live.forecast_1w(history, source)
        levels = weekly.groupby("target_timestamp").forecast_power_kw.sum().to_dict()
        frame = trial.day_ahead(model, weather, issue_day, levels)
        for offset in (1, 2):
            part = frame.loc[frame.lead_days.eq(offset)]
            target = issue_day + pd.Timedelta(days=offset)
            day[offset][0].append(trial.period_actuals(farm, pd.DatetimeIndex(part.target), 15))
            day[offset][1].append(part.power_kw.to_numpy(float))
            day[offset][2].append(np.full(len(part), levels.get(target, np.nan)))
            if offset == 1:  # the D+1 values fixed at 08:30 are the ones NSMO scores
                daily_day.append(nsmo_day_row(target, day[1][1][-1], day[1][0][-1], day[1][2][-1], "nsmo_day"))
    result = {"window": window, "nsmo_day": {f"D+{k}": score(*v, ("trial", "xgboost_daily_flat"))
                                            for k, v in day.items() if v[0]}}

    actual, predicted, reference = [], [], []
    for origin in pd.date_range(days[0] + pd.Timedelta(hours=1), last + pd.Timedelta(days=1), freq="70min"):
        if origin not in farm.index:
            continue
        frame = trial.real_time(model, weather, origin, float(farm[origin]))
        actual.append(trial.period_actuals(farm, pd.DatetimeIndex(frame.target), 15))
        predicted.append(frame.power_kw.to_numpy(float))
        reference.append(np.full(len(frame), float(farm[origin])))
    result["nsmo_rt"] = score(actual, predicted, reference, ("trial", "persistence"))

    # NSMO daily scoring of the real-time bulletin: each 15-minute period takes the value
    # of the last issue made >= 5 minutes before it starts (origin = last sample by then).
    daily_rt = []
    for target_day in pd.date_range(days[0] + pd.Timedelta(days=1), last, freq="D"):
        starts = pd.date_range(target_day, periods=96, freq="15min")
        values, reference = np.full(96, np.nan), np.full(96, np.nan)
        for i, start in enumerate(starts):
            origin = (start - trial.FIVE).floor("10min")
            if origin in farm.index:
                values[i] = trial.real_time(model, weather, origin, float(farm[origin])).power_kw.iloc[0]
                reference[i] = float(farm[origin])
        daily_rt.append(nsmo_day_row(target_day, values, trial.period_actuals(farm, starts, 15), reference, "nsmo_rt"))
    result["nsmo_daily"] = {"nsmo_day": summarize_days(daily_day, "XGBoost 1 ngày đang chạy"),
                            "nsmo_rt": summarize_days(daily_rt, "Giữ nguyên công suất")}
    result["nsmo_week"] = {"note": "Không đủ dữ liệu live để kiểm tra tuần W+1 (cần dự báo xa 6–13 ngày); "
                                   "chỉ đánh giá dần trong thời gian thử nghiệm."}
    for key in ("nsmo_day", "nsmo_rt", "nsmo_daily"):
        print(f"[backtest] {key}: {json.dumps(result[key])}")
    trial.BACKTEST_PATH.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(f"[backtest] saved {trial.BACKTEST_PATH}")


if __name__ == "__main__":
    main()
