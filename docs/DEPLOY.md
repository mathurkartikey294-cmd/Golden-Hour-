# Deployment, One-Command Local Run & Demo Reset (`T23`)

> **SIMULATED DATA** — Keep `DATA_MODE=SIMULATED` and `NEXT_PUBLIC_DATA_LABEL=SIMULATED` until live hospital/ambulance feeds exist. Never commit `.env` or real secrets.

## 1. Fresh-Machine Local Run (One Command)

**Windows PowerShell:**
```powershell
.\scripts\run_local.ps1 -ResetDemo
```

**Linux / macOS:**
```bash
bash scripts/run_local.sh --reset-demo
```

Both scripts automatically create `.env` (from `.env.example`), create `.venv` if missing, install backend/frontend dependencies if missing, optionally clear old SQLite demo state, and start:
- Backend API: `http://localhost:8000` (`GET /health`)
- Frontend UI: `http://localhost:3000` (`/caller`, `/crew`, `/hospital`, `/command`)

## 2. Demo Reset

- **Offline / stopped server:**
  - Windows: `.\scripts\reset_demo.ps1`
  - Linux/macOS: `bash scripts/reset_demo.sh`
- **Live running server (`APP_ENV != production`):**
  ```bash
  curl -X POST http://localhost:8000/demo/reset
  ```
  *(Requires a `DISPATCHER` bearer token when `AUTH_ENABLED=true`. Blocked with `403` when `APP_ENV=production`. Seed JSON files in `data/` are never modified.)*

## 3. Containerized Backend Deploy (Docker)

```bash
docker compose up --build -d
curl http://localhost:8000/health
```

- Runs as non-root user `appuser` inside `python:3.11-slim`.
- Persists SQLite state in the `golden_hour_state` volume.
- Defaults `AUTH_ENABLED=false` for local demos; set `APP_ENV=production`, `AUTH_ENABLED=true`, `AUTH_SECRET_KEY`, and `AUTH_USERS_JSON` before any public deployment.

Generate an `scrypt$` password hash for `AUTH_USERS_JSON`:
```bash
python -c "from backend.app.api.auth import hash_password; print(hash_password('replace-with-strong-password'))"
```

## 4. Offline Demo Backup
- All 4 frontend views (`/caller`, `/crew`, `/hospital`, `/command`) fall back cleanly to built-in simulated mock fixtures when the backend or internet is unavailable.
- `POST /intake/text` falls back deterministically to Hinglish keywords + quick buttons when `GEMINI_API_KEY` is unset or offline.
- `ROUTING_PROVIDER=haversine` works fully offline with zero OSRM dependency.
