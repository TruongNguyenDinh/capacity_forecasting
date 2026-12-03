# Local Dashboard Log Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a local Log page that displays, filters, and exports the full timestamped SCADA and production forecast history, and expose the same read-only records through a token-protected API.

**Architecture:** Keep the existing React app, Node HTTP server, Python worker, and SQLite database. The worker returns paginated log rows by joining SCADA samples to production forecasts on the forecast target timestamp; Node validates requests and exposes UI, CSV, and token-protected API routes. No EC2 changes are included.

**Tech Stack:** React, Node.js built-in HTTP server, Python worker, SQLite, existing CSS/ECharts setup.

**Spec:** `docs/superpowers/specs/2026-11-09-local-dashboard-log-design.md`

## Global Constraints

- Work only in the local project; do not deploy to EC2.
- Use the existing `logs/scada_history.sqlite3` persistence and current 45-day retention.
- Keep each query range at or below seven days and paginate with a hard maximum page size of 500 rows.
- Use a default page size of 100 rows; when no date range is supplied, show the latest page. Reject requests that supply only one of `start` or `end`.
- Display times in Vietnam time; API timestamps use ISO 8601 with an explicit timezone offset.
- Match forecasts by `forecast_records.target == scada_history.timestamp`; select only the production LSTM 10-minute model.
- Missing measurements or forecasts remain `null` and display as unavailable, never as numeric zero.
- Read-only API token comes from `LOG_API_TOKEN`; do not put credentials in source, query strings, or frontend assets.

## Review Focus

- Forecasts are matched by target timestamp, including rows with no forecast; confirm exact-target match and null behavior in Task 1.
- Time ranges at boundaries and invalid/missing values; confirm validation, Vietnam offsets, and the seven-day limit in Task 2.
- Pagination must not skip or duplicate records when multiple turbines share a timestamp; confirm stable timestamp/turbine ordering and page boundaries in Task 1.
- API access without a configured token or with a wrong token; confirm both in Task 2.
- Large result ranges must remain bounded in memory and database work; confirm the page-size cap and total count in Task 1.

---

### Task 1: Query and shape paginated log records

**Files:**
- Modify: `webapp/service/store.py`
- Modify: `webapp/service/worker.py`

**Interfaces:**
- Consumes: existing `scada_history` and `forecast_records` tables.
- Produces: worker method `log(params)` returning `{rows, total, limit, offset}`. Each row contains `timestamp`, `turbine`, `active_power_kw`, `forecast_power_kw`, `forecast_origin`, `forecast_target`, `model_version`, `temperature_c`, `wind_speed_m_s`, and `wind_direction_deg`.

- [x] **Step 1: Add bounded store query and worker dispatch**
  - Validate the requested time window through `store.time_range`.
  - Query the selected production model's forecasts and SCADA rows in a stable order, matching forecasts on target timestamp.
  - Apply turbine filter, `LIMIT`, and `OFFSET` in SQLite; return a separate total count.
  - Add `log` to worker dispatch without changing inference or existing history behavior.
- [x] **Step 2: Inspect the query behavior against a temporary local SQLite sample**

Confirm exact target-time forecast matching, null behavior, ordering, page boundaries, total count, and Vietnam timezone serialization without modifying production history.

---

### Task 2: Add validated UI, CSV, and external API routes

**Files:**
- Modify: `web/backend/server.mjs`

**Interfaces:**
- Consumes: worker `log(params)` from Task 1.
- Produces:
  - `GET /api/log?start&end&turbine&limit&offset` for the UI.
  - `GET /api/log.csv?start&end&turbine` for CSV download using the same row fields.
  - `GET /api/v1/log?start&end&turbine&limit&offset` for external callers; requires `Authorization: Bearer <LOG_API_TOKEN>`.

- [x] **Step 1: Implement query validation, token check, JSON response, and CSV response**
  - Return 503 for the external API when `LOG_API_TOKEN` is unset; never accept a token in the URL.
  - Keep UI routes same-origin for the React app and apply the same query validation and hard bounds.
  - Stream or serialize only the current page for CSV; do not load the entire retention window into memory.
- [x] **Step 2: Exercise route boundaries locally with automated route checks**

Check malformed/reversed/>7-day ranges, invalid turbine/pagination, missing/wrong/valid bearer token, CSV headers, and null forecast output.

---

### Task 3: Add Dashboard / Log navigation and full log table

**Files:**
- Create: `web/frontend/src/LogView.jsx`
- Modify: `web/frontend/src/App.jsx`
- Modify: `web/frontend/src/style.css`
- Modify: `web/frontend/src/format.js` if a shared timestamp formatter is needed

**Interfaces:**
- Consumes: `/api/log` paginated JSON and `/api/log.csv` from Task 2.
- Produces: header tabs `Dashboard` and `Log`; Dashboard renders the current dashboard unchanged; Log renders filters, complete data table, page controls, and CSV action.

- [x] **Step 1: Implement the Log view**
  - Add start/end date-time filters and All/Turbine 1–16 filter.
  - Show timestamp, turbine, actual power, matched forecast, wind speed, wind direction, and temperature in newest-first order.
  - Display missing values explicitly, page through results, show total row count, loading/error/empty states, and download the currently filtered range as CSV.
  - Add Dashboard/Log header navigation without changing the dashboard's existing charts or behavior.
- [x] **Step 2: Build the React frontend**

Run: `npm run build`

Expected: Vite produces a new frontend bundle with both navigation tabs and the Log page.

---

### Task 4: Document API and review the local workflow

**Files:**
- Modify: `web/README.md`
- Modify: `.env.example` or `web/.env.example` only if an existing environment template is present

- [x] **Step 1: Document local startup, `LOG_API_TOKEN`, API filters, pagination, returned fields, timestamp timezone, and CSV download.**
- [x] **Step 2: Start the local app on port 8503 in offline mode, verify the Log and legacy snapshot APIs, and confirm the existing Dashboard build is available.**

Run: `npm start`

Expected: both tabs work locally, the Log values match the stored target-time records, and the API rejects requests without the bearer token. Do not deploy to EC2.

---

## Self-Review

- The plan covers all design goals: navigation, complete rows, filters, pagination, CSV, token-protected API, target-time matching, and local-only verification.
- The UI route and external API route intentionally share the same worker query; only the external route requires the bearer token.
- No database migration is planned because the existing SCADA and forecast tables already contain all specified fields.
- EC2 deployment is explicitly excluded and remains a later, separately approved step after local review.
