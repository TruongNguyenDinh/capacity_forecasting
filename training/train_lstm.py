"""Train an LSTM forecaster for one horizon on the canonical dataset."""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

import joblib
import numpy as np
import torch
from sklearn.metrics import mean_absolute_error, mean_squared_error
from torch import nn
from torch.utils.data import DataLoader

from models.lstm.model import build_lstm
from preprocessing.forecasting_data import DEFAULT_DATA_PATH, HORIZONS
from preprocessing.lstm_data import prepare_lstm_data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("horizon", nargs="?", choices=HORIZONS, help="Forecast horizon, e.g. 10m")
    parser.add_argument("--horizon", dest="horizon_option", choices=HORIZONS,
                        help="Forecast horizon (alternative to the positional argument)")
    parser.add_argument("--training-cutoff", help="Optional ISO cutoff; defaults to chronological 80/20 split")
    parser.add_argument("--training-fraction", type=float, default=0.8,
                        help="Fraction of timestamps for training when no cutoff is supplied (default: 0.8)")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--epochs", type=int, default=100)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument("--patience", type=int, default=12)
    parser.add_argument("--encoder-length", type=int)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--future-observed-weather", action="store_true",
                        help="For 1d only, use measured weather on the target day (oracle experiment)")
    parser.add_argument("--complete-daily-data", action="store_true",
                        help="For 1d, restrict input and labels to days with all 144 samples")
    parser.add_argument("--nonnegative-keep-high-power", action="store_true",
                        help="10m experiment: floor negative power at 0 and retain values above 3100 kW")
    args = parser.parse_args()
    if args.horizon and args.horizon_option and args.horizon != args.horizon_option:
        parser.error("positional horizon and --horizon must match")
    args.horizon = args.horizon_option or args.horizon
    if not args.horizon:
        parser.error("provide a horizon, e.g. 10m or --horizon 10m")
    if args.future_observed_weather and args.horizon != "1d":
        parser.error("--future-observed-weather is supported only for horizon 1d")
    if args.nonnegative_keep_high_power and args.horizon != "10m":
        parser.error("--nonnegative-keep-high-power is supported only for horizon 10m")
    if not 0 < args.training_fraction < 1:
        parser.error("training-fraction must be strictly between 0 and 1")
    if args.epochs < 1 or args.batch_size < 1 or args.patience < 1:
        parser.error("epochs, batch-size, and patience must be positive")

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    prepared = prepare_lstm_data(
        args.horizon, args.training_cutoff, training_fraction=args.training_fraction,
        encoder_length=args.encoder_length, data_path=args.data,
        future_observed_weather=args.future_observed_weather,
        complete_daily_data=args.complete_daily_data,
        nonnegative_keep_high_power=args.nonnegative_keep_high_power,
    )
    if not len(prepared.validation):
        raise ValueError("No validation windows; adjust --training-cutoff")
    train_loader = DataLoader(prepared.train, batch_size=args.batch_size, shuffle=True)
    val_loader = DataLoader(prepared.validation, batch_size=args.batch_size, shuffle=False)
    model = build_lstm(args.horizon, input_size=len(prepared.feature_names)).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=1e-3, weight_decay=1e-5)
    loss_fn = nn.L1Loss()
    default_name = (
        f"lstm_{args.horizon}_nonnegative_keep_high_power" if args.nonnegative_keep_high_power
        else f"lstm_{args.horizon}_future_weather" if args.future_observed_weather
        else f"lstm_{args.horizon}_daily_complete" if args.complete_daily_data
        else f"lstm_{args.horizon}"
    )
    out = args.output_dir or Path("models") / default_name
    out.mkdir(parents=True, exist_ok=True)

    print(
        f"[lstm] horizon={args.horizon} cutoff={prepared.training_cutoff} "
        f"train_windows={len(prepared.train):,} validation_windows={len(prepared.validation):,} "
        f"encoder_length={prepared.encoder_length} batch_size={args.batch_size} "
        f"device={device} output={out}",
        flush=True,
    )
    best_mae, stale_epochs = float("inf"), 0
    for epoch in range(1, args.epochs + 1):
        epoch_start = time.perf_counter()
        model.train()
        train_loss_sum, train_items = 0.0, 0
        for features, target in train_loader:
            features, target = features.to(device), target.to(device)
            optimizer.zero_grad(set_to_none=True)
            loss = loss_fn(model(features), target)
            loss.backward()
            optimizer.step()
            train_loss_sum += float(loss.detach()) * len(features)
            train_items += len(features)

        model.eval()
        actual, predicted = [], []
        with torch.no_grad():
            for features, target in val_loader:
                predicted.append(model(features.to(device)).cpu().numpy())
                actual.append(target.numpy())
        y_true_scaled = np.concatenate(actual).reshape(-1, 1)
        y_pred_scaled = np.concatenate(predicted).reshape(-1, 1)
        y_true = prepared.target_scaler.inverse_transform(y_true_scaled).ravel()
        y_pred = prepared.target_scaler.inverse_transform(y_pred_scaled).ravel()
        val_mae = float(mean_absolute_error(y_true, y_pred))
        train_loss = train_loss_sum / max(train_items, 1)
        elapsed = time.perf_counter() - epoch_start
        print(
            f"[lstm] epoch={epoch}/{args.epochs} train_loss_scaled={train_loss:.6f} "
            f"validation_mae_kw={val_mae:.4f} elapsed_sec={elapsed:.1f}",
            flush=True,
        )
        if val_mae < best_mae:
            best_mae, stale_epochs = val_mae, 0
            torch.save({"state_dict": model.state_dict(), "horizon": args.horizon,
                        "feature_names": prepared.feature_names, "encoder_length": prepared.encoder_length,
                        "future_observed_weather": prepared.future_observed_weather,
                        "nonnegative_keep_high_power": args.nonnegative_keep_high_power},
                       out / "best_model.pt")
            best_rmse = float(np.sqrt(mean_squared_error(y_true, y_pred)))
            print(f"[lstm] new_best_checkpoint={out / 'best_model.pt'}", flush=True)
        else:
            stale_epochs += 1
            if stale_epochs >= args.patience:
                break

    joblib.dump(prepared.feature_scaler, out / "feature_scaler.joblib")
    joblib.dump(prepared.target_scaler, out / "target_scaler.joblib")
    (out / "metrics.json").write_text(json.dumps({
        "model": "lstm", "horizon": args.horizon,
        "training_cutoff": prepared.training_cutoff.isoformat(),
        "encoder_length": prepared.encoder_length,
        "feature_names": prepared.feature_names,
        "future_observed_weather": prepared.future_observed_weather,
        "complete_daily_data": prepared.complete_daily_data,
        "nonnegative_keep_high_power": args.nonnegative_keep_high_power,
        "data_path": str(prepared.data_path),
        "best_validation_mae_kw": best_mae, "best_validation_rmse_kw": best_rmse,
        "device": str(device), "seed": args.seed,
    }, indent=2), encoding="utf-8")
    print(
        f"[lstm] finished best_validation_mae_kw={best_mae:.4f} "
        f"best_validation_rmse_kw={best_rmse:.4f} checkpoint={out / 'best_model.pt'}",
        flush=True,
    )


if __name__ == "__main__":
    main()
