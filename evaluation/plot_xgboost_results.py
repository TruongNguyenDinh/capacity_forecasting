"""Plot XGBoost validation predictions against actual power and simple baselines."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error
from xgboost import XGBRegressor

from preprocessing.forecasting_data import DEFAULT_DATA_PATH, HORIZONS
from preprocessing.xgboost_data import make_xgboost_table


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("horizon", nargs="?", choices=HORIZONS, default="1d")
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    parser.add_argument("--days", type=int, default=30, help="Recent validation days displayed (default: 30)")
    parser.add_argument("--turbine", type=int, help="Plot one turbine; defaults to every turbine")
    args = parser.parse_args()
    if args.days < 1:
        parser.error("days must be positive")

    model_dir = args.model_dir or Path("models") / f"xgboost_{args.horizon}"
    model_path = model_dir / "model.json"
    metrics_path = model_dir / "metrics.json"
    missing = [str(path) for path in (model_path, metrics_path) if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Missing model artifacts: {', '.join(missing)}")

    metadata = json.loads(metrics_path.read_text(encoding="utf-8"))
    validation_start = pd.Timestamp(metadata["validation_start"])
    prediction_path = model_dir / "validation_predictions.csv.gz"
    if prediction_path.is_file():
        frame = pd.read_csv(prediction_path, compression="infer", parse_dates=["timestamp", "target_timestamp"])
        frame["previous_day_kw"] = frame["origin_power_kw"]
        if "power_lag_7_kw" in frame:
            frame["previous_week_kw"] = frame["power_lag_7_kw"]
    else:
        table = make_xgboost_table(
            args.horizon, data_path=args.data,
            include_future_observed_weather=bool(metadata.get("future_observed_weather", False)),
        )
        validation_mask = pd.to_datetime(table.keys["target_timestamp"]) >= validation_start
        if not validation_mask.any():
            raise ValueError(f"No validation rows found at or after {validation_start}")
        x_val = table.features.loc[validation_mask]
        actual = table.target.loc[validation_mask].to_numpy()
        keys = table.keys.loc[validation_mask].reset_index(drop=True)
        model = XGBRegressor()
        model.load_model(model_path)
        predictions = model.predict(x_val)
        frame = keys.copy()
        frame["actual_kw"] = actual
        frame["predicted_kw"] = predictions
        frame["previous_day_kw"] = x_val["active_power_kw"].to_numpy()
        if "active_power_kw_lag_7" in x_val:
            frame["previous_week_kw"] = x_val["active_power_kw_lag_7"].to_numpy()

    turbines = sorted(frame["turbine"].unique())
    if args.turbine is not None:
        if args.turbine not in turbines:
            raise ValueError(f"Turbine {args.turbine} has no validation predictions")
        turbines = [args.turbine]

    columns = 4 if len(turbines) > 1 else 1
    rows = math.ceil(len(turbines) / columns)
    fig, axes = plt.subplots(rows, columns, figsize=(5.2 * columns, 3.3 * rows), squeeze=False)
    for axis, turbine in zip(axes.flat, turbines):
        unit = frame.loc[frame["turbine"] == turbine].sort_values("target_timestamp")
        end_time = unit["target_timestamp"].max()
        recent = unit.loc[unit["target_timestamp"] >= end_time - pd.Timedelta(days=args.days)]
        mae = mean_absolute_error(unit["actual_kw"], unit["predicted_kw"])
        axis.plot(recent["target_timestamp"], recent["actual_kw"], label="Actual", linewidth=1.1)
        axis.plot(recent["target_timestamp"], recent["predicted_kw"], label="XGBoost", linewidth=1.1)
        for column, label in (("previous_day_kw", "Origin value"), ("previous_week_kw", "Seasonal lag")):
            if column not in recent:
                continue
            baseline = recent.dropna(subset=[column])
            if not baseline.empty:
                axis.plot(baseline["target_timestamp"], baseline[column], label=label,
                          linewidth=0.8, alpha=0.75)
        axis.set_title(f"Turbine {turbine:02d} | validation MAE {mae:.1f} kW")
        axis.set_ylabel("Daily mean power (kW)" if args.horizon == "1d" else "Power (kW)")
        axis.tick_params(axis="x", rotation=25, labelsize=8)
        axis.grid(alpha=0.2)
    for axis in list(axes.flat)[len(turbines):]:
        axis.set_visible(False)
    axes.flat[0].legend(loc="upper left", fontsize=8)
    fig.suptitle(
        f"XGBoost {args.horizon} validation | recent {args.days} days per turbine\n"
        f"Validation starts: {validation_start}"
        + (" | target-day observed weather (oracle)" if metadata.get("future_observed_weather") else "")
        + " | plot is shown only; no files are written",
        fontsize=14,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    plt.show()


if __name__ == "__main__":
    main()
