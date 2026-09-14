from pathlib import Path
import numpy as np
import pandas as pd


# ============================================================
# CONFIG
# ============================================================

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_PATH = BASE_DIR / "dataset" / "data_cleaned.csv"


# ============================================================
# LOAD DATA
# ============================================================

print("=" * 70)
print("LOAD DATA")
print("=" * 70)

df = pd.read_csv(DATA_PATH)

print(f"Shape: {df.shape}")
print()


# ============================================================
# 1. BASIC INFORMATION
# ============================================================

print("=" * 70)
print("1. BASIC INFORMATION")
print("=" * 70)

print(df.info())
print()


# ============================================================
# 2. TIMESTAMP
# ============================================================

print("=" * 70)
print("2. TIMESTAMP")
print("=" * 70)

df["PCTimeStamp"] = pd.to_datetime(
    df["PCTimeStamp"],
    errors="coerce"
)

print("Start:", df["PCTimeStamp"].min())
print("End  :", df["PCTimeStamp"].max())

print("Invalid timestamp:", df["PCTimeStamp"].isna().sum())

print("Unique timestamps:", df["PCTimeStamp"].nunique())
print("Duplicate timestamps:", df["PCTimeStamp"].duplicated().sum())

print()


# ============================================================
# 3. TIME INTERVAL
# ============================================================

print("=" * 70)
print("3. TIME INTERVAL")
print("=" * 70)

timestamps = (
    df["PCTimeStamp"]
    .dropna()
    .sort_values()
    .drop_duplicates()
)

diffs = timestamps.diff().dropna()

print("Most common intervals:")
print(
    diffs.value_counts().head(10)
)

print()

print("Interval statistics:")
print(diffs.describe())

print()


# ============================================================
# 4. MISSING VALUES
# ============================================================

print("=" * 70)
print("4. MISSING VALUES")
print("=" * 70)

missing = df.isna().sum()

missing = (
    missing[missing > 0]
    .sort_values(ascending=False)
)

if len(missing) == 0:
    print("No missing values.")
else:
    print(missing)

    print()
    print(
        f"Total missing cells: {df.isna().sum().sum():,}"
    )

    print(
        f"Missing ratio: "
        f"{df.isna().sum().sum() / df.size * 100:.3f}%"
    )

print()


# ============================================================
# 5. MISSING BY TURBINE
# ============================================================

print("=" * 70)
print("5. MISSING BY TURBINE")
print("=" * 70)

turbines = [
    "WTG01",
    "WTG02",
    "WTG03",
    "WTG04",
    "WTG05",
    "WTG06",
    "WTG07",
]

for turbine in turbines:

    cols = [
        col for col in df.columns
        if col.startswith(turbine)
    ]

    missing_count = df[cols].isna().sum().sum()

    total = df[cols].size

    ratio = missing_count / total * 100

    print(
        f"{turbine}: "
        f"{missing_count:,} missing "
        f"({ratio:.3f}%)"
    )

print()


# ============================================================
# 6. POWER COLUMNS
# ============================================================

print("=" * 70)
print("6. POWER CHECK")
print("=" * 70)

power_cols = [
    col for col in df.columns
    if "Grid Production Power" in col
]

for col in power_cols:

    s = df[col]

    print()
    print(col)

    print("  min :", s.min())
    print("  max :", s.max())
    print("  mean:", s.mean())

    print(
        "  zero:",
        (s == 0).sum(),
        f"({(s == 0).mean() * 100:.2f}%)"
    )

    print(
        "  negative:",
        (s < 0).sum()
    )

print()


# ============================================================
# 7. WIND SPEED
# ============================================================

print("=" * 70)
print("7. WIND SPEED CHECK")
print("=" * 70)

wind_speed_cols = [
    col for col in df.columns
    if "Ambient WindSpeed" in col
]

for col in wind_speed_cols:

    s = df[col]

    print()
    print(col)

    print("  min :", s.min())
    print("  max :", s.max())
    print("  mean:", s.mean())

    print(
        "  zero:",
        (s == 0).sum(),
        f"({(s == 0).mean() * 100:.2f}%)"
    )

    print(
        "  negative:",
        (s < 0).sum()
    )

print()


# ============================================================
# 8. WIND DIRECTION
# ============================================================

print("=" * 70)
print("8. WIND DIRECTION CHECK")
print("=" * 70)

wind_dir_cols = [
    col for col in df.columns
    if "Ambient WindDir" in col
]

for col in wind_dir_cols:

    s = df[col]

    print()
    print(col)

    print("  min :", s.min())
    print("  max :", s.max())
    print("  mean:", s.mean())

    print(
        "  outside [0, 360]:",
        ((s < 0) | (s >= 360)).sum()
    )

print()


# ============================================================
# 9. TEMPERATURE
# ============================================================

print("=" * 70)
print("9. TEMPERATURE CHECK")
print("=" * 70)

temperature_cols = [
    col for col in df.columns
    if "Ambient Temp." in col
]

for col in temperature_cols:

    s = df[col]

    print()
    print(col)

    print("  min :", s.min())
    print("  max :", s.max())
    print("  mean:", s.mean())

print()


# ============================================================
# END
# ============================================================

print("=" * 70)
print("STEP 1 COMPLETE")
print("=" * 70)