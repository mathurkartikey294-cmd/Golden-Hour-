# Golden Hour — Agent Operating Rules (Single Source of Truth)

This file is the canonical operating brief for all AI coding agents (Claude Code, Gemini CLI, OpenCode) working on **Golden Hour**. Do not duplicate these rules in `CLAUDE.md` or `GEMINI.md`.

## 1. Product
A decision-support layer for emergency dispatchers that assigns multiple road-crash victims to hospitals that are capable and ready — not just nearest — and re-plans when conditions change.

- It does **NOT** replace `112`, `CATS`, or private ambulance fleets.
- Ambulance and live capacity data is **SIMULATED** and must be labelled so in the UI.
- Seed hospitals are **fictional** until `T15` adds publicly sourced ones.
- Core flow: `intake (text/buttons) -> AI extracts JSON -> dedup -> triage -> optimizer -> hospital ACCEPT/DIVERT (Telegram) -> live map`.
- Out of scope: green-corridor signal control (future scope slide only), medical diagnosis, AI-written first aid, storing patient identity.

## 2. Stack
- **Backend:** Python 3.11+, FastAPI, WebSockets, OR-Tools CP-SAT, SQLite, pytest.
- **Frontend:** Next.js (TypeScript), Leaflet + OpenStreetMap.
- **AI:** Gemini API (model name read from env — never hardcode).
- **Routing:** Static/haversine estimate first; OSRM later (`T16`).

## 3. Hard Rules (non-negotiable)
1. AI only turns messy input into structured fields. It never writes medical advice, triages or picks a hospital.
2. First-aid text lives in `data/first_aid.json`. Agents must NOT write or edit medical text. Use `TODO_VERIFIED_TEXT` placeholders; humans paste it from a named source (WHO / Indian Red Cross) with a source URL.
3. Bystander input gives only PROVISIONAL priority. Paramedic START input overrides it.
4. START (adults): can walk -> GREEN; not breathing after airway opened -> BLACK; resp rate >30 -> RED; no radial pulse or cap refill >2s -> RED; cannot obey commands -> RED; else YELLOW.
5. UNSTABLE patient (airway compromised or uncontrolled bleeding) goes to the fastest hospital able to stabilise. DIVERT is advisory and never blocks this.
6. A silent hospital is UNKNOWN, not FULL. After 45s show "call hospital", apply a penalty and re-plan.
7. Total time = ambulance to scene + loading + drive to hospital + queue. Handle ambulances making a second trip.
8. Reroute only if it saves more than 5 min, or a required capability is lost, or the patient deteriorates.
9. Never add up victim counts from different callers. Keep the max and flag conflicts. Dispatcher can SPLIT a merged incident.
10. Weights (RED 10, YELLOW 3, GREEN 1), queue penalty (20 min per patient above free bays) and thresholds are configurable heuristics, not medically validated.
11. No Aadhaar, names or permanent patient records. No patient identity in Telegram messages.
12. Never commit secrets. Keep `.env.example` updated.
13. Designated-hospital (PM-RAHAT) status is a flag on each hospital and a tie-breaker, never above medical capability.

## 4. Contract Clarifications (binding)
- `IntakeReport` (AI output): `location`, `victim_count`, per-victim observations and `injury_tags`, `hazards`, `confidence`. **NO priority.** `backend/app/core/triage.py` alone computes `priority` and `provisional`.
- Missing START inputs never count as normal. Bystander-only victims with unknown vital signs are at least `YELLOW`, and `RED` if unresponsive, not breathing normally, or bleeding heavily. Only paramedic START (`triage_source == PARAMEDIC`) should return `BLACK` (airway opened check).
- `Victim` also has optional: `can_walk`, `breathing_after_airway`, `resp_rate`, `radial_pulse_present`, `cap_refill_gt_2s`, `obeys_commands`, `airway_compromised`, `uncontrolled_bleeding`, `triage_source` (`BYSTANDER` | `PARAMEDIC`).
- `Incident` also has: `report_count`, `count_conflict`, `parent_incident_id`.
- `Assignment` also has: `trip_number`, `status` (`ASSIGNED` | `EN_ROUTE_SCENE` | `AT_SCENE` | `EN_ROUTE_HOSPITAL` | `ARRIVED`), `call_hospital`. `ARRIVED` is never rerouted.
- `POST /hospitals/{id}/respond` body: `action` (`ACCEPT` | `NO_BAY` | `CT_DOWN` | `NO_NEURO`), `incident_id`. Effects are temporary, timestamped overrides; never edit the seed registry. `NO_BAY`: `free_resus_bays=0`. `CT_DOWN`: `ct_available=false`. `NO_NEURO`: neuro unavailable. `CT_DOWN` and `NO_NEURO` affect only victims who need them, not the whole hospital. Overrides clear on a later `ACCEPT` (note: see `docs/DECISIONS.md` ADR-006 regarding `CT_DOWN`/`NO_NEURO` clearance before implementing `T12`).
- `ALS`/`BLS`: `RED` or `unstable` prefers `ALS`. Use `BLS` if no `ALS` can reach within 8 extra minutes (configurable heuristic). Never leave a `RED` victim waiting only for `ALS`.
- Neuro/CT bottleneck (v1): each extra head-injury victim at the same hospital gets the same 20 min queue penalty, even if resus bays are free. `ct_available` stays a boolean; record this limit in `docs/DECISIONS.md`.
- `T08` output is `IntakeReport`, not `Incident`.
- `T06`: with a proven optimal solve, CP-SAT cannot lose on its own objective. Also report unweighted average time, worst single-victim time, solver runtime, and results with stale or `UNKNOWN` hospital data, including where it does worse.

## 5. Repository Structure & Ownership
| Path | Owner |
|---|---|
| `contracts/schemas.py`, `contracts/examples/*.json` | **Shared** (all 3 approvals required on PR) |
| `backend/app/core/triage.py`, `optimizer.py`, `routing.py` | **Kartikey** |
| `data/hospitals.json`, `data/ambulances.json`, `data/scenarios/` | **Kartikey** |
| `sim/` | **Kartikey** |
| `backend/app/core/dedup.py`, `state.py` | **Pushpit** |
| `backend/app/api/` (REST, WebSocket) | **Pushpit** |
| `backend/app/telegram/`, `backend/app/sms/`, `backend/app/alerts/` | **Pushpit** |
| `backend/app/ai/first_aid.py`, `data/first_aid.json` | **Pushpit** |
| `backend/app/ai/intake.py`, `backend/app/ai/hazard.py` | **Attishay** |
| `frontend/` (caller, crew, hospital, command, replay) | **Attishay** |
| `backend/tests/` | Each owner tests their own code |

## 6. Team Workflow (every agent must follow)
1. Ask who you are working for (`Kartikey`, `Pushpit`, or `Attishay`) if unclear.
2. `git pull` on `main`, read `docs/TASKS.md` and `docs/PROGRESS.md`.
3. Take **ONE** task owned by that person whose dependencies are done. **BEFORE writing or editing ANY code**, verify you are NOT on `main` and create a new branch from the latest `main`:
   ```bash
   git checkout main && git pull
   git checkout -b <name>/<task-id>-short-title
   ```
   *(Examples: `pushpit/T05-rest-ws-state`, `attishay/T08-gemini-intake`, `kartikey/T03-start-triage`. Windows PowerShell: use `;` instead of `&&`.)*
   If the user has never used branches before, the agent MUST create/switch to the branch before editing files and briefly explain what it did in simple Hinglish.
4. Edit only that owner's folders. Changes to `contracts/` need all three members' approval in the PR.
5. Write tests, run them, show the real output. Never claim untested work is done.
6. Small commits: `T03: add triage rules`. Open a PR and **STOP — do NOT merge your own PR**. **Kartikey reviews and merges** all PRs from Pushpit and Attishay into `main`. For **Kartikey's own PRs**, Pushpit or Attishay reviews (and checks CI) before Kartikey merges. Never push to `main`.
7. Append to `docs/PROGRESS.md`: date, task, what changed, what is left, problems.
8. Explain what you changed and why in simple Hinglish.
9. If a requirement is unclear or breaks a hard rule, stop and ask.

## 7. Run & Test Commands
```bash
# Backend contract & unit tests (from repo root)
python -m pip install -r backend/requirements.txt
pytest

# Backend dev server (after T05)
uvicorn backend.app.main:app --reload --port 8000

# Frontend build / dev
cd frontend
npm install
npm run build
npm run dev
```

*(Windows PowerShell: use `;` instead of `&&`.)*
