# Golden Hour

Decision-support coordination layer for emergency dispatchers that assigns multiple road-crash victims to capable and ready hospitals — not just the nearest one — and re-plans live when conditions change.

> **Disclaimer:** Golden Hour does **NOT** replace `112`, `CATS`, or private ambulance fleets. All ambulance and live capacity data is **SIMULATED** and labelled as such in the UI. Seed hospitals are fictional until `T15` adds publicly sourced entries. Heuristic weights and thresholds are configurable and **not medically validated**.

## Core Flow
```text
Intake (text / buttons)
  -> AI extracts IntakeReport JSON (no priority, no medical advice)
  -> Dedup (max victim count, conflict flag, dispatcher SPLIT)
  -> Rule-based START Triage + UNSTABLE flag
  -> OR-Tools CP-SAT Optimizer (scene + load + drive + queue, multi-trip)
  -> Hospital ACCEPT / DIVERT / CT_DOWN / NO_NEURO (Telegram, 45s UNKNOWN rule)
  -> Live Command Map (WebSocket)
```

## Tech Stack
- **Backend:** Python 3.11+, FastAPI, WebSockets, OR-Tools CP-SAT, SQLite, pytest
- **Frontend:** Next.js (TypeScript), Leaflet + OpenStreetMap
- **AI:** Gemini API (`GEMINI_MODEL` env var)
- **Routing:** Static/haversine estimate first; OSRM later (`T16`)

## Team & Ownership
- **Kartikey:** `routing.py`, `triage.py`, `optimizer.py`, `data/hospitals.json`, `data/ambulances.json`, `data/scenarios/`, `sim/` *(reviewed by Pushpit or Attishay; **only Kartikey merges PRs into `main`**)*
- **Pushpit:** `dedup.py`, `state.py`, `api/`, `telegram/`, `sms/`, `alerts/`, `ai/first_aid.py`, `data/first_aid.json` *(reviewed & merged by Kartikey; do NOT self-merge)*
- **Attishay:** `ai/intake.py`, `ai/hazard.py`, `frontend/` (`caller`, `crew`, `hospital`, `command`, `replay`) *(reviewed & merged by Kartikey; do NOT self-merge)*
- **Shared:** `contracts/schemas.py`, `contracts/examples/*.json` *(requires approval from all 3 members)*

See [AGENTS.md](AGENTS.md) for all hard rules and workflow, [CONTRIBUTING.md](CONTRIBUTING.md) for the quick PR guide, [docs/TASKS.md](docs/TASKS.md) for the task board, [docs/CONTRACTS.md](docs/CONTRACTS.md) for schemas and API definitions, [docs/DATA_POLICY.md](docs/DATA_POLICY.md) for privacy/data rules, and [THIRD_PARTY.md](THIRD_PARTY.md) for licenses & attribution.

## License
Code in this repository is licensed under the [MIT License](LICENSE). Third-party libraries, map/routing services, and external content keep their own terms (see [THIRD_PARTY.md](THIRD_PARTY.md)).

## Quick Setup
```bash
git clone https://github.com/mathurkartikey294-cmd/Golden-Hour-.git
cd Golden-Hour-

# Environment variables (never commit .env)
cp .env.example .env

# Backend setup & contract tests
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt
pytest

# Backend server stub
uvicorn backend.app.main:app --reload --port 8000

# Frontend setup & build
cd frontend
npm install
npm run build
npm run dev
```

## Status
**Bootstrap complete (structure, docs, contracts, seed data, stubs, CI).** No feature logic is implemented yet. Start with `T01` in [docs/TASKS.md](docs/TASKS.md).

## First-Time Branch & PR Guide (No Direct Coding on `main`!)
Never edit files directly on `main`. Always make a branch **before** writing code:

```bash
# 1. Start from latest main
git checkout main
git pull

# 2. Create your own branch BEFORE writing any code
git checkout -b <yourname>/<task-id>-short-title
# Example: git checkout -b pushpit/T05-rest-ws-state

# 3. Write code & run tests (pytest / npm run build), then commit
git add .
git commit -m "T05: add state store and REST routes"

# 4. Push your branch (NOT main)
git push -u origin <yourname>/<task-id>-short-title
```

5. Open GitHub → click **"Compare & pull request"** → fill the PR checklist → **STOP and wait**. Do **not** merge it yourself — **Kartikey will review and merge it into `main`**.
