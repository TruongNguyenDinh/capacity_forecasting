from pathlib import Path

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
# LOAD
# ============================================================

df = pd.read_csv(DATA_PATH)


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

temperature_cols = [
    col for col in df.columns
    if "Ambient Temp." in col
]

print("=" * 80)
print("ZERO POWER VS WIND SPEED")
print("=" * 80)

bins = [0, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 100]
labels = [
    "0-2",
    "2-3",
    "3-4",
    "4-5",
    "5-6",
    "6-8",
    "8-10",
    "10-12",
    "12-15",
    "15-20",
    "20+"
]

for turbine, ws_col, power_col in zip(
    TURBINES,
    wind_speed_cols,
    power_cols
):

    temp = df[[ws_col, power_col]].dropna().copy()

    temp["wind_bin"] = pd.cut(
        temp[ws_col],
        bins=bins,
        labels=labels,
        right=False
    )

    zero = temp[temp[power_col] == 0]

    counts = zero["wind_bin"].value_counts().reindex(labels, fill_value=0)

    print(f"\n{turbine}")

    total_zero = len(zero)

    for label, count in counts.items():

        percentage = (
            count / total_zero * 100
            if total_zero > 0
            else 0
        )

        print(
            f"  Wind {label:>5} m/s : "
            f"{count:>6,} "
            f"({percentage:6.2f}%)"
        )
# ============================================================
# PROBABILITY OF ZERO POWER GIVEN WIND SPEED
# ============================================================

print("=" * 80)
print("P(POWER = 0 | WIND SPEED)")
print("=" * 80)

bins = [0, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 100]

labels = [
    "0-2",
    "2-3",
    "3-4",
    "4-5",
    "5-6",
    "6-8",
    "8-10",
    "10-12",
    "12-15",
    "15-20",
    "20+"
]

for turbine, ws_col, power_col in zip(
    TURBINES,
    wind_speed_cols,
    power_cols
):

    temp = df[[ws_col, power_col]].dropna().copy()

    temp["wind_bin"] = pd.cut(
        temp[ws_col],
        bins=bins,
        labels=labels,
        right=False
    )

    print(f"\n{turbine}")

    for label in labels:

        subset = temp[
            temp["wind_bin"] == label
        ]

        if len(subset) == 0:
            continue

        zero_count = (
            subset[power_col] == 0
        ).sum()

        probability = (
            zero_count / len(subset) * 100
        )

        print(
            f"  Wind {label:>5} m/s : "
            f"{probability:6.2f}% "
            f"({zero_count:,}/{len(subset):,})"
        )
# ============================================================
# 1. WIND SPEED DISTRIBUTION
# ============================================================

plt.figure(figsize=(12, 6))

for turbine, col in zip(TURBINES, wind_speed_cols):

    plt.hist(
        df[col].dropna(),
        bins=60,
        alpha=0.35,
        label=turbine
    )

plt.xlabel("Wind Speed (m/s)")
plt.ylabel("Frequency")
plt.title("Wind Speed Distribution")
plt.legend()
plt.grid(True)
plt.tight_layout()
plt.show()


# ============================================================
# 2. POWER DISTRIBUTION
# ============================================================

plt.figure(figsize=(12, 6))

for turbine, col in zip(TURBINES, power_cols):

    plt.hist(
        df[col].dropna(),
        bins=60,
        alpha=0.35,
        label=turbine
    )

plt.xlabel("Power (kW)")
plt.ylabel("Frequency")
plt.title("Power Distribution")
plt.legend()
plt.grid(True)
plt.tight_layout()
plt.show()


# ============================================================
# 3. TEMPERATURE DISTRIBUTION
# ============================================================

plt.figure(figsize=(12, 6))

for turbine, col in zip(TURBINES, temperature_cols):

    plt.hist(
        df[col].dropna(),
        bins=40,
        alpha=0.35,
        label=turbine
    )

plt.xlabel("Temperature (°C)")
plt.ylabel("Frequency")
plt.title("Temperature Distribution")
plt.legend()
plt.grid(True)
plt.tight_layout()
plt.show()


# ============================================================
# 4. POWER = 0 VS WIND SPEED
# ============================================================

# ============================================================
# POWER ZERO ANALYSIS
# ============================================================

plt.figure(figsize=(12, 6))

for turbine, ws_col, power_col in zip(
    TURBINES,
    wind_speed_cols,
    power_cols
):

    zero_power_wind = df.loc[
        df[power_col] == 0,
        ws_col
    ].dropna()

    plt.hist(
        zero_power_wind,
        bins=40,
        alpha=0.35,
        label=turbine
    )

plt.xlabel("Wind Speed (m/s)")
plt.ylabel("Frequency")
plt.title("Wind Speed Distribution When Power = 0")
plt.legend()
plt.grid(True)
plt.tight_layout()
plt.show()
