#!/usr/bin/env bash
# Start the Android MCP server (HTTP by default; pass --transport stdio for local use).
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f .env ] || { echo "ERROR: .env not found. Run ./scripts/setup.sh first."; exit 1; }
[ -x .venv/bin/python ] || { echo "ERROR: .venv missing. Run ./scripts/setup.sh first."; exit 1; }

set -a
# shellcheck disable=SC1091
source .env
set +a

exec .venv/bin/python server.py "$@"
