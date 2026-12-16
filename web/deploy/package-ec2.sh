#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUTPUT="${1:-${ROOT}/ec2-full-deploy.tar.gz}"
STAGE="$(mktemp -d)"
APP="${STAGE}/wind-dashboard"
trap 'rm -rf "${STAGE}"' EXIT

mkdir -p "${APP}/web/backend" "${APP}/web/frontend" "${APP}/web/deploy" \
  "${APP}/webapp/providers" "${APP}/webapp/service" "${APP}/models/xgboost" \
  "${APP}/models/xgboost_short_horizon" "${APP}/models/xgboost_daily_nwp" \
  "${APP}/preprocessing" "${APP}/docs" "${APP}/logs"

# Build the exact UI to be served by Node, then stage source and built assets.
cd "${ROOT}/web"
npm ci
npm run build

cp -a "${ROOT}/web/backend/admin.mjs" "${ROOT}/web/backend/auth.mjs" \
  "${ROOT}/web/backend/mail.mjs" "${ROOT}/web/backend/python.mjs" \
  "${ROOT}/web/backend/server.mjs" "${ROOT}/web/backend/reports.mjs" "${APP}/web/backend/"
cp -a "${ROOT}/web/frontend/src" "${APP}/web/frontend/"
cp -a "${ROOT}/web/frontend/index.html" "${APP}/web/frontend/"
cp -a "${ROOT}/web/frontend/dist" "${APP}/web/frontend/"
cp -a "${ROOT}/web/package.json" "${ROOT}/web/package-lock.json" "${ROOT}/web/vite.config.js" "${APP}/web/"
cp -a "${ROOT}/web/deploy/requirements-ec2.txt" "${ROOT}/web/deploy/wind-dashboard.env.example" \
  "${ROOT}/web/deploy/wind-dashboard-ec2.service" "${ROOT}/web/deploy/setup-ec2.sh" \
  "${ROOT}/web/deploy/check-models.py" "${APP}/web/deploy/"
cp -a "${ROOT}/web/deploy/README-EC2.md" "${APP}/README.md"
cp -a "${ROOT}/DEPLOY.md" "${APP}/DEPLOY.md"

cp -a "${ROOT}/webapp/__init__.py" "${APP}/webapp/"
cp -a "${ROOT}/webapp/providers/__init__.py" "${ROOT}/webapp/providers/scada.py" \
  "${ROOT}/webapp/providers/weather.py" "${APP}/webapp/providers/"
cp -a "${ROOT}/webapp/service/__init__.py" "${ROOT}/webapp/service/store.py" \
  "${ROOT}/webapp/service/auth_store.py" "${ROOT}/webapp/service/xgb_live.py" \
  "${ROOT}/webapp/service/worker.py" "${ROOT}/webapp/service/report.py"   "${ROOT}/webapp/service/nsmo_trial.py" "${APP}/webapp/service/"
cp -a "${ROOT}/models/__init__.py" "${APP}/models/"
# Trial NSMO bulletins (experimental, until TRIAL_END): fitted curves + offline test results.
mkdir -p "${APP}/models/nsmo_trial"
for FILE in curves.json backtest.json; do
  test -s "${ROOT}/models/nsmo_trial/${FILE}" || { echo "Missing models/nsmo_trial/${FILE}" >&2; exit 1; }
  cp -a "${ROOT}/models/nsmo_trial/${FILE}" "${APP}/models/nsmo_trial/"
done

# Production models (all XGBoost; no PyTorch on the server):
#   xgboost_short_horizon -> 10m (+10 min step) and 1h (six steps)
#   xgboost_daily_nwp     -> 1d and 1w
# Each ships its weights, feature order, calibrated ~80% band, the final-refit
# metadata and the selection run's holdout metrics.
cp -a "${ROOT}/models/xgboost/model.py" "${ROOT}/models/xgboost/quantile_band.py" \
  "${ROOT}/models/xgboost/adaptive.py" "${APP}/models/xgboost/"
for MODEL in xgboost_short_horizon xgboost_daily_nwp; do
  for FILE in model.json feature_names.json metrics.json selection_metrics.json band_model.json band.json; do
    test -s "${ROOT}/models/${MODEL}/${FILE}" || { echo "Missing models/${MODEL}/${FILE}" >&2; exit 1; }
    cp -a "${ROOT}/models/${MODEL}/${FILE}" "${APP}/models/${MODEL}/"
  done
done
cp -a "${ROOT}/evaluation/reports/production_holdout.md" "${APP}/docs/"

# Feature builders shared with training; weather is fetched live, no training tables needed.
cp -a "${ROOT}/preprocessing/__init__.py" "${ROOT}/preprocessing/forecasting_data.py" \
  "${ROOT}/preprocessing/prepare_daily_dataset.py" "${ROOT}/preprocessing/fetch_nwp_history.py" \
  "${ROOT}/preprocessing/daily_nwp_data.py" "${ROOT}/preprocessing/short_horizon_data.py" \
  "${APP}/preprocessing/"
touch "${APP}/logs/.gitkeep"

mkdir -p "$(dirname "${OUTPUT}")"
tar -C "${STAGE}" -czf "${OUTPUT}" wind-dashboard
echo "Created ${OUTPUT}"
du -h "${OUTPUT}"
