from pathlib import Path
import numpy as np
import pandas as pd


# ============================================================
# CONFIG
# ============================================================

BASE_DIR = Path(__file__).resolve().parents[1]

INPUT_FILE = BASE_DIR / "dataset" / "data_cleaned.csv"
OUTPUT_DIR = BASE_DIR / "dataset" / "prepared_v4"

LOOKBACK = 12       # 12 x 10 phút = 2 giờ
HORIZON = 1         # dự đoán 10 phút tiếp theo

TRAIN_RATIO = 0.70
VAL_RATIO = 0.15
TEST_RATIO = 0.15


# ============================================================
# LOAD DATA
# ============================================================

print("=" * 70)
print("V4 DATASET PREPARATION")
print("=" * 70)

print(f"\nInput : {INPUT_FILE}")
print(f"Output: {OUTPUT_DIR}")

df = pd.read_csv(INPUT_FILE)

print(f"\nRaw shape: {df.shape}")


# ============================================================
# DATETIME
# ============================================================

df["PCTimeStamp"] = pd.to_datetime(
    df["PCTimeStamp"],
    errors="coerce"
)

# Remove invalid timestamp
df = df.dropna(subset=["PCTimeStamp"])

# Sort chronologically
df = df.sort_values("PCTimeStamp").reset_index(drop=True)

print(
    f"Date range: "
    f"{df['PCTimeStamp'].min()} -> "
    f"{df['PCTimeStamp'].max()}"
)


# ============================================================
# COLUMN GROUPS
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
    if "Ambient Temp." in col
]

power_cols = [
    col for col in df.columns
    if "Grid Production Power" in col
]


print("\nDetected columns:")
print(f"Wind speed   : {len(wind_speed_cols)}")
print(f"Wind direction: {len(wind_dir_cols)}")
print(f"Temperature  : {len(temperature_cols)}")
print(f"Power        : {len(power_cols)}")


# ============================================================
# WIND DIRECTION -> SIN / COS
# ============================================================

wind_dir_transformed_cols = []

for col in wind_dir_cols:

    sin_col = f"{col}_sin"
    cos_col = f"{col}_cos"

    angle_rad = np.deg2rad(df[col])

    df[sin_col] = np.sin(angle_rad)
    df[cos_col] = np.cos(angle_rad)

    wind_dir_transformed_cols.extend([
        sin_col,
        cos_col
    ])


# ============================================================
# PLANT POWER
# ============================================================

# Sum only when ALL turbines have valid power values.
# This prevents a partially missing plant power value.
df["PlantPower"] = df[power_cols].sum(
    axis=1,
    min_count=len(power_cols)
)


# ============================================================
# V4 TARGET
# ============================================================

# Target:
#
# DeltaPlantPower(t)
#     = PlantPower(t + HORIZON)
#       - PlantPower(t)
#
# Example:
#
# Current power = 20,000 kW
# Future power  = 21,000 kW
#
# Target = +1,000 kW
#
df["DeltaPlantPower"] = (
    df["PlantPower"].shift(-HORIZON)
    - df["PlantPower"]
)

target_col = "DeltaPlantPower"


# ============================================================
# FEATURES
# ============================================================

feature_cols = (
    wind_speed_cols
    + temperature_cols
    + power_cols
    + wind_dir_transformed_cols
    + ["PlantPower"]
)


print("\nFeature configuration:")
print(f"Number of features: {len(feature_cols)}")

print("\nFeatures:")
for i, col in enumerate(feature_cols):
    print(f"{i:2d}: {col}")


# ============================================================
# REQUIRED COLUMNS
# ============================================================

required_cols = [
    "PCTimeStamp"
] + feature_cols + [
    target_col
]


# Check columns
missing_cols = [
    col for col in required_cols
    if col not in df.columns
]

if missing_cols:
    raise ValueError(
        f"Missing required columns: {missing_cols}"
    )


# ============================================================
# BUILD SEQUENCES
# ============================================================

print("\n" + "=" * 70)
print("BUILDING SEQUENCES")
print("=" * 70)

X = []
y = []
current_power = []
timestamps = []

total_possible = 0
skipped = 0

n_rows = len(df)

for i in range(LOOKBACK - 1, n_rows - HORIZON):

    total_possible += 1

    # --------------------------------------------------------
    # History
    # --------------------------------------------------------

    history_start = i - LOOKBACK + 1
    history_end = i + 1

    history = df.iloc[
        history_start:history_end
    ]

    # --------------------------------------------------------
    # Target
    # --------------------------------------------------------

    target_idx = i + HORIZON

    target = df.iloc[target_idx]

    # --------------------------------------------------------
    # Timestamp continuity
    # --------------------------------------------------------

    history_times = history["PCTimeStamp"].values

    # Difference between consecutive timestamps
    time_diffs = (
        pd.Series(history_times)
        .diff()
        .dropna()
    )

    # History must contain exactly 10-minute intervals
    if not all(
        diff == pd.Timedelta(minutes=10)
        for diff in time_diffs
    ):
        skipped += 1
        continue

    # Target must be exactly HORIZON * 10 minutes
    last_history_time = history["PCTimeStamp"].iloc[-1]
    target_time = target["PCTimeStamp"]

    expected_target_time = (
        last_history_time
        + pd.Timedelta(minutes=10 * HORIZON)
    )

    if target_time != expected_target_time:
        skipped += 1
        continue

    # --------------------------------------------------------
    # Feature values
    # --------------------------------------------------------

    history_features = history[feature_cols].values

    # Check NaN / Inf in history
    if not np.isfinite(history_features).all():
        skipped += 1
        continue

    # --------------------------------------------------------
    # Target value
    # --------------------------------------------------------

    target_value = target[target_col]

    if pd.isna(target_value):
        skipped += 1
        continue

    if not np.isfinite(target_value):
        skipped += 1
        continue

    # --------------------------------------------------------
    # Current PlantPower
    # --------------------------------------------------------

    current_power_value = history["PlantPower"].iloc[-1]

    if pd.isna(current_power_value):
        skipped += 1
        continue

    if not np.isfinite(current_power_value):
        skipped += 1
        continue

    # --------------------------------------------------------
    # Store
    # --------------------------------------------------------

    X.append(history_features.astype(np.float32))

    y.append(
        np.float32(target_value)
    )

    current_power.append(
        np.float32(current_power_value)
    )

    timestamps.append(
        target_time
    )


# ============================================================
# CONVERT TO NUMPY
# ============================================================

X = np.asarray(
    X,
    dtype=np.float32
)

y = np.asarray(
    y,
    dtype=np.float32
)

current_power = np.asarray(
    current_power,
    dtype=np.float32
)

timestamps = np.asarray(
    timestamps,
    dtype="datetime64[ns]"
)


# ============================================================
# BASIC VALIDATION
# ============================================================

if len(X) == 0:
    raise RuntimeError(
        "No valid sequences were generated."
    )

if not (
    len(X)
    == len(y)
    == len(current_power)
    == len(timestamps)
):
    raise RuntimeError(
        "Dataset arrays have inconsistent lengths."
    )


# ============================================================
# PRINT DATASET INFORMATION
# ============================================================

print(f"\nPossible sequences : {total_possible:,}")
print(f"Skipped sequences  : {skipped:,}")
print(f"Valid sequences    : {len(X):,}")

print("\nShapes:")
print(f"X              : {X.shape}")
print(f"y              : {y.shape}")
print(f"current_power  : {current_power.shape}")
print(f"timestamps     : {timestamps.shape}")


# ============================================================
# CHRONOLOGICAL SPLIT
# ============================================================

n_samples = len(X)

train_end = int(
    n_samples * TRAIN_RATIO
)

val_end = train_end + int(
    n_samples * VAL_RATIO
)


X_train = X[:train_end]
y_train = y[:train_end]
current_power_train = current_power[:train_end]
timestamps_train = timestamps[:train_end]


X_val = X[train_end:val_end]
y_val = y[train_end:val_end]
current_power_val = current_power[train_end:val_end]
timestamps_val = timestamps[train_end:val_end]


X_test = X[val_end:]
y_test = y[val_end:]
current_power_test = current_power[val_end:]
timestamps_test = timestamps[val_end:]


# ============================================================
# SPLIT INFORMATION
# ============================================================

print("\n" + "=" * 70)
print("DATASET SPLIT")
print("=" * 70)

print(
    f"\nTrain: {len(X_train):,}"
)

print(
    f"Val  : {len(X_val):,}"
)

print(
    f"Test : {len(X_test):,}"
)

print("\nShapes:")

print(
    f"X_train: {X_train.shape}"
)

print(
    f"y_train: {y_train.shape}"
)

print(
    f"X_val  : {X_val.shape}"
)

print(
    f"y_val  : {y_val.shape}"
)

print(
    f"X_test : {X_test.shape}"
)

print(
    f"y_test : {y_test.shape}"
)


# ============================================================
# TARGET STATISTICS
# ============================================================

print("\n" + "=" * 70)
print("TARGET STATISTICS")
print("=" * 70)

print(
    f"\nDeltaPlantPower train:"
)

print(
    f"  mean : {y_train.mean():.3f} kW"
)

print(
    f"  std  : {y_train.std():.3f} kW"
)

print(
    f"  min  : {y_train.min():.3f} kW"
)

print(
    f"  max  : {y_train.max():.3f} kW"
)


# ============================================================
# CURRENT POWER STATISTICS
# ============================================================

print("\nCurrent PlantPower:")

print(
    f"  mean : {current_power_train.mean():.3f} kW"
)

print(
    f"  std  : {current_power_train.std():.3f} kW"
)

print(
    f"  min  : {current_power_train.min():.3f} kW"
)

print(
    f"  max  : {current_power_train.max():.3f} kW"
)


# ============================================================
# CREATE OUTPUT DIRECTORY
# ============================================================

OUTPUT_DIR.mkdir(
    parents=True,
    exist_ok=True
)


# ============================================================
# SAVE FEATURE NAMES
# ============================================================

features_file = OUTPUT_DIR / "features.csv"

pd.DataFrame({
    "feature": feature_cols
}).to_csv(
    features_file,
    index=False
)


# ============================================================
# SAVE DATASETS
# ============================================================

np.savez_compressed(
    OUTPUT_DIR / "train.npz",
    X=X_train,
    y=y_train,
    current_power=current_power_train,
    timestamps=timestamps_train
)

np.savez_compressed(
    OUTPUT_DIR / "val.npz",
    X=X_val,
    y=y_val,
    current_power=current_power_val,
    timestamps=timestamps_val
)

np.savez_compressed(
    OUTPUT_DIR / "test.npz",
    X=X_test,
    y=y_test,
    current_power=current_power_test,
    timestamps=timestamps_test
)


# ============================================================
# FINAL CHECK
# ============================================================

print("\n" + "=" * 70)
print("FILES SAVED")
print("=" * 70)

print(
    f"\n{OUTPUT_DIR / 'train.npz'}"
)

print(
    f"{OUTPUT_DIR / 'val.npz'}"
)

print(
    f"{OUTPUT_DIR / 'test.npz'}"
)

print(
    f"{features_file}"
)


# ============================================================
# VERIFY SAVED DATA
# ============================================================

train_check = np.load(
    OUTPUT_DIR / "train.npz"
)

val_check = np.load(
    OUTPUT_DIR / "val.npz"
)

test_check = np.load(
    OUTPUT_DIR / "test.npz"
)

print("\nVerification:")

print(
    f"Train X             : {train_check['X'].shape}"
)

print(
    f"Train y             : {train_check['y'].shape}"
)

print(
    f"Train current_power : {train_check['current_power'].shape}"
)

print(
    f"Val X               : {val_check['X'].shape}"
)

print(
    f"Val y               : {val_check['y'].shape}"
)

print(
    f"Val current_power   : {val_check['current_power'].shape}"
)

print(
    f"Test X              : {test_check['X'].shape}"
)

print(
    f"Test y              : {test_check['y'].shape}"
)

print(
    f"Test current_power  : {test_check['current_power'].shape}"
)


# ============================================================
# FINISHED
# ============================================================

print("\n" + "=" * 70)
print("V4 DATASET PREPARATION COMPLETED")
print("=" * 70)