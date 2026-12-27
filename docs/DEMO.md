# Golden Hour — Stage Demo Script (`T13`)

> **SIMULATED DATA** — All ambulance locations, live ER bays, CT status, and incident reports are synthetic. Golden Hour does **not** replace `112`, `CATS`, or ambulance fleets. Never enter real patient names, phone numbers, or Aadhaar.

## 1. Pre-Demo Checklist (Human-Required Items)
- [ ] Python `3.11` or `3.12` venv created with `pip install -r backend/requirements.txt`
- [ ] `.env` copied from `.env.example` (set `GEMINI_API_KEY`, `GEMINI_MODEL`, optional `TELEGRAM_BOT_TOKEN` & `TELEGRAM_HOSPITAL_CHAT_IDS_JSON`)
- [ ] Human-verified WHO / Indian Red Cross text pasted into `data/first_aid.json` (replace `TODO_VERIFIED_TEXT` before any public medical text claim)
- [ ] `frontend/` dependencies installed cleanly (`npm install`)
- [ ] Backup 3-minute screen recording captured (`T27`) in case venue Wi-Fi fails
- [ ] `data/hospitals.json` untouched (`SIM-H01`..`SIM-H08`)

## 2. Clean Start & Reset

**Windows PowerShell:**
```powershell
# Terminal 1 — Backend (delete old DB for a clean stage run)
Remove-Item .\golden_hour.db -ErrorAction SilentlyContinue
uvicorn backend.app.main:app --reload --port 8000

# Terminal 2 — Frontend
cd frontend
npm run dev
```

**Verify health (Terminal 3):**
```powershell
Invoke-RestMethod http://localhost:8000/health
# Expected: status=ok, data_mode=SIMULATED
```

## 3. Device Layout (Stage)
- **Laptop (projector):** `http://localhost:3000/command` (Control Room Map + Audit Log)
- **Phone 1 / Browser Tab 1:** `http://localhost:3000/caller` (Bystander Intake)
- **Phone 2 / Browser Tab 2:** `http://localhost:3000/crew` (Solo-EMT 1-Tap View)
- **Phone 3 / Browser Tab 3:** `http://localhost:3000/hospital` (ER Kiosk — optional Telegram test chat)

---

## 4. 3-Minute Live Walkthrough (`MCI-104`)

### 0:00–0:25 — Hook & Honesty
- State clearly: *"Mukarba Chowk (NH-44) pe car-bus crash, 6 log ghayal. Yeh 112 replace nahi karta — control room ko capability-aware dispatch mein madad karta hai. Live beds aur ambulance positions `SIMULATED` hain."*

### 0:25–0:55 — Caller Intake + Carriageway Dedup (`/caller` or `POST /intake/text`)
- On `/caller`, select Highway side **`NORTHBOUND`**, type: `"Mukarba flyover ke paas takkar, 5 log ghayal, ek behosh, sar se khoon"`, tap quick YES/NO buttons, submit.
- Optional API duplicate test (same lane → merges, max count; opposite lane → separate!):
```powershell
# Same lane duplicate (4 victims < 5 -> keeps max=5, count_conflict=true, HTTP 200)
Invoke-RestMethod -Method Post http://localhost:8000/intake/text -ContentType "application/json" -Body '{"text":"Same crash 4 log ghayal","lat":28.7501,"lng":77.1526,"direction":"NORTHBOUND","victim_count":4}'

# Opposite highway lane (creates NEW incident, HTTP 201 — prevents +12m U-turn mix-up!)
Invoke-RestMethod -Method Post http://localhost:8000/intake/text -ContentType "application/json" -Body '{"text":"Opposite lane bike crash","lat":28.7497,"lng":77.1525,"direction":"SOUTHBOUND","victim_count":2}'
```
- Point out: AI never returns `priority` or medical advice; `data/first_aid.json` carries verified-only slots.

### 0:55–1:30 — Control Room Dispatch (`/command`)
- Show map + assignment table on projector:
  - `V1` (`RED`, `UNSTABLE`, `head_injury`) gets `ALS` (`SIM-A01`) and capable `SIM-H08`/`SIM-H01`.
  - Second head-injury victim spreads to avoid the `20 min` CT/neuro queue.
  - `PM-RAHAT` flag acts as tie-breaker only, never above medical capability.

### 1:30–2:00 — Solo-EMT 1-Tap Override (`/crew` → `/hospital`)
- On `/crew`, tap **`CRITICAL BLEED (RED / UNSTABLE)`** → **`Save START & Re-plan`**.
- Point out **`Open in Google Maps`** (turn-by-turn navigation stays with Google Maps!).
- Show `/hospital` updating live (`WS /live`) with **zero PII**, priority, `UNSTABLE`, required caps, and ETA (plus optional Audio Chime toggle).

### 2:00–2:40 — Live Twists (Chaos + ADR-011 Safeguards)
1. **Shift Heartbeat + `CT_DOWN`:** On `/hospital`, toggle CT **`OFF`** (or tap **`CT DOWN (Audited)`**). Show only CT-needing stable victims re-route; ortho/burn stay put!
2. **`<5m` Gate Route Lock:** On `/crew`, tap **`<5m from Gate (Lock Route)`**. Fire `CT_DOWN` again — ambulance stays **`ROUTE LOCKED (<5m)`** instead of mid-transit reroute!
3. **45s Silence (`HOSPITAL_SILENT`):**
```powershell
Invoke-RestMethod -Method Post http://localhost:8000/chaos -ContentType "application/json" -Body '{"event_type":"HOSPITAL_SILENT","hospital_id":"SIM-H02"}'
```
   Show blinking **`UNKNOWN · CALL HOSPITAL`** badge (*never `FULL`*).
4. **`ROAD_JAM`:**
```powershell
Invoke-RestMethod -Method Post http://localhost:8000/chaos -ContentType "application/json" -Body '{"event_type":"ROAD_JAM","hospital_id":"SIM-H01","road_jam_extra_min":25}'
```
5. **Anti-Dumping Audit Log:** Scroll to **`112 Override Audit Log`** on `/command` — show every `ER LOAD RED`, `CT_DOWN`, `UNKNOWN`, and `SHIFT_HEARTBEAT` appended immutably!

### 2:40–3:00 — Proof & Close
- Show `sim/report.md` (`T06` benchmark, once generated with `--with-t04`), including cases where optimal has trade-offs.
- Closing line: *"AI perceives messy text/voice/hazards; Google Maps navigates; exact math & safety rules decide dispatch — with mandatory stabilization and audit accountability."*

---

## 5. 3× Repeatability Acceptance Log (`T13`)

`T13` passes only after **3 consecutive clean runs without code edits**:

| Run # | Date | Runner | Backend + Frontend Clean? | Twists Passed? | Notes |
|---|---|---|---|---|---|
| 1 | — | — | [ ] | [ ] | Pending live run |
| 2 | — | — | [ ] | [ ] | Pending live run |
| 3 | — | — | [ ] | [ ] | Pending live run |

### Local Verification Snapshot (2026-12-27)

No packages were installed and no source/data files were modified during this check (`0d2e867`). Live `localhost:8000` (`uvicorn`) and browser `localhost:3000` runs were **NOT** executed, so all 3× acceptance rows above remain unchecked.

**What actually ran & passed:**
- **Pytest (scratch 64-bit Python `3.12.15` venv, `ortools==9.15.6755`):** `245 passed in 12.03s` (exit code `0`) across `test_contracts.py`, `test_seed_data.py`, `test_triage.py`, `test_routing.py`, `test_optimizer.py`, `test_first_aid.py`, `test_intake.py`, `test_v2_upgrades.py`, and `test_routing_osrm.py`.
- **In-process `TestClient` route check (NOT live `uvicorn` `localhost:8000`):** mounted `backend.app.api.routes.router` directly on a temp SQLite `StateStore` bypassing `backend.app.main`'s `load_dotenv()`. All checked Phase 1 steps returned HTTP `200`/`201` with expected behavior and no runtime exceptions:
  - `GET /health` -> `200` (`status=ok`, `data_mode=SIMULATED`).
  - `POST /intake/text` (no `GEMINI_API_KEY`) -> `201`, `used_fallback=true`, `model_used=null`, no top-level `priority` key, `5` victims / `5` assignments.
  - Same-lane duplicate (`NORTHBOUND`, count `4 < 5`) -> `200`, `merged=true`, kept `victim_count=5`, `report_count=2`, `count_conflict=true`. Opposite lane (`SOUTHBOUND`, count `2`) -> `201`, `merged=false`, separate incident.
  - `POST /victims/{id}/triage` (`PARAMEDIC`) -> `200`, `provisional=false`, `unstable=true`, `priority=RED`.
  - `POST /hospitals/SIM-H08/respond` (`CT_DOWN`) -> `200`, `ct_available=false`, `status=ACCEPT` (moved `head_injury` victim to `SIM-H01`; reassigned non-CT victim into `SIM-H08`, confirming the whole hospital is not blocked).
  - `POST /ambulances/SIM-A01/status` (`EN_ROUTE_HOSPITAL`, `eta_hospital_remaining_min=2.5`) -> `200`, `route_locked=true`; re-fired `POST /chaos` `CT_DOWN` -> `200`, locked victim stayed at `SIM-H01` (`rerouted_victims=[]`).
  - `POST /chaos` `HOSPITAL_SILENT` -> `200`, `status=UNKNOWN` (never `FULL`); unlocked victim rerouted off `SIM-H02`; locked victim at `SIM-H01` stayed locked with `call_hospital=true`.
  - `POST /chaos` `ROAD_JAM` (`SIM-H01`, `+25 min`) -> `200`, affected both incidents and rerouted `1` victim.
  - `GET /audit/overrides` -> `200`, `5` immutable entries (`CT_DOWN`, `UNKNOWN`, `ROAD_JAM`).
- **Read-only compliance checks:** `data/first_aid.json` contains `9` entries (`fallback` + `8` protocols), all strictly `TODO_VERIFIED_TEXT` with `source_name=null` and `source_url=null`.

**Blocked / Not Completed:**
- **Live backend startup (`localhost:8000`) BLOCKED:** scratch `venv-py312` lacks `uvicorn`, `python-dotenv` (`backend.app.main` fails on line 12: `ModuleNotFoundError: No module named 'dotenv'`), `websockets`, `google-genai`, and `python-telegram-bot`, and has no `pip` module. Consequently, `test_api.py`, `test_dedup_chaos.py`, and `test_integration_t13.py` fail collection on `dotenv`, and `test_telegram.py` fails collection on `telegram`. System Python (`3.15.0rc3`, 32-bit) lacks `fastapi`, `ortools`, `uvicorn`, `dotenv`, `websockets`, `google-genai`, `telegram`, and `httpx`. Install `backend/requirements.txt` into a fresh 64-bit Python `3.11`/`3.12` venv (or via `uv pip install`) before running `uvicorn`.
- **Frontend `npm run build` FAILED (exit code `1`):** in `C:\Users\Admin\golden-hour\frontend` (Node `v24.21.0`, npm `11.19.0`), `next build` failed with `'next' is not recognized as an internal or external command`. `node_modules` is incomplete/partial (`node_modules\.bin` has `0` entries, leftover temp dirs `.nanoid-*`/`.next-*`/`.semver-*`/`.typescript-*`, no `package-lock.json`); run a clean `npm install` before building or running `npm run dev`.
- **Missing `.env` / secrets:** no `.env` exists in the repo root or main checkout (`GEMINI_API_KEY`, `GEMINI_MODEL`, optional `TELEGRAM_BOT_TOKEN` & `TELEGRAM_HOSPITAL_CHAT_IDS_JSON` unset).
- **Human-verified first-aid text pending:** `data/first_aid.json` still has `TODO_VERIFIED_TEXT` placeholders (must be filled by humans from WHO / Indian Red Cross with source URLs before any medical-text claim).
- **Pending `T01` sign-off:** `docs/TASKS.md` still shows `T01` as `IN_PROGRESS` (Pushpit's approval pending).
