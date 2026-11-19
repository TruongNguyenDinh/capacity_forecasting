"""Run a saved LSTM on validation windows and show actual/predicted plots."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import joblib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch
from sklearn.metrics import mean_absolute_error
from torch.utils.data import DataLoader

from models.lstm.model import build_lstm
from preprocessing.forecasting_data import DEFAULT_DATA_PATH, HORIZONS
from preprocessing.lstm_data import prepare_lstm_data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("horizon", nargs="?", choices=HORIZONS, default="15m")
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    parser.add_argument("--batch-size", type=int, default=512)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--turbine", type=int, help="Plot only one turbine; defaults to all turbines")
    parser.add_argument("--days", type=int, default=7, help="Recent days shown in each turbine panel")
    args = parser.parse_args()
    if args.batch_size < 1 or args.workers < 0 or args.days < 1:
        parser.error("batch-size and days must be positive; workers cannot be negative")

    model_dir = args.model_dir or Path("models") / f"lstm_{args.horizon}"
    checkpoint_path = model_dir / "best_model.pt"
    metadata_path = model_dir / "metrics.json"
    scaler_paths = [model_dir / "feature_scaler.joblib", model_dir / "target_scaler.joblib"]
    missing = [str(path) for path in [checkpoint_path, metadata_path, *scaler_paths] if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Missing model artifacts: {', '.join(missing)}")

    run_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    future_observed_weather = bool(run_metadata.get("future_observed_weather", False))
    complete_daily_data = bool(run_metadata.get("complete_daily_data", future_observed_weather))
    cutoff = run_metadata.get("training_cutoff")
    if not cutoff:
        raise ValueError(f"No training_cutoff found in {metadata_path}")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    checkpoint = torch.load(checkpoint_path, map_location=device, weights_only=True)
    if checkpoint.get("horizon") != args.horizon:
        raise ValueError(f"Checkpoint horizon {checkpoint.get('horizon')!r} does not match {args.horizon!r}")

    prepared = prepare_lstm_data(
        args.horizon,
        training_cutoff=cutoff,
        encoder_length=checkpoint.get("encoder_length", run_metadata.get("encoder_length")),
        feature_scaler=joblib.load(scaler_paths[0]),
        target_scaler=joblib.load(scaler_paths[1]),
        data_path=args.data,
        future_observed_weather=future_observed_weather,
        complete_daily_data=complete_daily_data,
    )
    if not len(prepared.validation):
        raise ValueError("No validation windows; check the dataset and training cutoff")

    model = build_lstm(args.horizon, input_size=len(checkpoint.get("feature_names", prepared.feature_names))).to(device)
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()
    loader = DataLoader(
        prepared.validation,
        batch_size=args.batch_size,
        shuffle=False,
        num_workers=args.workers,
        pin_memory=device.type == "cuda",
    )
    actual_parts, prediction_parts = [], []
    print(
        f"[plot:lstm] predicting {len(prepared.validation):,} validation windows "
        f"for horizon={args.horizon}, cutoff={cutoff}, device={device}",
        flush=True,
    )
    with torch.inference_mode():
        for batch_index, (features, target) in enumerate(loader, start=1):
            prediction = model(features.to(device, non_blocking=True)).cpu().numpy()
            actual_parts.append(target.numpy())
            prediction_parts.append(prediction)
            if batch_index % 500 == 0 or batch_index == len(loader):
                print(f"[plot:lstm] batches={batch_index}/{len(loader)}", flush=True)

    output_length = HORIZONS[args.horizon].prediction_length
    actual_scaled = np.concatenate(actual_parts).reshape(-1, output_length)
    predicted_scaled = np.concatenate(prediction_parts).reshape(-1, output_length)
    actual = prepared.target_scaler.inverse_transform(actual_scaled.reshape(-1, 1)).reshape(actual_scaled.shape)
    predicted = prepared.target_scaler.inverse_transform(predicted_scaled.reshape(-1, 1)).reshape(predicted_scaled.shape)

    series_indices, end_indices = prepared.validation.windows.T
    turbine_by_sample = prepared.validation.turbine_ids[series_indices]
    origins = np.empty(len(end_indices), dtype="datetime64[ns]")
    for series_index in np.unique(series_indices):
        mask = series_indices == series_index
        origins[mask] = prepared.validation.timestamps[int(series_index)][end_indices[mask]]
    origin_times = pd.to_datetime(origins)
    spec = HORIZONS[args.horizon]
    if args.horizon == "15m":
        target_times = np.repeat(origin_times + pd.Timedelta(minutes=15), output_length)
    else:
        offsets = pd.to_timedelta(np.arange(1, output_length + 1) * pd.Timedelta(spec.cadence))
        target_times = (origin_times.to_numpy()[:, None] + offsets.to_numpy()[None, :]).reshape(-1)
    predictions = pd.DataFrame({
        "turbine": np.repeat(turbine_by_sample, output_length),
        "target_timestamp": target_times,
        "actual_kw": actual.reshape(-1),
        "predicted_kw": predicted.reshape(-1),
    })

    turbines = sorted(predictions["turbine"].unique())
    if args.turbine is not None:
        if args.turbine not in turbines:
            raise ValueError(f"Turbine {args.turbine} has no validation predictions")
        turbines = [args.turbine]

    columns = 4 if len(turbines) > 1 else 1
    rows = math.ceil(len(turbines) / columns)
    fig, axes = plt.subplots(rows, columns, figsize=(5.2 * columns, 3.2 * rows), squeeze=False)
    for axis, turbine in zip(axes.flat, turbines):
        unit = predictions.loc[predictions["turbine"] == turbine].sort_values("target_timestamp")
        end_time = unit["target_timestamp"].max()
        recent = unit.loc[unit["target_timestamp"] >= end_time - pd.Timedelta(days=args.days)]
        mae = mean_absolute_error(unit["actual_kw"], unit["predicted_kw"])
        axis.plot(recent["target_timestamp"], recent["actual_kw"], label="Actual", linewidth=0.9)
        axis.plot(recent["target_timestamp"], recent["predicted_kw"], label="Predicted", linewidth=0.9)
        axis.set_title(f"Turbine {turbine:02d} | MAE {mae:.1f} kW")
        axis.set_ylabel("Active power (kW)")
        axis.tick_params(axis="x", rotation=25, labelsize=8)
        axis.grid(alpha=0.2)
    for axis in list(axes.flat)[len(turbines):]:
        axis.set_visible(False)
    axes.flat[0].legend(loc="upper left")
    fig.suptitle(
        f"LSTM {args.horizon} validation forecasts | last {args.days} days per turbine\n"
        f"Cutoff: {cutoff}"
        + (" | uses target-day observed weather (oracle)" if future_observed_weather else "")
        + " | no files are written",
        fontsize=14,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    plt.show()


if __name__ == "__main__":
    main()
