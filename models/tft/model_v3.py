from typing import List, Optional

import torch

from pytorch_forecasting import TemporalFusionTransformer
from pytorch_forecasting.metrics import MAE, QuantileLoss, SMAPE


def build_tft(
    training,
    hidden_size: int = 64,
    attention_head_size: int = 4,
    hidden_continuous_size: int = 32,
    lstm_layers: int = 1,
    dropout: float = 0.2,
    learning_rate: float = 1e-3,
    weight_decay: float = 1e-4,
    optimizer: str = "adam",
    loss: str = "mae",
    quantiles: Optional[List[float]] = None,
    reduce_on_plateau_patience: int = 10,
) -> TemporalFusionTransformer:
    """
    Build a TemporalFusionTransformer from a pytorch_forecasting TimeSeriesDataSet.

    Parameters
    ----------
    training : TimeSeriesDataSet
        Dataset used by TFT to infer encoders/scalers for each variable.
    loss : {"mae", "quantile", "smape"}
        "mae"      -> point forecast (output_size=1). Backward-compatible
                      with the original behavior of this function.
        "quantile" -> probabilistic forecast with prediction intervals,
                      output_size is set automatically from `quantiles`.
                      Downstream code that reads a single scalar prediction
                      (e.g. `output.prediction`) will need to select a
                      quantile index (the median) instead of assuming a
                      single value.
        "smape"    -> point forecast (output_size=1) trained directly on
                      relative error, bounded 0-200% (unlike raw MAPE,
                      which is numerically unstable near actual=0). Use
                      this when the deliverable/grading metric is
                      MAPE-based, since it optimizes the same family of
                      error the final metric reports on.
    quantiles : list of float, optional
        Only used when loss="quantile". Defaults to QuantileLoss's
        standard set (0.02, 0.1, 0.25, 0.5, 0.75, 0.9, 0.98) if omitted.
    weight_decay : float
        L2 regularization. With 35 input features, some regularization
        helps prevent overfitting; default changed from 0.0 -> 1e-4.
    reduce_on_plateau_patience : int
        Epochs to wait before reducing LR on a validation plateau.
        Default raised from 3 -> 10 so it doesn't fire many times before
        EarlyStopping (patience=30 in the training script) ever kicks in.

    Raises
    ------
    ValueError
        If `loss` is not one of "mae", "quantile", or "smape".
    """

    if loss == "mae":
        loss_fn = MAE()
        output_size = 1
    elif loss == "quantile":
        loss_fn = QuantileLoss(quantiles=quantiles) if quantiles else QuantileLoss()
        output_size = len(loss_fn.quantiles)
    elif loss == "smape":
        loss_fn = SMAPE()
        output_size = 1
    else:
        raise ValueError(
            f"Unsupported loss type: {loss!r}. Use 'mae', 'quantile', or 'smape'."
        )

    model = TemporalFusionTransformer.from_dataset(
        training,
        hidden_size=hidden_size,
        attention_head_size=attention_head_size,
        hidden_continuous_size=hidden_continuous_size,
        lstm_layers=lstm_layers,
        dropout=dropout,
        learning_rate=learning_rate,
        optimizer=optimizer,
        weight_decay=weight_decay,
        loss=loss_fn,
        output_size=output_size,
        log_interval=10,
        log_val_interval=1,
        reduce_on_plateau_patience=reduce_on_plateau_patience,
    )

    return model


def count_parameters(model: torch.nn.Module) -> int:
    """Count trainable parameters in a PyTorch model."""
    return sum(
        p.numel()
        for p in model.parameters()
        if p.requires_grad
    )