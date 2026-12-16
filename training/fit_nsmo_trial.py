"""Fit the trial NSMO bulletin curves (webapp/service/nsmo_trial.py).

Chronological, no shuffling:
  curve fit   hours before --fit-before (archived NWP x farm power from dataset/final)
  validation  --fit-before .. end of dataset/final: picks the real-time constant and
              scores every bulletin; never used to fit the curves. The day-ahead level
              comes from the XGBoost *selection* run (trained before 2025-11-09), so
              these validation days are unseen by it too.
Writes models/nsmo_trial/curves.json.

    python -m training.fit_nsmo_trial [--fit-before 2026-08-18]
"""

from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

from webapp.service import nsmo_trial as trial

LEADS = tuple(range(1, 8))
BETAS = (0.25, 0.5, 0.75, 1.0)


def load_farm() -> pd.Series:
    data = pd.read_csv("dataset/final/wind_turbine_10min.csv.gz", parse_dates=["timestamp"],
                       usecols=["timestamp", "turbine", "active_power_kw", "flag_power_out_of_range"])
    data = data.loc[~data.flag_power_out_of_range.astype(bool)]
    return trial.farm_power(data)


def hourly_target(farm: pd.Series) -> pd.Series:
    """Mean farm power over the six 10-minute samples around each hour (h-30 .. h+20)."""
    grid = farm.reindex(pd.date_range(farm.index.min().floor("h"), farm.index.max().ceil("h"), freq="10min"))
    mean = grid.rolling(6, min_periods=6).mean().shift(-2, freq="10min")
    hours = mean.index[mean.index.minute == 0]
    return mean.reindex(hours).dropna()


def load_weather() -> dict[str, pd.DataFrame]:
    return {s: pd.read_csv(f"dataset/external/{s}_previous_runs_hourly.csv.gz", parse_dates=["time"])
            for s in trial.SOURCES}


def fit(weather, target, before) -> dict:
    curves = {}
    for source, hourly in weather.items():
        curves[source] = {}
        for lead in LEADS:
            rows = hourly.loc[hourly.lead.eq(lead) & hourly.time.lt(before), ["time", "wind_speed_m_s"]]
            joined = rows.set_index("time").join(target.rename("kw"), how="inner")
            curve = trial.fit_curve(joined.wind_speed_m_s.to_numpy(float), joined.kw.to_numpy(float))
            if curve is not None:
                curves[source][str(lead)] = curve
    return curves


def selection_levels() -> pd.Series:
    sel = pd.read_csv("models/xgboost_daily_nwp/selection_validation_predictions.csv.gz",
                      parse_dates=["origin", "target_timestamp"])
    return sel.groupby(["origin", "target_timestamp"]).predicted_kw.sum()


def score(actual, predicted, reference, names) -> dict:
    a, p, r = (np.concatenate(x) for x in (actual, predicted, reference))
    ok = np.isfinite(a) & np.isfinite(p) & np.isfinite(r)
    return {names[0]: trial.metrics(a[ok], p[ok]), names[1]: trial.metrics(a[ok], r[ok])}


def validate_day(model, weather, farm, days, levels) -> dict:
    out = {}
    for offset in (1, 2):
        actual, predicted, reference = [], [], []
        for day in days:
            target = day + pd.Timedelta(days=offset)
            level = levels.get((day - pd.Timedelta(days=1), target), np.nan)
            frame = trial.day_ahead(model, weather, day, {target: level})
            part = frame.loc[frame.lead_days.eq(offset)]
            actual.append(trial.period_actuals(farm, pd.DatetimeIndex(part.target), 15))
            predicted.append(part.power_kw.to_numpy(float))
            reference.append(np.full(len(part), level))
        out[f"D+{offset}"] = score(actual, predicted, reference, ("trial", "xgboost_daily_flat"))
    return out


def validate_rt(model, weather, farm, origins) -> dict:
    results = {}
    for beta in BETAS:
        actual, predicted, reference = [], [], []
        for origin in origins:
            if origin not in farm.index:
                continue
            frame = trial.real_time({**model, "rt_beta": beta}, weather, origin, float(farm[origin]))
            actual.append(trial.period_actuals(farm, pd.DatetimeIndex(frame.target), 15))
            predicted.append(frame.power_kw.to_numpy(float))
            reference.append(np.full(len(frame), float(farm[origin])))
        results[beta] = score(actual, predicted, reference, ("trial", "persistence"))
    return results


def validate_week(model, weather, farm, days) -> dict:
    """Only weeks' first two days are checkable: archived runs reach 7 days ahead."""
    actual, predicted, reference = [], [], []
    for day in days:
        if day.weekday() != 1:
            continue
        issue = day + trial.WEEK_ISSUE
        starts = pd.date_range(trial.week_start_for(day), periods=96, freq="30min")
        actual.append(trial.period_actuals(farm, starts, 30))
        predicted.append(trial.curve_forecast(model, weather, 7, trial.period_mids(starts, 30)))
        recent = farm.loc[(farm.index >= issue - pd.Timedelta(days=7)) & (farm.index < issue)]
        reference.append(np.full(len(starts), recent.mean()))
    result = score(actual, predicted, reference, ("trial", "mean_last_7_days"))
    result["issues"] = len(actual)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fit-before", default="2026-08-18")
    args = parser.parse_args()
    before = pd.Timestamp(args.fit_before)
    farm, weather = load_farm(), load_weather()
    model = {"curves": fit(weather, hourly_target(farm), before)}
    end = farm.index.max().normalize() - pd.Timedelta(days=3)
    days = pd.date_range(before, end, freq="D")
    window = [days[0].date().isoformat(), days[-1].date().isoformat()]
    print(f"[fit] curves on hours before {before.date()}; validation {window[0]}..{window[1]}", flush=True)
    rt = validate_rt(model, weather, farm, pd.date_range(before + pd.Timedelta(hours=1), end, freq="70min"))
    beta = min(rt, key=lambda k: rt[k]["trial"]["mae_kw"])
    model["rt_beta"] = beta
    validation = {"nsmo_day": validate_day(model, weather, farm, days, selection_levels()),
                  "nsmo_rt": rt[beta], "nsmo_week": validate_week(model, weather, farm, days)}
    for key, value in validation.items():
        print(f"[validation] {key}: {json.dumps(value)}", flush=True)
    trial.TRIAL_DIR.mkdir(parents=True, exist_ok=True)
    trial.CURVES_PATH.write_text(json.dumps({
        "method": "Đường cong công suất toàn nhà máy theo gió dự báo (GFS, ECMWF IFS, ICON – Open-Meteo), "
                  "trung bình các nguồn. Ngày tới: hình dạng 15 phút từ 3 lượt bản tin liên tiếp, mức trung "
                  "bình ngày theo XGBoost 1 tuần đang chạy. Chu kỳ tới: công suất hiện tại cộng mức thay đổi "
                  "mà gió dự báo cho thấy (hệ số beta). Tuần tới: đường cong theo bản tin mới nhất.",
        "fit": {"curves_fitted_before": before.date().isoformat(), "validation_window": window,
                "rt_beta": beta, "validation": validation},
        "rt_beta": beta, "curves": model["curves"]}, indent=1), encoding="utf-8")
    print(f"[fit] beta={beta}; saved {trial.CURVES_PATH}", flush=True)


if __name__ == "__main__":
    main()
