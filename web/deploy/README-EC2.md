# EC2 deployment · Wind Farm Forecast Dashboard

This archive runs the React dashboard, Node.js API, SQLite history/auth stores, SCADA collector, and CPU inference for the production LSTM 10m and TFT 1h/1d/1w models. It does **not** train models. The included training tables are only used to rebuild the TFT encoders needed for inference.

## Included files

- React UI source and built production assets; Node API, authentication, email, and Python worker bridge.
- Production checkpoints only: LSTM 10m, TFT 1h, TFT 1d, TFT 1w, their scalers/run metadata, and the LSTM model definition.
- The two canonical compressed training tables required by TFT startup: `wind_turbine_10min.csv.gz` (about 32 MB) and `wind_turbine_daily.csv.gz` (about 0.5 MB).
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

Node.js must be at least `22.12`. Python must be at least `3.10`. The tested dependency set is pinned in `web/deploy/requirements-ec2.txt`. The setup installs the CPU-only PyTorch `2.13.0` wheel, so it does not need a GPU or CUDA driver.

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

The script creates a restricted `winddash` Linux user and Python virtual environment, installs CPU PyTorch plus the pinned inference libraries, normalizes TorchMetrics device metadata in the TFT checkpoints for CPU-only loading, installs only the Node runtime dependencies (`npm ci --omit=dev`), loads each production model on CPU and runs a shape-check inference, installs the systemd service, and starts it. The normalization changes only the saved metric device metadata; model weights remain unchanged. The React production bundle is built while creating the archive; Vite and other build-only dependencies are not installed on EC2.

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

The 1d and 1w forecasts require seven complete consecutive SCADA days before they can run. The 1w forecast also calls Open-Meteo for seven days of weather; set `OPEN_METEO_API_KEY` only when using a licensed customer endpoint. With no key, the configured public Open-Meteo endpoint is used.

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

The archive pins Node dependencies in `web/package-lock.json` and inference dependencies in `web/deploy/requirements-ec2.txt`. PyTorch is installed separately from the official CPU wheel index as `torch==2.13.0`. There are no Streamlit, XGBoost, plotting, notebook, or training dependencies in the EC2 environment.
