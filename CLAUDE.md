# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Wind farm (16 × ~3.1 MW turbines) power forecasting: a Python ML pipeline (LSTM, TFT, XGBoost) plus a live React/Node dashboard that runs inference on SCADA data. `README.md` (English) covers the ML side in depth; `web/README.md` (Vietnamese) covers the dashboard, env vars, auth, and API contracts.

The repo lives in WSL (`~/projects/capacity_forecasting`). Run Python and Node inside WSL; do not mix Windows Node with the Linux `.venv`.

## Commands

All Python commands run from the repo root as modules (`python -m ...`), because packages import each other by top-level name (`preprocessing`, `models`, `webapp`).

```bash
# Environment
python -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt

# Rebuild canonical dataset from dataset/raw/ -> dataset/final/wind_turbine_10min.csv.gz
python -m preprocessing.prepare_new_dataset

# Training (one model × horizon per run; outputs to models/<model>_<horizon>/)
python -m training.train_xgboost --horizon 10m
python -m training.train_lstm 1w            # --training-cutoff, --data, --epochs, --batch-size
python -m training.train_tft --horizon 1h   # --encoder-length; no 15m horizon for TFT

# Evaluation / plots of saved checkpoints (no retraining)
python -m evaluation.evaluate_lstm 15m [--save-predictions]
python -m evaluation.evaluate_tft 10m [--checkpoint PATH] [--save-predictions]
python -m evaluation.plot_tft_results 10m [--turbine 6] [--days 14]

# Python tests (unittest; no network, training, or real DB writes)
.venv/bin/python -m unittest discover -s tests -p 'test_react_service.py'
.venv/bin/python -m unittest tests.test_react_service.ServiceTests.test_restart_deduplicates_predictions

# Dashboard (from web/; Node >= 22.12 via nvm)
source ~/.nvm/nvm.sh
npm ci
npm test                    # node --test backend/*.test.mjs
npm run build
PORT=8502 npm run start     # production: UI + API + SSE on one port
npm run dev                 # Vite on 5173 + Node API on 8502
node backend/admin.mjs create-admin
```

Training scripts invoke `fit` and can overwrite checkpoints under `models/`. Do not start training unless the user asks for it; the README says training needs an approved horizon, cutoff, and validation plan.

## Architecture

### Data pipeline
- `preprocessing/new_dataset_sources.py` + `new_dataset_transform.py` → `prepare_new_dataset.py`: merges 16 turbine CSV exports (`dataset/raw/all/ALL/`) and older VACM XLS files into one long table: one row per (`timestamp`, `turbine`) at 10-minute cadence. Out-of-range values are **flagged, not modified or dropped**. Duplicates are collapsed only when all measurements agree.
- `preprocessing/forecasting_data.py` is the shared base. `HORIZONS` / `HorizonSpec` define `10m, 15m, 1h, 1d, 1w, 15d`. It also handles masking flagged readings, regularizing each turbine's timeline, sin/cos encoding for direction and calendar, daily-mean aggregation for horizons ≥ 1d, and `chronological_cutoff` (default: last 20% of unique timestamps held out).
- Each model has its own preparer built on that base: `xgboost_data.py` (lag/rolling features, one row per turbine × origin × lead), `lstm_data.py` (lazy windows; scalers fit only before the cutoff), `tft_data.py` (pytorch-forecasting `TimeSeriesDataSet`; calendar inputs are known-future, while measurements and `farm_context_v1` farm averages are encoder-only).
- Model builders live in `models/{lstm,tft,xgboost}/model.py`. The trained artifacts in `models/<model>_<horizon>/` (scalers, checkpoints, `run.json` with the cutoff and best checkpoint) are what evaluation and the live service load.

Invariants to preserve: splits are always chronological, never random. Forecasts are per turbine, and farm totals are summed afterwards. No model uses actual (measured) future weather, except the `*_future_weather` oracle experiments; production models use only weather forecasts issued before the origin. 15m is an interpolated target, so it is LSTM/XGBoost only. Avoid MAPE because zero power is common.

### Live service (dashboard)
- `web/backend/server.mjs` (Node, no framework) serves the built React app (`web/frontend/src`, ECharts), REST + SSE endpoints, and auth (`auth.mjs`, `admin.mjs`, `mail.mjs`; separate `logs/auth.sqlite3`). It polls SCADA (Google Sheet, every 30 s) and loads cloud-logger history once at startup.
- `web/backend/python.mjs` spawns a single long-lived `python -m webapp.service.worker` (from `PYTHON_BIN` or `.venv/bin/python`) and exchanges **newline-delimited JSON over stdin/stdout** (`{id, ...}` request/response). stdout is reserved for the protocol, so log to stderr in worker code.
- `webapp/service/worker.py` keeps models in memory and dispatches `handle(message)` → `sync`, `bootstrap`, `infer`, `snapshot`, `history`, `export`, `log`. Production models (all XGBoost, via `webapp/service/xgb_live.py`): 10m = +10 min step and 1h = six steps of `models/xgboost_short_horizon`; 1d/1w = `models/xgboost_daily_nwp`. The LSTM/TFT checkpoints and `tft_live.py` are research leftovers, not used live; the server needs no PyTorch. Status keys keep their `tft_1h_*`/`tft_1d_*`/`tft_1w_*` names because the React app reads them. It also replays past origins (`kind=replay`) using only data available before each origin.
- 1d/1w use archived NWP forecasts (GFS, ECMWF IFS, ICON) from the Open-Meteo Previous Runs API: `previous_day{k}` for target day D+k is issued before origin D closes, so training (`preprocessing/fetch_nwp_history.py` → `dataset/external/`) and live use the same inputs. Training and live share the feature builders in `preprocessing/daily_nwp_data.py` and `preprocessing/short_horizon_data.py`; keep them shared. Retrain with `python -m training.train_daily_nwp` / `python -m training.train_short_horizon`; compare with `python -m evaluation.compare_daily_models`.
- ~80% prediction bands: `python -m training.train_bands daily|short` writes `band_model.json` + `band.json` beside each point model (normalized split-conformal, calibrated on the early-stop window; `models/xgboost/quantile_band.py`). Retrain bands after retraining a point model. Bands are stored as nullable `power_low`/`power_high` (and daily `weather_wind_m_s`) columns in `forecast_records`; farm bands are per-turbine sums. `worker.ramp_risk` raises the 1h swing warning when the farm band reaches `RAMP_ALERT_KW` from current output.
- `webapp/service/store.py` holds SQLite persistence (`logs/scada_history.sqlite3`, 45-day retention), with one prediction per (model version, origin, turbine). Model version strings come from the checkpoint dirs, so swapping a checkpoint creates a new version.
- Plant reports: `webapp/service/report.py` (worker method `report`) computes daily/weekly figures from stored SCADA + forecasts and writes .docx (python-docx) and .pdf (reportlab, DejaVu fonts); `web/backend/reports.mjs` schedules them (default 01:00 VN; weekly on Mondays), emails them via `mail.mjs` and serves `/api/admin/reports*`. Plant details/recipients live in `report_settings`; reports in `report_records` + `REPORT_DIR`, outside the 45-day retention. Never fill plant details with guessed values.
- `webapp/app.py` is an older Streamlit dashboard (`streamlit run webapp/app.py`) that shares `webapp/providers/`.
- `ec2-deploy/` is a separate cloud receiver copy of the web app with no Python or models; the local server pushes snapshots to its `POST /api/push`. `web/deploy/` holds the full-runtime EC2 packaging (`package-ec2.sh`, systemd units).

Only run one SCADA-collecting Node process per database. Live inference needs 144 contiguous 10-minute samples for all 16 turbines and never back-fills missing SCADA timestamps.

### Live data differs from the training exports (important when changing features)
- The SCADA Google Sheet gives one farm-wide wind/direction/temperature (copied to all 16 turbines) from a different sensor than the turbine anemometers in `dataset/final` (about 1 m/s lower near rated wind). Production models use feature set **v2** (`select_features(..., "v2")` in both builders), which excludes measured-weather features; do not reintroduce them without checking `python -m evaluation.evaluate_live_period`.
- Deployed post-processing is part of the model: the rated-output rule (`xgb_live.RATED_GATE_KW`, persistence at >= 3,000 kW) for 10m/1h and the adaptive daily scale (`models/xgboost/adaptive.py`). `evaluation/evaluate_production.py` scores the holdout with both applied.
- Metrics: use `evaluation/metrics.py` (MAE, RMSE, bias, nMAE vs installed capacity, skill vs persistence). Do not use MAPE.

## Conventions
- Commits: short imperative subjects, often `feat:`-prefixed.
- `.gitignore` excludes `*.pth`, `*.ckpt`, `*.pkl`, `*.npz`, `*.yaml`, `lightning_logs/`, SQLite logs, `web/node_modules`, and `web/.env`. Don't commit generated checkpoints, data copies, or secrets (SMTP, `LOG_API_TOKEN`).
- New Python tests go in `tests/` as `test_*.py`.
