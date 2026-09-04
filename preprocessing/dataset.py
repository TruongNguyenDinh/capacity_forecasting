from pathlib import Path

import numpy as np
import pandas as pd


# ============================================================
# CONFIG
# ============================================================

BASE_DIR = Path(__file__).resolve().parent.parent

INPUT_FILE = BASE_DIR / "dataset" / "data_cleaned.csv"
OUTPUT_DIR = BASE_DIR / "dataset" / "prepared"

LOOKBACK = 12          # 12 x 10 minutes = 2 hours
HORIZON = 1            # Predict next 10 minutes

TRAIN_RATIO = 0.70
VAL_RATIO = 0.15
TEST_RATIO = 0.15


# ============================================================
# LOAD DATA
# ============================================================

print("=" * 70)
print("LOAD CLEANED DATA")
print("=" * 70)

df = pd.read_csv(INPUT_FILE)

df["PCTimeStamp"] = pd.to_datetime(
    df["PCTimeStamp"],
    errors="coerce"
)

df = df.dropna(subset=["PCTimeStamp"])

df = df.sort_values("PCTimeStamp").reset_index(drop=True)

print(f"Rows: {len(df):,}")


# ============================================================
# CHECK TIMESTAMP
# ============================================================

print("\n" + "=" * 70)
print("CHECK TIMESTAMP")
print("=" * 70)

time_diff = df["PCTimeStamp"].diff()

invalid_intervals = (
    time_diff.notna()
    & (time_diff != pd.Timedelta(minutes=10))
)

print(
    f"Non-10-minute intervals: "
    f"{invalid_intervals.sum():,}"
)


# ============================================================
# DEFINE FEATURES
# ============================================================

wind_speed_cols = [
    col for col in df.columns
    if "Ambient WindSpeed" in col
]

wind_dir_cols = [
    col for col in df.columns
    if "Ambient WindDir" in col
]

temperature_cols = [
    col for col in df.columns
    if "Ambient Temp" in col
]

power_cols = [
    col for col in df.columns
    if "Grid Production Power" in col
]


print("\n" + "=" * 70)
print("FEATURES")
print("=" * 70)

print(f"Wind speed  : {len(wind_speed_cols)}")
print(f"Wind dir    : {len(wind_dir_cols)}")
print(f"Temperature : {len(temperature_cols)}")
print(f"Power       : {len(power_cols)}")


# ============================================================
# WIND DIRECTION -> SIN / COS
# ============================================================

for col in wind_dir_cols:

    angle_rad = np.deg2rad(df[col])

    df[f"{col}_sin"] = np.sin(angle_rad)
    df[f"{col}_cos"] = np.cos(angle_rad)


wind_dir_transformed_cols = []

for col in wind_dir_cols:
    wind_dir_transformed_cols.append(f"{col}_sin")
    wind_dir_transformed_cols.append(f"{col}_cos")


# ============================================================
# FINAL FEATURES
# ============================================================

feature_cols = (
    wind_speed_cols
    + temperature_cols
    + power_cols
    + wind_dir_transformed_cols
)


print("\nTotal input features:", len(feature_cols))

print("\nFeatures:")
for i, col in enumerate(feature_cols, start=1):
    print(f"{i:2d}. {col}")


# ============================================================
# TARGET
# ============================================================

# Target = total plant power at t + 10 minutes
#
# WTG01 + WTG02 + ... + WTG07

df["PlantPower"] = df[power_cols].sum(
    axis=1,
    min_count=len(power_cols)
)

target_col = "PlantPower"

print("\nTarget:")
print(f"  {target_col} at t + {HORIZON} timestep")


# ============================================================
# KEEP ONLY REQUIRED DATA
# ============================================================

required_cols = [
    "PCTimeStamp"
] + feature_cols + [target_col]

data = df[required_cols].copy()


# ============================================================
# REMOVE NaN SEQUENCES
# ============================================================

print("\n" + "=" * 70)
print("CREATE SEQUENCES")
print("=" * 70)

X = []
y = []
timestamps = []

total_possible = (
    len(data) - LOOKBACK - HORIZON + 1
)

skipped = 0


for i in range(total_possible):

    history_start = i
    history_end = i + LOOKBACK

    target_index = history_end + HORIZON - 1

    history = data.iloc[
        history_start:history_end
    ]

    target = data.iloc[
        target_index
    ]

    # --------------------------------------------------------
    # Check timestamp continuity
    # --------------------------------------------------------

    history_time = history["PCTimeStamp"]

    history_diff = history_time.diff().dropna()

    history_continuous = (
        (history_diff == pd.Timedelta(minutes=10)).all()
    )

    if not history_continuous:
        skipped += 1
        continue

    # --------------------------------------------------------
    # Check target timestamp
    # --------------------------------------------------------

    last_history_time = history_time.iloc[-1]
    target_time = target["PCTimeStamp"]

    expected_target_time = (
        last_history_time
        + pd.Timedelta(minutes=10)
    )

    if target_time != expected_target_time:
        skipped += 1
        continue

    # --------------------------------------------------------
    # Check missing values
    # --------------------------------------------------------

    history_values = history[feature_cols]

    if history_values.isna().any().any():
        skipped += 1
        continue

    if pd.isna(target[target_col]):
        skipped += 1
        continue

    # --------------------------------------------------------
    # Store
    # --------------------------------------------------------

    X.append(
        history_values.to_numpy(
            dtype=np.float32
        )
    )

    y.append(
        np.float32(target[target_col])
    )

    timestamps.append(target_time)


X = np.asarray(X, dtype=np.float32)
y = np.asarray(y, dtype=np.float32)
timestamps = np.asarray(
    timestamps,
    dtype="datetime64[ns]"
)


print(f"Possible sequences : {total_possible:,}")
print(f"Skipped sequences  : {skipped:,}")
print(f"Valid sequences    : {len(X):,}")


# ============================================================
# TRAIN / VALIDATION / TEST SPLIT
# ============================================================

print("\n" + "=" * 70)
print("TRAIN / VALIDATION / TEST SPLIT")
print("=" * 70)

n_samples = len(X)

train_end = int(
    n_samples * TRAIN_RATIO
)

val_end = train_end + int(
    n_samples * VAL_RATIO
)

X_train = X[:train_end]
y_train = y[:train_end]
ts_train = timestamps[:train_end]

X_val = X[train_end:val_end]
y_val = y[train_end:val_end]
ts_val = timestamps[train_end:val_end]

X_test = X[val_end:]
y_test = y[val_end:]
ts_test = timestamps[val_end:]


print(f"Train: {len(X_train):,}")
print(f"Val  : {len(X_val):,}")
print(f"Test : {len(X_test):,}")


print("\nTime ranges:")

print(
    f"Train: "
    f"{ts_train[0]} → {ts_train[-1]}"
)

print(
    f"Val  : "
    f"{ts_val[0]} → {ts_val[-1]}"
)

print(
    f"Test : "
    f"{ts_test[0]} → {ts_test[-1]}"
)


# ============================================================
# SAVE
# ============================================================

OUTPUT_DIR.mkdir(
    parents=True,
    exist_ok=True
)


np.savez_compressed(
    OUTPUT_DIR / "train.npz",
    X=X_train,
    y=y_train,
    timestamps=ts_train
)

np.savez_compressed(
    OUTPUT_DIR / "val.npz",
    X=X_val,
    y=y_val,
    timestamps=ts_val
)

np.savez_compressed(
    OUTPUT_DIR / "test.npz",
    X=X_test,
    y=y_test,
    timestamps=ts_test
)


# ============================================================
# SAVE FEATURE INFORMATION
# ============================================================

feature_info = pd.DataFrame({
    "index": range(len(feature_cols)),
    "feature": feature_cols
})

feature_info.to_csv(
    OUTPUT_DIR / "features.csv",
    index=False
)


# ============================================================
# SUMMARY
# ============================================================

print("\n" + "=" * 70)
print("DATASET SUMMARY")
print("=" * 70)

print(f"LOOKBACK : {LOOKBACK} steps")
print(f"          {LOOKBACK * 10} minutes")

print(f"HORIZON  : {HORIZON} step")
print(f"          {HORIZON * 10} minutes")

print(f"Features : {len(feature_cols)}")

print(f"\nX_train shape: {X_train.shape}")
print(f"y_train shape: {y_train.shape}")

print(f"X_val shape  : {X_val.shape}")
print(f"y_val shape  : {y_val.shape}")

print(f"X_test shape : {X_test.shape}")
print(f"y_test shape : {y_test.shape}")

print(f"\nSaved to:")
print(OUTPUT_DIR)

print("\nDataset preparation completed.")
