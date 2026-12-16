# Wind Farm Capacity Forecasting

**Chạy và triển khai EC2:** xem [`DEPLOY.md`](DEPLOY.md) (tiếng Việt).

## React Dashboard

The React dashboard and persistent Node/Python forecasting service are in `web/`.
The service collects SCADA data and records forecasts in SQLite independently of
browser sessions. All four tabs (10 minutes, 1 hour, 1 day, 1 week) run live
inference with the production models below.

Run the local web on port 8502 from WSL after installing the Python dependencies
in `.venv` and Node dependencies in `web/`:

```bash
cd ~/projects/capacity_forecasting
source ~/.nvm/nvm.sh
cd web
npm ci
npm run build
PORT=8502 npm run start
```

Open `http://localhost:8502`. For first-time setup, install Python packages with
`../.venv/bin/python -m pip install -r ../requirements.txt` from `web/`.
See [web/README.md](web/README.md) for configuration, authentication, and API use.

## Production forecasting models

One model family per horizon, chosen on an untouched chronological holdout
(origins 2025-11-09 to 2026-10-16) and checked on live SCADA recorded after the
training data ends (November 2026). Full numbers: `evaluation/reports/production_holdout.md`.

| Tab | Model | Inputs | Holdout skill vs persistence (per turbine) |
|---|---|---|---|
| 10 min | XGBoost short-horizon, +10 min step | 24 h of all 16 turbines' power, hourly GFS/ECMWF forecast wind, 24 h capability | 1.8% |
| 1 hour | Same model, six 10-minute steps | same | 3.4% |
| 1 day | XGBoost daily + archived NWP (GFS, ECMWF IFS, ICON) | daily turbine/farm history, forecast wind for each lead, capability/regime | 35.6% |
| 1 week | Same daily model, leads 1-7 | same | 49.9% |

The former LSTM 10m and TFT 1h/1d/1w were compared on identical rows and replaced
(LSTM 10m: XGBoost RMSE 225 vs 232 kW; TFT 1d/1w MAE 354/474 vs 260/318 kW).

How the live inputs match training, and why:

- **Weather forecasts, not measurements.** Training uses Open-Meteo Previous Runs
  (`*_previous_day{k}`, issued before each origin); live uses the same endpoint
  (`preprocessing/fetch_nwp_history.py`, `webapp/service/xgb_live.py`).
- **Feature set v2.** The live SCADA sheet publishes one farm-wide wind, direction
  and temperature from a different sensor than the turbine anemometers in the
  training exports (about 1 m/s lower near rated wind). v2 drops those measured
  features and adds power-only capability features and, for daily, recent output
  per m/s of forecast wind, which identify curtailment versus unconstrained running.
- **Rated-output rule (10m/1h).** At >= 3,000 kW a turbine's forecast holds
  (persistence); long full-power spells were rare in training (3% of rows).
- **Adaptive daily scale.** Each origin compares the model's own uncorrected
  lead-1 forecasts with measured output over the last 7 days and, only when they
  differ by more than 25%, scales forecasts at half strength
  (`models/xgboost/adaptive.py`). It improved both the holdout and November 2026,
  when the farm produced ~30% more per m/s of forecast wind than in any training period.
- **~80% prediction bands** come from a quantile model calibrated with normalized
  split-conformal prediction (`models/xgboost/quantile_band.py`); holdout coverage
  79% (1h) and 85% (daily). In unusual regimes they are too narrow: live November
  daily coverage was 51-69%.

Metrics (`evaluation/metrics.py`): MAE, RMSE, bias, nMAE (MAE / installed capacity:
3.1 MW per turbine, 49.6 MW farm) and skill vs persistence. MAPE is not used,
because wind output is often near zero.

Retrain and evaluate (from the repository root):

```bash
python -m preprocessing.fetch_nwp_history --source gfs     # also: --source ecmwf, --source icon
python -m training.train_daily_nwp                         # selection run, scores the holdout
python -m training.train_bands daily
python -m training.train_short_horizon
python -m training.train_bands short
python -m evaluation.evaluate_production                   # holdout report
python -m training.train_daily_nwp --final && python -m training.train_bands daily --final
python -m training.train_short_horizon --final && python -m training.train_bands short --final
python -m evaluation.evaluate_live_period                  # check on data recorded by the live service
```

The selection run's holdout metrics are kept in `selection_metrics.json` beside
each final model. The sections below describe the earlier research pipeline
(LSTM/TFT/XGBoost per horizon), kept for reference.

This repository now uses turbine measurements formerly stored under `docs/` as its source of truth. The old prepared CSV/NPZ datasets and earlier TFT analysis documents have been removed. Legacy training notebooks have been replaced by model-specific scripts for the current dataset.

## Dataset Layout

- `dataset/raw/all/ALL/`: 16 turbine CSV exports, sampled every 10 minutes.
- `dataset/raw/vacm/`: historical VACM XLS measurements and the turbine-coordinate workbook.
- `dataset/reference/`: engineering report and foundation-coordinate reference.
- `dataset/final/wind_turbine_10min.csv.gz`: merged, deduplicated, long-format model input.
- `preprocessing/`: source loading, schema normalization, deduplication, quality flags, and final dataset export.

Create the environment and rebuild the dataset from the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m preprocessing.prepare_new_dataset
```

The canonical table has one row per `timestamp` and `turbine`, with `temperature_c`, `wind_speed_m_s`, `wind_direction_deg`, `active_power_kw`, `source_files`, and quality flags. Raw measurement values are retained; flags identify records to review rather than silently changing or deleting them. Duplicate turbine/timestamp records are accepted only when all measurements agree, then collapsed while retaining both source paths.

## Data Exploration

The merged dataset contains **2,537,110 rows** for turbines 1–16 from **2021-10-31 through 2026-10-17**. The ALL exports contribute 2,004,266 rows; VACM adds earlier records. The eight VACM files for early 2024 exactly overlap the ALL exports, so the rebuild removes 120,698 duplicate keys. Yearly row counts after deduplication:

| Year | Rows | Coverage note |
| --- | ---: | --- |
| 2021 | 1,097 | Turbine 1 only; partial year |
| 2022 | 117,316 | Eight turbines; start dates vary |
| 2023 | 414,431 | Eight turbines (1, 2, 3, 6–10) |
| 2024 | 510,776 | Eight turbines early in the year; all 16 begin overlapping from mid-October |
| 2025 | 835,959 | Near-complete 16-turbine coverage |
| 2026 | 657,531 | Through October 17 |

The native cadence is **10 minutes**. The ALL CSVs have no blank cells or duplicate turbine/timestamp pairs. Missing timestamps and staggered turbine start dates still matter: a farm total must require all intended turbines, or explicitly report its turbine coverage. The early VACM history is an unbalanced panel, so it is more suitable for turbine-level experiments than for a complete-farm target.

Quality screening found **6,495 negative wind-speed values**, **8,033 temperatures outside 0–60°C**, and **50 power values outside 0–3,100 kW**. These are flags, not automatic corrections. Zero power is common and can mean low wind, curtailment, outage, or telemetry trouble; without availability/status logs, do not infer which explanation applies. Direction values are within 0–360 degrees; encode them with sine and cosine for models rather than treating degrees as a linear variable.

On complete 16-turbine timestamps in 2025, average farm output was approximately **14.55 MW**. Across the full ALL data, wind speed and active power have a strong positive association (Pearson correlation about **0.82**). This is descriptive, not a causal model or an availability-adjusted performance estimate. The engineering report in `dataset/reference/` describes the proposed 16 × 3.1 MW configuration and is dated 2023; confirm current operating specifications before using it as a hard limit.

## Forecast Models and Model-Specific Data

The repository includes LSTM, Temporal Fusion Transformer (TFT), and XGBoost model builders with preprocessing and training scripts tailored to each model. The default forecast unit is **per turbine**; farm totals can be formed by summing turbine forecasts after scoring. The scripts train only when explicitly run.

| Horizon | LSTM | TFT | XGBoost | Prepared target |
| --- | --- | --- | --- | --- |
| 10 minutes | Yes | Yes | Yes | Next 10-minute power |
| 15 minutes | Yes | — | Yes | Midpoint estimate between the next 10- and 20-minute readings |
| 1 hour | Yes | Yes | Yes | Six-step 10-minute power profile |
| 1 day | Yes | Yes | Yes | Next day's mean power |
| 1 week | Yes | Yes | Yes | Seven daily mean-power values |
| 15 days | Yes | Yes | Yes | Fifteen daily mean-power values |

The 15-minute label is interpolated because measurements arrive every 10 minutes; it adds no measurement detail. TFT requires equally spaced decoder steps, so the non-native 15-minute horizon is assigned to LSTM/XGBoost. Longer horizons use daily mean power rather than recursively generating thousands of 10-minute steps. Future weather forecasts are not present, so no model uses actual future wind or temperature. Add archived weather forecasts later if they become available.

`preprocessing/forecasting_data.py` loads the canonical file, masks sensor readings marked out of range, regularizes each turbine's timeline, creates cyclical direction/calendar features, and aggregates long-horizon targets to daily means. `preprocessing/xgboost_data.py` builds lag/rolling features and one row per turbine, origin, and forecast lead; XGBoost can handle missing lag values. `preprocessing/lstm_data.py` builds lazy sequence windows and fits feature/target scalers only on rows before a required chronological cutoff. TFT training uses its own `TimeSeriesDataSet`: calendar inputs are known in the future, while measurements and shared farm averages remain encoder-only inputs. The farm context includes historical average power, weather, and turbine coverage at each timestamp.

Example preparation calls (these do not call `fit`):

```python
from preprocessing.xgboost_data import make_xgboost_table
from preprocessing.lstm_data import prepare_lstm_data
from preprocessing.tft_data import prepare_tft_data
from models.lstm.model import build_lstm
from models.tft.model import build_tft
from models.xgboost.model import create_model

xgb_data = make_xgboost_table("1h")
xgb_model = create_model()
lstm_data = prepare_lstm_data("1w", training_cutoff="2025-01-01")
lstm_model = build_lstm("1w")
tft_data = prepare_tft_data("15d", training_cutoff="2025-01-01", include_farm_context=True)
tft_model = build_tft(tft_data.training)
```

The snippet creates model objects and prepared inputs only; do not call `fit` or a Lightning `Trainer` until the training plan is approved.

### Training entry points

The legacy training notebooks have been replaced with horizon-specific command-line scripts. By default, each script reserves the latest 20% of unique timestamps for chronological validation and trains on the first 80%; pass `--training-cutoff` (or XGBoost's `--validation-start`) to set a specific boundary. Metrics are calculated on the held-out validation period. Outputs are saved under `models/<model>_<horizon>/` (for example, `models/lstm_10m/`). The default input is `dataset/final/wind_turbine_10min.csv.gz`; override it with `--data` when needed.

```bash
python -m training.train_xgboost --horizon 10m
python -m training.train_lstm 1w
python -m training.train_tft --horizon 1h
```

Choose one command per model and horizon; TFT intentionally excludes the interpolated 15-minute target. Training commands invoke `fit`/optimization. The automatic split is chronological and uses validation data for early stopping or model scoring.

During training, each script prints the selected cutoff, train/validation sizes, device or model configuration, and output path. LSTM reports train loss and validation MAE each epoch; XGBoost prints evaluation progress every 100 boosting rounds; TFT shows Lightning's progress bar and validation loss. The final log identifies the best checkpoint and validation metrics.

TFT training uses the `farm_context_v1` feature set, a 90-day encoder for daily horizons (144 steps for 10-minute cadence), a smaller regularized network, and a learning-rate scheduler that reduces the rate before early stopping. Override history length with `--encoder-length`; training remains capped at 100 epochs by default and stops based on validation loss.

Evaluate a saved LSTM checkpoint without retraining (default horizon is `15m`):

```bash
python -m evaluation.evaluate_lstm 15m
```

This reloads the saved checkpoint and scalers, reports MAE, RMSE, R², bias, WAPE, and sMAPE overall and by forecast step, and writes `evaluation_metrics.json` next to the model. Add `--save-predictions` to export row-level predictions as a compressed CSV. This evaluates the validation period used for early stopping; it is not a separate untouched test set.

Evaluate a saved TFT checkpoint on the matching chronological validation split:

```bash
python -m evaluation.evaluate_tft 10m
```

The TFT evaluator reads the best checkpoint path and training cutoff from `models/tft_<horizon>/run.json`, reports the same metrics overall, by turbine, and by forecast step, and writes `evaluation_metrics.json` beside the checkpoint. Add `--save-predictions` to export row-level forecasts; use `--checkpoint` to select a specific Lightning checkpoint.

Open a Matplotlib window with all turbines directly from the saved model; this runs inference in memory and does not write prediction or image files:

```bash
python -m evaluation.plot_lstm_results 15m
python -m evaluation.plot_tft_results 10m
```

The plot shows a recent one-week actual/predicted trace for each turbine, with its MAE in the title. Use `--turbine 6` to show one turbine or `--days 14` to show two weeks. The TFT plot uses the best checkpoint and cutoff recorded in `run.json`.

Compare models with chronological rolling-origin validation, never random row splits. Report MAE/RMSE for power and daily/period energy MAE for longer horizons; avoid MAPE because zero-power observations make it unstable. Include error by turbine, month, forecast lead, and data-quality flag.

## Before Model Training

1. Review flagged sensor values and add SCADA availability/curtailment status if available; keep raw readings unchanged.
2. Choose a common complete-turbine window for farm-level training, or model each turbine as its own series and aggregate forecasts afterward.
3. Build horizon-specific baselines and chronological validation windows, then compare candidate models on the same periods.
4. Review the automatic chronological 80/20 split or supply an explicit cutoff. LSTM scalers and TFT normalizers are fit only on the training portion.
5. Review the existing checkpoints before using them: they were created by older experiments and are not automatically compatible with the new dataset or model output lengths.

Model builders and per-model input preparation are implemented. No models have been trained on the new dataset; training remains a separate step after you approve the horizon, cutoff, target aggregation, and validation plan.
