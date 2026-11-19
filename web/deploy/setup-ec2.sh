#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run with sudo: sudo bash web/deploy/setup-ec2.sh" >&2
  exit 1
fi

APP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SERVICE_NAME="wind-dashboard"
SERVICE_USER="winddash"
STATE_DIR="/var/lib/wind-dashboard"
ENV_FILE="/etc/wind-dashboard.env"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

if ! command -v node >/dev/null 2>&1; then
  echo "Node.js 22.12+ is required. Install it using web/deploy/README-EC2.md first." >&2
  exit 1
fi
node -e 'const [major,minor]=process.versions.node.split(".").map(Number); if(major<22 || (major===22 && minor<12)) process.exit(1)' || {
  echo "Node.js 22.12+ is required; found $(node --version)." >&2
  exit 1
}
command -v python3 >/dev/null 2>&1 || { echo "python3 is required." >&2; exit 1; }

if ! id "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --home-dir "${STATE_DIR}" --create-home --shell /usr/sbin/nologin "${SERVICE_USER}"
fi
install -d -o "${SERVICE_USER}" -g "${SERVICE_USER}" -m 0750 "${STATE_DIR}"
install -d -m 0750 /etc/wind-dashboard

if [[ ! -f "${APP_ROOT}/.venv/bin/python" ]]; then
  python3 -m venv "${APP_ROOT}/.venv"
fi
"${APP_ROOT}/.venv/bin/python" -m pip install --upgrade pip
"${APP_ROOT}/.venv/bin/python" -m pip install torch==2.13.0 --index-url https://download.pytorch.org/whl/cpu
"${APP_ROOT}/.venv/bin/python" -m pip install -r "${APP_ROOT}/web/deploy/requirements-ec2.txt"

# Training checkpoints may pickle TorchMetrics objects with their original
# CUDA device. map_location moves tensors, but not the Metric._device field.
# Normalize those runtime-only metric devices before loading on CPU.
"${APP_ROOT}/.venv/bin/python" "${APP_ROOT}/web/deploy/prepare-cpu-checkpoints.py"

cd "${APP_ROOT}/web"
npm ci --omit=dev
test -s "${APP_ROOT}/web/frontend/dist/index.html" || {
  echo "The React production build is missing from the package." >&2
  exit 1
}

PYTHON_BIN="${APP_ROOT}/.venv/bin/python" "${APP_ROOT}/.venv/bin/python" "${APP_ROOT}/web/deploy/check-models.py"

if [[ ! -f "${ENV_FILE}" ]]; then
  install -m 0640 "${APP_ROOT}/web/deploy/wind-dashboard.env.example" "${ENV_FILE}"
fi
if ! grep -q '^APP_BASE_URL=http' "${ENV_FILE}"; then
  echo "Set APP_BASE_URL in ${ENV_FILE} to the public web URL." >&2
fi

install -m 0644 "${APP_ROOT}/web/deploy/wind-dashboard-ec2.service" "${SERVICE_FILE}"
chown -R root:"${SERVICE_USER}" "${APP_ROOT}"
chmod -R g+rX "${APP_ROOT}"
systemctl daemon-reload
systemctl enable --now "${SERVICE_NAME}"
systemctl --no-pager --full status "${SERVICE_NAME}" || true

cat <<EOF

Deployment prepared at ${APP_ROOT}.
Edit ${ENV_FILE} for the EC2 public URL and optional SMTP settings, then run:
  sudo systemctl restart ${SERVICE_NAME}
Create the first ADMIN using the command in web/deploy/README-EC2.md.
EOF
