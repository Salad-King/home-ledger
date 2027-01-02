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

MAX_BACKUPS="${MAX_BACKUPS:-3}"
DB_PATH="data/hearthledger.db"
BACKUP_DIR="data/backups"

if [[ -f "$DB_PATH" ]]; then
  echo "==> Backing up database (keeping newest ${MAX_BACKUPS} snapshots)..."
  python3 - "$DB_PATH" "$BACKUP_DIR" "$MAX_BACKUPS" <<'PY'
import os
import pathlib
import sqlite3
import sys
from datetime import datetime

db_path = pathlib.Path(sys.argv[1])
backup_dir = pathlib.Path(sys.argv[2])
max_backups = max(1, int(sys.argv[3]))

backup_dir.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
final_path = backup_dir / f"hearthledger-{stamp}.db"
tmp_path = backup_dir / f".hearthledger-{stamp}.db.tmp"

src = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
dst = sqlite3.connect(str(tmp_path))
try:
    src.backup(dst)
    dst.commit()
finally:
    dst.close()
    src.close()

os.replace(tmp_path, final_path)
print(f"    Created snapshot: {final_path} ({final_path.stat().st_size} bytes)")

snapshots = sorted(
    backup_dir.glob("hearthledger-*.db"),
    key=lambda p: (p.stat().st_mtime, p.name),
)
while len(snapshots) > max_backups:
    oldest = snapshots.pop(0)
    oldest.unlink()
    print(f"    Removed old snapshot: {oldest}")
print(f"    Active snapshots ({len(snapshots)}/{max_backups}): {', '.join(p.name for p in snapshots)}")
PY
else
  echo "==> No database found at ${DB_PATH}; skipping backup."
fi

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
