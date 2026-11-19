"""Read and normalize the new ALL and VACM wind measurement exports."""

from __future__ import annotations

from pathlib import Path

import pandas as pd


CANONICAL_COLUMNS = [
    "timestamp",
    "turbine",
    "temperature_c",
    "wind_speed_m_s",
    "wind_direction_deg",
    "active_power_kw",
]
MEASURES = CANONICAL_COLUMNS[2:]

ALL_COLUMNS = {
    "Time": "timestamp",
    "turbine": "turbine",
    "avg_groutdoortemperature": "temperature_c",
    "avg_grwindspeed": "wind_speed_m_s",
    "avg_grwinddirctiontonorth": "wind_direction_deg",
    "avg_grgridactivepower(kW)": "active_power_kw",
}
VACM_COLUMNS = {
    "Thời gian": "timestamp",
    "turbine": "turbine",
    "Nhiệt độ ngoài trời": "temperature_c",
    "Tốc độ gió trung bình(m/s)": "wind_speed_m_s",
    "Hướng gió so với hướng Bắc": "wind_direction_deg",
    "Công suất tác dụng(kW)": "active_power_kw",
}


def _normalize(frame: pd.DataFrame, mapping: dict[str, str], source: Path, root: Path) -> pd.DataFrame:
    missing = set(mapping).difference(frame.columns)
    if missing:
        raise ValueError(f"{source} is missing expected columns: {sorted(missing)}")

    normalized = frame[list(mapping)].rename(columns=mapping).copy()
    normalized["timestamp"] = pd.to_datetime(normalized["timestamp"], errors="coerce")
    normalized["turbine"] = pd.to_numeric(normalized["turbine"], errors="coerce")
    for column in MEASURES:
        normalized[column] = pd.to_numeric(normalized[column], errors="coerce")
    normalized["source_file"] = source.relative_to(root).as_posix()
    return normalized


def load_sources(raw_dir: Path, root: Path) -> pd.DataFrame:
    """Load ALL CSV and VACM XLS files into one normalized table."""
    all_dir = raw_dir / "all"
    all_files = sorted(path for path in all_dir.rglob("*") if path.suffix.lower() == ".csv")
    if not all_files:
        raise FileNotFoundError(f"No ALL CSV files found under {all_dir}")

    vacm_dir = raw_dir / "vacm"
    vacm_files = sorted(vacm_dir.rglob("WT*.xls"))
    if not vacm_files:
        raise FileNotFoundError(f"No VACM WT*.xls files found under {vacm_dir}")

    frames = [
        _normalize(pd.read_csv(path), ALL_COLUMNS, path, root)
        for path in all_files
    ]
    frames.extend(
        _normalize(pd.read_excel(path, engine="xlrd"), VACM_COLUMNS, path, root)
        for path in vacm_files
    )
    data = pd.concat(frames, ignore_index=True)

    invalid_keys = data["timestamp"].isna() | data["turbine"].isna()
    if invalid_keys.any():
        raise ValueError(f"Source data contains {int(invalid_keys.sum()):,} invalid timestamp/turbine keys")
    if (data["turbine"] % 1 != 0).any():
        raise ValueError("Source data contains a non-integer turbine ID")
    data["turbine"] = data["turbine"].astype("int16")
    if not data["turbine"].between(1, 16).all():
        raise ValueError("Turbine IDs must be between 1 and 16")
    return data
