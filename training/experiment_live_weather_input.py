"""Backtest archived weather forecasts against the deployed 10-minute SCADA log.

The logger supplies a recent out-of-time power/wind test period. Historical
power/weather observations train the model; archived GFS runs provide the
weather forecasts that would have been available at each forecast origin.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error
from xgboost import XGBRegressor

ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT))

from preprocessing.forecasting_data import (  # noqa: E402
    add_calendar_features,
    load_measurements,
)
from preprocessing.xgboost_data import make_xgboost_table  # noqa: E402
from webapp.providers.scada import fetch_logger_history  # noqa: E402


SOURCE_ROOT = Path(os.environ.get("CAPACITY_FORECASTING_DATA_ROOT", ROOT.parent / "capacity_forecasting"))
HISTORICAL_DATA = SOURCE_ROOT / "dataset/final/wind_turbine_10min.csv.gz"
LOGGER_URL = os.environ.get("SCADA_LOGGER_URL", "http://54.224.71.217").rstrip("/")
WEATHER_CACHE = Path(os.environ.get("TMPDIR", "/tmp")) / "capacity_forecasting_gfs_runs"
WEATHER_URL = "https://single-runs-api.open-meteo.com/v1/forecast"
WEATHER_FIELDS = [
    "temperature_2m",
    "wind_speed_100m",
    "wind_direction_100m",
    "wind_gusts_10m",
]
WEATHER_INPUTS = [
    "forecast_temperature_2m",
    "forecast_wind_speed_100m",
    "forecast_wind_direction_sin",
    "forecast_wind_direction_cos",
    "forecast_wind_gusts_10m",
]


def site_weather_mean(data: pd.DataFrame) -> pd.DataFrame:
    """Match the logger's site-level weather values across turbine rows."""
    frame = data.copy()
    direction = np.deg2rad(pd.to_numeric(frame["wind_direction_deg"], errors="coerce"))
    frame["_direction_sin"] = np.sin(direction)
    frame["_direction_cos"] = np.cos(direction)
    weather = frame.groupby("timestamp", as_index=False).agg(
        temperature_c=("temperature_c", "mean"),
        wind_speed_m_s=("wind_speed_m_s", "mean"),
        _direction_sin=("_direction_sin", "mean"),
        _direction_cos=("_direction_cos", "mean"),
    )
    weather["wind_direction_deg"] = (
        np.rad2deg(np.arctan2(weather["_direction_sin"], weather["_direction_cos"])) % 360
    )
    weather["wind_direction_sin"] = weather["_direction_sin"]
    weather["wind_direction_cos"] = weather["_direction_cos"]
    return weather.drop(columns=["_direction_sin", "_direction_cos"])


def make_model_input(training_start: pd.Timestamp) -> tuple[pd.DataFrame, pd.Timestamp, pd.Timestamp]:
    historical = load_measurements(HISTORICAL_DATA)
    print(f"Loaded {len(historical):,} historical turbine rows", flush=True)
    live = fetch_logger_history(mask_invalid_power=True)
    live_start = pd.Timestamp(live["timestamp"].min())
    live_end = pd.Timestamp(live["timestamp"].max())
    print(
        f"Loaded {len(live):,} logger rows from {live_start} through {live_end}", flush=True
    )
    historical_weather = site_weather_mean(historical)
    historical = historical.drop(
        columns=["temperature_c", "wind_speed_m_s", "wind_direction_deg", "wind_direction_sin", "wind_direction_cos"]
    ).merge(historical_weather, on="timestamp", how="left", validate="many_to_one")
    live_weather = site_weather_mean(live)
    live = live.drop(
        columns=["temperature_c", "wind_speed_m_s", "wind_direction_deg"]
    ).merge(live_weather, on="timestamp", how="left", validate="many_to_one")
    combined = pd.concat([historical, live], ignore_index=True, sort=False)
    combined["timestamp"] = pd.to_datetime(combined["timestamp"], errors="coerce")
    combined["turbine"] = pd.to_numeric(combined["turbine"], errors="raise").astype("int16")
    if combined.duplicated(["timestamp", "turbine"]).any():
        raise ValueError("Historical and live inputs overlap on timestamp/turbine")
    combined = add_calendar_features(combined)
    combined = combined.sort_values(["turbine", "timestamp"], kind="stable").reset_index(drop=True)
    keep_from = training_start - pd.Timedelta(days=3)
    combined = combined.loc[combined["timestamp"].ge(keep_from)].reset_index(drop=True)
    print(f"Kept {len(combined):,} rows from {keep_from.date()} onward for lagged tables", flush=True)
    return combined, live_start, live_end


def run_for_origin(timestamp: pd.Timestamp) -> str:
    """Pick the latest six-hour GFS run with a conservative six-hour delivery lag."""
    local = pd.Timestamp(timestamp).tz_localize("Asia/Ho_Chi_Minh")
    available_by = local.tz_convert("UTC") - pd.Timedelta(hours=6)
    run = available_by.floor("6h")
    return run.strftime("%Y-%m-%dT%H:%M")


def fetch_gfs_run(run: str) -> pd.DataFrame:
    WEATHER_CACHE.mkdir(parents=True, exist_ok=True)
    path = WEATHER_CACHE / f"{run.replace(':', '').replace('-', '')}.json"
    if path.is_file():
        payload = json.loads(path.read_text(encoding="utf-8"))
    else:
        params = {
            "latitude": 8.549627,
            "longitude": 104.930838,
            "hourly": ",".join(WEATHER_FIELDS),
            "wind_speed_unit": "ms",
            "timezone": "Asia/Ho_Chi_Minh",
            "forecast_days": 2,
            "cell_selection": "sea",
            "models": "gfs_global",
            "run": run,
        }
        request = Request(
            f"{WEATHER_URL}?{urlencode(params)}",
            headers={"User-Agent": "capacity-forecasting/1.0"},
        )
        error = None
        for attempt in range(4):
            try:
                with urlopen(request, timeout=60) as response:
                    payload = json.load(response)
                break
            except Exception as exc:  # retry transient archive/rate-limit errors
                error = exc
                time.sleep(1.5 * (attempt + 1))
        else:
            raise RuntimeError(f"Could not fetch archived GFS run {run}: {error}") from error
        if payload.get("error"):
            raise ValueError(f"GFS run {run}: {payload.get('reason', 'unknown API error')}")
        path.write_text(json.dumps(payload), encoding="utf-8")

    if payload.get("timezone") != "Asia/Ho_Chi_Minh":
        raise ValueError(f"GFS run {run} returned an unexpected timezone")
    hourly = payload.get("hourly", {})
    times = pd.to_datetime(hourly.get("time", []), errors="coerce")
    if len(times) == 0 or any(len(hourly.get(name, [])) != len(times) for name in WEATHER_FIELDS):
        raise ValueError(f"GFS run {run} returned incomplete hourly data")
    frame = pd.DataFrame({"timestamp": times})
    for name in WEATHER_FIELDS:
        frame[name] = pd.to_numeric(hourly[name], errors="coerce")
    return frame.dropna(subset=WEATHER_FIELDS).sort_values("timestamp").reset_index(drop=True)


def forecast_features(keys: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    origins = pd.to_datetime(keys["timestamp"])
    targets = pd.to_datetime(keys["target_timestamp"])
    runs = origins.map(run_for_origin)
    unique_runs = sorted(runs.unique())
    archive: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(fetch_gfs_run, run): run for run in unique_runs}
        for index, future in enumerate(as_completed(futures), start=1):
            run = futures[future]
            archive[run] = future.result()
            if index == 1 or index % 10 == 0 or index == len(unique_runs):
                print(f"Downloaded {index}/{len(unique_runs)} archived GFS runs", flush=True)

    # Some archived GFS cycles have temperatures and timestamps but no wind.
    # Fall back to the most recent earlier complete cycle, which was also
    # available at the forecast origin, and record each fallback.
    fallback_runs: dict[str, str] = {}
    for index, run in enumerate(unique_runs):
        if not archive[run].empty:
            continue
        earlier_complete = [candidate for candidate in unique_runs[:index] if not archive[candidate].empty]
        if not earlier_complete:
            raise ValueError(f"No earlier complete GFS wind run is available before {run}")
        fallback = earlier_complete[-1]
        archive[run] = archive[fallback]
        fallback_runs[run] = fallback

    result = pd.DataFrame(index=np.arange(len(keys)))
    selected_runs = runs.map(lambda run: fallback_runs.get(run, run))
    result["weather_run_utc"] = selected_runs.to_numpy()
    for name in WEATHER_FIELDS:
        values = np.full(len(keys), np.nan, dtype=np.float32)
        for run in unique_runs:
            mask = runs.eq(run).to_numpy()
            forecast = archive[run]
            forecast_times = forecast["timestamp"].astype("int64").to_numpy()
            target_ns = targets.loc[mask].astype("int64").to_numpy()
            values[mask] = np.interp(
                target_ns,
                forecast_times,
                forecast[name].to_numpy(dtype=np.float64),
                left=np.nan,
                right=np.nan,
            ).astype(np.float32)
        result[f"forecast_{name}"] = values
    direction = np.deg2rad(result["forecast_wind_direction_100m"])
    result["forecast_wind_direction_sin"] = np.sin(direction).astype(np.float32)
    result["forecast_wind_direction_cos"] = np.cos(direction).astype(np.float32)
    result = result.rename(columns={"forecast_wind_speed_100m": "forecast_wind_speed_100m"})
    result = result.rename(columns={"forecast_wind_gusts_10m": "forecast_wind_gusts_10m"})
    # Keep only model columns plus the run identifier used for auditability.
    return result, {
        "archive": "Open-Meteo Single Runs API, GFS Global",
        "run_selection": "latest 00/06/12/18 UTC run available at least 6h before origin",
        "unique_runs": len(unique_runs),
        "first_run_utc": unique_runs[0] if unique_runs else None,
        "last_run_utc": unique_runs[-1] if unique_runs else None,
        "fallback_runs": fallback_runs,
        "hourly_to_10min": "linear interpolation of the archived hourly forecast",
    }


def model() -> XGBRegressor:
    return XGBRegressor(
        n_estimators=500,
        learning_rate=0.035,
        max_depth=7,
        min_child_weight=3,
        subsample=0.9,
        colsample_bytree=0.9,
        objective="reg:squarederror",
        tree_method="hist",
        device="cpu",
        n_jobs=4,
        random_state=42,
    )


def scores(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float]:
    return {
        "mae_kw": float(mean_absolute_error(actual, predicted)),
        "rmse_kw": float(np.sqrt(mean_squared_error(actual, predicted))),
    }


def wind_scores(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float]:
    return {
        "mae_m_s": float(mean_absolute_error(actual, predicted)),
        "rmse_m_s": float(np.sqrt(mean_squared_error(actual, predicted))),
    }


def train_and_score(
    features: pd.DataFrame,
    train_mask: np.ndarray,
    fit_mask: np.ndarray,
    early_mask: np.ndarray,
    test_mask: np.ndarray,
    target: pd.Series,
) -> tuple[XGBRegressor, np.ndarray, dict]:
    # XGBoost accepts missing lag values; only masks and targets determine rows.
    valid_train = train_mask & target.notna().to_numpy()
    valid_fit = fit_mask & target.notna().to_numpy()
    valid_early = early_mask & target.notna().to_numpy()
    valid_test = test_mask & target.notna().to_numpy()
    train_model = model()
    train_model.set_params(early_stopping_rounds=35)
    train_model.fit(
        features.loc[valid_fit],
        target.loc[valid_fit],
        eval_set=[(features.loc[valid_early], target.loc[valid_early])],
        verbose=False,
    )
    best_rounds = max(1, int(train_model.best_iteration) + 1)
    final_model = model()
    final_model.set_params(n_estimators=best_rounds)
    final_model.fit(features.loc[train_mask], target.loc[train_mask], verbose=False)
    prediction = final_model.predict(features.loc[test_mask])
    return final_model, prediction, {
        "best_rounds": best_rounds,
        "train_rows": int(train_mask.sum()),
        "early_stopping_rows": int(fit_mask.sum()),
        "test_rows": int(test_mask.sum()),
        "features": list(features.columns),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "evaluation/experiments/live_weather_input")
    parser.add_argument("--training-start", default="2026-10-01", help="Start of archived-weather power training period")
    args = parser.parse_args()

    train_start = pd.Timestamp(args.training_start)
    data, live_start, live_end = make_model_input(train_start)
    print("Building 1-hour forecasts from 10-minute origins", flush=True)
    table = make_xgboost_table(
        "1h", data=data, data_path=HISTORICAL_DATA, hourly_origins_only=False
    )
    print(f"Built {len(table.target):,} origin/lead rows", flush=True)
    keys = table.keys.reset_index(drop=True)
    power_x = table.features.reset_index(drop=True)
    power_y = table.target.reset_index(drop=True)
    forecast, archive_metadata = forecast_features(keys)
    forecast = forecast.reset_index(drop=True)

    target_time = pd.to_datetime(keys["target_timestamp"])
    train_mask = (target_time.ge(train_start) & target_time.lt(live_start) & power_y.notna()).to_numpy()
    test_mask = (target_time.ge(live_start) & target_time.le(live_end) & power_y.notna()).to_numpy()
    if train_mask.sum() < 1000 or test_mask.sum() < 100:
        raise RuntimeError(
            f"Insufficient rows: train={int(train_mask.sum())}, test={int(test_mask.sum())}; "
            "check logger coverage and selected training start"
        )
    # Keep the latest 20% of the historical training window for model-size
    # selection, then refit on the complete pre-live period.
    train_dates = pd.Series(target_time.loc[train_mask].unique()).sort_values().reset_index(drop=True)
    validation_start = train_dates.iloc[max(1, int(len(train_dates) * 0.8))]
    fit_mask = train_mask & target_time.lt(validation_start).to_numpy()
    early_mask = train_mask & target_time.ge(validation_start).to_numpy()
    base_features = power_x.loc[:, power_x.notna().any(axis=0)].copy()
    forecast_wind = forecast["forecast_wind_speed_100m"].rename("forecast_wind_speed_100m")
    full_weather_columns = [
        "forecast_temperature_2m",
        "forecast_wind_speed_100m",
        "forecast_wind_direction_sin",
        "forecast_wind_direction_cos",
        "forecast_wind_gusts_10m",
    ]
    base_plus_wind = pd.concat([base_features, forecast_wind], axis=1)
    base_plus_weather = pd.concat([base_features, forecast[full_weather_columns]], axis=1)
    weather_changes = pd.DataFrame(index=forecast.index)
    weather_changes["forecast_minus_current_wind_m_s"] = (
        forecast["forecast_wind_speed_100m"].to_numpy()
        - power_x["wind_speed_m_s"].to_numpy()
    )
    weather_changes["forecast_minus_current_temperature_c"] = (
        forecast["forecast_temperature_2m"].to_numpy()
        - power_x["temperature_c"].to_numpy()
    )
    forecast_direction = np.deg2rad(forecast["forecast_wind_direction_100m"].to_numpy())
    current_direction = np.arctan2(
        power_x["wind_direction_sin"].to_numpy(),
        power_x["wind_direction_cos"].to_numpy(),
    )
    weather_changes["forecast_direction_change_sin"] = np.sin(forecast_direction - current_direction)
    weather_changes["forecast_direction_change_cos"] = np.cos(forecast_direction - current_direction)
    base_plus_weather_changes = pd.concat(
        [base_features, forecast[full_weather_columns], weather_changes], axis=1
    )
    observed_weather = data[[
        "timestamp", "turbine", "temperature_c", "wind_speed_m_s",
        "wind_direction_sin", "wind_direction_cos",
    ]].copy()
    observed_weather["timestamp"] = pd.to_datetime(observed_weather["timestamp"])
    future_observed = keys[["target_timestamp", "turbine"]].copy()
    future_observed["target_timestamp"] = pd.to_datetime(future_observed["target_timestamp"])
    future_observed = future_observed.merge(
        observed_weather,
        left_on=["target_timestamp", "turbine"],
        right_on=["timestamp", "turbine"],
        how="left",
        validate="many_to_one",
    )
    oracle_columns = {
        "temperature_c": "actual_future_temperature_c",
        "wind_speed_m_s": "actual_future_wind_speed_m_s",
        "wind_direction_sin": "actual_future_wind_direction_sin",
        "wind_direction_cos": "actual_future_wind_direction_cos",
    }
    oracle = future_observed.rename(columns=oracle_columns)[list(oracle_columns.values())].copy()
    base_plus_oracle = pd.concat([base_features, oracle], axis=1)

    variants = {
        "baseline_current_measurements": base_features,
        "archived_forecast_wind_speed": base_plus_wind,
        "archived_forecast_weather": base_plus_weather,
        "archived_weather_with_changes": base_plus_weather_changes,
        "oracle_actual_future_weather_upper_bound": base_plus_oracle,
    }
    predictions: dict[str, np.ndarray] = {}
    models: dict[str, XGBRegressor] = {}
    model_info = {}
    score_test_masks: dict[str, np.ndarray] = {}
    target = power_y
    required_columns = {
        "baseline_current_measurements": [],
        "archived_forecast_wind_speed": ["forecast_wind_speed_100m"],
        "archived_forecast_weather": full_weather_columns,
        "archived_weather_with_changes": [*full_weather_columns, *weather_changes.columns],
        "oracle_actual_future_weather_upper_bound": list(oracle_columns.values()),
    }
    for name, features in variants.items():
        required = required_columns[name]
        available = features[required].notna().all(axis=1).to_numpy() if required else np.ones(len(features), dtype=bool)
        variant_train = train_mask & available
        variant_fit = fit_mask & available
        variant_early = early_mask & available
        variant_test = test_mask & available
        # All variants are scored on the same complete-row subset below.
        models[name], predictions[name], model_info[name] = train_and_score(
            features, variant_train, variant_fit, variant_early, variant_test, target
        )
        score_test_masks[name] = variant_test
        model_info[name]["common_test_rows"] = int(variant_test.sum())

    common = test_mask.copy()
    common &= forecast[full_weather_columns].notna().all(axis=1).to_numpy()
    common &= oracle.notna().all(axis=1).to_numpy()
    for name, columns in required_columns.items():
        if columns:
            common &= variants[name][columns].notna().all(axis=1).to_numpy()
    common_actual = power_y.loc[common].to_numpy()
    # train_and_score predictions were built on each variant's complete rows;
    # align them to the common set before comparing models.
    scores_by_variant = {}
    for name, features in variants.items():
        variant_test = score_test_masks[name]
        predicted_series = pd.Series(predictions[name], index=np.flatnonzero(variant_test))
        aligned = predicted_series.loc[np.flatnonzero(common)].to_numpy()
        scores_by_variant[name] = scores(common_actual, aligned)
    baseline_mae = scores_by_variant["baseline_current_measurements"]["mae_kw"]

    forecast_actual = future_observed["wind_speed_m_s"].to_numpy(dtype=np.float32)
    origin_wind = power_x["wind_speed_m_s"].to_numpy(dtype=np.float32)
    forecast_wind_values = forecast_wind.to_numpy(dtype=np.float32)
    wind_forecast_mask = common & np.isfinite(forecast_actual) & np.isfinite(forecast_wind_values)
    wind_persistence_mask = wind_forecast_mask & np.isfinite(origin_wind)
    weather_wind_metrics = {
        "gfs_forecast": wind_scores(
            forecast_actual[wind_forecast_mask], forecast_wind_values[wind_forecast_mask]
        ),
        "origin_persistence": wind_scores(
            forecast_actual[wind_persistence_mask], origin_wind[wind_persistence_mask]
        ),
        "gfs_forecast_samples": int(wind_forecast_mask.sum()),
        "origin_persistence_samples": int(wind_persistence_mask.sum()),
    }

    leads = (
        (pd.to_datetime(keys["target_timestamp"]) - pd.to_datetime(keys["timestamp"]))
        .dt.total_seconds()
        .div(60)
        .to_numpy()
    )
    ramp_delta = forecast_actual - origin_wind
    event_sets = {
        "all_common_test_rows": common,
        "wind_rise_at_least_1_5_m_s": common & np.isfinite(ramp_delta) & (ramp_delta >= 1.5),
        "absolute_wind_change_at_least_1_5_m_s": common & np.isfinite(ramp_delta) & (np.abs(ramp_delta) >= 1.5),
    }
    event_scores = {}
    for event_name, event_mask in event_sets.items():
        indices = np.flatnonzero(event_mask)
        rows = {"samples": int(len(indices)), "by_lead_minutes": {}}
        if len(indices):
            for variant_name, prediction in predictions.items():
                variant_mask = score_test_masks[variant_name]
                prediction_map = dict(zip(np.flatnonzero(variant_mask), prediction))
                event_prediction = np.asarray([prediction_map[index] for index in indices])
                rows[variant_name] = scores(power_y.loc[indices].to_numpy(), event_prediction)
            for lead in sorted(np.unique(leads[indices])):
                lead_idx = indices[leads[indices] == lead]
                rows["by_lead_minutes"][str(int(lead))] = {"samples": int(len(lead_idx))}
                for variant_name, prediction in predictions.items():
                    variant_mask = score_test_masks[variant_name]
                    prediction_map = dict(zip(np.flatnonzero(variant_mask), prediction))
                    event_prediction = np.asarray([prediction_map[index] for index in lead_idx])
                    rows["by_lead_minutes"][str(int(lead))][variant_name] = scores(
                        power_y.loc[lead_idx].to_numpy(), event_prediction
                    )
        event_scores[event_name] = rows

    results = {
        "experiment": "1-hour power profile recalculated at every 10-minute SCADA origin",
        "forecast_origin_cadence_minutes": 10,
        "forecast_leads_minutes": [10, 20, 30, 40, 50, 60],
        "logger": LOGGER_URL,
        "live_data": {
            "start": live_start.isoformat(),
            "end": live_end.isoformat(),
            "source_rows": int((pd.to_datetime(data["timestamp"]) >= live_start).sum()),
            "source_timestamps": int(data.loc[pd.to_datetime(data["timestamp"]) >= live_start, "timestamp"].nunique()),
            "turbines": int(data.loc[pd.to_datetime(data["timestamp"]) >= live_start, "turbine"].nunique()),
        },
        "training_period": {
            "start": train_start.isoformat(),
            "end": live_start.isoformat(),
            "early_stop_start": validation_start.isoformat(),
            "train_rows": int(train_mask.sum()),
            "model_fit_rows": int(fit_mask.sum()),
            "early_stop_rows": int(early_mask.sum()),
        },
        "archive_metadata": archive_metadata,
        "common_test_rows": int(common.sum()),
        "metrics_kw": scores_by_variant,
        "mae_change_percent_vs_baseline": {
            name: float((score["mae_kw"] / baseline_mae - 1) * 100)
            for name, score in scores_by_variant.items()
        },
        "forecast_wind_metrics_m_s": weather_wind_metrics,
        "metrics_on_wind_change_events_kw": event_scores,
        "model_fit": model_info,
        "known_limits": [
            "The archive uses GFS Global forecasts at a roughly 25 km grid; the wind farm and turbine row are much smaller.",
            "The public SCADA logger provides one site-average wind value copied to all 16 turbine rows.",
            "Hourly weather forecasts are linearly interpolated to the 10-minute power target times.",
            "The perfect-future-weather model is an unattainable upper-bound diagnostic, not a deployable forecast.",
            "Results cover one short live period and should be confirmed on additional months.",
        ],
    }
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / "metrics.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    predictions_out = keys.loc[common].reset_index(drop=True).copy()
    predictions_out["actual_power_kw"] = common_actual
    predictions_out["actual_future_wind_speed_m_s"] = forecast_actual[common]
    predictions_out["origin_wind_speed_m_s"] = origin_wind[common]
    predictions_out["gfs_forecast_wind_speed_m_s"] = forecast_wind_values[common]
    for name, prediction in predictions.items():
        variant_mask = score_test_masks[name]
        prediction_map = dict(zip(np.flatnonzero(variant_mask), prediction))
        predictions_out[f"predicted_{name}_kw"] = [prediction_map[index] for index in np.flatnonzero(common)]
    predictions_out.to_csv(out / "validation_predictions.csv.gz", index=False, compression="gzip")
    for name, fitted in models.items():
        fitted.save_model(out / f"{name}.json")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
