"""Recursively forecast 15 days with the trained 10-minute LSTM.

This performs 2,160 one-step predictions per turbine. Since future weather
forecasts are not available, temperature, wind speed, and wind direction are
held at their last observed values throughout the forecast. Errors can compound
over this long recursive rollout; treat the output as an experiment, not an
operational forecast.

Run from the repository root:
    python -m inference.forecast_lstm_15d
"""

from __future__ import annotations

import argparse
from pathlib import Path

import joblib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch

from models.lstm.model import build_lstm
from preprocessing.forecasting_data import (
    BASE_FEATURES,
    DEFAULT_DATA_PATH,
    add_calendar_features,
    load_measurements,
    make_regular_panel,
)


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL_DIR = ROOT / "models" / "lstm_10m"
STEPS_PER_DAY = 24 * 6
FORECAST_DAYS = 15
CADENCE = pd.Timedelta(minutes=10)
POWER_LIMIT_KW = 3100.0


def _latest_common_encoder(
    data_path: Path,
    encoder_length: int,
) -> tuple[pd.DataFrame, pd.Timestamp, list[int]]:
    """Return aligned, complete encoder windows for all turbines."""
    measurements = load_measurements(data_path)
    panel = make_regular_panel(measurements, "10m")
    panel[BASE_FEATURES] = panel.groupby("turbine", sort=False)[BASE_FEATURES].ffill(limit=2)
    panel = panel.sort_values(["turbine", "timestamp"], kind="stable").reset_index(drop=True)
    turbines = sorted(panel["turbine"].dropna().astype(int).unique().tolist())
    if not turbines:
        raise ValueError(f"No turbine rows found in {data_path}")

    cadence_ns = CADENCE.value
    common_ends: set[pd.Timestamp] | None = None
    for turbine in turbines:
        group = panel.loc[panel["turbine"].eq(turbine)].reset_index(drop=True)
        valid = group[BASE_FEATURES].notna().all(axis=1).to_numpy()
        candidate_ends = np.arange(encoder_length - 1, len(group), dtype=np.int64)
        starts = candidate_ends + 1 - encoder_length
        invalid_prefix = np.r_[0, np.cumsum(~valid)]
        complete = invalid_prefix[candidate_ends + 1] - invalid_prefix[starts] == 0
        times_ns = group["timestamp"].to_numpy(dtype="datetime64[ns]").astype("int64")
        consecutive = times_ns[candidate_ends] - times_ns[starts] == (encoder_length - 1) * cadence_ns
        ends = pd.DatetimeIndex(group.loc[candidate_ends[complete & consecutive], "timestamp"])
        turbine_ends = set(ends)
        common_ends = turbine_ends if common_ends is None else common_ends.intersection(turbine_ends)

    if not common_ends:
        raise ValueError(
            f"Could not find a common {encoder_length}-step, gap-free history window "
            "for every turbine. Check the latest dataset coverage or reduce the encoder length."
        )
    anchor = max(common_ends)
    windows = []
    for turbine in turbines:
        window = panel.loc[
            panel["turbine"].eq(turbine) & panel["timestamp"].le(anchor)
        ].tail(encoder_length)
        if len(window) != encoder_length or window[BASE_FEATURES].isna().any().any():
            raise ValueError(f"Incomplete encoder window for turbine {turbine} at {anchor}")
        windows.append(window)
    return pd.concat(windows, ignore_index=True), anchor, turbines


def _next_feature_rows(
    timestamps: pd.DatetimeIndex,
    power_kw: np.ndarray,
    weather: np.ndarray,
) -> pd.DataFrame:
    """Create next-step model inputs, carrying forward the latest weather."""
    calendar = add_calendar_features(pd.DataFrame({"timestamp": timestamps}))
    rows = pd.DataFrame({
        "active_power_kw": power_kw,
        "temperature_c": weather[:, 0],
        "wind_speed_m_s": weather[:, 1],
        "wind_direction_sin": weather[:, 2],
        "wind_direction_cos": weather[:, 3],
    })
    for column in (
        "hour_sin", "hour_cos", "weekday_sin", "weekday_cos",
        "dayofyear_sin", "dayofyear_cos",
    ):
        rows[column] = calendar[column].to_numpy()
    return rows[BASE_FEATURES]


def forecast_15_days(
    model_dir: Path = DEFAULT_MODEL_DIR,
    data_path: Path = DEFAULT_DATA_PATH,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.Timestamp]:
    """Run a recursive 15-day forecast and return forecasts plus recent history."""
    checkpoint_path = model_dir / "best_model.pt"
    feature_scaler_path = model_dir / "feature_scaler.joblib"
    target_scaler_path = model_dir / "target_scaler.joblib"
    required = (checkpoint_path, feature_scaler_path, target_scaler_path)
    missing = [path for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError(
            "Missing trained 10m LSTM artifacts: " + ", ".join(map(str, missing))
        )

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    checkpoint = torch.load(checkpoint_path, map_location=device, weights_only=True)
    if checkpoint.get("horizon") != "10m":
        raise ValueError(
            f"Expected a 10m checkpoint, found horizon={checkpoint.get('horizon')!r} at {checkpoint_path}"
        )
    feature_names = checkpoint.get("feature_names", BASE_FEATURES)
    if list(feature_names) != list(BASE_FEATURES):
        raise ValueError("Checkpoint feature order does not match the current BASE_FEATURES")
    encoder_length = int(checkpoint.get("encoder_length", 144))
    feature_scaler = joblib.load(feature_scaler_path)
    target_scaler = joblib.load(target_scaler_path)

    window_frame, anchor, turbines = _latest_common_encoder(data_path, encoder_length)
    raw_windows = window_frame[BASE_FEATURES].to_numpy(dtype=np.float64)
    n_turbines = len(turbines)
    history_scaled = feature_scaler.transform(
        pd.DataFrame(raw_windows, columns=BASE_FEATURES)
    ).astype(np.float32).reshape(n_turbines, encoder_length, len(BASE_FEATURES))
    latest_rows = window_frame.groupby("turbine", sort=True).tail(1).sort_values("turbine")
    weather = latest_rows[[
        "temperature_c", "wind_speed_m_s", "wind_direction_sin", "wind_direction_cos"
    ]].to_numpy(dtype=np.float64)

    model = build_lstm("10m").to(device)
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()

    forecast_steps = STEPS_PER_DAY * FORECAST_DAYS
    origin = pd.Timestamp(anchor)
    predictions = np.empty((forecast_steps, n_turbines), dtype=np.float32)
    with torch.inference_mode():
        for step in range(forecast_steps):
            inputs = torch.from_numpy(history_scaled).to(device)
            next_scaled = model(inputs).reshape(n_turbines, 1).cpu().numpy()
            next_power = target_scaler.inverse_transform(next_scaled).ravel()
            next_power = np.clip(next_power, 0.0, POWER_LIMIT_KW)
            predictions[step] = next_power

            next_time = origin + (step + 1) * CADENCE
            next_rows = _next_feature_rows(
                pd.DatetimeIndex([next_time] * n_turbines), next_power, weather
            )
            next_scaled_features = feature_scaler.transform(next_rows).astype(np.float32)
            history_scaled = np.concatenate(
                (history_scaled[:, 1:, :], next_scaled_features[:, None, :]), axis=1
            )
            if (step + 1) % STEPS_PER_DAY == 0:
                print(
                    f"[forecast:lstm-15d] completed day {(step + 1) // STEPS_PER_DAY}/15",
                    flush=True,
                )

    target_times = pd.date_range(
        start=origin + CADENCE,
        periods=forecast_steps,
        freq=CADENCE,
    )
    forecast = pd.DataFrame({
        "target_timestamp": np.repeat(target_times.to_numpy(), n_turbines),
        "turbine": np.tile(np.asarray(turbines, dtype=np.int16), forecast_steps),
        "predicted_power_kw": predictions.reshape(-1),
    })
    forecast["forecast_step"] = np.repeat(np.arange(1, forecast_steps + 1), n_turbines)

    history = window_frame.loc[
        window_frame["timestamp"].ge(origin - pd.Timedelta(days=1))
    ][["timestamp", "turbine", "active_power_kw"]].copy()
    return forecast, history, origin


def _plot_forecast(forecast: pd.DataFrame, history: pd.DataFrame, origin: pd.Timestamp,
                   turbines: list[int] | None = None) -> None:
    import math

    selected = sorted(forecast["turbine"].unique().tolist())
    if turbines is not None:
        missing = sorted(set(turbines).difference(selected))
        if missing:
            raise ValueError(f"Unknown turbine IDs: {missing}")
        selected = turbines
    columns = min(4, len(selected))
    rows = math.ceil(len(selected) / columns)
    fig, axes = plt.subplots(rows, columns, figsize=(5.2 * columns, 3.2 * rows), squeeze=False)
    for axis, turbine in zip(axes.flat, selected):
        observed = history.loc[history["turbine"].eq(turbine)]
        predicted = forecast.loc[forecast["turbine"].eq(turbine)]
        axis.plot(observed["timestamp"], observed["active_power_kw"], label="Recent actual", linewidth=0.8)
        axis.plot(predicted["target_timestamp"], predicted["predicted_power_kw"],
                  label="Recursive forecast", linewidth=0.8)
        axis.axvline(origin, color="gray", linestyle=":", linewidth=0.8)
        axis.set_title(f"Turbine {turbine:02d}")
        axis.set_ylabel("Active power (kW)")
        axis.tick_params(axis="x", rotation=25, labelsize=8)
        axis.grid(alpha=0.2)
    for axis in list(axes.flat)[len(selected):]:
        axis.set_visible(False)
    axes.flat[0].legend(loc="upper left")
    fig.suptitle(
        "LSTM 10m recursive forecast | 15 days (2,160 steps)\n"
        f"Origin: {origin} | future weather held at latest observation",
        fontsize=13,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.95))

    farm = forecast.groupby("target_timestamp", as_index=False)["predicted_power_kw"].sum()
    farm_fig, farm_axis = plt.subplots(figsize=(12, 4))
    farm_axis.plot(farm["target_timestamp"], farm["predicted_power_kw"], color="tab:green")
    farm_axis.set_title("Farm total forecast | 15 days")
    farm_axis.set_ylabel("Total active power (kW)")
    farm_axis.set_xlabel("Target time")
    farm_axis.grid(alpha=0.25)
    farm_fig.tight_layout()
    plt.show()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, default=DEFAULT_MODEL_DIR)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    parser.add_argument("--turbine", type=int, action="append",
                        help="Plot selected turbine(s); default plots all turbines")
    parser.add_argument("--no-plot", action="store_true", help="Print summary without opening figures")
    parser.add_argument("--save-csv", type=Path,
                        help="Optional path for the 15-day per-turbine forecast CSV")
    args = parser.parse_args()
    print(
        "[forecast:lstm-15d] recursively forecasting 2,160 ten-minute steps; "
        "future weather is held at the last observed values. Errors may compound.",
        flush=True,
    )
    forecast, history, origin = forecast_15_days(args.model_dir, args.data)
    end_time = forecast["target_timestamp"].max()
    print(
        f"[forecast:lstm-15d] origin={origin} forecast_start={forecast['target_timestamp'].min()} "
        f"forecast_end={end_time} rows={len(forecast):,}",
        flush=True,
    )
    daily = (
        forecast.assign(forecast_day=(forecast["forecast_step"] - 1) // STEPS_PER_DAY + 1)
        .groupby(["forecast_day", "turbine"], as_index=False)["predicted_power_kw"].mean()
    )
    print("15-day mean power per turbine (kW):")
    print(daily.pivot(index="forecast_day", columns="turbine", values="predicted_power_kw").round(1).to_string())
    if args.save_csv is not None:
        args.save_csv.parent.mkdir(parents=True, exist_ok=True)
        forecast.to_csv(args.save_csv, index=False)
        print(f"[forecast:lstm-15d] saved={args.save_csv}", flush=True)
    if not args.no_plot:
        _plot_forecast(forecast, history, origin, args.turbine)


if __name__ == "__main__":
    main()
