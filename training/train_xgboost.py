"""Train one horizon-specific XGBoost model on the canonical dataset."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error

from models.xgboost.model import create_model
from preprocessing.forecasting_data import (
    DEFAULT_DAILY_DATA_PATH, DEFAULT_DATA_PATH, HORIZONS, chronological_cutoff,
)
from preprocessing.xgboost_data import make_xgboost_table


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--horizon", choices=HORIZONS, required=True)
    parser.add_argument("--validation-start", help="Optional ISO validation boundary; defaults to chronological 80/20 split")
    parser.add_argument("--training-fraction", type=float, default=0.8,
                        help="Fraction of timestamps for training without an explicit boundary (default: 0.8)")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--future-observed-weather", action="store_true",
                        help="For 1d only, use measured target-day weather (oracle experiment)")
    args = parser.parse_args()
    if not 0 < args.training_fraction < 1:
        parser.error("training-fraction must be strictly between 0 and 1")

    if args.future_observed_weather and args.horizon != "1d":
        parser.error("--future-observed-weather is supported only for horizon 1d")
    table = make_xgboost_table(
        args.horizon, data_path=args.data,
        include_future_observed_weather=args.future_observed_weather,
    )
    validation_start = (
        pd.Timestamp(args.validation_start)
        if args.validation_start
        else chronological_cutoff(table.keys["target_timestamp"], args.training_fraction)
    )
    split = pd.to_datetime(table.keys["target_timestamp"]) < validation_start
    if not split.any() or split.all():
        raise ValueError("validation-start must leave non-empty chronological train and validation sets")
    x_train, y_train = table.features.loc[split], table.target.loc[split]
    x_val, y_val = table.features.loc[~split], table.target.loc[~split]

    model = create_model(early_stopping_rounds=50)
    print(
        f"[xgboost] horizon={args.horizon} train_rows={len(x_train):,} "
        f"validation_rows={len(x_val):,} features={x_train.shape[1]} "
        f"validation_start={validation_start} early_stopping_rounds=50",
        flush=True,
    )
    model.fit(x_train, y_train, eval_set=[(x_val, y_val)], verbose=100)
    prediction = model.predict(x_val)
    baseline_columns = ["active_power_kw"]
    if "active_power_kw_lag_7" in x_val:
        baseline_columns.append("active_power_kw_lag_7")
    comparison_mask = x_val[baseline_columns].notna().all(axis=1)
    comparison_target = y_val.loc[comparison_mask]
    comparison_prediction = prediction[comparison_mask.to_numpy()]
    comparison = {
        "samples": int(comparison_mask.sum()),
        "xgboost": {
            "mae_kw": float(mean_absolute_error(comparison_target, comparison_prediction)),
            "rmse_kw": float(np.sqrt(mean_squared_error(comparison_target, comparison_prediction))),
        },
        "persistence_from_origin": {
            "mae_kw": float(mean_absolute_error(
                comparison_target, x_val.loc[comparison_mask, "active_power_kw"]
            )),
            "rmse_kw": float(np.sqrt(mean_squared_error(
                comparison_target, x_val.loc[comparison_mask, "active_power_kw"]
            ))),
        },
    }
    if "active_power_kw_lag_7" in x_val:
        comparison["same_weekday_previous_week"] = {
            "mae_kw": float(mean_absolute_error(
                comparison_target, x_val.loc[comparison_mask, "active_power_kw_lag_7"]
            )),
            "rmse_kw": float(np.sqrt(mean_squared_error(
                comparison_target, x_val.loc[comparison_mask, "active_power_kw_lag_7"]
            ))),
        }
    default_name = (
        f"xgboost_{args.horizon}_future_weather" if args.future_observed_weather
        else f"xgboost_{args.horizon}"
    )
    out = args.output_dir or Path("models") / default_name
    out.mkdir(parents=True, exist_ok=True)
    model.save_model(out / "model.json")
    summary = {
        "model": "xgboost", "horizon": args.horizon,
        "validation_start": validation_start.isoformat(),
        "train_rows": int(split.sum()), "validation_rows": int((~split).sum()),
        "mae_kw": float(mean_absolute_error(y_val, prediction)),
        "rmse_kw": float(np.sqrt(mean_squared_error(y_val, prediction))),
        "baseline_comparison_same_rows": comparison,
        "future_observed_weather": args.future_observed_weather,
        "data": str(DEFAULT_DAILY_DATA_PATH if args.future_observed_weather else args.data),
        "by_forecast_lead": [],
        "features": list(table.features.columns),
    }
    validation_keys = table.keys.loc[~split].reset_index(drop=True)
    for lead in sorted(validation_keys["forecast_lead"].unique()):
        lead_mask = validation_keys["forecast_lead"].eq(lead).to_numpy()
        lead_actual = y_val.to_numpy()[lead_mask]
        lead_prediction = prediction[lead_mask]
        lead_persistence = x_val.loc[lead_mask, "active_power_kw"].to_numpy()
        persistence_valid = np.isfinite(lead_persistence)
        summary["by_forecast_lead"].append({
            "forecast_lead": int(lead),
            "target_minutes_ahead": int(
                (pd.to_datetime(validation_keys.loc[lead_mask, "target_timestamp"])
                 - pd.to_datetime(validation_keys.loc[lead_mask, "timestamp"])).dt.total_seconds().iloc[0] / 60
            ),
            "samples": int(lead_mask.sum()),
            "mae_kw": float(mean_absolute_error(lead_actual, lead_prediction)),
            "rmse_kw": float(np.sqrt(mean_squared_error(lead_actual, lead_prediction))),
            "origin_persistence_samples": int(persistence_valid.sum()),
            "origin_persistence_mae_kw": (
                float(mean_absolute_error(lead_actual[persistence_valid], lead_persistence[persistence_valid]))
                if persistence_valid.any() else None
            ),
            "origin_persistence_rmse_kw": (
                float(np.sqrt(mean_squared_error(lead_actual[persistence_valid], lead_persistence[persistence_valid])))
                if persistence_valid.any() else None
            ),
        })
    (out / "metrics.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    validation_rows = validation_keys.copy()
    validation_rows["actual_kw"] = y_val.to_numpy()
    validation_rows["predicted_kw"] = prediction
    validation_rows["origin_power_kw"] = x_val["active_power_kw"].to_numpy()
    if "active_power_kw_lag_7" in x_val:
        validation_rows["power_lag_7_kw"] = x_val["active_power_kw_lag_7"].to_numpy()
    validation_rows.to_csv(out / "validation_predictions.csv.gz", index=False, compression="gzip")
    print(json.dumps({key: value for key, value in summary.items() if key != "features"}, indent=2))
    print(f"[xgboost] best_iteration={model.best_iteration} model_saved={out / 'model.json'}", flush=True)


if __name__ == "__main__":
    main()
