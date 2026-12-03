"""Point-forecast metrics shared by training, comparison and reporting scripts.

Definitions (e = forecast - actual, n rows, C = installed capacity of the unit
being scored: 3,100 kW per turbine, 49,600 kW for the 16-turbine farm):

    MAE   = mean |e|                    RMSE  = sqrt(mean e^2)
    bias  = mean e  (positive = over-forecast)
    nMAE  = 100 * MAE / C  (%)          nRMSE = 100 * RMSE / C  (%)
    R^2   = 1 - sum e^2 / sum (actual - mean actual)^2
    skill = 100 * (1 - MAE_model / MAE_reference)  (%), reference = persistence

MAPE is deliberately absent: wind power is often near zero, so dividing by the
actual value makes it unstable. nMAE (normalised by capacity) is the usual
wind-industry choice and is comparable across periods and units.

The peak/low-day numbers condition on the *actual* value being extreme. Any
calibrated forecast is biased toward the mean on such rows (regression to the
mean), so they describe behaviour on extremes but are not a fair ranking metric
on their own; use them together with ``std_ratio`` and RMSE.
"""

from __future__ import annotations

import numpy as np

TURBINE_CAPACITY_KW = 3100.0
FARM_CAPACITY_KW = 16 * TURBINE_CAPACITY_KW


def point_metrics(actual, predicted, capacity_kw: float = TURBINE_CAPACITY_KW) -> dict:
    actual = np.asarray(actual, float)
    predicted = np.asarray(predicted, float)
    keep = np.isfinite(actual) & np.isfinite(predicted)
    actual, predicted = actual[keep], predicted[keep]
    if actual.size == 0:
        return {"samples": 0}
    error = predicted - actual
    mae = float(np.abs(error).mean())
    rmse = float(np.sqrt((error ** 2).mean()))
    variance = ((actual - actual.mean()) ** 2).sum()
    out = {
        "samples": int(actual.size),
        "mae_kw": mae,
        "rmse_kw": rmse,
        "bias_kw": float(error.mean()),
        "nmae_percent": 100 * mae / capacity_kw,
        "nrmse_percent": 100 * rmse / capacity_kw,
        "r2": float(1 - (error ** 2).sum() / variance) if variance > 0 else None,
        "std_ratio": float(predicted.std() / actual.std()) if actual.std() > 0 else None,
    }
    if actual.size >= 20:
        hi, lo = np.quantile(actual, 0.9), np.quantile(actual, 0.1)
        top, bottom = actual >= hi, actual <= lo
        out.update({
            "peak_days_mae_kw": float(np.abs(error[top]).mean()),
            "peak_days_bias_kw": float(error[top].mean()),
            "low_days_mae_kw": float(np.abs(error[bottom]).mean()),
            "low_days_bias_kw": float(error[bottom].mean()),
        })
    return out


def skill_percent(model_mae: float, reference_mae: float) -> float | None:
    """MAE skill score vs a reference (persistence). >0 means better than reference."""
    if not reference_mae:
        return None
    return 100 * (1 - model_mae / reference_mae)
