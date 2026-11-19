"""Registry metadata for forecast models and supported horizons."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelOption:
    """A model and one forecast horizon supported by the dashboard."""

    model_id: str
    model_label: str
    horizon: str
    lead_minutes: int


_MODEL_OPTIONS = (
    ModelOption(model_id="lstm", model_label="LSTM", horizon="10m", lead_minutes=10),
    ModelOption(model_id="lstm", model_label="LSTM", horizon="15m", lead_minutes=15),
)


def available_models() -> tuple[ModelOption, ...]:
    """Return registered model/horizon combinations in display order."""
    return _MODEL_OPTIONS
