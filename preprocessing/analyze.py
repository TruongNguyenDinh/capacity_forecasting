from pathlib import Path
import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent.parent
FILE = BASE_DIR / "dataset" / "data.csv"

df = pd.read_csv(FILE)

TIME_COL = "PCTimeStamp"

POWER_COLS = [
    col for col in df.columns
    if "Grid Production Power" in col
]

WIND_SPEED_COLS = [
    col for col in df.columns
    if "WindSpeed" in col
]

WIND_DIR_COLS = [
    col for col in df.columns
    if "WindDir" in col
]

TEMP_COLS = [
    col for col in df.columns
    if "Temp." in col
]


def section(title):
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


section("1. DATASET")

print(f"File: {FILE}")
print(f"Rows: {len(df):,}")
print(f"Columns: {len(df.columns)}")
print(f"Memory: {df.memory_usage(deep=True).sum() / 1024**2:.2f} MB")


section("2. TIMESTAMP")

df[TIME_COL] = pd.to_datetime(
    df[TIME_COL],
    errors="coerce"
)

print(f"Invalid timestamp: {df[TIME_COL].isna().sum():,}")
print(f"Start: {df[TIME_COL].min()}")
print(f"End:   {df[TIME_COL].max()}")
print(f"Unique timestamps: {df[TIME_COL].nunique():,}")
print(f"Duplicate timestamps: {df[TIME_COL].duplicated().sum():,}")

time_diff = df[TIME_COL].sort_values().diff().dropna()

print("\nTime interval distribution:")
print(
    time_diff
    .value_counts()
    .sort_index()
    .head(20)
    .to_string()
)

print("\nMost common interval:")
print(time_diff.mode().iloc[0])


section("3. MISSING DATA")

missing = pd.DataFrame({
    "missing": df.isna().sum(),
    "percent": df.isna().mean() * 100
})

missing = missing[missing["missing"] > 0]
missing = missing.sort_values("missing", ascending=False)

if len(missing) == 0:
    print("No missing values.")
else:
    print(missing.to_string())


section("4. MISSING DATA BY TURBINE")

for turbine in range(1, 8):
    prefix = f"WTG{turbine:02d}_"

    cols = [
        col for col in df.columns
        if col.startswith(prefix)
    ]

    total_missing = df[cols].isna().sum().sum()
    total_values = len(df) * len(cols)

    print(
        f"WTG{turbine:02d}: "
        f"{total_missing:,} missing / "
        f"{total_values:,} "
        f"({total_missing / total_values * 100:.3f}%)"
    )


section("5. WIND SPEED")

wind_stats = df[WIND_SPEED_COLS].describe().T

print(
    wind_stats[
        ["count", "mean", "std", "min", "25%", "50%", "75%", "max"]
    ].to_string()
)

print("\nNegative wind speed:")

for col in WIND_SPEED_COLS:
    count = (df[col] < 0).sum()

    if count > 0:
        print(f"{col}: {count:,}")


section("6. WIND DIRECTION")

wind_dir_stats = df[WIND_DIR_COLS].describe().T

print(
    wind_dir_stats[
        ["count", "mean", "std", "min", "25%", "50%", "75%", "max"]
    ].to_string()
)

print("\nInvalid wind direction:")

for col in WIND_DIR_COLS:
    invalid = ((df[col] < 0) | (df[col] > 360)).sum()

    if invalid > 0:
        print(f"{col}: {invalid:,}")


section("7. TEMPERATURE")

temp_stats = df[TEMP_COLS].describe().T

print(
    temp_stats[
        ["count", "mean", "std", "min", "25%", "50%", "75%", "max"]
    ].to_string()
)


section("8. POWER")

power_stats = df[POWER_COLS].describe().T

print(
    power_stats[
        ["count", "mean", "std", "min", "25%", "50%", "75%", "max"]
    ].to_string()
)


section("9. NEGATIVE POWER")

for col in POWER_COLS:
    negative = (df[col] < 0).sum()
    negative_percent = negative / len(df) * 100

    print(
        f"{col}: "
        f"{negative:,} "
        f"({negative_percent:.3f}%)"
    )


section("10. ZERO POWER")

for col in POWER_COLS:
    zero = (df[col] == 0).sum()
    zero_percent = zero / len(df) * 100

    print(
        f"{col}: "
        f"{zero:,} "
        f"({zero_percent:.3f}%)"
    )


section("11. POWER ABOVE RATED POWER")

RATED_POWER = 4200.192

for col in POWER_COLS:
    above = (df[col] > RATED_POWER).sum()
    above_percent = above / len(df) * 100

    print(
        f"{col}: "
        f"{above:,} "
        f"({above_percent:.3f}%)"
    )


section("12. POWER NEAR RATED POWER")

for col in POWER_COLS:
    near_rated = (
        df[col].between(
            RATED_POWER * 0.98,
            RATED_POWER * 1.01
        )
    ).sum()

    percent = near_rated / len(df) * 100

    print(
        f"{col}: "
        f"{near_rated:,} "
        f"({percent:.3f}%)"
    )


section("13. PLANT POWER")

plant_power = df[POWER_COLS].sum(axis=1, min_count=1)

print("Plant power statistics:")
print(plant_power.describe().to_string())

print(f"\nPlant rated power: {RATED_POWER * 7:.3f} kW")
print(f"Plant rated power: {RATED_POWER * 7 / 1000:.3f} MW")

print(
    f"Plant power > rated: "
    f"{(plant_power > RATED_POWER * 7).sum():,}"
)


section("14. PLANT POWER MISSING")

all_power_missing = df[POWER_COLS].isna().all(axis=1)

some_power_missing = df[POWER_COLS].isna().any(axis=1)

print(
    f"All 7 turbines missing: "
    f"{all_power_missing.sum():,}"
)

print(
    f"At least 1 turbine missing: "
    f"{some_power_missing.sum():,}"
)


section("15. TURBINE OFFLINE INDICATOR")

for col in POWER_COLS:
    offline = (df[col] < 0).sum()

    print(
        f"{col}: "
        f"{offline:,} negative-power samples"
    )


section("16. DUPLICATE ROWS")

print(f"Duplicate rows: {df.duplicated().sum():,}")


section("17. DATA QUALITY SUMMARY")

print(f"Rows:                 {len(df):,}")
print(f"Columns:              {len(df.columns)}")
print(f"Duplicate rows:       {df.duplicated().sum():,}")
print(f"Duplicate timestamps: {df[TIME_COL].duplicated().sum():,}")
print(f"Invalid timestamps:   {df[TIME_COL].isna().sum():,}")
print(f"Missing cells:        {df.isna().sum().sum():,}")
print(
    f"Missing percentage:   "
    f"{df.isna().mean().mean() * 100:.3f}%"
)

print("\nAnalysis completed.")