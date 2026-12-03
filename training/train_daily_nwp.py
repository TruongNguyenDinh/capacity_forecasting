"""Train the direct multi-lead daily XGBoost model with archived GFS inputs (1d + 1w).

Split (chronological by target day):
  train          target < early_stop_start
  early stopping early_stop_start <= target < validation_start (tuning only)
  validation     target >= validation_start  (untouched; used only for scoring)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from models.xgboost.model import create_model
from preprocessing.daily_nwp_data import make_daily_nwp_table, select_features


def score(actual: np.ndarray, predicted: np.ndarray, capacity_kw: float = 3100.0) -> dict:
    """Per-turbine metrics by default; see ``evaluation.metrics`` for definitions."""
    from evaluation.metrics import point_metrics
    return point_metrics(actual, predicted, capacity_kw)


def save_final(directory: Path, model, feature_names: list[str], info: dict) -> None:
    """Write a production refit. The selection run's holdout metrics (the only
    honest accuracy numbers) are preserved as selection_metrics.json."""
    directory.mkdir(parents=True, exist_ok=True)
    metrics, selection = directory / "metrics.json", directory / "selection_metrics.json"
    if metrics.is_file() and not json.loads(metrics.read_text()).get("final_refit"):
        selection.write_text(metrics.read_text(), encoding="utf-8")
        predictions = directory / "validation_predictions.csv.gz"
        if predictions.is_file():
            predictions.replace(directory / "selection_validation_predictions.csv.gz")
    if not selection.is_file():
        raise FileNotFoundError("Run the selection (holdout) training first so its metrics are kept")
    info["selection_holdout_metrics"] = "selection_metrics.json"
    model.save_model(directory / "model.json")
    (directory / "feature_names.json").write_text(json.dumps(feature_names), encoding="utf-8")
    metrics.write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(f"[final] saved production refit to {directory} (best_iteration={info['best_iteration']})", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validation-start", default="2025-11-09")
    parser.add_argument("--final", action="store_true",
                        help="Production refit: train on everything except the last --early-stop-days, "
                             "which are used for early stopping (and band calibration). No holdout is "
                             "scored; the selection run's holdout metrics are kept in selection_metrics.json.")
    parser.add_argument("--early-stop-days", type=int, default=60)
    parser.add_argument("--objective", default="reg:squarederror")
    parser.add_argument("--output-dir", type=Path, default=Path("models") / "xgboost_daily_nwp")
    parser.add_argument("--feature-set", choices=("v1", "v2"), default="v2",
                        help="v2 (default): no measured-wind/temperature sensor features (live SCADA uses a "
                             "different farm-wide sensor) plus capability/regime features; v1: original set")
    parser.add_argument("--sources", default="ecmwf,icon",
                        help="Extra archived NWP sources besides GFS (comma list; '' for GFS only)")
    parser.add_argument("--max-depth", type=int, default=4)
    parser.add_argument("--performance", action="store_true",
                        help="Add power-curve performance features (small gain in tuning; off by default)")
    parser.add_argument("--min-train-performance", type=float, default=None,
                        help="Optionally drop training target days below this actual/expected ratio "
                             "(hurt tuning MAE; off by default). Validation always keeps every day.")
    args = parser.parse_args()

    sources = tuple(s for s in args.sources.split(",") if s)
    if args.min_train_performance is not None and not args.performance:
        parser.error("--min-train-performance requires --performance")
    if args.final and args.performance:
        parser.error("--final does not support --performance")
    table = None
    if args.final:
        table = make_daily_nwp_table(extra_sources=sources, capability=args.feature_set == "v2")
        validation_start = table.keys["target_timestamp"].max().normalize() + pd.Timedelta(days=1)
    else:
        validation_start = pd.Timestamp(args.validation_start)
    early_start = validation_start - pd.Timedelta(days=args.early_stop_days)
    if table is None:
        table = make_daily_nwp_table(curve_fit_before=early_start if args.performance else None,
                                     extra_sources=sources, capability=args.feature_set == "v2")
    target_day = table.keys["target_timestamp"]
    threshold = args.min_train_performance if args.min_train_performance is not None else -np.inf
    normal = (~(table.target_performance < threshold)).to_numpy()
    train = (target_day < early_start).to_numpy() & normal
    early = ((target_day >= early_start) & (target_day < validation_start)).to_numpy() & normal
    # Validation origins must also be after the boundary so no row straddles it.
    valid = (table.keys["origin"] >= validation_start).to_numpy()

    x, y = table.features[select_features(table.features.columns, args.feature_set)], table.target.to_numpy()
    model = create_model(
        objective=args.objective, n_estimators=3000, learning_rate=0.02, max_depth=args.max_depth,
        min_child_weight=10, subsample=0.8, colsample_bytree=0.7, reg_lambda=5.0,
        early_stopping_rounds=200, eval_metric="mae", base_score=float(y[train].mean()),
    )
    print(f"[daily-nwp] train={train.sum():,} early_stop={early.sum():,} validation={valid.sum():,} "
          f"features={x.shape[1]} train_targets<{early_start.date()} validation_origins>={validation_start.date()}",
          flush=True)
    model.fit(x[train], y[train], eval_set=[(x[early], y[early])], verbose=250)
    if args.final:
        save_final(args.output_dir, model, list(x.columns), {
            "model": "xgboost_daily_nwp", "final_refit": True, "objective": args.objective,
            "nwp_sources": ["gfs", *sources], "feature_set": args.feature_set, "feature_set": args.feature_set,
            "train_targets_before": early_start.isoformat(),
            "early_stop_window": [early_start.isoformat(), validation_start.isoformat()],
            "train_rows": int(train.sum()), "best_iteration": int(model.best_iteration),
        })
        return
    prediction = np.clip(model.predict(x[valid]), 0, 3100)

    keys = table.keys.loc[valid].reset_index(drop=True)
    frame = keys.assign(actual_kw=y[valid], predicted_kw=prediction,
                        persistence_kw=x.loc[valid, "power_d0"].to_numpy(),
                        climatology_kw=x.loc[valid, "power_mean_30"].to_numpy(),
                        target_performance=table.target_performance.loc[valid].to_numpy())
    normal_val = ~(frame.target_performance < 0.6)
    summary = {
        "model": "xgboost_daily_nwp", "objective": args.objective,
        "nwp_sources": ["gfs", *sources], "feature_set": args.feature_set,
        "performance_features": args.performance,
        "min_train_performance": args.min_train_performance,
        "train_rows_dropped_abnormal": int(((target_day < validation_start).to_numpy() & ~normal).sum()),
        "overall_normal_days": score(frame.actual_kw[normal_val], frame.predicted_kw[normal_val]),
        "validation_start": validation_start.isoformat(),
        "early_stop_start": early_start.isoformat(),
        "best_iteration": int(model.best_iteration),
        "nwp_source": "Open-Meteo Previous Runs API, previous_day{lead}",
        "overall": score(frame.actual_kw, frame.predicted_kw),
        "by_forecast_lead": [],
    }
    for lead, group in frame.groupby("forecast_lead"):
        ok = group.persistence_kw.notna()
        summary["by_forecast_lead"].append({
            "forecast_lead": int(lead),
            "model": score(group.actual_kw, group.predicted_kw),
            "persistence_same_rows": score(group.actual_kw[ok], group.persistence_kw[ok]),
            "model_same_rows_as_persistence": score(group.actual_kw[ok], group.predicted_kw[ok]),
        })
    args.output_dir.mkdir(parents=True, exist_ok=True)
    model.save_model(args.output_dir / "model.json")
    (args.output_dir / "feature_names.json").write_text(json.dumps(list(x.columns)), encoding="utf-8")
    (args.output_dir / "metrics.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    frame.to_csv(args.output_dir / "validation_predictions.csv.gz", index=False, compression="gzip")
    print(json.dumps(summary["overall"], indent=1))
    for item in summary["by_forecast_lead"]:
        m, p = item["model_same_rows_as_persistence"], item["persistence_same_rows"]
        print(f"lead {item['forecast_lead']}: model MAE {m['mae_kw']:.0f} vs persistence {p['mae_kw']:.0f} "
              f"| peak MAE {m['peak_days_mae_kw']:.0f} vs {p['peak_days_mae_kw']:.0f} "
              f"| std_ratio {m['std_ratio']:.2f}")
    print(f"[daily-nwp] saved {args.output_dir}", flush=True)


if __name__ == "__main__":
    main()
