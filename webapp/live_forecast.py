"""Inference adapters for trained 10-minute production checkpoints."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import torch

from models.lstm.model import build_lstm
from preprocessing.forecasting_data import BASE_FEATURES, add_calendar_features


ROOT = Path(__file__).resolve().parents[1]


def trained_models() -> dict[str, bool]:
    return {
        "LSTM": all((ROOT / "models/lstm_10m" / name).is_file() for name in (
            "best_model.pt", "feature_scaler.joblib", "target_scaler.joblib",
        )),
        "XGBoost": all((ROOT / "models/xgboost_10m" / name).is_file() for name in (
            "model.json", "metrics.json",
        )),
        "TFT": (ROOT / "models/tft_10m/best_model.ckpt").is_file(),
    }


def _prepare_history(history: pd.DataFrame) -> pd.DataFrame:
    result = history.copy()
    result["timestamp"] = pd.to_datetime(result["timestamp"])
    angle = np.deg2rad(result["wind_direction_deg"].astype(float))
    result["wind_direction_sin"] = np.sin(angle)
    result["wind_direction_cos"] = np.cos(angle)
    result = add_calendar_features(result)
    result[BASE_FEATURES] = result.groupby("turbine", sort=False)[BASE_FEATURES].ffill(limit=2)
    return result.sort_values(["turbine", "timestamp"], kind="stable").reset_index(drop=True)


@lru_cache(maxsize=2)
def _lstm_resources(signature, model_dir_path):
    """Keep weights/scalers resident; a changed artifact invalidates the cache."""
    model_dir = Path(model_dir_path)
    checkpoint = torch.load(model_dir / "best_model.pt", map_location="cpu", weights_only=False)
    feature_scaler = joblib.load(model_dir / "feature_scaler.joblib")
    target_scaler = joblib.load(model_dir / "target_scaler.joblib")
    feature_names = checkpoint.get("feature_names", BASE_FEATURES)
    encoder_length = int(checkpoint.get("encoder_length", 144))
    model = build_lstm("10m", input_size=len(feature_names))
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()
    return model, feature_scaler, target_scaler, feature_names, encoder_length


def lstm_resources(model_dir=None):
    model_dir = Path(model_dir) if model_dir is not None else ROOT / "models/lstm_10m"
    signature = tuple((model_dir / name).stat().st_mtime_ns for name in (
        "best_model.pt", "feature_scaler.joblib", "target_scaler.joblib",
    ))
    return _lstm_resources(signature, str(model_dir))


def forecast_lstm_10m(history: pd.DataFrame, model_dir=None, keep_high_power=False) -> pd.DataFrame:
    model, feature_scaler, target_scaler, feature_names, encoder_length = lstm_resources(model_dir)

    panel = _prepare_history(history)
    rows = []
    for turbine, group in panel.groupby("turbine", sort=True):
        group = group.tail(encoder_length)
        frame = group.loc[:, feature_names]
        scaled = feature_scaler.transform(frame).astype(np.float32)
        with torch.no_grad():
            prediction_scaled = model(torch.from_numpy(scaled).unsqueeze(0)).cpu().numpy().reshape(-1, 1)
        predicted = float(target_scaler.inverse_transform(prediction_scaled)[0, 0])
        current = group.iloc[-1]
        rows.append({
            "timestamp": current["timestamp"], "target_timestamp": current["timestamp"] + pd.Timedelta(minutes=10),
            "turbine": int(turbine), "current_power_kw": float(current["active_power_kw"]),
            "forecast_power_kw": float(max(0.0, predicted) if keep_high_power else np.clip(predicted, 0, 3100)),
            "wind_speed_m_s": float(current["wind_speed_m_s"]),
            "wind_direction_deg": float(current["wind_direction_deg"]),
            "temperature_c": float(current["temperature_c"]),
        })
    return pd.DataFrame(rows)


def forecast_xgboost_10m(history: pd.DataFrame) -> pd.DataFrame:
    import xgboost as xgb
    from preprocessing.xgboost_data import make_xgboost_table

    model_dir = ROOT / "models/xgboost_10m"
    metadata = json.loads((model_dir / "metrics.json").read_text(encoding="utf-8"))
    model = xgb.XGBRegressor()
    model.load_model(model_dir / "model.json")

    source = history.copy()
    source["timestamp"] = pd.to_datetime(source["timestamp"])
    latest = source["timestamp"].max()
    future = source.loc[source["timestamp"].eq(latest)].copy()
    future["timestamp"] = latest + pd.Timedelta(minutes=10)
    # This placeholder only lets the existing table builder materialize features
    # for the latest origin. It is never passed to the model as an input feature.
    extended = pd.concat([source, future], ignore_index=True)
    angle = np.deg2rad(extended["wind_direction_deg"].astype(float))
    extended["wind_direction_sin"] = np.sin(angle)
    extended["wind_direction_cos"] = np.cos(angle)
    table = make_xgboost_table("10m", data=extended)
    selected = table.keys["timestamp"].eq(latest).to_numpy()
    features = table.features.loc[selected].copy()
    if features.empty:
        raise ValueError("Could not construct XGBoost input features from the live SCADA buffer")
    expected = metadata["features"]
    features = features.reindex(columns=expected)
    prediction = model.predict(features)

    current_rows = source.loc[source["timestamp"].eq(latest)].sort_values("turbine")
    rows = []
    for (_, current), value in zip(current_rows.iterrows(), prediction):
        rows.append({
            "timestamp": latest, "target_timestamp": latest + pd.Timedelta(minutes=10),
            "turbine": int(current["turbine"]), "current_power_kw": float(current["active_power_kw"]),
            "forecast_power_kw": float(np.clip(value, 0, 3100)),
            "wind_speed_m_s": float(current["wind_speed_m_s"]),
            "wind_direction_deg": float(current["wind_direction_deg"]),
            "temperature_c": float(current["temperature_c"]),
        })
    return pd.DataFrame(rows)


def forecast_10m(model_name: str, history: pd.DataFrame) -> pd.DataFrame:
    if model_name == "LSTM":
        return forecast_lstm_10m(history)
    if model_name == "XGBoost":
        return forecast_xgboost_10m(history)
    raise ValueError(f"{model_name} does not have a trained 10-minute model")
