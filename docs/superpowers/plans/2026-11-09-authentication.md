# Authentication and Account Administration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add session-based login, ADMIN-only account administration, approved user API tokens, and administrator-approved password reset by one-time email link without changing SCADA storage or existing API contracts.

**Architecture:** The Node HTTP server owns routes, password/session/token cryptography, authorization, and SMTP delivery. A dedicated Python SQLite store persists auth data at `logs/auth.sqlite3`; it is separate from `logs/scada_history.sqlite3`. React gains login, reset, account, token-request, and ADMIN screens while the existing dashboard and Log components remain the same after authentication.

**Tech Stack:** Node.js HTTP, React, Python `sqlite3`, Node `crypto.scrypt`, Gmail SMTP via Nodemailer, Node test runner, Python `unittest`.

**Spec:** `docs/superpowers/specs/2026-11-09-auth-design.md`

## Global Constraints

- Use SQLite separate from the SCADA database at `logs/auth.sqlite3`; allow `AUTH_DB` to override the default.
- No public account registration; only ADMIN creates USER accounts.
- Passwords use `scrypt` with per-password salt; never store passwords in plaintext.
- Session cookies are `HttpOnly`, `SameSite=Lax`, and `Secure` under HTTPS; authenticate write requests with CSRF/origin checks.
- Sessions expire after 12 hours and are revoked on logout, password change, lock, or soft delete.
- A password reset request must match the email attached to the account; ADMIN approval sends a one-time link that expires after 30 minutes.
- User API tokens are random, stored as hashes, shown once, read-only with `log:read`, and revocable immediately.
- ADMIN approval authorizes a user to claim a token; the user claim endpoint creates the secret, returns it once to that user, and stores only its hash.
- `/api/v1/log` continues accepting the existing `LOG_API_TOKEN` and additionally accepts active user read tokens, preserving its path, parameters, and response contract.
- Existing SCADA synchronization, inference, dashboard, Log, SSE and cloud relay behavior must continue working.
- Keep `/api/health` public with its current response for infrastructure health checks; require session for browser snapshot/events/history/export/log routes.

## Review Focus

- A locked/deleted account with an old cookie cannot use the dashboard; pin this in the server auth integration tests.
- A reset request with an email different from the registered email cannot reach approval or send mail; pin this in auth store/API tests.
- Expired, already-used, or revoked reset tokens cannot set a password; pin this in reset service tests.
- Revoked user API tokens fail immediately while the legacy `LOG_API_TOKEN` still works; pin both cases in API integration tests.
- `/api/events` EventSource must send the session cookie and not leak snapshots to unauthenticated clients; pin this in the route integration tests.

---

### Task 1: Build the separate authentication SQLite store

**Files:**
- Create: `webapp/service/auth_store.py`
- Modify: `webapp/service/worker.py`
- Create: `tests/test_auth_store.py`
- Modify: `web/README.md`

**Interfaces:**
- Consumes: `AUTH_DB` environment variable; default is repository `logs/auth.sqlite3`.
- Produces: worker method `auth` accepting an `action` string and action fields, with JSON-serializable result; all database access stays in `auth_store.py`.
- Tables: `users`, `sessions`, `password_reset_requests`, `password_reset_tokens`, `api_token_requests`, `api_tokens`, `auth_audit`; include created/updated/last-seen timestamps, role, lock/deleted flags, email and token/reset status fields required by the spec.

- [ ] **Step 1: Write Python tests for store initialization and account lifecycle**
  - Assert it creates `AUTH_DB` in a temporary directory without creating/modifying `scada_history.sqlite3`.
  - Assert creating duplicate usernames fails; users can be listed, locked, unlocked, soft-deleted, and never remove the last active ADMIN.
  - Assert sessions and audit records persist across store connections.
- [ ] **Step 2: Run the focused tests and confirm they fail**

Run: `.venv/bin/python -m unittest discover -s tests -p 'test_auth_store.py' -v`

Expected: FAIL because the auth store and worker actions do not exist.
- [ ] **Step 3: Implement `auth_store.dispatch(action: str, payload: dict) -> object`**
  - Create schema idempotently, enable foreign keys, use parameterized SQL and transactions, and ensure the database parent directory exists.
  - Implement account, session, reset request/token, API token request/token, presence and audit operations; store only hashes for session/reset/API secrets.
- [ ] **Step 4: Route `auth` worker messages to `auth_store.dispatch` and initialize the auth DB on worker startup**
- [ ] **Step 5: Run focused Python tests and verify the SCADA database path/schema is unchanged**

Run: `.venv/bin/python -m unittest discover -s tests -p 'test_auth_store.py' -v`

Expected: PASS; temporary `AUTH_DB` exists and SCADA DB is untouched.
- [ ] **Step 6: Document `AUTH_DB` and backup requirements in `web/README.md`**

### Task 2: Add Node authentication services, CLI bootstrap, and protected API routes

**Files:**
- Create: `web/backend/auth.mjs`
- Create: `web/backend/mail.mjs`
- Create: `web/backend/admin.mjs`
- Create: `web/backend/auth.test.mjs`
- Modify: `web/backend/server.mjs`
- Modify: `web/backend/service.test.mjs`
- Modify: `web/package.json` and `web/package-lock.json` (add Nodemailer)

**Interfaces:**
- Consumes: `PythonWorker.request('auth', {action, ...fields})` from Task 1.
- Produces: `createAuthService({worker, env, mailer, now})`; methods for login/logout/session lookup/CSRF, account and reset/token workflows. `server.mjs` calls these methods and does not issue direct SQL.
- HTTP routes: `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`, `POST /api/auth/change-password`, `POST /api/auth/password-reset-requests`, and `POST /api/auth/password-reset/complete`. ADMIN/account and user token management routes are implemented in Task 5.

- [ ] **Step 1: Add failing Node integration tests for login/session/access control**
  - Cover unauthenticated dashboard JSON/SSE denial, successful login cookie, USER denied ADMIN route, session invalidation on logout/lock, CSRF/origin rejection, and rate-limited failed login.
  - Assert external `/api/v1/log` still accepts the old configured bearer token and returns the existing response shape.
- [ ] **Step 2: Run the focused test and confirm it fails**

Run: `cd web && node --test backend/auth.test.mjs`

Expected: FAIL because auth routes/services do not exist.
- [ ] **Step 3: Implement password hashing and opaque session cookies in `auth.mjs`**
  - Use Node `crypto.scrypt` with a unique salt and timing-safe verification.
  - Store only session ID hashes, issue `HttpOnly; SameSite=Lax` cookies, add `Secure` when `APP_BASE_URL` is HTTPS, expire idle sessions, and update last-seen for presence.
- [ ] **Step 4: Implement login/logout/current-session/password-change routes and route guards**
  - Protect `/api/snapshot`, `/api/events`, `/api/history`, `/api/export`, `/api/log`, and `/api/log.csv` with sessions; keep `/api/health` public with its current response; allow unauthenticated `/api/auth/*` login/reset endpoints and static frontend assets.
  - Preserve `/api/v1/log` contract and allow either legacy `LOG_API_TOKEN` or a valid active user token with `log:read`.
  - Ensure SSE verifies cookie before registering client and removes clients on session revocation/close.
- [ ] **Step 5: Add a terminal-only first-admin bootstrap command**
  - `node backend/admin.mjs create-admin` prompts for username, email, and password without echoing the password; refuse if an active ADMIN already exists.
  - Add an explicit password reset subcommand for an administrator; never print existing or generated long-lived passwords.
- [ ] **Step 6: Run the auth and existing service integration tests**
  - Update `service.test.mjs` to create a temporary ADMIN/session and send its cookie when exercising browser APIs; retain the old Bearer-token test for `/api/v1/log`.

Run: `cd web && node --test backend/*.test.mjs`

Expected: PASS; existing API contracts and health behavior remain unchanged apart from browser session requirements.

### Task 3: Implement administrator-approved password reset email

**Files:**
- Modify: `web/backend/mail.mjs`
- Modify: `web/backend/auth.mjs`
- Modify: `web/backend/server.mjs`
- Modify: `web/backend/auth.test.mjs`
- Modify: `web/frontend/src/AuthView.jsx`

**Interfaces:**
- Consumes: account email and reset request/token operations from Task 1; mailer transport from `mail.mjs`.
- Produces: user submits username + registered email; ADMIN lists/approves/rejects pending requests; approval sends reset URL to registered email; completion consumes one-time token and sets new password.

- [ ] **Step 1: Add failing tests for email match, approval, expiry, one-time consumption, and session revocation**
  - Assert email mismatch is rejected without sending mail; approval invokes mailer once with a 30-minute one-time URL; invalid/expired/used tokens fail; password reset revokes all prior sessions.
- [ ] **Step 2: Run reset tests and confirm they fail**

Run: `cd web && node --test backend/auth.test.mjs`

Expected: FAIL because reset request and email workflow are absent.
- [ ] **Step 3: Implement Gmail SMTP transport using `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`**
  - Support test mailer injection; construct reset links from `APP_BASE_URL`; never log SMTP credentials or raw reset tokens.
- [ ] **Step 4: Implement reset request, ADMIN approval/denial, and token completion**
  - Accept reset requests only when submitted email matches the account email; save request for ADMIN review.
  - On approval, create a random token, persist only its hash, set 30-minute expiry, and email link to the stored account email.
  - On use, atomically consume token, set scrypt password hash, mark password change complete and revoke sessions.
- [ ] **Step 5: Run reset tests and confirm expected mailer calls and one-time behavior**

Run: `cd web && node --test backend/auth.test.mjs`

Expected: PASS; invalid flows send no mail and do not alter credentials.

### Task 4: Add authenticated React login and user self-service screens

**Files:**
- Create: `web/frontend/src/AuthView.jsx`
- Create: `web/frontend/src/AccountView.jsx`
- Modify: `web/frontend/src/App.jsx`
- Modify: `web/frontend/src/style.css`

**Interfaces:**
- Consumes: `GET /api/auth/me` and auth endpoints from Task 2/3.
- Produces: unauthenticated login/reset screens; authenticated Dashboard/Log navigation; account password change; password-reset request form; one-time reset completion form.

- [ ] **Step 1: Add frontend API helpers with `credentials: 'same-origin'` and CSRF handling**
- [ ] **Step 2: Add login, request-reset, and reset-link forms with Vietnamese validation/error copy**
- [ ] **Step 3: Gate existing Dashboard/Log rendering on `/api/auth/me` and show ADMIN navigation only for ADMIN role**
- [ ] **Step 4: Add account password change UI; user API-token UI is implemented in Task 5 with token routes**
- [ ] **Step 5: Run the production frontend build and inspect the login/reset/account views at desktop and mobile widths**

Run: `cd web && npm run build`

Expected: build succeeds; existing Dashboard and Log routes remain available after sign-in.

### Task 5: Add ADMIN user, presence, password-reset, and token management screens

**Files:**
- Create: `web/frontend/src/AdminView.jsx`
- Modify: `web/frontend/src/AccountView.jsx`
- Modify: `web/frontend/src/App.jsx`
- Modify: `web/frontend/src/style.css`
- Modify: `web/backend/auth.mjs`
- Modify: `web/backend/server.mjs`
- Modify: `web/backend/auth.test.mjs`

**Interfaces:**
- Consumes: ADMIN-only APIs from Task 2/3 and role/session context from Task 4.
- Produces: `/admin/users` list/detail screens with online/offline and last activity, create account with registered email, lock/unlock, soft delete, reset request approval/rejection, API token request approval/rejection/revocation and audit details.

- [ ] **Step 1: Add failing route tests for create, list, lock/unlock, soft-delete, presence, reset approval, and token lifecycle**
  - Assert USER receives 403 on every admin endpoint; last active ADMIN cannot be deleted/locked; deleted users retain audit records but lose sessions/tokens.
- [ ] **Step 2: Run the focused tests and confirm they fail**

Run: `cd web && node --test backend/auth.test.mjs`

Expected: FAIL because ADMIN APIs are incomplete.
- [ ] **Step 3: Implement ADMIN account/reset/token endpoints and user token request/list/revoke endpoints; enforce 2-minute online presence rule**
- [ ] **Step 4: Implement account list/detail, create, lock/unlock and soft-delete UI**
- [ ] **Step 5: Implement ADMIN queues for reset and token requests, displaying token metadata but never stored token secrets**
- [ ] **Step 6: Run auth tests and build; confirm role enforcement and ADMIN screens**

Run: `cd web && node --test backend/*.test.mjs && npm run build`

Expected: PASS; ADMIN-only actions are unavailable to USER and UI build succeeds.

### Task 6: Deployment configuration and operator documentation

**Files:**
- Modify: `web/README.md`
- Modify: `web/deploy/wind-dashboard.service`
- Create: `web/.env.example`

- [ ] **Step 1: Document initial ADMIN bootstrap, user creation, first-login password change, reset approval, and API token workflow**
- [ ] **Step 2: Document `AUTH_DB`, `APP_BASE_URL`, Gmail SMTP app-password variables, HTTPS cookie behavior, and durable-volume backups**
- [ ] **Step 3: Add safe environment variable names to `.env.example` without real credentials**
- [ ] **Step 4: Document EC2 deployment steps including dependency installation, `npm run build`, bootstrap command, SMTP secrets and service restart**

## Self-Review

- Spec coverage: separate DB and path configuration (Task 1); ADMIN bootstrap and login/session/CSRF/rate limits (Task 2); email reset and token expiry (Task 3); USER UI and API-token request (Task 4); role administration, presence, lock/soft-delete, reset and token moderation (Task 5); operations and Gmail setup (Task 6); old API compatibility (Task 2).
- Review Focus cases are assigned to Tasks 2, 3, and 5 tests.
- Database boundary: only `auth_store.py` owns auth persistence; existing SCADA tables and worker store remain unmodified.
- External API compatibility: old bearer credential remains accepted; personal tokens add an authorization path without changing response JSON.

