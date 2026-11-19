#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUTPUT="${1:-${ROOT}/ec2-full-deploy.tar.gz}"
STAGE="$(mktemp -d)"
APP="${STAGE}/wind-dashboard"
trap 'rm -rf "${STAGE}"' EXIT

mkdir -p "${APP}/web/backend" "${APP}/web/frontend" "${APP}/web/deploy" \
  "${APP}/webapp/providers" "${APP}/webapp/service" "${APP}/models/lstm_10m" \
  "${APP}/models/lstm" "${APP}/models/tft_1h" "${APP}/models/tft_1d" \
  "${APP}/models/tft_1w_future_weather" "${APP}/preprocessing" \
  "${APP}/dataset/final" "${APP}/logs"

# Build the exact UI to be served by Node, then stage source and built assets.
cd "${ROOT}/web"
npm ci
npm run build

cp -a "${ROOT}/web/backend/admin.mjs" "${ROOT}/web/backend/auth.mjs" \
  "${ROOT}/web/backend/mail.mjs" "${ROOT}/web/backend/python.mjs" \
  "${ROOT}/web/backend/server.mjs" "${APP}/web/backend/"
cp -a "${ROOT}/web/frontend/src" "${APP}/web/frontend/"
cp -a "${ROOT}/web/frontend/index.html" "${APP}/web/frontend/"
cp -a "${ROOT}/web/frontend/dist" "${APP}/web/frontend/"
cp -a "${ROOT}/web/package.json" "${ROOT}/web/package-lock.json" "${ROOT}/web/vite.config.js" "${APP}/web/"
cp -a "${ROOT}/web/deploy/requirements-ec2.txt" "${ROOT}/web/deploy/wind-dashboard.env.example" \
  "${ROOT}/web/deploy/wind-dashboard-ec2.service" "${ROOT}/web/deploy/setup-ec2.sh" \
  "${ROOT}/web/deploy/check-models.py" "${APP}/web/deploy/"
cp -a "${ROOT}/web/deploy/prepare-cpu-checkpoints.py" "${APP}/web/deploy/"
cp -a "${ROOT}/web/deploy/README-EC2.md" "${APP}/README.md"

cp -a "${ROOT}/webapp/__init__.py" "${APP}/webapp/"
cp -a "${ROOT}/webapp/live_forecast.py" "${APP}/webapp/"
cp -a "${ROOT}/webapp/providers/__init__.py" "${ROOT}/webapp/providers/scada.py" \
  "${ROOT}/webapp/providers/weather.py" "${APP}/webapp/providers/"
cp -a "${ROOT}/webapp/service/__init__.py" "${ROOT}/webapp/service/store.py" \
  "${ROOT}/webapp/service/auth_store.py" "${ROOT}/webapp/service/tft_live.py" \
  "${ROOT}/webapp/service/worker.py" "${APP}/webapp/service/"
cp -a "${ROOT}/models/__init__.py" "${APP}/models/"
cp -a "${ROOT}/models/lstm/model.py" "${APP}/models/lstm/"

# Only deployed checkpoints and their metadata are needed at inference time.
cp -a "${ROOT}/models/lstm_10m/best_model.pt" "${ROOT}/models/lstm_10m/feature_scaler.joblib" \
  "${ROOT}/models/lstm_10m/target_scaler.joblib" "${APP}/models/lstm_10m/"
for HORIZON in tft_1h tft_1d tft_1w_future_weather; do
  cp -a "${ROOT}/models/${HORIZON}/run.json" "${APP}/models/${HORIZON}/"
  CHECKPOINT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["best_checkpoint"].split("/")[-1])' "${ROOT}/models/${HORIZON}/run.json")"
  cp -a "${ROOT}/models/${HORIZON}/${CHECKPOINT}" "${APP}/models/${HORIZON}/"
  python3 - "${APP}/models/${HORIZON}/run.json" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
run = json.loads(path.read_text(encoding="utf-8"))
run["best_checkpoint"] = Path(run["best_checkpoint"]).name
run.pop("data_path", None)
path.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
PY
done

cp -a "${ROOT}/preprocessing/__init__.py" "${ROOT}/preprocessing/forecasting_data.py" \
  "${ROOT}/preprocessing/tft_data.py" "${ROOT}/preprocessing/prepare_daily_dataset.py" \
  "${APP}/preprocessing/"
# TFT rebuilds its fitted encoders from these two canonical training tables at startup.
cp -a "${ROOT}/dataset/final/wind_turbine_10min.csv.gz" \
  "${ROOT}/dataset/final/wind_turbine_daily.csv.gz" "${APP}/dataset/final/"
touch "${APP}/logs/.gitkeep"

mkdir -p "$(dirname "${OUTPUT}")"
tar -C "${STAGE}" -czf "${OUTPUT}" wind-dashboard
echo "Created ${OUTPUT}"
du -h "${OUTPUT}"
