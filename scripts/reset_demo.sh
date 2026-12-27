#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB_PATH="${1:-$REPO_ROOT/golden_hour.db}"

for suffix in "" "-wal" "-shm" "-journal"; do
  target="${DB_PATH}${suffix}"
  if [[ -f "$target" ]]; then
    rm -f "$target"
    echo "Removed $target"
  fi
done

echo "Demo SQLite state cleared. Seed files in data/ were untouched."
