# React dashboard migration implementation plan

> Execute inline with the executing-plans workflow; preserve the current working tree.

**Goal:** Replace the Streamlit dashboard with a React UI and a persistent Node backend using existing Python checkpoints.

**Architecture:** Node serves the built React app, schedules synchronization and publishes SSE updates. A persistent Python JSON-lines worker reuses source parsing and LSTM inference, owns SQLite transactions and serves bounded history queries. Only the latest snapshot is cached in Node; measurements and predictions remain on disk.

**Scope:** Approved architecture in this conversation. LSTM 10m active; TFT 1h/1w visible as pending integrations. No model training. Existing data/checkpoints and Streamlit files remain available during migration.

- [x] Python worker: persistent model cache, raw SCADA preservation, synchronized 16-turbine windows, deduplicated durable predictions, bounded history/export and status queries.
- [x] Node service: worker lifecycle, periodic retries, immediate inference after ingestion, JSON API, SSE, static hosting, one command startup.
- [x] React UI: live/history charts, same-time comparison donut, next forecast and timestamp, weather, turbine detail/cards, errors and CSV download.
- [x] Validate real checkpoint inference, idempotency/restart behavior, time matching, API errors and production build; document launch and LAN access.

**Results:** Production Vite build succeeded. Seven Python service checks and two Node checks passed, including isolated API/static/SSE behavior. The running service loaded the existing LSTM checkpoint and produced predictions for all 16 turbines from cloud history. No training was performed. Browser visual review was unavailable in this environment. The sample systemd service was provided but not installed.

**Checks:** Source outages retain disk history and visible last result; stale forecasts are dated clearly; missing turbine samples prevent partial farm predictions; range requests are bounded; browser locale cannot change Vietnam timestamps; restart does not duplicate predictions; initial replays are marked separately from live predictions.
