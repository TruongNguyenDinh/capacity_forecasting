# Forecast Dashboard Design

## Intent

Provide a local web dashboard for reviewing turbine power forecasts now, while live measurements are unavailable. Keep model selection and data access replaceable so future forecast models and a live source can be added without rebuilding the page.

## Goals

- Run locally with one command: `streamlit run webapp/app.py`.
- Let users select a model and forecast horizon, and show a clearly labeled simulated/live status.
- Provide a farm overview with total current and forecast power, then a turbine detail view with its power forecast and environmental measurements.
- Start with the existing LSTM 10m and 15m choices; use deterministic simulated inputs and forecasts until live inputs are connected. Mock turbine IDs are 1–16 and power is bounded to 0–3,100 kW, matching repository dataset conventions.
- Refresh the simulated view automatically and expose the refresh interval in the sidebar.
- Keep model metadata and prediction adapters in a registry so adding a model is a small registration change.

## Non-goals

- Do not train models, connect to SCADA, or claim simulated values are real measurements.
- Do not add authentication, a database, or deployment configuration.
- Do not write forecast logs unless the user enables log saving in the UI.
- Do not promise live inference from trained checkpoints until a real-time feature window and its scaling contract are available.

## Approaches

1. **Streamlit (chosen):** Python-native, fast to run locally, and keeps the prototype close to the existing preprocessing and model code. Separate providers and a registry will preserve an easy path to more models.
2. **FastAPI + React:** stronger separation for a production service, but adds a frontend toolchain and API layer before a live source exists.
3. **Flask templates:** lightweight, but offers less direct support for interactive forecasting charts and periodic refresh than Streamlit.

## Proposed Structure and Behavior

- `webapp/app.py`: Streamlit layout, model/horizon controls, farm overview, turbine detail selection, refresh setting, KPIs, forecast charts, and status label.
- `webapp/model_registry.py`: model descriptors keyed by model and horizon, with a common forecast adapter interface.
- `webapp/providers/mock.py`: deterministic per-turbine measurements and forecast values with timestamps, bounded to the turbine power range.
- `webapp/forecast_log.py`: append optional forecast snapshots to a local CSV only when the user enables saving.
- The initial registry exposes LSTM 10m and LSTM 15m in demo mode. The mock provider is explicit; model checkpoints are not invoked without a corresponding live-compatible input window.
- Each current 10m/15m model selection produces one power value at its selected lead (10 or 15 minutes after the simulated current timestamp), matching the implemented LSTM targets.
- The overview shows summed current and forecast farm power, mean wind speed, and mean temperature for the 16 turbines. It does not average wind direction because that circular measurement needs a circular mean.
- A turbine detail selector shows that turbine's actual/mock power, forecast, wind speed, direction, and temperature. Charts distinguish mock history from forecast values.
- Users can select a model and forecast horizon independently; only valid model/horizon pairs appear. New models are added through registry entries.
- Periodic reruns update the simulated clock and values. A “Save forecast log” toggle, off by default, appends timestamp, forecast-valid time, model, horizon, turbine, current power, forecast power, wind, temperature, and simulation-status fields to `logs/web_forecast_log.csv`. With logging off, the app writes no forecast records.
- Adding a real provider later should only replace the input provider and model adapter implementation.

## Implementation Calls

- Use Streamlit's built-in chart support. Plotly is not installed in the current environment, and a separate chart dependency is unnecessary for this prototype.
- Keep the first version in-process and local, with no external service or credentials.
- Mark simulated values on the page and in chart labels so they cannot be mistaken for operational telemetry.
- Treat “log” as optional forecast history rather than application diagnostic output; log records are simulated until a live provider is connected.

## Acceptance Checks

- The app launches locally with the documented command.
- The overview total equals the sum of turbine-level power; 10m and 15m forecast options are available with compatible model selection.
- Turbine detail shows its power trace and wind speed, wind direction, and temperature.
- Refresh advances the displayed timestamp while keeping values visibly marked as simulated.
- Forecast log files are created/appended only while the user has enabled saving.
- Model descriptors can be extended without editing chart logic.
