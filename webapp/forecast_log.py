"""Append forecast snapshots to a local CSV file when logging is enabled."""

from __future__ import annotations

from pathlib import Path

import pandas as pd


LOG_COLUMNS = (
    "snapshot_id",
    "generated_at",
    "target_timestamp",
    "model_id",
    "horizon",
    "turbine",
    "current_power_kw",
    "forecast_power_kw",
    "wind_speed_m_s",
    "wind_direction_deg",
    "temperature_c",
    "is_simulated",
)


def append_forecast_log(
    forecast: pd.DataFrame,
    model_id: str,
    horizon: str,
    snapshot_id: str,
    path: Path,
) -> int:
    """Append one standardized record per turbine and return the row count."""
    missing_columns = set(LOG_COLUMNS) - set(forecast.columns) - {
        "snapshot_id", "model_id", "horizon"
    }
    if missing_columns:
        raise ValueError(f"Forecast data is missing columns: {sorted(missing_columns)}")

    rows = forecast.copy()
    rows["snapshot_id"] = snapshot_id
    rows["model_id"] = model_id
    rows["horizon"] = horizon
    rows = rows.loc[:, LOG_COLUMNS]

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists() or path.stat().st_size == 0
    rows.to_csv(path, mode="a", header=write_header, index=False)
    return len(rows)
