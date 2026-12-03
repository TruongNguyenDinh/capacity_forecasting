# Local Dashboard and Log Design

## Intent

Add a Log section to the existing local React web app so operators can inspect and export the SCADA readings and forecasts already collected by the local service. The existing dashboard remains available under a Dashboard header tab. Build and review this locally before making any EC2 deployment changes.

## Goals

- Add header navigation with Dashboard and Log views; Dashboard retains the current interface and behavior.
- Show a complete, timestamped log table with one row per turbine and sample time, including actual active power, matched forecast for that target timestamp, wind speed, wind direction, and air temperature.
- Allow filtering by time range and turbine, and downloading the filtered rows as CSV.
- Provide a read-only external API for querying the same log records, protected by a bearer token configured outside source control.
- Use the existing local SQLite history store as the source of truth; keep time ordering and Vietnam-local display while returning ISO timestamps in API responses.
- Implement and review locally first; do not deploy to EC2 in this change.

## Non-goals

- No new database or duplicate logging pipeline.
- No changes to model training, inference, or forecast generation.
- No EC2 deployment or public hosting changes.
- No write-capable external API.

## Existing System and Constraints

- `web/backend/server.mjs` serves the React build and currently exposes bounded history and CSV export endpoints.
- `webapp/service/worker.py` reads and writes persistent SCADA and forecast records through `webapp/service/store.py`.
- SCADA records contain timestamp, turbine, active power, temperature, wind speed, and wind direction. Forecast records are keyed by model version, horizon, origin, target, and turbine; the Log must join forecasts by their target timestamp, not by the forecast origin.
- Existing query windows are capped at seven days. The Log should use bounded, paginated queries so large history ranges do not load into RAM at once.

## Approaches

1. **Extend the existing app and SQLite store (recommended and selected):** Add navigation and Log view to the current React app; add bounded backend query/export/API routes over the current store. This avoids a second service and keeps dashboard/log data consistent.
2. Add a separate Log service and database: rejected because it duplicates persistence and creates a synchronization path that can drift.

## Proposed Behavior

- Dashboard remains the default view. The header switches between Dashboard and Log without a full page reload.
- Log initially shows the latest records, newest first, with timestamp and turbine visible alongside the weather, actual power, and matched forecast fields. Missing forecast/weather values are shown as unavailable, never as zero.
- Filters include a start/end time and turbine (all or one). Results are paginated; CSV download exports the selected filter range and fields.
- A versioned, read-only API exposes the same filters and fields. Requests to this external API require `Authorization: Bearer <LOG_API_TOKEN>`; the token is set through the local process environment and is never committed or embedded in frontend assets. API responses use JSON and ISO 8601 timestamps with timezone offsets.
- Forecast selection matches `forecast_records.target` to the SCADA sample timestamp; if several model records exist, only the production LSTM 10-minute forecast is shown in the initial Log view.

## Acceptance Criteria

- Existing Dashboard remains usable and keeps its current data and charts.
- Log lists rows across timestamps and turbines with the specified values, correct target-time forecast matching, filters, paging, and CSV export.
- External API returns equivalent filtered data, rejects missing/incorrect tokens, and never modifies records.
- Large ranges are served with bounded database queries and pagination.
- Local build and affected backend checks pass before the feature is presented for review; EC2 remains unchanged.

## Open Implementation Choices

- Choose the exact initial page size and API query parameter names to fit nearby conventions; keep a hard maximum page size.
- Prefer one row per turbine/sample in the table, with a separate aggregate option only if the existing API already supports it cleanly.
