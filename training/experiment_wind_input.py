"""Compare power forecasts with and without a causally predicted wind-speed input.

The canonical files live in the original checkout in this worktree experiment;
they are read-only inputs and are never copied or modified.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error
from xgboost import XGBRegressor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from preprocessing.forecasting_data import chronological_cutoff
from preprocessing.xgboost_data import _load_complete_daily_panel, make_xgboost_table


SOURCE_ROOT = Path(os.environ.get("CAPACITY_FORECASTING_DATA_ROOT", ROOT.parent / "capacity_forecasting"))
DAILY_DATA = SOURCE_ROOT / "dataset/final/wind_turbine_daily.csv.gz"
TEN_MINUTE_DATA = SOURCE_ROOT / "dataset/final/wind_turbine_10min.csv.gz"
WIND_FEATURES = [
    "wind_speed_m_s",
    "temperature_c",
    "wind_direction_sin",
    "wind_direction_cos",
    "hour_sin",
    "hour_cos",
    "weekday_sin",
    "weekday_cos",
    "dayofyear_sin",
    "dayofyear_cos",
    "forecast_lead_minutes",
    *[f"wind_speed_lag_{lag}" for lag in (1, 2, 3, 7, 14, 30)],
    *[f"wind_speed_mean_{window}" for window in (3, 7, 14, 30)],
    *[f"wind_direction_sin_lag_{lag}" for lag in (1, 3, 7, 14)],
    *[f"wind_direction_cos_lag_{lag}" for lag in (1, 3, 7, 14)],
    *[f"turbine_{turbine}" for turbine in range(1, 17)],
]


def make_wind_table(horizon: str, power_keys: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """Make future-wind targets with only weather observations available at origin."""
    panel = _load_complete_daily_panel(DAILY_DATA)
    panel = panel.sort_values(["turbine", "timestamp"], kind="stable").copy()
    groups = panel.groupby("turbine", sort=False)
    for lag in (1, 2, 3, 7, 14, 30):
        panel[f"wind_speed_lag_{lag}"] = groups["wind_speed_m_s"].shift(lag)
    for window in (3, 7, 14, 30):
        panel[f"wind_speed_mean_{window}"] = groups["wind_speed_m_s"].transform(
            lambda values: values.rolling(window, min_periods=max(1, window // 2)).mean()
        )
    for lag in (1, 3, 7, 14):
        panel[f"wind_direction_sin_lag_{lag}"] = groups["wind_direction_sin"].shift(lag)
        panel[f"wind_direction_cos_lag_{lag}"] = groups["wind_direction_cos"].shift(lag)

    turbine_codes = pd.get_dummies(panel["turbine"].astype(str), prefix="turbine", dtype=np.float32)
    for turbine in range(1, 17):
        name = f"turbine_{turbine}"
        panel[name] = turbine_codes[name] if name in turbine_codes else 0.0

    origin = power_keys[["timestamp", "target_timestamp", "turbine", "forecast_lead"]].copy()
    origin["timestamp"] = pd.to_datetime(origin["timestamp"])
    origin["target_timestamp"] = pd.to_datetime(origin["target_timestamp"])
    panel["timestamp"] = pd.to_datetime(panel["timestamp"])
    origin = origin.merge(panel, on=["timestamp", "turbine"], how="left", validate="many_to_one")
    origin["forecast_lead_minutes"] = (
        (origin["target_timestamp"] - origin["timestamp"]).dt.total_seconds() / 60
    ).astype(np.float32)
    future = panel[["timestamp", "turbine", "wind_speed_m_s"]].rename(
        columns={"timestamp": "target_timestamp", "wind_speed_m_s": "future_wind_speed_m_s"}
    )
    origin = origin.merge(
        future, on=["target_timestamp", "turbine"], how="left", validate="many_to_one"
    )
    features = origin[WIND_FEATURES].replace([np.inf, -np.inf], np.nan).astype(np.float32)
    target = pd.to_numeric(origin["future_wind_speed_m_s"], errors="coerce").astype(np.float32)
    return features, target


def wind_model() -> XGBRegressor:
    return XGBRegressor(
        n_estimators=350,
        learning_rate=0.035,
        max_depth=5,
        min_child_weight=3,
        subsample=0.9,
        colsample_bytree=0.9,
        objective="reg:squarederror",
        tree_method="hist",
        device="cpu",
        n_jobs=4,
        random_state=42,
    )


def power_model() -> XGBRegressor:
    return XGBRegressor(
        n_estimators=650,
        learning_rate=0.03,
        max_depth=7,
        min_child_weight=2,
        subsample=0.9,
        colsample_bytree=0.9,
        objective="reg:squarederror",
        tree_method="hist",
        device="cpu",
        n_jobs=4,
        random_state=42,
    )


def metrics(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float]:
    return {
        "mae": float(mean_absolute_error(actual, predicted)),
        "rmse": float(np.sqrt(mean_squared_error(actual, predicted))),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--horizon", choices=("1d", "1w"), required=True)
    parser.add_argument("--training-fraction", type=float, default=0.8)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "evaluation/experiments/wind_input")
    args = parser.parse_args()

    table = make_xgboost_table(args.horizon, data_path=TEN_MINUTE_DATA)
    wind_x, wind_y = make_wind_table(args.horizon, table.keys)
    cutoff = chronological_cutoff(table.keys["target_timestamp"], args.training_fraction)
    target_time = pd.to_datetime(table.keys["target_timestamp"])
    train_mask = target_time.lt(cutoff).to_numpy()
    valid_mask = ~train_mask
    wind_valid = wind_y.notna().to_numpy()

    # Generate chronological out-of-fold wind predictions for power-model
    # training so the second model never trains on true future wind values.
    train_positions = np.flatnonzero(train_mask & wind_valid)
    train_dates = target_time.iloc[train_positions]
    unique_dates = pd.Series(train_dates.unique()).sort_values().reset_index(drop=True)
    first_fold = max(1, int(len(unique_dates) * 0.40))
    fold_edges = np.linspace(first_fold, len(unique_dates), num=5, dtype=int)
    oof_wind = np.full(len(table.target), np.nan, dtype=np.float32)
    prior_fold = first_fold
    for fold_end in fold_edges[1:]:
        if fold_end <= prior_fold:
            continue
        block_start = unique_dates.iloc[prior_fold]
        block_end = unique_dates.iloc[min(fold_end, len(unique_dates)) - 1]
        wind_train = train_mask & wind_valid & target_time.lt(block_start).to_numpy()
        wind_block = train_mask & wind_valid & target_time.between(block_start, block_end).to_numpy()
        if wind_train.sum() == 0 or wind_block.sum() == 0:
            prior_fold = fold_end
            continue
        model = wind_model()
        model.fit(wind_x.loc[wind_train], wind_y.loc[wind_train])
        oof_wind[wind_block] = model.predict(wind_x.loc[wind_block]).astype(np.float32)
        prior_fold = fold_end + 1

    # Train the deployed wind model only on weather observations available
    # before validation, then forecast wind for the held-out future dates.
    final_wind_train = train_mask & wind_valid
    valid_positions = np.flatnonzero(valid_mask)
    final_wind = wind_model()
    final_wind.fit(wind_x.loc[final_wind_train], wind_y.loc[final_wind_train])
    valid_wind = final_wind.predict(wind_x.loc[valid_mask]).astype(np.float32)
    oof_wind[valid_mask] = valid_wind

    train_ready = train_mask & np.isfinite(oof_wind)
    valid_ready = valid_mask & np.isfinite(oof_wind) & wind_valid
    if train_ready.sum() == 0 or valid_ready.sum() == 0:
        raise RuntimeError("No aligned training or validation rows remain after causal wind prediction")

    common_valid = table.features.loc[valid_ready].copy()
    common_y = table.target.loc[valid_ready].to_numpy()
    # Both power models use exactly the same rows to make the comparison fair.
    baseline = power_model()
    baseline.fit(table.features.loc[train_ready], table.target.loc[train_ready])
    baseline_prediction = baseline.predict(common_valid)

    added_x = table.features.copy()
    added_x["predicted_future_wind_speed_m_s"] = oof_wind
    augmented = power_model()
    augmented.fit(added_x.loc[train_ready], table.target.loc[train_ready])
    augmented_prediction = augmented.predict(added_x.loc[valid_ready])

    # Wind skill is scored against simple wind persistence on the same valid rows.
    wind_actual = wind_y.loc[valid_ready].to_numpy()
    wind_prediction = oof_wind[valid_ready]
    wind_origin = wind_x.loc[valid_ready, "wind_speed_m_s"].to_numpy()
    origin_valid = np.isfinite(wind_origin)
    wind_scores = {
        "predicted_wind": metrics(wind_actual, wind_prediction),
        "origin_persistence": metrics(wind_actual[origin_valid], wind_origin[origin_valid]),
        "origin_persistence_samples": int(origin_valid.sum()),
        "samples": int(valid_ready.sum()),
    }
    power_scores = {
        "baseline_without_future_wind": metrics(common_y, baseline_prediction),
        "with_out_of_fold_predicted_wind": metrics(common_y, augmented_prediction),
        "samples": int(valid_ready.sum()),
        "mae_change_percent": float(
            (mean_absolute_error(common_y, augmented_prediction)
             / mean_absolute_error(common_y, baseline_prediction) - 1) * 100
        ),
    }

    by_lead = {}
    validation_leads = table.keys.loc[valid_ready, "forecast_lead"].to_numpy()
    for lead in sorted(np.unique(validation_leads)):
        mask = validation_leads == lead
        by_lead[str(int(lead))] = {
            "target_days_ahead": int(lead),
            "samples": int(mask.sum()),
            "baseline": metrics(common_y[mask], baseline_prediction[mask]),
            "with_predicted_wind": metrics(common_y[mask], augmented_prediction[mask]),
        }

    result = {
        "experiment": "two-stage future wind speed input; all validation wind is model-predicted",
        "horizon": args.horizon,
        "cutoff": cutoff.isoformat(),
        "train_power_rows_total": int(train_mask.sum()),
        "train_power_rows_with_out_of_fold_wind": int(train_ready.sum()),
        "validation_power_rows_total": int(valid_mask.sum()),
        "validation_rows_scored": int(valid_ready.sum()),
        "wind_features": WIND_FEATURES,
        "wind_forecast_metrics_m_s": wind_scores,
        "power_metrics_kw": power_scores,
        "power_metrics_by_lead": by_lead,
        "limitations": [
            "Historical data contain measured weather, not archived weather forecast runs.",
            "Wind model evaluation is causal rolling-origin validation but forecasts measured turbine wind from prior daily measurements.",
            "Results are offline validation results, not independent final test-set results.",
        ],
    }
    out = args.output_dir / args.horizon
    out.mkdir(parents=True, exist_ok=True)
    (out / "metrics.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    predictions = table.keys.loc[valid_ready].reset_index(drop=True).copy()
    predictions["actual_power_kw"] = common_y
    predictions["baseline_power_kw"] = baseline_prediction
    predictions["predicted_wind_speed_m_s"] = wind_prediction
    predictions["actual_wind_speed_m_s"] = wind_actual
    predictions["wind_persistence_m_s"] = wind_origin
    predictions["power_with_predicted_wind_kw"] = augmented_prediction
    predictions.to_csv(out / "validation_predictions.csv.gz", index=False, compression="gzip")
    final_wind.save_model(out / "wind_model.json")
    augmented.save_model(out / "power_model_with_wind.json")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
