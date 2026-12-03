#!/usr/bin/env bash
set -euo pipefail

if ! command -v node >/dev/null 2>&1; then
  echo "Node.js 22.12 or newer is required." >&2
  exit 1
fi
if ! node -e 'const [major, minor] = process.versions.node.split(".").map(Number); process.exit(major > 22 || (major === 22 && minor >= 12) ? 0 : 1)'; then
  echo "Node.js 22.12 or newer is required." >&2
  exit 1
fi
node -e 'require("node:sqlite")' >/dev/null
echo "Node.js runtime is ready. Set CLOUD_PUSH_TOKEN, then run ./start.sh."
