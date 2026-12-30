#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
echo "==> Building home-ledger container image..."
docker compose build "$@"
echo "==> Build complete."
