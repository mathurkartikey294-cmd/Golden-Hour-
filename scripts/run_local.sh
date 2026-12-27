#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

RESET_DEMO=false
SKIP_FRONTEND=false
for arg in "$@"; do
  case "$arg" in
    --reset-demo) RESET_DEMO=true ;;
    --skip-frontend) SKIP_FRONTEND=true ;;
    *) echo "Unknown flag: $arg" >&2; exit 2 ;;
  esac
done

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example (fill keys locally; never commit .env)."
fi

if [[ ! -d .venv ]]; then
  python3 -m venv .venv
fi

if ! .venv/bin/python -c "import uvicorn" >/dev/null 2>&1; then
  .venv/bin/python -m pip install -r backend/requirements.txt
fi

if [[ "$RESET_DEMO" == "true" ]]; then
  bash "$REPO_ROOT/scripts/reset_demo.sh"
fi

echo "Starting Golden Hour backend on http://localhost:8000 (SIMULATED)..."
.venv/bin/python -m uvicorn backend.app.main:app --reload --port 8000 &
BACK_PID=$!

cleanup() {
  kill "$BACK_PID" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

if [[ "$SKIP_FRONTEND" == "false" ]]; then
  cd "$REPO_ROOT/frontend"
  if [[ ! -d node_modules ]]; then
    npm install --no-audit --no-fund
  fi
  echo "Starting Golden Hour frontend on http://localhost:3000 (SIMULATED)..."
  npm run dev
else
  wait "$BACK_PID"
fi
