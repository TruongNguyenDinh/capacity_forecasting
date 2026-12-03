"""Build a daily-mean dataset from complete 10-minute turbine observations."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from preprocessing.forecasting_data import (
    DEFAULT_DATA_PATH,
    DEFAULT_DAILY_DATA_PATH,
    load_measurements,
)


MEASURE_COLUMNS = [
    "active_power_kw",
    "temperature_c",
    "wind_speed_m_s",
    "wind_direction_sin",
    "wind_direction_cos",
]
DEFAULT_OUTPUT_PATH = DEFAULT_DAILY_DATA_PATH
SAMPLES_PER_DAY = 144


def make_daily_dataset(data: pd.DataFrame, minimum_samples: int = SAMPLES_PER_DAY) -> pd.DataFrame:
    """Average measurements per turbine/day and retain days meeting sample coverage."""
    if not 1 <= minimum_samples <= SAMPLES_PER_DAY:
        raise ValueError(f"minimum_samples must be between 1 and {SAMPLES_PER_DAY}")

    daily_frames: list[pd.DataFrame] = []
    for turbine, group in data.groupby("turbine", sort=True):
        indexed = group.set_index("timestamp").sort_index()
        means = indexed[MEASURE_COLUMNS].resample("1D").mean()
        counts = indexed[MEASURE_COLUMNS].resample("1D").count()
        complete_enough = counts.min(axis=1) >= minimum_samples
        means = means.loc[complete_enough]
        daily_counts = counts.loc[complete_enough]
        if means.empty:
            continue

        direction = np.rad2deg(np.arctan2(means["wind_direction_sin"], means["wind_direction_cos"]))
        direction = direction.mod(360)
        daily_frames.append(pd.DataFrame({
            "timestamp": means.index,
            "turbine": int(turbine),
            "active_power_kw": means["active_power_kw"].to_numpy(),
            "temperature_c": means["temperature_c"].to_numpy(),
            "wind_speed_m_s": means["wind_speed_m_s"].to_numpy(),
            "wind_direction_deg": direction.to_numpy(),
            "sample_count": daily_counts["active_power_kw"].to_numpy(),
            "coverage": daily_counts["active_power_kw"].to_numpy() / SAMPLES_PER_DAY,
        }))

    if not daily_frames:
        raise ValueError(f"No turbine-days meet minimum_samples={minimum_samples}")
    return pd.concat(daily_frames, ignore_index=True).sort_values(
        ["turbine", "timestamp"], kind="stable"
    ).reset_index(drop=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument(
        "--minimum-samples", type=int, default=SAMPLES_PER_DAY,
        help="Minimum valid samples per measurement per turbine-day (default: 144)",
    )
    args = parser.parse_args()

    measurements = load_measurements(args.data)
    daily = make_daily_dataset(measurements, args.minimum_samples)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    daily.to_csv(args.output, index=False, compression="infer", date_format="%Y-%m-%d")
    print(
        f"[daily-dataset] saved={args.output} rows={len(daily):,} "
        f"turbines={daily['turbine'].nunique()} "
        f"date_range={daily['timestamp'].min():%Y-%m-%d}..{daily['timestamp'].max():%Y-%m-%d} "
        f"minimum_samples={args.minimum_samples}/144",
        flush=True,
    )
    print("[daily-dataset] rows_by_turbine:")
    print(daily.groupby("turbine").size().to_string())


if __name__ == "__main__":
    main()
