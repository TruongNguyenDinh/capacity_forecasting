"""Build the canonical merged dataset from current ALL and VACM sources."""

from __future__ import annotations

from pathlib import Path

from preprocessing.new_dataset_sources import load_sources
from preprocessing.new_dataset_transform import KEY_COLUMNS, merge_and_flag


ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "dataset" / "raw"
OUTPUT_FILE = ROOT / "dataset" / "final" / "wind_turbine_10min.csv.gz"


def main() -> None:
    data = merge_and_flag(load_sources(RAW_DIR, ROOT))
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    data.to_csv(
        OUTPUT_FILE,
        index=False,
        compression={"method": "gzip", "mtime": 0},
        date_format="%Y-%m-%d %H:%M:%S",
    )

    print(f"Output: {OUTPUT_FILE.relative_to(ROOT)}")
    print(f"Rows: {len(data):,}")
    print(f"Turbines: {', '.join(map(str, sorted(data['turbine'].unique())))}")
    print(f"Period: {data['timestamp'].min()} to {data['timestamp'].max()}")
    print(f"Duplicate keys remaining: {data.duplicated(KEY_COLUMNS).sum():,}")
    print("Quality flags:")
    for flag in [column for column in data if column.startswith("flag_")]:
        print(f"  {flag}: {int(data[flag].sum()):,}")
    print("Rows by year:")
    print(data.groupby(data["timestamp"].dt.year).size().to_string())


if __name__ == "__main__":
    main()
