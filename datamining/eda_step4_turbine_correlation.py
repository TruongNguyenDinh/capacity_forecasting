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
# LOAD
# ============================================================

df = pd.read_csv(DATA_PATH)

df["PCTimeStamp"] = pd.to_datetime(
    df["PCTimeStamp"],
    errors="coerce"
)

df = df.sort_values("PCTimeStamp").reset_index(drop=True)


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
# CREATE SIMPLE NAMES
# ============================================================

wind_df = df[wind_speed_cols].copy()
wind_df.columns = TURBINES

power_df = df[power_cols].copy()
power_df.columns = TURBINES


# ============================================================
# 4.1 POWER CORRELATION
# ============================================================

power_corr = power_df.corr(method="pearson")


print()
print("=" * 80)
print("4.1 POWER CORRELATION")
print("=" * 80)

print(
    power_corr.round(3).to_string()
)


plt.figure(figsize=(9, 7))

plt.imshow(
    power_corr,
    vmin=-1,
    vmax=1,
    aspect="auto"
)

plt.colorbar(
    label="Pearson Correlation"
)

plt.xticks(
    range(len(TURBINES)),
    TURBINES
)

plt.yticks(
    range(len(TURBINES)),
    TURBINES
)

plt.title(
    "Power Correlation Between Turbines"
)

for i in range(len(TURBINES)):
    for j in range(len(TURBINES)):

        plt.text(
            j,
            i,
            f"{power_corr.iloc[i, j]:.2f}",
            ha="center",
            va="center"
        )

plt.tight_layout()
plt.show()


# ============================================================
# 4.2 WIND SPEED CORRELATION
# ============================================================

wind_corr = wind_df.corr(method="pearson")


print()
print("=" * 80)
print("4.2 WIND SPEED CORRELATION")
print("=" * 80)

print(
    wind_corr.round(3).to_string()
)


plt.figure(figsize=(9, 7))

plt.imshow(
    wind_corr,
    vmin=-1,
    vmax=1,
    aspect="auto"
)

plt.colorbar(
    label="Pearson Correlation"
)

plt.xticks(
    range(len(TURBINES)),
    TURBINES
)

plt.yticks(
    range(len(TURBINES)),
    TURBINES
)

plt.title(
    "Wind Speed Correlation Between Turbines"
)

for i in range(len(TURBINES)):
    for j in range(len(TURBINES)):

        plt.text(
            j,
            i,
            f"{wind_corr.iloc[i, j]:.2f}",
            ha="center",
            va="center"
        )

plt.tight_layout()
plt.show()


# ============================================================
# 4.3 PLANT POWER CORRELATION
# ============================================================

plant_power = power_df.sum(
    axis=1,
    min_count=7
)

plant_df = power_df.copy()
plant_df["PlantPower"] = plant_power


plant_corr = plant_df.corr()["PlantPower"].drop(
    "PlantPower"
)


print()
print("=" * 80)
print("4.3 TURBINE POWER CORRELATION WITH PLANT POWER")
print("=" * 80)

print(
    plant_corr
    .sort_values(ascending=False)
    .round(3)
    .to_string()
)


# ============================================================
# 4.4 LAG CORRELATION - POWER
# ============================================================

print()
print("=" * 80)
print("4.4 LAG CORRELATION - POWER")
print("=" * 80)


MAX_LAG = 12
# ============================================================
# LAG CORRELATION FUNCTION
# ============================================================

def lag_correlation(
    source,
    target,
    max_lag=12
):
    """
    Correlation between:

        source(t)

    and

        target(t + lag)

    lag > 0 means target is shifted into the future.
    """

    results = []

    for lag in range(0, max_lag + 1):

        if lag == 0:

            x = source
            y = target

        else:

            x = source.iloc[:-lag]
            y = target.iloc[lag:]

        valid = (
            x.notna()
            & y.notna()
        )

        if valid.sum() < 100:

            corr = np.nan

        else:

            corr = x[valid].corr(
                y[valid]
            )

        results.append(
            {
                "lag": lag,
                "minutes": lag * 10,
                "correlation": corr
            }
        )

    return pd.DataFrame(results)


# ============================================================
# POWER LAG CORRELATION
# ============================================================

lag_results = []


for i, source_turbine in enumerate(TURBINES):

    for j, target_turbine in enumerate(TURBINES):

        if source_turbine == target_turbine:
            continue

        source = power_df[source_turbine]
        target = power_df[target_turbine]

        result = lag_correlation(
            source,
            target,
            max_lag=MAX_LAG
        )

        result["source"] = source_turbine
        result["target"] = target_turbine

        lag_results.append(
            result
        )


lag_df = pd.concat(
    lag_results,
    ignore_index=True
)


# ============================================================
# FIND BEST LAG FOR EACH PAIR
# ============================================================

best_lags = []


for (source, target), group in lag_df.groupby(
    ["source", "target"]
):

    group = group.dropna(
        subset=["correlation"]
    )

    if len(group) == 0:
        continue

    best = group.loc[
        group["correlation"].abs().idxmax()
    ]

    best_lags.append(
        {
            "source": source,
            "target": target,
            "best_lag": int(best["lag"]),
            "minutes": int(best["minutes"]),
            "correlation": best["correlation"]
        }
    )


best_lag_df = pd.DataFrame(
    best_lags
)


print()
print("=" * 80)
print("BEST POWER LAG CORRELATION")
print("=" * 80)

print(
    best_lag_df
    .sort_values(
        "correlation",
        ascending=False
    )
    .round(3)
    .to_string(index=False)
)


# ============================================================
# HIGHEST CROSS-TURBINE RELATIONSHIPS
# ============================================================

top_relationships = (
    best_lag_df
    .assign(
        abs_corr=lambda x:
        x["correlation"].abs()
    )
    .sort_values(
        "abs_corr",
        ascending=False
    )
)


print()
print("=" * 80)
print("TOP CROSS-TURBINE RELATIONSHIPS")
print("=" * 80)

print(
    top_relationships[
        [
            "source",
            "target",
            "best_lag",
            "minutes",
            "correlation"
        ]
    ]
    .head(20)
    .round(3)
    .to_string(index=False)
)