"""Deduplicate and flag quality issues without changing source measurements."""

from __future__ import annotations

import pandas as pd

from preprocessing.new_dataset_sources import MEASURES


KEY_COLUMNS = ["timestamp", "turbine"]


def merge_and_flag(data: pd.DataFrame) -> pd.DataFrame:
    """Merge exact overlaps, reject conflicts, sort and attach quality flags."""
    duplicate_mask = data.duplicated(KEY_COLUMNS, keep=False)
    duplicates = data.loc[duplicate_mask]
    if not duplicates.empty:
        conflicting = (
            duplicates.groupby(KEY_COLUMNS, sort=False)[MEASURES]
            .nunique(dropna=False)
            .gt(1)
            .any(axis=1)
        )
        if conflicting.any():
            examples = conflicting[conflicting].index[:5].tolist()
            raise ValueError(f"Conflicting duplicate turbine/timestamp rows: {examples}")

        source_map = (
            duplicates.groupby(KEY_COLUMNS, sort=False)["source_file"]
            .agg(lambda values: " | ".join(sorted(set(values))))
            .rename("duplicate_sources")
        )
        data = data.drop_duplicates(KEY_COLUMNS, keep="first")
        data = data.join(source_map, on=KEY_COLUMNS)
        data["source_files"] = data["duplicate_sources"].fillna(data["source_file"])
        data = data.drop(columns=["source_file", "duplicate_sources"])
    else:
        data = data.rename(columns={"source_file": "source_files"})

    data = data.sort_values(KEY_COLUMNS, kind="stable").reset_index(drop=True)
    data["flag_wind_speed_negative"] = data["wind_speed_m_s"] < 0
    data["flag_wind_direction_out_of_range"] = ~data["wind_direction_deg"].between(
        0, 360, inclusive="left"
    )
    data["flag_temperature_suspect"] = (data["temperature_c"] < 0) | (data["temperature_c"] > 60)
    data["flag_power_out_of_range"] = (data["active_power_kw"] < 0) | (data["active_power_kw"] > 3100)
    return data
