"""Train a Temporal Fusion Transformer for one supported horizon."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from lightning.pytorch import Trainer, seed_everything
from lightning.pytorch.callbacks import EarlyStopping, ModelCheckpoint

from models.tft.model import build_tft
from preprocessing.tft_data import make_tft_validation_dataset, prepare_tft_data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    horizons = ("10m", "1h", "1d", "1w", "15d")
    parser.add_argument("horizon", nargs="?", choices=horizons, help="Forecast horizon, e.g. 10m")
    parser.add_argument("--horizon", dest="horizon_option", choices=horizons,
                        help="Forecast horizon (alternative to the positional argument)")
    parser.add_argument("--training-cutoff", help="Optional ISO cutoff; defaults to chronological 80/20 split")
    parser.add_argument("--training-fraction", type=float, default=0.8,
                        help="Fraction of timestamps for training when no cutoff is supplied (default: 0.8)")
    parser.add_argument("--data", type=Path,
                        help="Input dataset; 1d and future-weather 1w default to the complete daily dataset")
    parser.add_argument(
        "--future-observed-weather", action="store_true",
        help="Use measured weather on target dates as known future input (1d or 1w oracle experiment)",
    )
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--epochs", type=int, default=100)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--patience", type=int, default=18)
    parser.add_argument("--encoder-length", type=int,
                        help="History length; defaults to 7 days for complete daily data, 90 days for other daily horizons, or 144 steps otherwise")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workers", type=int, default=0)
    args = parser.parse_args()
    if args.horizon and args.horizon_option and args.horizon != args.horizon_option:
        parser.error("positional horizon and --horizon must match")
    args.horizon = args.horizon_option or args.horizon
    if not args.horizon:
        parser.error("provide a horizon, e.g. 10m or --horizon 10m")
    if args.future_observed_weather and args.horizon not in {"1d", "1w"}:
        parser.error("--future-observed-weather is supported only for horizons 1d and 1w")
    if not 0 < args.training_fraction < 1:
        parser.error("training-fraction must be strictly between 0 and 1")
    if min(args.epochs, args.batch_size, args.patience) < 1 or args.workers < 0:
        parser.error("epochs, batch-size, and patience must be positive; workers cannot be negative")
    if args.encoder_length is not None and args.encoder_length < 1:
        parser.error("encoder-length must be positive")

    seed_everything(args.seed, workers=True)
    prepared = prepare_tft_data(
        args.horizon,
        args.training_cutoff,
        training_fraction=args.training_fraction,
        data_path=args.data,
        encoder_length=args.encoder_length,
        include_farm_context=True,
        include_future_observed_weather=args.future_observed_weather,
    )
    validation = make_tft_validation_dataset(prepared)
    if len(prepared.training) == 0 or len(validation) == 0:
        raise ValueError("Training and validation windows must both be non-empty; adjust --training-cutoff")
    default_model_name = (
        f"tft_{args.horizon}_future_weather" if args.future_observed_weather else f"tft_{args.horizon}"
    )
    out = args.output_dir or Path("models") / default_model_name
    out.mkdir(parents=True, exist_ok=True)
    checkpoint = ModelCheckpoint(
        dirpath=out, filename="best-{epoch:02d}-{val_loss:.4f}", monitor="val_loss",
        mode="min", save_top_k=1,
    )
    trainer = Trainer(
        max_epochs=args.epochs, accelerator="auto", devices=1,
        callbacks=[
            checkpoint,
            EarlyStopping(monitor="val_loss", mode="min", patience=args.patience),
        ],
        default_root_dir=out, enable_model_summary=False, enable_progress_bar=True,
        log_every_n_steps=50,
    )
    model = build_tft(prepared.training)
    train_loader = prepared.training.to_dataloader(
        train=True, batch_size=args.batch_size, num_workers=args.workers
    )
    val_loader = validation.to_dataloader(
        train=False, batch_size=args.batch_size, num_workers=args.workers
    )
    print(
        f"[tft] horizon={args.horizon} cutoff={prepared.validation_start} "
        f"train_windows={len(prepared.training):,} validation_windows={len(validation):,} "
        f"batch_size={args.batch_size} epochs={args.epochs} "
        f"encoder_length={prepared.encoder_length} feature_set={prepared.feature_set} "
        f"data={prepared.data_path} "
        f"parameters={sum(p.numel() for p in model.parameters() if p.requires_grad):,} output={out}",
        flush=True,
    )
    trainer.fit(
        model,
        train_dataloaders=train_loader,
        val_dataloaders=val_loader,
    )
    (out / "run.json").write_text(json.dumps({
        "model": "tft", "horizon": args.horizon,
        "training_cutoff": prepared.validation_start.isoformat(),
        "encoder_length": prepared.encoder_length,
        "feature_set": prepared.feature_set,
        "data_path": str(prepared.data_path),
        "future_observed_weather": args.future_observed_weather,
        "max_epochs": args.epochs,
        "early_stopping_patience": args.patience,
        "seed": args.seed,
        "best_checkpoint": checkpoint.best_model_path,
        "best_validation_loss": float(checkpoint.best_model_score),
    }, indent=2), encoding="utf-8")
    print(
        f"[tft] finished best_validation_loss={float(checkpoint.best_model_score):.6f} "
        f"checkpoint={checkpoint.best_model_path}",
        flush=True,
    )


if __name__ == "__main__":
    main()
