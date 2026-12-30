#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

PULL=0
SKIP_TESTS=0
SKIP_PASS=0
COMPOSE_ARGS=()

for arg in "$@"; do
  case "$arg" in
    --pull) PULL=1 ;;
    --skip-tests) SKIP_TESTS=1 ;;
    --skip-pass) SKIP_PASS=1 ;;
    *) COMPOSE_ARGS+=("$arg") ;;
  esac
done

if [[ "$PULL" -eq 1 ]]; then
  echo "==> Pulling latest code..."
  git pull --ff-only
fi

if [[ "$SKIP_TESTS" -eq 0 ]]; then
  echo "==> Running tests..."
  python3 -m unittest discover -s tests -q
fi

if [[ "$SKIP_PASS" -eq 0 && -f secrets.env ]]; then
  echo "==> Loading secrets from secrets.env via pass..."
  while IFS='=' read -r var path || [[ -n "$var" ]]; do
    [[ -z "$var" || "$var" == \#* || -z "$path" ]] && continue
    export "$var"="$(pass show "$path")"
  done < secrets.env
fi

echo "==> Building updated image..."
docker compose build

echo "==> Redeploying container..."
docker compose up -d --force-recreate --remove-orphans "${COMPOSE_ARGS[@]}"

echo "==> Waiting for health check..."
HOST_PORT="${HOST_PORT:-3005}"
for i in $(seq 1 15); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${HOST_PORT}/api/health', timeout=2)" >/dev/null 2>&1; then
    echo "==> Healthy at http://127.0.0.1:${HOST_PORT}"
    docker compose ps
    exit 0
  fi
  sleep 1
done

echo "WARNING: Health check did not respond yet. Check logs with: just logs" >&2
docker compose ps
exit 1
