import torch

from pytorch_forecasting import TemporalFusionTransformer
from pytorch_forecasting.metrics import MAE


def build_tft(
    training,
    hidden_size=64,
    attention_head_size=4,
    hidden_continuous_size=32,
    dropout=0.2,
    learning_rate=1e-3,
):
    model = TemporalFusionTransformer.from_dataset(
        training,
        hidden_size=hidden_size,
        attention_head_size=attention_head_size,
        hidden_continuous_size=hidden_continuous_size,
        dropout=dropout,
        learning_rate=learning_rate,
        loss=MAE(),
        output_size=1,
        log_interval=10,
        log_val_interval=1,
        reduce_on_plateau_patience=3,
    )

    return model


def count_parameters(model):
    return sum(
        p.numel()
        for p in model.parameters()
        if p.requires_grad
    )