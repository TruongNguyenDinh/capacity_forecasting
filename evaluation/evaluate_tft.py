"""Evaluate a saved TFT checkpoint on its chronological validation split."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from pytorch_forecasting import TemporalFusionTransformer
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from torch.utils.data import DataLoader

# Allow both `python -m evaluation.evaluate_tft` from the repository root and
# `python evaluate_tft.py` from inside evaluation/.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from preprocessing.forecasting_data import DEFAULT_DATA_PATH, DEFAULT_DAILY_DATA_PATH, HORIZONS
from preprocessing.tft_data import make_tft_validation_dataset, prepare_tft_data


TFT_HORIZONS = ("10m", "1h", "1d", "1w", "15d")


def regression_metrics(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float | int | None]:
    valid = np.isfinite(actual) & np.isfinite(predicted)
    actual = actual[valid]
    predicted = predicted[valid]
    if not actual.size:
        return {
            "samples": 0, "mae_kw": None, "rmse_kw": None, "r2": None,
            "bias_kw": None, "wape_percent": None, "smape_percent": None,
        }

    errors = predicted - actual
    denominator = np.abs(actual).sum()
    smape_denominator = np.abs(actual) + np.abs(predicted)
    valid_smape = smape_denominator > 0
    return {
        "samples": int(actual.size),
        "mae_kw": float(mean_absolute_error(actual, predicted)),
        "rmse_kw": float(np.sqrt(mean_squared_error(actual, predicted))),
        "r2": float(r2_score(actual, predicted)) if actual.size > 1 else None,
        "bias_kw": float(errors.mean()),
        "wape_percent": float(np.abs(errors).sum() / denominator * 100) if denominator else None,
        "smape_percent": float(
            (2 * np.abs(errors[valid_smape]) / smape_denominator[valid_smape]).mean() * 100
        ) if valid_smape.any() else None,
    }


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


def _resolve_checkpoint(model_dir: Path, run_info: dict, override: Path | None) -> Path:
    if override is not None:
        checkpoint = override
        if not checkpoint.is_absolute() and not checkpoint.is_file():
            checkpoint = model_dir / checkpoint
    else:
        saved_path = run_info.get("best_checkpoint")
        checkpoint = Path(saved_path) if saved_path else Path()
        if not saved_path:
            candidates = sorted(model_dir.glob("best-*.ckpt"))
            if len(candidates) == 1:
                checkpoint = candidates[0]
        elif not checkpoint.is_absolute() and not checkpoint.is_file():
            checkpoint = model_dir / checkpoint.name

    if not checkpoint.is_file():
        raise FileNotFoundError(
            f"TFT checkpoint not found: {checkpoint}. Train the model first or pass --checkpoint."
        )
    return checkpoint


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("horizon", nargs="?", choices=TFT_HORIZONS, default="10m")
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--checkpoint", type=Path, help="Override checkpoint recorded in run.json")
    parser.add_argument("--data", type=Path, help="Override the dataset recorded for training")
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--save-predictions", action="store_true")
    args = parser.parse_args()
    if args.batch_size < 1 or args.workers < 0:
        parser.error("batch-size must be positive and workers cannot be negative")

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
    checkpoint_path = _resolve_checkpoint(model_dir, run_info, args.checkpoint)
    recorded_data = run_info.get("data_path")
    if args.data is not None:
        data_path = args.data
    elif recorded_data:
        data_path = Path(recorded_data)
    elif str(run_info.get("feature_set", "")).startswith("daily_complete_144"):
        data_path = DEFAULT_DAILY_DATA_PATH
    else:
        data_path = DEFAULT_DATA_PATH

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
        raise ValueError("No validation windows were created; check the dataset and training cutoff")

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = TemporalFusionTransformer.load_from_checkpoint(checkpoint_path, map_location=device)
    model.to(device)
    model.eval()
    loader = validation.to_dataloader(
        train=False, batch_size=args.batch_size, num_workers=args.workers
    )
    spec = HORIZONS[args.horizon]
    forecast_steps = spec.prediction_length
    print(
        f"[evaluate:tft] split=validation cutoff={cutoff} windows={len(validation):,} "
        f"batch_size={args.batch_size} device={device} checkpoint={checkpoint_path}",
        flush=True,
    )

    actual_parts: list[np.ndarray] = []
    predicted_parts: list[np.ndarray] = []
    turbine_parts: list[np.ndarray] = []
    first_target_time_parts: list[np.ndarray] = []
    timestamp_origin = prepared.frame["timestamp"].min()
    cadence = pd.Timedelta(spec.cadence)
    with torch.inference_mode():
        for batch_index, (x, y) in enumerate(loader, start=1):
            index = validation.x_to_index(x)
            x_device = _move_to_device(x, device)
            output = model(x_device)
            predicted = output.prediction
            if predicted.ndim == 3 and predicted.shape[-1] == 1:
                predicted = predicted.squeeze(-1)

            # TFT.forward() returns predictions rescaled to kW. GroupNormalizer
            # leaves the validation target in kW, so inverse-scaling it again
            # would inflate actual values by the turbine's scale factor.
            actual_array = y[0].detach().cpu().numpy()
            predicted_array = predicted.detach().cpu().numpy()
            if actual_array.ndim == 1:
                actual_array = actual_array[:, None]
            if predicted_array.ndim == 1:
                predicted_array = predicted_array[:, None]
            if actual_array.shape != predicted_array.shape:
                raise ValueError(
                    f"TFT target shape {actual_array.shape} does not match prediction shape {predicted_array.shape}"
                )

            turbine_text = index["turbine_id"].astype(str)
            turbine_ids = turbine_text.str.extract(r"(\d+)$", expand=False)
            if turbine_ids.isna().any():
                raise ValueError("Could not decode turbine IDs from TFT validation index")
            first_target_idx = pd.to_numeric(index["time_idx"], errors="raise").to_numpy(dtype=np.int64)
            first_target_times = (
                timestamp_origin + pd.to_timedelta(first_target_idx * cadence)
            ).to_numpy(dtype="datetime64[ns]")

            actual_parts.append(actual_array)
            predicted_parts.append(predicted_array)
            turbine_parts.append(turbine_ids.to_numpy(dtype=np.int16))
            first_target_time_parts.append(first_target_times)
            if batch_index % 500 == 0 or batch_index == len(loader):
                print(f"[evaluate:tft] batches={batch_index}/{len(loader)}", flush=True)

    actual = np.concatenate(actual_parts, axis=0)
    predicted = np.concatenate(predicted_parts, axis=0)
    turbine_by_sample = np.concatenate(turbine_parts)
    first_target_times = np.concatenate(first_target_time_parts)
    if actual.shape[1] != forecast_steps:
        raise ValueError(
            f"Checkpoint returned {actual.shape[1]} steps; expected {forecast_steps} for {args.horizon}"
        )

    report = {
        "model": "tft",
        "horizon": args.horizon,
        "evaluation_split": "validation_used_for_early_stopping",
        "training_cutoff": cutoff,
        "feature_set": run_info.get("feature_set", "legacy"),
        "future_observed_weather": "future_observed_weather" in str(run_info.get("feature_set", "")),
        "windows": int(actual.shape[0]),
        "forecast_steps": forecast_steps,
        "overall": regression_metrics(actual.ravel(), predicted.ravel()),
        "by_forecast_step": [
            {"step": step + 1, **regression_metrics(actual[:, step], predicted[:, step])}
            for step in range(forecast_steps)
        ],
        "by_turbine": [],
        "checkpoint": str(checkpoint_path),
        "data": str(prepared.data_path),
    }
    for turbine in np.unique(turbine_by_sample):
        mask = turbine_by_sample == turbine
        report["by_turbine"].append({
            "turbine": int(turbine),
            **regression_metrics(actual[mask].ravel(), predicted[mask].ravel()),
        })

    report_path = model_dir / "evaluation_metrics.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    print(f"[evaluate:tft] metrics_saved={report_path}", flush=True)

    if args.save_predictions:
        rows = np.arange(actual.shape[0])
        offsets = pd.to_timedelta(np.arange(forecast_steps) * cadence)
        target_times = (
            first_target_times[:, None] + offsets.to_numpy()[None, :]
        ).reshape(-1)
        prediction_frame = pd.DataFrame({
            "sample_index": np.repeat(rows, forecast_steps),
            "turbine": np.repeat(turbine_by_sample, forecast_steps),
            "origin_timestamp": np.repeat(
                pd.to_datetime(first_target_times) - cadence, forecast_steps
            ),
            "target_timestamp": target_times,
            "forecast_step": np.tile(np.arange(1, forecast_steps + 1), actual.shape[0]),
            "actual_kw": actual.reshape(-1),
            "predicted_kw": predicted.reshape(-1),
        })
        prediction_path = model_dir / "validation_predictions.csv.gz"
        prediction_frame.to_csv(prediction_path, index=False, compression="gzip")
        print(f"[evaluate:tft] predictions_saved={prediction_path}", flush=True)


if __name__ == "__main__":
    main()
