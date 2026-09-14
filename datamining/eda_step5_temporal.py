from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt


# ============================================================
# CONFIG
# ============================================================

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_PATH = BASE_DIR / "dataset" / "data_cleaned.csv"

TURBINES = [
    "WTG01",
    "WTG02",
    "WTG03",
    "WTG04",
    "WTG05",
    "WTG06",
    "WTG07",
]


# ============================================================
# LOAD DATA
# ============================================================

df = pd.read_csv(DATA_PATH)

df["PCTimeStamp"] = pd.to_datetime(
    df["PCTimeStamp"],
    errors="coerce"
)

df = df.dropna(
    subset=["PCTimeStamp"]
).sort_values(
    "PCTimeStamp"
).reset_index(drop=True)


# ============================================================
# COLUMN GROUPS
# ============================================================

wind_speed_cols = [
    col for col in df.columns
    if "Ambient WindSpeed" in col
]

power_cols = [
    col for col in df.columns
    if "Grid Production Power" in col
]


# ============================================================
# PLANT POWER
# ============================================================

df["PlantPower"] = df[power_cols].sum(
    axis=1,
    min_count=7
)


# ============================================================
# TIME FEATURES
# ============================================================

df["Hour"] = df["PCTimeStamp"].dt.hour
df["Month"] = df["PCTimeStamp"].dt.month
df["DayOfWeek"] = df["PCTimeStamp"].dt.dayofweek


# ============================================================
# PLANT POWER BY HOUR
# ============================================================

hourly_power = (
    df
    .groupby("Hour")["PlantPower"]
    .agg(
        mean="mean",
        median="median",
        count="count"
    )
)


print()
print("=" * 80)
print("5.1 PLANT POWER BY HOUR")
print("=" * 80)

print(
    hourly_power
    .round(2)
    .to_string()
)


# ============================================================
# WIND SPEED BY HOUR
# ============================================================

df["MeanWindSpeed"] = df[
    wind_speed_cols
].mean(
    axis=1
)

hourly_wind = (
    df
    .groupby("Hour")["MeanWindSpeed"]
    .agg(
        mean="mean",
        median="median",
        count="count"
    )
)


print()
print("=" * 80)
print("5.2 WIND SPEED BY HOUR")
print("=" * 80)

print(
    hourly_wind
    .round(2)
    .to_string()
)


# ============================================================
# FIGURE 1
# HOURLY PATTERN
# ============================================================

fig, axes = plt.subplots(
    2,
    1,
    figsize=(13, 10)
)


# ------------------------------------------------------------
# Plant Power
# ------------------------------------------------------------

axes[0].plot(
    hourly_power.index,
    hourly_power["mean"],
    marker="o",
    linewidth=2,
    label="Mean"
)

axes[0].plot(
    hourly_power.index,
    hourly_power["median"],
    marker="o",
    linewidth=2,
    label="Median"
)

axes[0].set_title(
    "Plant Power by Hour of Day"
)

axes[0].set_xlabel(
    "Hour"
)

axes[0].set_ylabel(
    "Plant Power (kW)"
)

axes[0].set_xticks(
    range(24)
)

axes[0].grid(True)
axes[0].legend()


# ------------------------------------------------------------
# Wind Speed
# ------------------------------------------------------------

axes[1].plot(
    hourly_wind.index,
    hourly_wind["mean"],
    marker="o",
    linewidth=2,
    label="Mean"
)

axes[1].plot(
    hourly_wind.index,
    hourly_wind["median"],
    marker="o",
    linewidth=2,
    label="Median"
)

axes[1].set_title(
    "Mean Wind Speed by Hour of Day"
)

axes[1].set_xlabel(
    "Hour"
)

axes[1].set_ylabel(
    "Wind Speed (m/s)"
)

axes[1].set_xticks(
    range(24)
)

axes[1].grid(True)
axes[1].legend()


plt.tight_layout()
plt.show()


# ============================================================
# PLANT POWER BY MONTH
# ============================================================

monthly_power = (
    df
    .groupby("Month")["PlantPower"]
    .agg(
        mean="mean",
        median="median",
        count="count"
    )
)


print()
print("=" * 80)
print("5.3 PLANT POWER BY MONTH")
print("=" * 80)

print(
    monthly_power
    .round(2)
    .to_string()
)


# ============================================================
# FIGURE 2
# MONTHLY PATTERN
# ============================================================

plt.figure(figsize=(13, 6))

plt.plot(
    monthly_power.index,
    monthly_power["mean"],
    marker="o",
    linewidth=2,
    label="Mean"
)

plt.plot(
    monthly_power.index,
    monthly_power["median"],
    marker="o",
    linewidth=2,
    label="Median"
)

plt.title(
    "Plant Power by Month"
)

plt.xlabel(
    "Month"
)

plt.ylabel(
    "Plant Power (kW)"
)

plt.xticks(
    range(1, 13)
)

plt.grid(True)
plt.legend()

plt.tight_layout()
plt.show()


# ============================================================
# FIGURE 3
# 30-DAY PLANT POWER TIME SERIES
# ============================================================

# Lấy một đoạn 30 ngày ở giữa dataset
start_date = df["PCTimeStamp"].min()
end_date = start_date + pd.Timedelta(days=30)

sample_30d = df[
    (df["PCTimeStamp"] >= start_date)
    &
    (df["PCTimeStamp"] <= end_date)
]


plt.figure(figsize=(16, 6))

plt.plot(
    sample_30d["PCTimeStamp"],
    sample_30d["PlantPower"],
    linewidth=0.8
)

plt.title(
    "Plant Power - First 30 Days"
)

plt.xlabel(
    "Time"
)

plt.ylabel(
    "Plant Power (kW)"
)

plt.grid(True)

plt.tight_layout()
plt.show()


# ============================================================
# FIGURE 4
# DAILY PLANT POWER
# ============================================================

df["Date"] = df["PCTimeStamp"].dt.date

daily_power = (
    df
    .groupby("Date")["PlantPower"]
    .agg(
        mean="mean",
        median="median",
        max="max",
        min="min"
    )
)


plt.figure(figsize=(16, 6))

plt.plot(
    pd.to_datetime(daily_power.index),
    daily_power["mean"],
    linewidth=1
)

plt.title(
    "Daily Mean Plant Power"
)

plt.xlabel(
    "Date"
)

plt.ylabel(
    "Mean Plant Power (kW)"
)

plt.grid(True)

plt.tight_layout()
plt.show()


# ============================================================
# SUMMARY
# ============================================================

print()
print("=" * 80)
print("TEMPORAL EDA SUMMARY")
print("=" * 80)

print(
    f"Start : {df['PCTimeStamp'].min()}"
)

print(
    f"End   : {df['PCTimeStamp'].max()}"
)

print(
    f"Days  : "
    f"{(df['PCTimeStamp'].max() - df['PCTimeStamp'].min()).days}"
)