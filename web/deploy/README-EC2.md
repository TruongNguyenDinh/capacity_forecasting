# EC2 deployment · Wind Farm Forecast Dashboard

This archive runs the React dashboard, Node.js API, SQLite history/auth stores, SCADA collector, and CPU inference for the production XGBoost models (10m, 1h, 1d, 1w). It does **not** train models. The XGBoost models fetch archived-run weather forecasts (GFS, ECMWF IFS, ICON) from the Open-Meteo Previous Runs API at runtime, so EC2 needs outbound HTTPS to `previous-runs-api.open-meteo.com`.

## Included files

- React UI source and built production assets; Node API, authentication, email, and Python worker bridge.
- Production models only: XGBoost 10m/1h (`models/xgboost_short_horizon`) and XGBoost 1d/1w (`models/xgboost_daily_nwp`), each with its feature list, calibrated ~80% band, final-refit metadata and the holdout metrics of its selection run (`selection_metrics.json`). `docs/production_holdout.md` summarises the evaluation.
- The feature-building modules shared with training. No training tables are needed at runtime.
- The minimal Python dependency list, setup script, systemd service, and this guide.

The archive excludes source research files, notebooks, validation predictions, unused model experiments, the old Streamlit app, local virtual environments, `node_modules`, credentials, and local SQLite databases. EC2 imports SCADA history from the configured logger once at startup and then polls the Google Sheet; its SQLite files are created under `/var/lib/wind-dashboard`.

## EC2 recommendation and network

The selected `m7i-flex.large` (2 vCPU, 8 GiB RAM, x86_64) is suitable for CPU inference and the dashboard workload. Model training is intentionally not part of deployment. Allocate at least 10 GB free disk for the archive, Python/Node packages, two databases, and operating logs; more disk is useful for model history.

In the EC2 security group, allow inbound TCP `8502` from the users who need the dashboard. Allow SSH TCP `22` only from your management IP. The service listens on `0.0.0.0`; outbound HTTPS access is needed for Google Sheets, Open-Meteo, package installation, and optional Gmail SMTP. No inbound access is needed for SCADA or the model worker.

The dashboard and its same-origin read endpoints are public by design. `/api/v1/log` and `/api/v1/data` remain protected by an approved Bearer token. Restrict port 8502 at the security group or put the service behind HTTPS/reverse proxy if the dashboard should not be open to everyone.

## 1. Install system packages

These commands target Ubuntu 22.04 or 24.04, 64-bit x86 EC2:

```bash
sudo apt update
sudo apt install -y ca-certificates curl git python3 python3-venv python3-pip build-essential

curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs
node --version
python3 --version
```

Node.js must be at least `22.12`. Python must be at least `3.10`. The tested dependency set is pinned in `web/deploy/requirements-ec2.txt`. Inference needs only numpy, pandas and the CPU build of XGBoost (`xgboost-cpu`); no GPU, CUDA or PyTorch.

## 2. Upload and extract the archive

From the computer holding the archive:

```bash
scp ec2-full-deploy.tar.gz ubuntu@EC2_PUBLIC_IP:/tmp/
```

On EC2, for the first install:

```bash
sudo tar -xzf /tmp/ec2-full-deploy.tar.gz -C /opt
cd /opt/wind-dashboard
```

For an upgrade, stop the service, preserve `/var/lib/wind-dashboard`, move the old `/opt/wind-dashboard` directory aside, and extract the new archive. Do not delete `/var/lib/wind-dashboard`; it contains the live SQLite databases.

## 3. Install Node/Python packages and start the service

```bash
sudo bash web/deploy/setup-ec2.sh
```

The script creates a restricted `winddash` Linux user and Python virtual environment, installs the pinned inference libraries (numpy, pandas, scikit-learn, xgboost-cpu), installs only the Node runtime dependencies (`npm ci --omit=dev`), loads each production model on CPU and runs a shape-check inference (including one live weather fetch), installs the systemd service, and starts it. The React production bundle is built while creating the archive; Vite and other build-only dependencies are not installed on EC2.

Setup creates `/etc/wind-dashboard.env` from the example if it does not exist. Edit it and set the real public URL before enabling password-reset emails:

```bash
sudo nano /etc/wind-dashboard.env
```

At minimum set `APP_BASE_URL=http://EC2_PUBLIC_IP:8502`. When using a domain and HTTPS, set it to `https://your-domain`. SMTP variables are optional for serving the dashboard; configure a Gmail App Password in `SMTP_USER`, `SMTP_PASS`, and `SMTP_FROM` if password-reset email is needed. Keep this file private; do not put secrets in the archive.

Restart after editing the environment:

```bash
sudo systemctl restart wind-dashboard
sudo systemctl status wind-dashboard --no-pager
sudo journalctl -u wind-dashboard -f
```

## 4. Create the first ADMIN

The archive intentionally contains no local user database. Create a fresh ADMIN on EC2 after setup:

```bash
sudo -u winddash env \
  PYTHON_BIN=/opt/wind-dashboard/.venv/bin/python \
  FORECAST_DB=/var/lib/wind-dashboard/scada_history.sqlite3 \
  AUTH_DB=/var/lib/wind-dashboard/auth.sqlite3 \
  /usr/bin/node /opt/wind-dashboard/web/backend/admin.mjs create-admin
```

Open `http://EC2_PUBLIC_IP:8502`. Dashboard and Log do not require a login. Sign in to administer accounts or request/claim an API token. ADMIN approval is required before a user token can read `/api/v1/log` or `/api/v1/data`.

## 5. Check the deployment

Run on EC2:

```bash
curl -fsS http://127.0.0.1:8502/api/health
curl -I http://127.0.0.1:8502/
sudo journalctl -u wind-dashboard -n 100 --no-pager
```

The health endpoint reports whether a snapshot is ready and whether the Python worker is running. At the first start, the service attempts a one-time history import from `SCADA_LOGGER_URL`; ongoing realtime collection comes from the Google Sheet every 30 seconds. It needs outbound internet access. A network timeout during the one-time import does not prevent the worker from retrying SCADA polling; already saved EC2 history remains available.

The 1d and 1w forecasts need a complete SCADA day for all 16 turbines as the origin and at least seven complete farm days in the last 40 days. They call the Open-Meteo Previous Runs API (free, non-commercial terms) about three times per hour, one request per weather model; the 1h model also uses it but still forecasts if weather is unavailable.

## Operational commands

```bash
sudo systemctl restart wind-dashboard
sudo systemctl stop wind-dashboard
sudo systemctl start wind-dashboard
sudo systemctl status wind-dashboard --no-pager
sudo journalctl -u wind-dashboard -f
```

Back up `/var/lib/wind-dashboard/scada_history.sqlite3` and `/var/lib/wind-dashboard/auth.sqlite3` independently. They are kept outside the release directory so replacing the application does not erase logs or users.

To stop the EC2 instance after the end of 5 December 2026 in Vietnam, schedule the EC2 **instance stop** for `2026-12-05 17:00 UTC` (midnight at the start of 6 December in Vietnam) through EventBridge Scheduler, using an IAM role that can call `ec2:StopInstances` for this instance. Stopping only the systemd service leaves the EC2 instance running and billable.

## Package versions

The archive pins Node dependencies in `web/package-lock.json` and inference dependencies in `web/deploy/requirements-ec2.txt`. There are no PyTorch, Streamlit, plotting, notebook, or training dependencies in the EC2 environment.
