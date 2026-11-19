"""Evaluate a saved LSTM checkpoint on its chronological validation split."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import torch
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from torch.utils.data import DataLoader

from models.lstm.model import build_lstm
from preprocessing.forecasting_data import DEFAULT_DATA_PATH, HORIZONS
from preprocessing.lstm_data import prepare_lstm_data


def regression_metrics(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float | int | None]:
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
        "smape_percent": float((2 * np.abs(errors[valid_smape]) / smape_denominator[valid_smape]).mean() * 100)
        if valid_smape.any() else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("horizon", nargs="?", choices=HORIZONS, default="15m")
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    parser.add_argument("--batch-size", type=int, default=512)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--save-predictions", action="store_true")
    args = parser.parse_args()
    if args.batch_size < 1 or args.workers < 0:
        parser.error("batch-size must be positive and workers cannot be negative")
    model_dir = args.model_dir or Path("models") / f"lstm_{args.horizon}"
    checkpoint_path = model_dir / "best_model.pt"
    metrics_path = model_dir / "metrics.json"
    required_paths = [checkpoint_path, metrics_path, model_dir / "feature_scaler.joblib",
                      model_dir / "target_scaler.joblib"]
    missing = [str(path) for path in required_paths if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Missing model artifacts: {', '.join(missing)}")

    run_info = json.loads(metrics_path.read_text(encoding="utf-8"))
    future_observed_weather = bool(run_info.get("future_observed_weather", False))
    complete_daily_data = bool(run_info.get("complete_daily_data", future_observed_weather))
    nonnegative_keep_high_power = bool(run_info.get("nonnegative_keep_high_power", False))
    cutoff = run_info.get("training_cutoff")
    if not cutoff:
        raise ValueError(f"No training_cutoff found in {metrics_path}")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    checkpoint = torch.load(checkpoint_path, map_location=device, weights_only=True)
    if checkpoint.get("horizon") != args.horizon:
        raise ValueError(f"Checkpoint horizon {checkpoint.get('horizon')!r} does not match {args.horizon!r}")
    feature_scaler = joblib.load(model_dir / "feature_scaler.joblib")
    target_scaler = joblib.load(model_dir / "target_scaler.joblib")
    prepared = prepare_lstm_data(
        args.horizon,
        training_cutoff=cutoff,
        encoder_length=checkpoint.get("encoder_length", run_info.get("encoder_length")),
        feature_scaler=feature_scaler,
        target_scaler=target_scaler,
        data_path=args.data,
        future_observed_weather=future_observed_weather,
        complete_daily_data=complete_daily_data,
        nonnegative_keep_high_power=nonnegative_keep_high_power,
    )
    if not len(prepared.validation):
        raise ValueError("No validation windows were created; check the dataset and training cutoff")

    model = build_lstm(args.horizon, input_size=len(checkpoint.get("feature_names", prepared.feature_names))).to(device)
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()
    output_length = HORIZONS[args.horizon].prediction_length
    print(
        f"[evaluate:lstm] split=validation cutoff={cutoff} windows={len(prepared.validation):,} "
        f"batch_size={args.batch_size} device={device} checkpoint={checkpoint_path}",
        flush=True,
    )
    loader = DataLoader(
        prepared.validation,
        batch_size=args.batch_size,
        shuffle=False,
        num_workers=args.workers,
        pin_memory=device.type == "cuda",
    )
    actual_parts, prediction_parts = [], []
    with torch.inference_mode():
        for batch_index, (features, target) in enumerate(loader, start=1):
            prediction = model(features.to(device, non_blocking=True)).cpu().numpy()
            actual_parts.append(target.numpy())
            prediction_parts.append(prediction)
            if batch_index % 500 == 0 or batch_index == len(loader):
                print(f"[evaluate:lstm] batches={batch_index}/{len(loader)}", flush=True)

    actual_scaled = np.concatenate(actual_parts).reshape(-1, output_length)
    predicted_scaled = np.concatenate(prediction_parts).reshape(-1, output_length)
    actual = target_scaler.inverse_transform(
        actual_scaled.reshape(-1, 1)
    ).reshape(actual_scaled.shape)
    predicted = target_scaler.inverse_transform(
        predicted_scaled.reshape(-1, 1)
    ).reshape(predicted_scaled.shape)
    series_indices, end_indices = prepared.validation.windows.T
    turbine_by_sample = prepared.validation.turbine_ids[series_indices]
    origin_times = np.empty(len(end_indices), dtype="datetime64[ns]")
    for series_index in np.unique(series_indices):
        mask = series_indices == series_index
        origin_times[mask] = prepared.validation.timestamps[int(series_index)][end_indices[mask]]
    evaluation_steps = output_length

    report = {
        "model": "lstm",
        "horizon": args.horizon,
        "evaluation_split": "validation_used_for_early_stopping",
        "training_cutoff": cutoff,
        "windows": int(actual.shape[0]),
        "forecast_steps": evaluation_steps,
        "overall": regression_metrics(actual.ravel(), predicted.ravel()),
        "by_forecast_step": [
            {"step": step + 1, **regression_metrics(actual[:, step], predicted[:, step])}
            for step in range(evaluation_steps)
        ],
        "by_turbine": [],
        "checkpoint": str(checkpoint_path),
        "data": str(prepared.data_path),
        "future_observed_weather": future_observed_weather,
        "complete_daily_data": complete_daily_data,
        "nonnegative_keep_high_power": nonnegative_keep_high_power,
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
    print(f"[evaluate:lstm] metrics_saved={report_path}", flush=True)

    if args.save_predictions:
        rows = np.arange(actual.shape[0])
        spec = HORIZONS[args.horizon]
        origin_timestamps = pd.to_datetime(origin_times)
        lead_values = np.tile(np.arange(1, evaluation_steps + 1), actual.shape[0])
        if args.horizon == "15m":
            target_times = np.repeat(origin_timestamps + pd.Timedelta(minutes=15), output_length)
        else:
            offsets = pd.to_timedelta(np.arange(1, output_length + 1) * pd.Timedelta(spec.cadence))
            target_times = (origin_timestamps.to_numpy()[:, None] + offsets.to_numpy()[None, :]).reshape(-1)
        columns = {
            "sample_index": np.repeat(rows, evaluation_steps),
            "turbine": np.repeat(turbine_by_sample, evaluation_steps),
            "origin_timestamp": np.repeat(origin_timestamps, evaluation_steps),
            "target_timestamp": target_times,
            "forecast_step": lead_values,
            "actual_kw": actual.reshape(-1),
            "predicted_kw": predicted.reshape(-1),
        }
        prediction_path = model_dir / "validation_predictions.csv.gz"
        pd.DataFrame(columns).to_csv(prediction_path, index=False, compression="gzip")
        print(f"[evaluate:lstm] predictions_saved={prediction_path}", flush=True)

if __name__ == "__main__":
    main()
