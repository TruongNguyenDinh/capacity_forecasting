#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-8502}"
export CLOUD_DB="${CLOUD_DB:-logs/cloud_history.sqlite3}"

cd "$ROOT/web"
exec node backend/server.mjs
