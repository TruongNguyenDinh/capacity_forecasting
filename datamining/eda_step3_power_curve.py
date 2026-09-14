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

wind_speed_cols = [
    col for col in df.columns
    if "Ambient WindSpeed" in col
]

power_cols = [
    col for col in df.columns
    if "Grid Production Power" in col
]


# ============================================================
# SETTINGS
# ============================================================

bins = np.arange(0, 32.5, 0.5)

# Lưu power curve của từng turbine
power_curves = {}


# ============================================================
# CALCULATE POWER CURVES
# ============================================================

for turbine, ws_col, power_col in zip(
    TURBINES,
    wind_speed_cols,
    power_cols
):

    data = df[
        [ws_col, power_col]
    ].dropna().copy()

    data["wind_bin"] = pd.cut(
        data[ws_col],
        bins=bins,
        right=False
    )

    grouped = (
        data
        .groupby(
            "wind_bin",
            observed=True
        )[power_col]
        .agg(
            mean="mean",
            median="median",
            count="count",
            p10=lambda x: x.quantile(0.10),
            p90=lambda x: x.quantile(0.90),
        )
        .reset_index()
    )

    # Midpoint của bin
    grouped["wind_speed"] = (
        grouped["wind_bin"]
        .apply(lambda x: x.left + 0.25)
    )

    # Bỏ bin quá ít dữ liệu
    grouped = grouped[
        grouped["count"] >= 20
    ].copy()

    power_curves[turbine] = grouped


# ============================================================
# FIGURE
# 4 ROWS × 2 COLUMNS
# ============================================================

fig, axes = plt.subplots(
    4,
    2,
    figsize=(16, 20)
)

axes = axes.flatten()


# ============================================================
# 7 TURBINES
# ============================================================

for i, turbine in enumerate(TURBINES):

    ax = axes[i]

    grouped = power_curves[turbine]

    # --------------------------------------------------------
    # Raw data
    # --------------------------------------------------------

    ws_col = wind_speed_cols[i]
    power_col = power_cols[i]

    raw = df[
        [ws_col, power_col]
    ].dropna()

    ax.scatter(
        raw[ws_col],
        raw[power_col],
        s=2,
        alpha=0.08,
        label="Raw"
    )

    # --------------------------------------------------------
    # Median
    # --------------------------------------------------------

    ax.plot(
        grouped["wind_speed"],
        grouped["median"],
        linewidth=2,
        label="Median"
    )

    # --------------------------------------------------------
    # Mean
    # --------------------------------------------------------

    ax.plot(
        grouped["wind_speed"],
        grouped["mean"],
        linewidth=2,
        linestyle="--",
        label="Mean"
    )

    # --------------------------------------------------------
    # Axis
    # --------------------------------------------------------

    ax.set_title(
        turbine,
        fontsize=14
    )

    ax.set_xlabel(
        "Wind Speed (m/s)"
    )

    ax.set_ylabel(
        "Power (kW)"
    )

    ax.set_xlim(0, 25)
    ax.set_ylim(-100, 4400)

    ax.grid(True)

    ax.legend()


# ============================================================
# MEDIAN OF 7 TURBINES
# ============================================================

ax = axes[7]


# Tạo dataframe chứa median curve
median_data = []

for turbine in TURBINES:

    curve = power_curves[turbine][
        [
            "wind_speed",
            "median"
        ]
    ].copy()

    curve["turbine"] = turbine

    median_data.append(curve)


median_df = pd.concat(
    median_data,
    ignore_index=True
)


# Median giữa 7 turbine tại mỗi wind speed
overall_median = (
    median_df
    .groupby("wind_speed")["median"]
    .median()
    .reset_index()
)


# ------------------------------------------------------------
# Vẽ median của từng turbine mờ
# ------------------------------------------------------------

for turbine in TURBINES:

    curve = power_curves[turbine]

    ax.plot(
        curve["wind_speed"],
        curve["median"],
        linewidth=1,
        alpha=0.4
    )


# ------------------------------------------------------------
# Overall Median
# ------------------------------------------------------------

ax.plot(
    overall_median["wind_speed"],
    overall_median["median"],
    linewidth=3,
    label="Overall Median"
)


ax.set_title(
    "MEDIAN - 7 Turbines",
    fontsize=14
)

ax.set_xlabel(
    "Wind Speed (m/s)"
)

ax.set_ylabel(
    "Median Power (kW)"
)

ax.set_xlim(0, 25)
ax.set_ylim(-100, 4400)

ax.grid(True)

ax.legend()


# ============================================================
# FIGURE TITLE
# ============================================================

fig.suptitle(
    "Power Curve Analysis - 7 Wind Turbines",
    fontsize=20
)

plt.tight_layout(
    rect=[0, 0, 1, 0.97]
)

plt.show()


# ============================================================
# PRINT MEDIAN TABLE
# ============================================================

print()
print("=" * 90)
print("OVERALL MEDIAN POWER CURVE")
print("=" * 90)

print(
    overall_median
    .round(2)
    .to_string(index=False)
)