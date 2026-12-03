# Wind Farm Forecast · EC2 dashboard receiver

This is the cloud copy of the current React + Node.js web application. It serves the
same dashboard, receives SCADA measurements and LSTM forecast snapshots from the local
web server, and stores the received history in SQLite on the EC2 disk. **No model,
Python runtime, or training code is deployed to EC2.** The local computer remains
responsible for SCADA collection and model inference.

The local Node backend sends one complete 16-turbine snapshot to `POST /api/push`
whenever a new forecast snapshot is ready. The EC2 Node backend authenticates that
request, upserts the SCADA and forecast rows into `logs/cloud_history.sqlite3`, and
streams the latest state to connected browsers. Historical data begins when the relay
is enabled. To copy existing local history too, run the included one-time relay script
from the repository after both servers are available; it backfills up to the local
45-day retention window.

## EC2 requirements

- Ubuntu 22.04 (64-bit)
- Node.js 22.12 or newer
- 2 vCPU and 2 GB RAM is sufficient for the dashboard receiver and SQLite
- Outbound internet access for Node.js setup and inbound TCP `8502` in the EC2
  security group

SQLite uses Node's built-in `node:sqlite`; no Python, PyTorch, model weights, or npm
packages are needed on EC2. The dashboard bundle is already built.

## Upload and start on EC2

From the repository directory on your computer:

```bash
tar -czf ec2-deploy.tar.gz ec2-deploy
scp ec2-deploy.tar.gz ubuntu@EC2_PUBLIC_IP:~
```

On EC2, install Node.js 22.12 or newer, then:

```bash
tar -xzf ec2-deploy.tar.gz
cd ec2-deploy
chmod +x setup.sh start.sh
export CLOUD_PUSH_TOKEN="PASTE_THE_SHARED_RANDOM_SECRET_HERE"
./setup.sh
./start.sh
```

Generate a secret of at least 32 characters, for example with `openssl rand -hex 32`.
Use the same secret on EC2 and the local web server. Keep it private. Allow inbound TCP
`8502` in the EC2 security group and open `http://EC2_PUBLIC_IP:8502` to view the
dashboard.

For access beyond a short private trial, put HTTPS in front of the EC2 app with a
domain and reverse proxy. The local sender transmits the shared token in its HTTP
Authorization header, so configure `CLOUD_PUSH_URL` as an HTTPS URL before sending
over the public internet.

## Connect the local web server

Set these variables in the environment that starts the existing local `web` server:

```bash
export CLOUD_PUSH_URL="https://YOUR_DOMAIN/api/push"
export CLOUD_PUSH_TOKEN="THE_SAME_RANDOM_SECRET"
cd web
npm run start
```

When the local backend produces a new 10-minute snapshot, it sends the turbine power,
weather readings, production forecast, and experimental forecast to EC2. If the cloud
is temporarily unreachable, the local process retries at the next refresh. Browsers
connect only to the cloud dashboard; they do not need access to the local computer.

To backfill the local database once, keep the local web server running and run this
from the repository root:

```bash
node web/scripts/push_history_to_cloud.mjs
```

The backfill sends complete 10-minute turbine readings and saved forecasts in batches.
Later live pushes update those records and continue the cloud history.

The 1-hour and 1-week tabs remain placeholders, matching the current dashboard. The
cloud database retains 45 days of SCADA and forecast history.

## Keep the service running

For a short trial:

```bash
mkdir -p logs
nohup ./start.sh > logs/app.log 2>&1 < /dev/null &
```

For long-running use, run `start.sh` under `systemd`. Keep `logs/` on the persistent
EBS volume. Back up `logs/cloud_history.sqlite3` if the collected history matters.
