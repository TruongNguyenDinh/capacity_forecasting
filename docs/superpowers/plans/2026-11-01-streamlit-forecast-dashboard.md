# Streamlit Forecast Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a local Streamlit dashboard that simulates LSTM forecasts for 10m/15m, shows farm totals and turbine detail, and optionally logs forecast snapshots.

**Architecture:** A model registry maps model/horizon pairs to metadata. A mock provider returns deterministic history, simulated turbine measurements, and one forecast point per turbine. The Streamlit page renders overview/detail views and an optional append-only CSV logger; it does not load model checkpoints or claim live data.

**Tech Stack:** Python, Streamlit fragments, pandas, NumPy, built-in Streamlit charts.

**Spec:** `docs/superpowers/specs/2026-11-01-streamlit-forecast-dashboard-design.md`

## Global Constraints

- Streamlit must be at least 1.37.0 to support `st.fragment(run_every=...)` for periodic refresh ([official docs](https://docs.streamlit.io/develop/concepts/architecture/fragments)).
- Use Streamlit's built-in chart support; do not add Plotly.
- Demo turbine IDs are 1–16; simulated power is bounded to 0–3,100 kW.
- Initial model/horizon pairs are LSTM 10m and LSTM 15m; each yields one forecast value at its lead time.
- Clearly label all measurements and predictions as simulated. Do not train models or invoke checkpoints.
- Forecast logging is off by default and writes only when enabled; log rows include current and forecast power plus model, horizon, target time, weather fields, and simulation status.
- Keep the app local, in-process, without authentication, database, credentials, or external data services.

## Review Focus

- Farm totals must equal the sum of the 16 per-turbine power values — manually compare overview totals with the detail table after Task 2.
- Model and horizon choices must remain valid as registry entries change — manually switch 10m/15m and confirm the selected lead/forecast time after Task 2.
- Simulation must advance on timed refresh without showing itself as real telemetry — manually observe two refresh cycles after Task 2.
- Log off must produce no file; log on must append one set of turbine records per refresh bucket, without duplicates on ordinary reruns — manually inspect the CSV after Task 3.
- Turbine detail must show power forecast, wind speed/direction, and temperature for the selected turbine — manually inspect two turbine selections after Task 2.

---

### Task 1: Define model registry and simulated forecast provider

**Files:**
- Create: `webapp/__init__.py`
- Create: `webapp/model_registry.py`
- Create: `webapp/providers/__init__.py`
- Create: `webapp/providers/mock.py`

**Interfaces:**
- `ModelOption`: immutable fields `model_id`, `model_label`, `horizon`, and `lead_minutes`.
- `available_models() -> tuple[ModelOption, ...]`: initially returns LSTM 10m and LSTM 15m.
- `generate_demo_forecast(option: ModelOption, now: datetime, refresh_seconds: int = 10) -> DemoForecast`: returns `generated_at`, `snapshot_id`, `history` (timestamp/turbine/power rows), and `forecast` (one row per turbine with current power, forecast power, valid time, wind speed, wind direction, temperature, and simulation flag). `snapshot_id` is bucketed by the selected refresh interval.
- Use deterministic NumPy generation seeded by the refresh time bucket and turbine ID; clip mock power to 0–3,100 kW and wind speed to a nonnegative range.

- [ ] **Step 1: Create the package files and registry types** with the two initial LSTM model/horizon options.
- [ ] **Step 2: Implement the mock provider** with 16 turbine series, a short recent history, one target point at `now + lead_minutes`, and repeatable values within the same refresh bucket.
- [ ] **Step 3: Manually inspect provider output** using a short Python invocation; confirm 16 forecast rows, both lead times, stable same-bucket values, and bounded measurements.

### Task 2: Build the overview, turbine detail, and automatic refresh

**Files:**
- Modify: `requirements.txt`
- Create: `webapp/app.py`
- Modify: `README.md`

**Interfaces:**
- Consume `available_models()` and `generate_demo_forecast()` from Task 1.
- `render_dashboard(option, detail_turbine, refresh_seconds, save_log)` renders the active snapshot and selected view.

- [ ] **Step 1: Add `streamlit>=1.37.0`** to `requirements.txt` and document installation and launch with `streamlit run webapp/app.py`.
- [ ] **Step 2: Implement sidebar controls** for model, compatible horizon, all/single turbine detail, refresh interval (default 10 seconds), and optional save-log toggle.
- [ ] **Step 3: Implement the farm overview** with total current/forecast power, mean wind speed and temperature, all-turbine summary, and summed historical/forecast chart.
- [ ] **Step 4: Implement turbine detail** with current/forecast power, wind speed, direction, temperature, and historical-plus-forecast chart; mark all values DEMO/SIMULATED.
- [ ] **Step 5: Add timed updates** with a Streamlit fragment using the chosen refresh interval; keep controls and chart state consistent across reruns.
- [ ] **Step 6: Run the app locally** and manually check both horizons, overview totals, detail for two turbines, and at least two automatic refreshes.

### Task 3: Add opt-in forecast log persistence

**Files:**
- Create: `webapp/forecast_log.py`
- Modify: `webapp/app.py`
- Modify: `.gitignore`

**Interfaces:**
- `append_forecast_log(forecast: pd.DataFrame, model_id: str, horizon: str, snapshot_id: str, path: Path) -> int`: appends one row per turbine, including snapshot/target timestamps, current/forecast kW, wind speed/direction, temperature, and `is_simulated`; returns rows written.

- [ ] **Step 1: Implement append-only CSV output** with header creation on first opt-in write and a stable column order.
- [ ] **Step 2: Guard writes in Streamlit session state** so one refresh snapshot is written at most once per model/horizon pair, even if a widget causes a rerun.
- [ ] **Step 3: Add `/logs/web_forecast_log.csv` to `.gitignore`** and show the active save state and log path in the UI.
- [ ] **Step 4: Manually verify opt-in behavior:** leave logging off and confirm no file is created; enable it and confirm each refresh appends 16 rows once.

### Task 4: Final local smoke check and usage documentation

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Document demo limitations, model registration steps, log columns/path, and how to run the app.**
- [ ] **Step 2: Run `streamlit run webapp/app.py` from the repository root** and confirm the app opens without errors and meets all Review Focus checks.
- [ ] **Step 3: Stop the server and report the launch command, log behavior, and mock-data limitation.**
