from pathlib import Path
import pandas as pd

# ============================================================
# CONFIG
# ============================================================

BASE_DIR = Path(__file__).resolve().parent.parent
INPUT_FILE = BASE_DIR / "dataset" / "data.csv"

# ============================================================
# LOAD DATA
# ============================================================

df = pd.read_csv(INPUT_FILE)

df["PCTimeStamp"] = pd.to_datetime(
    df["PCTimeStamp"],
    errors="coerce"
)

# Bỏ timestamp không hợp lệ chỉ để phục vụ phân tích
df = df.dropna(subset=["PCTimeStamp"])

df = df.sort_values("PCTimeStamp").reset_index(drop=True)

# ============================================================
# COLUMNS
# ============================================================

scada_cols = [
    col for col in df.columns
    if col != "ID" and col != "PCTimeStamp"
]

# ============================================================
# FIND MISSING RUNS
# ============================================================

all_results = []

for col in scada_cols:

    missing = df[col].isna()

    # Timestamp hiện tại
    time_diff = df["PCTimeStamp"].diff()

    # Một missing run mới bắt đầu khi:
    # 1. dòng hiện tại missing
    # 2. dòng trước không missing
    # hoặc khoảng thời gian không còn là 10 phút

    new_run = (
        missing
        & (
            (~missing.shift(1, fill_value=False))
            | (time_diff != pd.Timedelta(minutes=10))
        )
    )

    run_id = new_run.cumsum()

    missing_rows = df.loc[missing].copy()
    missing_rows["run_id"] = run_id[missing].values

    if missing_rows.empty:
        continue

    runs = (
        missing_rows
        .groupby("run_id")
        .agg(
            start=("PCTimeStamp", "min"),
            end=("PCTimeStamp", "max"),
            samples=("PCTimeStamp", "count")
        )
        .reset_index(drop=True)
    )

    runs["duration"] = (
        runs["end"] - runs["start"]
        + pd.Timedelta(minutes=10)
    )

    runs["column"] = col

    all_results.append(runs)

# ============================================================
# COMBINE
# ============================================================

missing_runs = pd.concat(
    all_results,
    ignore_index=True
)

# ============================================================
# SUMMARY
# ============================================================

print("\n" + "=" * 70)
print("MISSING DATA RUN ANALYSIS")
print("=" * 70)

summary = (
    missing_runs
    .groupby("column")
    .agg(
        runs=("samples", "count"),
        total_missing=("samples", "sum"),
        shortest=("samples", "min"),
        longest=("samples", "max"),
        average=("samples", "mean")
    )
)

summary["longest_duration"] = (
    pd.to_timedelta(summary["longest"] * 10, unit="min")
)

print(summary.to_string())

# ============================================================
# LONGEST MISSING RUNS
# ============================================================

print("\n" + "=" * 70)
print("TOP 20 LONGEST MISSING RUNS")
print("=" * 70)

top20 = (
    missing_runs
    .sort_values("samples", ascending=False)
    .head(20)
    [["column", "start", "end", "samples", "duration"]]
)

print(top20.to_string(index=False))

# ============================================================
# DISTRIBUTION
# ============================================================

print("\n" + "=" * 70)
print("MISSING RUN DISTRIBUTION")
print("=" * 70)

bins = [0, 1, 3, 6, 12, 24, 48, 144, 288, float("inf")]

labels = [
    "1 sample (10 min)",
    "2-3 samples (20-30 min)",
    "4-6 samples (40-60 min)",
    "7-12 samples (70-120 min)",
    "13-24 samples (130-240 min)",
    "25-48 samples (250-480 min)",
    "49-144 samples (8-24 h)",
    "145-288 samples (24-48 h)",
    ">288 samples (>48 h)"
]

distribution = pd.cut(
    missing_runs["samples"],
    bins=bins,
    labels=labels,
    right=True
)

print(
    distribution
    .value_counts()
    .sort_index()
    .to_string()
)