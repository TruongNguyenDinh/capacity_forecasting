"""Train calibrated P10-P90 bands beside an existing XGBoost point model.

Uses the same chronological splits as the point model's training script:
train -> fit quantiles, early-stop window -> stopping + conformal calibration,
validation -> scored once (coverage and width). The point model is untouched.

    python -m training.train_bands daily
    python -m training.train_bands short
    python -m training.train_bands daily --final   # after training.train_daily_nwp --final

With --final the calibration window is the point model's own early-stop window
(read from its metrics.json); there is no holdout to score, so band.json keeps
the selection run's holdout band metrics under "selection_validation".
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from models.xgboost.quantile_band import band_metrics, fit_band, predict_band, save_band


def daily(validation_start: pd.Timestamp, early_days: int) -> None:
    from preprocessing.daily_nwp_data import make_daily_nwp_table
    from xgboost import XGBRegressor

    out = Path("models") / "xgboost_daily_nwp"
    names = json.loads((out / "feature_names.json").read_text())
    point = XGBRegressor()
    point.load_model(out / "model.json")
    table = make_daily_nwp_table(extra_sources=("ecmwf", "icon"), capability="power_max_7" in names)
    x, y = table.features[names], table.target.to_numpy()
    early_start = validation_start - pd.Timedelta(days=early_days)
    day, lead = table.keys["target_timestamp"], table.keys["forecast_lead"].to_numpy()
    train = (day < early_start).to_numpy()
    early = ((day >= early_start) & (day < validation_start)).to_numpy()
    valid = (table.keys["origin"] >= validation_start).to_numpy()
    if not valid.any():
        valid = None
    center_early = np.clip(point.predict(x[early]), 0, 3100)
    model, calibration = fit_band(x[train], y[train], x[early], y[early], lead[early],
                              y[early] - center_early, floor_kw=50.0,
                              n_estimators=3000, learning_rate=0.02, max_depth=4, min_child_weight=10,
                              subsample=0.8, colsample_bytree=0.7, reg_lambda=5.0,
                              early_stopping_rounds=200)
    if valid is None:
        return finish_final(out, model, calibration)
    center = np.clip(point.predict(x[valid]), 0, 3100)
    low, high = predict_band(model, calibration, x[valid], lead[valid], center)
    metrics = band_metrics(y[valid], low, high, lead[valid])
    save_band(out, model, calibration, metrics)
    report(metrics)


def short(validation_start: pd.Timestamp, early_days: int) -> None:
    from preprocessing.forecasting_data import load_measurements
    from preprocessing.short_horizon_data import make_short_horizon_table
    from xgboost import XGBRegressor

    out = Path("models") / "xgboost_short_horizon"
    names = json.loads((out / "feature_names.json").read_text())
    point = XGBRegressor()
    point.load_model(out / "model.json")
    early_start = validation_start - pd.Timedelta(days=early_days)
    measurements = load_measurements()
    tr = make_short_horizon_table(measurements, end=early_start - pd.Timedelta(hours=1), origin_stride=6)
    es = make_short_horizon_table(measurements, start=early_start,
                                  end=validation_start - pd.Timedelta(hours=1), origin_stride=6)
    va = (make_short_horizon_table(measurements, start=validation_start, origin_stride=2)
          if measurements["timestamp"].max() >= validation_start else None)
    es_current = es.current_power.to_numpy()
    es_center = np.clip(es_current + point.predict(es.features[names]), 0, 3100)
    model, calibration = fit_band(tr.features[names], tr.target_delta, es.features[names],
                              es.target_delta.to_numpy(), es.keys["forecast_lead"].to_numpy(),
                              es_current + es.target_delta.to_numpy() - es_center, floor_kw=20.0,
                              n_estimators=4000, learning_rate=0.05, max_depth=8, min_child_weight=50,
                              subsample=0.8, colsample_bytree=0.6, reg_lambda=5.0,
                              early_stopping_rounds=300, device="cuda")
    if va is None or len(va.features) == 0:
        return finish_final(out, model, calibration)
    current = va.current_power.to_numpy()
    center = np.clip(current + point.predict(va.features[names]), 0, 3100)
    lead = va.keys["forecast_lead"].to_numpy()
    low, high = predict_band(model, calibration, va.features[names], lead, center)
    metrics = band_metrics(current + va.target_delta.to_numpy(), low, high, lead)
    save_band(out, model, calibration, metrics)
    report(metrics)


def finish_final(out: Path, model, calibration: dict) -> None:
    previous = out / "band.json"
    selection = json.loads(previous.read_text())["validation"] if previous.is_file() else None
    if selection is not None and selection.get("final_refit"):
        selection = selection.get("selection_validation")
    save_band(out, model, calibration, {"final_refit": True, "selection_validation": selection})
    print(f"[final] band recalibrated on the last early-stop window; multipliers {calibration['multipliers']}")


def final_validation_start(model: str) -> pd.Timestamp:
    directory = Path("models") / ("xgboost_daily_nwp" if model == "daily" else "xgboost_short_horizon")
    info = json.loads((directory / "metrics.json").read_text())
    if not info.get("final_refit"):
        raise ValueError("--final needs a point model trained with --final first")
    return pd.Timestamp(info["early_stop_window"][1])


def report(metrics: dict) -> None:
    print(f"80% band coverage {metrics['coverage']:.1%}, mean width {metrics['mean_width_kw']:.0f} kW, "
          f"interval score {metrics['interval_score']:.0f}")
    for item in metrics["by_forecast_lead"]:
        print(f"  lead {item['forecast_lead']}: coverage {item['coverage']:.1%} width {item['mean_width_kw']:.0f} kW")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=("daily", "short"))
    parser.add_argument("--validation-start", default="2025-11-09")
    parser.add_argument("--early-stop-days", type=int, default=60)
    parser.add_argument("--final", action="store_true",
                        help="Calibrate the band for a --final point model (no holdout scoring)")
    args = parser.parse_args()
    start = final_validation_start(args.model) if args.final else pd.Timestamp(args.validation_start)
    {"daily": daily, "short": short}[args.model](start, args.early_stop_days)


if __name__ == "__main__":
    main()
