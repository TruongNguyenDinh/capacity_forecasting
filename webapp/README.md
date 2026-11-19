# Live forecasting dashboard

Run from the repository root after installing `requirements.txt`:

```bash
streamlit run webapp/app.py
```

The dashboard fetches current SCADA metrics from the public Google Sheet and reads its 10-minute history from the cloud logger at `SCADA_LOGGER_URL` (default `http://54.224.71.217`). It uses `/api/download/ai-train.csv.gz`, which already converts turbine active power from MW to kW and exports the model's 11-column source schema. If the cloud history endpoint is unavailable, the app falls back to collecting a local buffer in `logs/scada_history.sqlite3`.

The LSTM and XGBoost checkpoints under `models/lstm_10m/` and `models/xgboost_10m/` are available for a 10-minute forecast. TFT and other horizons remain visible as future options. Inference requires 145 contiguous 10-minute samples (24 hours) per turbine. If the cloud logger is stale, inference is paused. Flagged out-of-range power values are treated as missing rather than passed as valid readings.

Forecast logging is separate and opt-in. When enabled, rows are appended to `logs/web_forecast_log.csv` once per model and SCADA sample.
