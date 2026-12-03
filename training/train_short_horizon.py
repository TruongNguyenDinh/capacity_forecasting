"""Train the farm-wide 10m..1h XGBoost delta model (leads 1..6).

Split by origin time: train < early_stop_start <= early stop < validation_start
<= validation (untouched, scored once). Predictions are persistence + delta.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from models.xgboost.model import create_model
from preprocessing.forecasting_data import load_measurements
from preprocessing.short_horizon_data import make_short_horizon_table, select_features


def metrics(actual, predicted) -> dict:
    error = np.asarray(predicted, float) - np.asarray(actual, float)
    return {"samples": int(len(error)), "mae_kw": float(np.abs(error).mean()),
            "rmse_kw": float(np.sqrt((error ** 2).mean())), "bias_kw": float(error.mean())}


def ramp_metrics(actual, predicted, current, threshold=500.0) -> dict:
    """Error on rows where power actually moves by >= threshold kW (ramps)."""
    actual, predicted, current = map(lambda v: np.asarray(v, float), (actual, predicted, current))
    ramp = np.abs(actual - current) >= threshold
    if not ramp.any():
        return {"samples": 0}
    up = ramp & (actual > current)
    down = ramp & (actual < current)
    return {
        "samples": int(ramp.sum()),
        "mae_kw": float(np.abs(predicted[ramp] - actual[ramp]).mean()),
        "up_ramp_bias_kw": float((predicted[up] - actual[up]).mean()) if up.any() else None,
        "down_ramp_bias_kw": float((predicted[down] - actual[down]).mean()) if down.any() else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validation-start", default="2025-11-09")
    parser.add_argument("--early-stop-days", type=int, default=60)
    parser.add_argument("--train-stride", type=int, default=6, help="Origins every N*10 min in training")
    parser.add_argument("--validation-stride", type=int, default=2)
    parser.add_argument("--objective", default="reg:absoluteerror",
                        help="Median objective: best MAE in tuning; reg:squarederror lowers RMSE and ramp error but raises MAE")
    parser.add_argument("--eval-metric", default="mae")
    parser.add_argument("--feature-set", choices=("v1", "v2"), default="v2",
                        help="v2 (default): no measured-wind sensor features plus 24 h capability; v1: original")
    parser.add_argument("--output-dir", type=Path, default=Path("models") / "xgboost_short_horizon")
    parser.add_argument("--final", action="store_true",
                        help="Production refit: train on everything except the last --early-stop-days "
                             "(early stopping + band calibration); keeps selection_metrics.json.")
    args = parser.parse_args()

    measurements = load_measurements()
    # Day after the last measurement (ceil() would keep an exact midnight unchanged).
    validation_start = (measurements["timestamp"].max().floor("D") + pd.Timedelta(days=1) if args.final
                        else pd.Timestamp(args.validation_start))
    early_start = validation_start - pd.Timedelta(days=args.early_stop_days)
    train = make_short_horizon_table(measurements, end=early_start - pd.Timedelta(hours=1),
                                     origin_stride=args.train_stride)
    early = make_short_horizon_table(measurements, start=early_start,
                                     end=validation_start - pd.Timedelta(hours=1),
                                     origin_stride=args.train_stride)
    valid = None if args.final else make_short_horizon_table(measurements, start=validation_start,
                                                             origin_stride=args.validation_stride)
    columns = select_features(train.features.columns, args.feature_set)
    train.features, early.features = train.features[columns], early.features[columns]
    if valid is not None:
        valid.features = valid.features[columns]
    print(f"[short] train={len(train.features):,} early={len(early.features):,} "
          f"validation={0 if valid is None else len(valid.features):,} features={train.features.shape[1]}", flush=True)

    extra = {"huber_slope": 200.0} if args.objective == "reg:pseudohubererror" else {}
    model = create_model(objective=args.objective, n_estimators=4000, learning_rate=0.05,
                         max_depth=8, min_child_weight=50, subsample=0.8, colsample_bytree=0.6,
                         reg_lambda=5.0, early_stopping_rounds=300, eval_metric=args.eval_metric,
                         device="cuda", base_score=0.0, **extra)
    model.fit(train.features, train.target_delta,
              eval_set=[(early.features, early.target_delta)], verbose=250)
    if args.final:
        from training.train_daily_nwp import save_final
        save_final(args.output_dir, model, list(train.features.columns), {
            "model": "xgboost_short_horizon", "final_refit": True, "objective": args.objective,
            "feature_set": args.feature_set,
            "train_origins_before": early_start.isoformat(),
            "early_stop_window": [early_start.isoformat(), validation_start.isoformat()],
            "train_rows": int(len(train.features)), "best_iteration": int(model.best_iteration),
        })
        return

    delta = model.predict(valid.features)
    current = valid.current_power.to_numpy()
    predicted = np.clip(current + delta, 0, 3100)
    actual = current + valid.target_delta.to_numpy()
    leads = valid.keys["forecast_lead"].to_numpy()
    summary = {
        "model": "xgboost_short_horizon", "objective": args.objective,
        "validation_start": validation_start.isoformat(), "early_stop_start": early_start.isoformat(),
        "best_iteration": int(model.best_iteration), "validation_stride": args.validation_stride,
        "by_forecast_lead": [],
    }
    for lead in range(1, 7):
        mask = leads == lead
        summary["by_forecast_lead"].append({
            "forecast_lead": lead, "minutes_ahead": lead * 10,
            "model": metrics(actual[mask], predicted[mask]),
            "persistence": metrics(actual[mask], current[mask]),
            "ramps_model": ramp_metrics(actual[mask], predicted[mask], current[mask]),
            "ramps_persistence": ramp_metrics(actual[mask], current[mask], current[mask]),
        })
    summary["one_hour_mean"] = {
        "model": metrics(actual, predicted), "persistence": metrics(actual, current)}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    model.save_model(args.output_dir / "model.json")
    (args.output_dir / "feature_names.json").write_text(json.dumps(list(train.features.columns)))
    (args.output_dir / "metrics.json").write_text(json.dumps(summary, indent=2))
    out = valid.keys.assign(actual_kw=actual, predicted_kw=predicted, persistence_kw=current)
    out.to_csv(args.output_dir / "validation_predictions.csv.gz", index=False, compression="gzip")
    for item in summary["by_forecast_lead"]:
        m, p = item["model"], item["persistence"]
        rm, rp = item["ramps_model"], item["ramps_persistence"]
        print(f"+{item['minutes_ahead']:>2}m MAE {m['mae_kw']:.0f} vs persist {p['mae_kw']:.0f} "
              f"({100 * (m['mae_kw'] / p['mae_kw'] - 1):+.1f}%) | RMSE {m['rmse_kw']:.0f} vs {p['rmse_kw']:.0f} "
              f"| ramp MAE {rm.get('mae_kw', 0):.0f} vs {rp.get('mae_kw', 0):.0f}")
    h = summary["one_hour_mean"]
    print(f"1h mean MAE {h['model']['mae_kw']:.1f} vs persistence {h['persistence']['mae_kw']:.1f}; "
          f"best_iteration={model.best_iteration}")


if __name__ == "__main__":
    main()
