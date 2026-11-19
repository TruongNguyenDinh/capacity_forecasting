"""Offline evaluation of a last-ramp correction; never changes production artifacts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import joblib
import numpy as np
import torch
from sklearn.metrics import mean_absolute_error, mean_squared_error
from torch.utils.data import DataLoader

from models.lstm.model import build_lstm
from preprocessing.forecasting_data import DEFAULT_DATA_PATH
from preprocessing.lstm_data import prepare_lstm_data

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_MODEL = ROOT / "models/lstm_10m"
EXPERIMENT_DIR = ROOT / "models/lstm_10m_ramp_experiment"


def metrics(actual, predicted):
    return {
        "samples": int(len(actual)),
        "mae_kw": float(mean_absolute_error(actual, predicted)),
        "rmse_kw": float(np.sqrt(mean_squared_error(actual, predicted))),
        "bias_kw": float(np.mean(predicted - actual)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alpha", type=float, default=0.5,
                        help="Fraction of the most recent 10-minute power change added to LSTM")
    parser.add_argument("--ramp-threshold-kw", type=float, default=300,
                        help="Absolute target change used to define a high-ramp validation sample")
    parser.add_argument("--batch-size", type=int, default=2048)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    args = parser.parse_args()
    if not 0 <= args.alpha <= 1 or args.ramp_threshold_kw <= 0 or args.batch_size < 1:
        parser.error("alpha must be 0..1; threshold and batch size must be positive")

    run = json.loads((PRODUCTION_MODEL / "metrics.json").read_text(encoding="utf-8"))
    checkpoint = torch.load(PRODUCTION_MODEL / "best_model.pt", map_location="cpu", weights_only=True)
    feature_scaler = joblib.load(PRODUCTION_MODEL / "feature_scaler.joblib")
    target_scaler = joblib.load(PRODUCTION_MODEL / "target_scaler.joblib")
    prepared = prepare_lstm_data("10m", training_cutoff=run["training_cutoff"],
        encoder_length=checkpoint.get("encoder_length", run.get("encoder_length")),
        feature_scaler=feature_scaler, target_scaler=target_scaler, data_path=args.data)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = build_lstm("10m", input_size=len(checkpoint.get("feature_names", prepared.feature_names))).to(device)
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()
    loader = DataLoader(prepared.validation, batch_size=args.batch_size, shuffle=False)
    power_index = checkpoint.get("feature_names", prepared.feature_names).index("active_power_kw")
    power_mean, power_scale = feature_scaler.mean_[power_index], feature_scaler.scale_[power_index]
    actuals, baselines, corrected, recent, origins = [], [], [], [], []
    with torch.inference_mode():
        for batch_idx, (features, target) in enumerate(loader, start=1):
            baseline = target_scaler.inverse_transform(
                model(features.to(device)).cpu().numpy().reshape(-1, 1)).ravel()
            # The last two encoder measurements are known at forecast origin.
            latest = features[:, -1, power_index].numpy() * power_scale + power_mean
            previous = features[:, -2, power_index].numpy() * power_scale + power_mean
            ramp = latest - previous
            actual = target_scaler.inverse_transform(target.numpy().reshape(-1, 1)).ravel()
            actuals.append(actual)
            origins.append(latest)
            baselines.append(baseline)
            corrected.append(baseline + args.alpha * ramp)
            recent.append(ramp)
            if batch_idx % 1000 == 0 or batch_idx == len(loader):
                print(f"[ramp-experiment] batches={batch_idx}/{len(loader)}", flush=True)

    actual = np.concatenate(actuals)
    baseline = np.concatenate(baselines)
    adjusted = np.concatenate(corrected)
    recent_ramp = np.concatenate(recent)
    origin_power = np.concatenate(origins)
    high_ramp = np.abs(actual - origin_power) >= args.ramp_threshold_kw

    result = {
        "experiment": "last_observed_ramp_addition",
        "production_checkpoint": str(PRODUCTION_MODEL / "best_model.pt"),
        "production_files_modified": False,
        "training_performed": False,
        "evaluation_split": "validation_used_for_early_stopping",
        "training_cutoff": run["training_cutoff"],
        "alpha": args.alpha,
        "output_clipping": False,
        "ramp_threshold_kw": args.ramp_threshold_kw,
        "mean_absolute_recent_ramp_kw": float(np.mean(np.abs(recent_ramp))),
        "all_samples": {"baseline": metrics(actual, baseline), "corrected": metrics(actual, adjusted)},
        "high_ramp_samples": {
            "baseline": metrics(actual[high_ramp], baseline[high_ramp]) if high_ramp.any() else None,
            "corrected": metrics(actual[high_ramp], adjusted[high_ramp]) if high_ramp.any() else None,
        },
        "low_ramp_samples": {
            "baseline": metrics(actual[~high_ramp], baseline[~high_ramp]),
            "corrected": metrics(actual[~high_ramp], adjusted[~high_ramp]),
        },
    }
    EXPERIMENT_DIR.mkdir(parents=True, exist_ok=True)
    output = EXPERIMENT_DIR / "validation_metrics.json"
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    print(f"[ramp-experiment] metrics_saved={output}")


if __name__ == "__main__":
    main()
