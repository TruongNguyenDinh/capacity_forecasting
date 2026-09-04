from pathlib import Path

import pandas as pd


# ============================================================
# CONFIG
# ============================================================

BASE_DIR = Path(__file__).resolve().parent.parent

INPUT_FILE = BASE_DIR / "dataset" / "data.csv"
OUTPUT_FILE = BASE_DIR / "dataset" / "data_cleaned_input.csv"


# ============================================================
# LOAD DATA
# ============================================================

print("=" * 70)
print("LOADING DATA")
print("=" * 70)

df = pd.read_csv(INPUT_FILE)

print(f"Input file : {INPUT_FILE}")
print(f"Rows       : {len(df):,}")
print(f"Columns    : {len(df.columns)}")


# ============================================================
# 1. PARSE TIMESTAMP
# ============================================================

print("\n" + "=" * 70)
print("1. PROCESS TIMESTAMP")
print("=" * 70)

df["PCTimeStamp"] = pd.to_datetime(
    df["PCTimeStamp"],
    errors="coerce"
)

invalid_timestamp = df["PCTimeStamp"].isna().sum()

print(f"Invalid timestamps: {invalid_timestamp:,}")

# Loại các dòng không có timestamp hợp lệ
df = df.dropna(subset=["PCTimeStamp"])

# Sort theo thời gian
df = df.sort_values("PCTimeStamp").reset_index(drop=True)

print(f"Rows after timestamp cleaning: {len(df):,}")


# ============================================================
# 2. REMOVE DUPLICATE TIMESTAMPS
# ============================================================

print("\n" + "=" * 70)
print("2. PROCESS DUPLICATE TIMESTAMPS")
print("=" * 70)

duplicate_timestamp = df["PCTimeStamp"].duplicated(keep=False)

duplicate_count = duplicate_timestamp.sum()

print(f"Duplicate timestamp rows: {duplicate_count:,}")

if duplicate_count > 0:
    print("Removing duplicate timestamps...")
    
    # Giữ bản ghi đầu tiên tại mỗi timestamp
    df = df.drop_duplicates(
        subset=["PCTimeStamp"],
        keep="first"
    ).reset_index(drop=True)

print(f"Rows after duplicate removal: {len(df):,}")


# ============================================================
# 3. CONVERT NEGATIVE POWER TO ZERO
# ============================================================

print("\n" + "=" * 70)
print("3. PROCESS NEGATIVE POWER")
print("=" * 70)

power_cols = [
    col
    for col in df.columns
    if "Grid Production Power" in col
]

print(f"Power columns found: {len(power_cols)}")

total_negative_before = 0

for col in power_cols:
    negative_count = (df[col] < 0).sum()
    total_negative_before += negative_count

    print(
        f"{col}: "
        f"{negative_count:,} negative values"
    )

# Convert negative values to zero
df[power_cols] = df[power_cols].clip(lower=0)

print(f"\nTotal negative values converted to zero: "
      f"{total_negative_before:,}")


# ============================================================
# 4. CHECK TIMESTAMP INTERVAL
# ============================================================

print("\n" + "=" * 70)
print("4. CHECK TIMESTAMP INTERVAL")
print("=" * 70)

time_diff = df["PCTimeStamp"].diff()

interval_counts = time_diff.value_counts().sort_index()

print(interval_counts)

normal_interval = pd.Timedelta(minutes=10)

invalid_intervals = time_diff[
    (time_diff != normal_interval)
    & time_diff.notna()
]

print(
    f"\nNon-10-minute intervals: "
    f"{len(invalid_intervals):,}"
)


# ============================================================
# 5. MISSING DATA REPORT
# ============================================================

print("\n" + "=" * 70)
print("5. MISSING DATA")
print("=" * 70)

missing = df.isna().sum()

missing = missing[missing > 0].sort_values(ascending=False)

if len(missing) == 0:
    print("No missing values.")
else:
    print(missing.to_string())

    print(
        f"\nTotal missing cells: "
        f"{missing.sum():,}"
    )


# ============================================================
# 6. FINAL DATASET INFORMATION
# ============================================================

print("\n" + "=" * 70)
print("6. FINAL DATASET")
print("=" * 70)

print(f"Rows       : {len(df):,}")
print(f"Columns    : {len(df.columns)}")

print(
    f"Start      : "
    f"{df['PCTimeStamp'].min()}"
)

print(
    f"End        : "
    f"{df['PCTimeStamp'].max()}"
)

print(
    f"Duplicate timestamps: "
    f"{df['PCTimeStamp'].duplicated().sum():,}"
)

print(
    f"Missing cells: "
    f"{df.isna().sum().sum():,}"
)


# ============================================================
# 7. SAVE
# ============================================================

print("\n" + "=" * 70)
print("7. SAVE CLEANED DATA")
print("=" * 70)

df.to_csv(
    OUTPUT_FILE,
    index=False
)

print(f"Saved to:")
print(OUTPUT_FILE)

print("\nCleaning completed.")
