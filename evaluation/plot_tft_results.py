"""Run a saved TFT on validation windows and show actual/predicted plots."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch
from pytorch_forecasting import TemporalFusionTransformer
from sklearn.metrics import mean_absolute_error

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from preprocessing.forecasting_data import DEFAULT_DATA_PATH, DEFAULT_DAILY_DATA_PATH, HORIZONS
from preprocessing.tft_data import make_tft_validation_dataset, prepare_tft_data


TFT_HORIZONS = ("10m", "1h", "1d", "1w", "15d")


def _move_to_device(value, device: torch.device):
    if torch.is_tensor(value):
        return value.to(device, non_blocking=True)
    if isinstance(value, dict):
        return {key: _move_to_device(item, device) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(_move_to_device(item, device) for item in value)
    if isinstance(value, list):
        return [_move_to_device(item, device) for item in value]
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("horizon", nargs="?", choices=TFT_HORIZONS, default="10m")
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--checkpoint", type=Path, help="Override checkpoint recorded in run.json")
    parser.add_argument("--data", type=Path, help="Override the dataset recorded for training")
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--turbine", type=int, help="Plot one turbine; defaults to all turbines")
    parser.add_argument("--days", type=int, default=7, help="Recent days shown in each turbine panel")
    args = parser.parse_args()
    if args.batch_size < 1 or args.workers < 0 or args.days < 1:
        parser.error("batch-size and days must be positive; workers cannot be negative")

    model_dir = args.model_dir or ROOT / "models" / f"tft_{args.horizon}"
    run_path = model_dir / "run.json"
    if not run_path.is_file():
        raise FileNotFoundError(f"Missing TFT training metadata: {run_path}")
    run_info = json.loads(run_path.read_text(encoding="utf-8"))
    if run_info.get("horizon") != args.horizon:
        raise ValueError(
            f"Training metadata horizon {run_info.get('horizon')!r} does not match {args.horizon!r}"
        )
    cutoff = run_info.get("training_cutoff")
    if not cutoff:
        raise ValueError(f"No training_cutoff found in {run_path}")
    recorded_data = run_info.get("data_path")
    if args.data is not None:
        data_path = args.data
    elif recorded_data:
        data_path = Path(recorded_data)
    elif str(run_info.get("feature_set", "")).startswith("daily_complete_144"):
        data_path = DEFAULT_DAILY_DATA_PATH
    else:
        data_path = DEFAULT_DATA_PATH

    checkpoint_value = args.checkpoint or run_info.get("best_checkpoint")
    if not checkpoint_value:
        candidates = sorted(model_dir.glob("best-*.ckpt"))
        checkpoint_path = candidates[0] if len(candidates) == 1 else None
    else:
        checkpoint_path = Path(checkpoint_value)
        if not checkpoint_path.is_absolute() and not checkpoint_path.is_file():
            checkpoint_path = model_dir / checkpoint_path.name
    if checkpoint_path is None or not checkpoint_path.is_file():
        raise FileNotFoundError(f"TFT checkpoint not found for {model_dir}; train the model first")

    default_encoder_length = 144 if HORIZONS[args.horizon].cadence == "10min" else 30
    prepared = prepare_tft_data(
        args.horizon,
        training_cutoff=cutoff,
        data_path=data_path,
        encoder_length=run_info.get("encoder_length", default_encoder_length),
        include_farm_context=str(run_info.get("feature_set", "")).endswith("farm_context_v1"),
        include_future_observed_weather="future_observed_weather" in str(run_info.get("feature_set", "")),
    )
    validation = make_tft_validation_dataset(prepared)
    if not len(validation):
        raise ValueError("No validation windows; check the dataset and training cutoff")

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = TemporalFusionTransformer.load_from_checkpoint(checkpoint_path, map_location=device)
    model.to(device)
    model.eval()
    loader = validation.to_dataloader(
        train=False, batch_size=args.batch_size, num_workers=args.workers
    )
    spec = HORIZONS[args.horizon]
    timestamp_origin = prepared.frame["timestamp"].min()
    cadence = pd.Timedelta(spec.cadence)
    prediction_parts, actual_parts, turbine_parts, time_parts, origin_time_parts = [], [], [], [], []
    print(
        f"[plot:tft] predicting {len(validation):,} validation windows "
        f"for horizon={args.horizon}, cutoff={cutoff}, device={device}",
        flush=True,
    )
    with torch.inference_mode():
        for batch_index, (x, y) in enumerate(loader, start=1):
            index = validation.x_to_index(x)
            x_device = _move_to_device(x, device)
            output = model(x_device)
            prediction = output.prediction
            if prediction.ndim == 3 and prediction.shape[-1] == 1:
                prediction = prediction.squeeze(-1)
            prediction_array = prediction.detach().cpu().numpy()
            # TFT.forward() rescales its predictions; GroupNormalizer keeps y
            # in the original kW units, so do not inverse-scale y a second time.
            actual_array = y[0].detach().cpu().numpy()
            if prediction_array.ndim == 1:
                prediction_array = prediction_array[:, None]
            if actual_array.ndim == 1:
                actual_array = actual_array[:, None]
            if actual_array.shape != prediction_array.shape:
                raise ValueError(
                    f"TFT target shape {actual_array.shape} does not match prediction shape {prediction_array.shape}"
                )

            turbine_ids = index["turbine_id"].astype(str).str.extract(r"(\d+)$", expand=False)
            if turbine_ids.isna().any():
                raise ValueError("Could not decode turbine IDs from TFT validation index")
            time_indices = pd.to_numeric(index["time_idx"], errors="raise").to_numpy(dtype=np.int64)
            first_target_times = timestamp_origin + pd.to_timedelta(time_indices * cadence)
            prediction_parts.append(prediction_array)
            actual_parts.append(actual_array)
            turbine_parts.append(turbine_ids.to_numpy(dtype=np.int16))
            time_parts.append(first_target_times.to_numpy(dtype="datetime64[ns]"))
            origin_time_parts.append((first_target_times - cadence).to_numpy(dtype="datetime64[ns]"))
            if batch_index % 500 == 0 or batch_index == len(loader):
                print(f"[plot:tft] batches={batch_index}/{len(loader)}", flush=True)

    predicted = np.concatenate(prediction_parts, axis=0)
    actual = np.concatenate(actual_parts, axis=0)
    turbine_by_sample = np.concatenate(turbine_parts)
    first_target_times = np.concatenate(time_parts)
    origin_times = np.concatenate(origin_time_parts)
    steps = predicted.shape[1]
    offsets = pd.to_timedelta(np.arange(steps) * cadence)
    target_times = (first_target_times[:, None] + offsets.to_numpy()[None, :]).reshape(-1)
    predictions = pd.DataFrame({
        "turbine": np.repeat(turbine_by_sample, steps),
        "origin_timestamp": np.repeat(origin_times, steps),
        "target_timestamp": target_times,
        "actual_kw": actual.reshape(-1),
        "predicted_kw": predicted.reshape(-1),
    })
    predictions = predictions.replace([np.inf, -np.inf], np.nan).dropna(
        subset=["actual_kw", "predicted_kw"]
    )
    turbines = sorted(predictions["turbine"].unique())
    if args.turbine is not None:
        if args.turbine not in turbines:
            raise ValueError(f"Turbine {args.turbine} has no validation predictions")
        turbines = [args.turbine]
    if not turbines:
        raise ValueError("No finite TFT validation predictions are available to plot")

    columns = min(4, len(turbines))
    rows = math.ceil(len(turbines) / columns)
    fig, axes = plt.subplots(rows, columns, figsize=(5.2 * columns, 3.2 * rows), squeeze=False)
    for axis, turbine in zip(axes.flat, turbines):
        unit = predictions.loc[predictions["turbine"] == turbine].sort_values("target_timestamp")
        if args.horizon == "1w":
            latest_origin = unit["origin_timestamp"].max()
            unit = unit.loc[unit["origin_timestamp"] == latest_origin]
        end_time = unit["target_timestamp"].max()
        recent = unit.loc[unit["target_timestamp"] >= end_time - pd.Timedelta(days=args.days)]
        mae = mean_absolute_error(recent["actual_kw"], recent["predicted_kw"])
        axis.plot(recent["target_timestamp"], recent["actual_kw"], label="Actual", linewidth=0.9)
        axis.plot(recent["target_timestamp"], recent["predicted_kw"], label="Predicted", linewidth=0.9)
        axis.set_title(f"Turbine {int(turbine):02d} | MAE {mae:.1f} kW")
        axis.set_ylabel("Daily mean active power (kW)" if args.horizon == "1d" else "Active power (kW)")
        axis.tick_params(axis="x", rotation=25, labelsize=8)
        axis.grid(alpha=0.2)
    for axis in list(axes.flat)[len(turbines):]:
        axis.set_visible(False)
    axes.flat[0].legend(loc="upper left")
    fig.suptitle(
        f"TFT {args.horizon} validation forecasts | last {args.days} days per turbine\n"
        f"Cutoff: {cutoff} | "
        f"{'uses target-period observed weather (oracle)' if 'future_observed_weather' in str(run_info.get('feature_set', '')) else 'past observations only'} | no files are written",
        fontsize=14,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    plt.show()


if __name__ == "__main__":
    main()
