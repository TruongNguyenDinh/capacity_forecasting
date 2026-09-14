"""
Aggregate 10-minute SCADA data into daily data, ready to feed into a
TimeSeriesDataSet with time_idx = day index (instead of 10-minute
index). This avoids the recursive/climatology hack from before --
every input here is real historical data, no future estimation
needed, because we're only ever using PAST days to predict future
days directly (not chaining single 10-minute predictions).
"""

from pathlib import Path

import numpy as np
import pandas as pd

# ============================================================
# CONFIG -- reuse the same paths/columns convention as the main pipeline
# ============================================================

BASE_DIR = Path("/home/j4vis/projects/capacity_forecasting")
INPUT_FILE = BASE_DIR / "dataset" / "data_cleaned.csv"
OUTPUT_FILE = BASE_DIR / "dataset" / "data_daily.csv"


# ============================================================
# LOAD + CLEAN (same steps as train_tft.ipynb)
# ============================================================

df = pd.read_csv(INPUT_FILE)

df["PCTimeStamp"] = pd.to_datetime(df["PCTimeStamp"], errors="coerce")
df = df.dropna(subset=["PCTimeStamp"])
df = df.sort_values("PCTimeStamp").reset_index(drop=True)

wind_speed_cols = [c for c in df.columns if "Ambient WindSpeed" in c]
wind_dir_cols = [c for c in df.columns if "Ambient WindDir" in c]
temperature_cols = [c for c in df.columns if "Ambient Temp" in c]
power_cols = [c for c in df.columns if "Grid Production Power" in c]

# clip negative power (parasitic/auxiliary consumption) same as main pipeline
df[power_cols] = df[power_cols].clip(lower=0)

# wind direction -> sin/cos BEFORE aggregating (averaging raw degrees
# across a day is wrong -- e.g. mean of 350 deg and 10 deg should be
# ~0 deg, not 180 deg. Averaging sin/cos components handles this
# correctly, a.k.a. circular mean.)
wind_dir_transformed_cols = []
for col in wind_dir_cols:
    angle_rad = np.deg2rad(df[col])
    df[f"{col}_sin"] = np.sin(angle_rad)
    df[f"{col}_cos"] = np.cos(angle_rad)
    wind_dir_transformed_cols += [f"{col}_sin", f"{col}_cos"]

df["PlantPower"] = df[power_cols].sum(axis=1, min_count=len(power_cols))

df["date"] = df["PCTimeStamp"].dt.date


# ============================================================
# DAILY AGGREGATION
# ============================================================

agg_dict = {}

for col in wind_speed_cols:
    agg_dict[f"{col}_mean"] = (col, "mean")
    agg_dict[f"{col}_max"] = (col, "max")

for col in temperature_cols:
    agg_dict[f"{col}_mean"] = (col, "mean")

for col in wind_dir_transformed_cols:
    agg_dict[f"{col}_mean"] = (col, "mean")  # circular mean via sin/cos avg

for col in power_cols:
    agg_dict[f"{col}_mean"] = (col, "mean")  # avg power that day (kW)

agg_dict["PlantPower_mean"] = ("PlantPower", "mean")   # avg plant power (kW)
agg_dict["PlantPower_max"] = ("PlantPower", "max")     # peak instantaneous power that day
agg_dict["n_readings"] = ("PlantPower", "count")       # data-quality check: readings per day

daily = df.groupby("date").agg(**agg_dict).reset_index()

daily["date"] = pd.to_datetime(daily["date"])

# Daily total energy in MWh, from average power (kW) x 24h, /1000 for MW
daily["PlantEnergy_MWh"] = daily["PlantPower_mean"] * 24 / 1000

# flag incomplete days (a full day @ 10-min resolution = 144 readings)
EXPECTED_READINGS_PER_DAY = 144
daily["is_complete_day"] = daily["n_readings"] >= (EXPECTED_READINGS_PER_DAY * 0.9)  # allow 10% missing

print(f"Total days       : {len(daily)}")
print(f"Complete days     : {daily['is_complete_day'].sum()}")
print(f"Incomplete days   : {(~daily['is_complete_day']).sum()}")


# ============================================================
# CALENDAR FEATURES (known future -- exact, no estimation needed
# at daily granularity, unlike the 10-min recursive case)
# ============================================================

daily["dow_sin"] = np.sin(2 * np.pi * daily["date"].dt.dayofweek / 7)
daily["dow_cos"] = np.cos(2 * np.pi * daily["date"].dt.dayofweek / 7)

daily["doy_sin"] = np.sin(2 * np.pi * daily["date"].dt.dayofyear / 365.25)
daily["doy_cos"] = np.cos(2 * np.pi * daily["date"].dt.dayofyear / 365.25)

daily["month_sin"] = np.sin(2 * np.pi * daily["date"].dt.month / 12)
daily["month_cos"] = np.cos(2 * np.pi * daily["date"].dt.month / 12)

daily["time_idx"] = (
    (daily["date"] - daily["date"].iloc[0]).dt.days
)  # integer day index, gaps preserved if any days are missing entirely

daily["group_id"] = "wind_farm"


# ============================================================
# SAVE
# ============================================================

OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
daily.to_csv(OUTPUT_FILE, index=False)

print()
print(f"Saved daily dataset to: {OUTPUT_FILE}")
print(f"Columns: {list(daily.columns)}")
print()
print(daily.head())