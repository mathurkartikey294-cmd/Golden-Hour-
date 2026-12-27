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

No source or data files were modified (`0d2e867`). Note: full 3× stage repeatability runs (with browser UI + `.env` Gemini key + human-verified `data/first_aid.json`) are **NOT** yet complete, so the 3× acceptance table above remains unchecked.

**What actually ran & passed:**
- **Full backend `pytest` suite (scratch 64-bit Python `3.12.15` venv with `backend/requirements.txt` deps installed: `ortools==9.15.6755`, `uvicorn==0.58.0`, `python-dotenv==1.2.5`, `websockets==17.4`, `google-genai==3.12.0`, `python-telegram-bot==22.8`):** all 13 test files passed — **`278 passed in 400.28s (0:06:40)`** (exit code `0`).
- **Live `uvicorn` walkthrough (`http://127.0.0.1:8000` + `ws://127.0.0.1:8000/live`, scratch SQLite DB, no `.env` / no `GEMINI_API_KEY`):** all 10 Phase 1 + ADR-011 steps passed with `0` runtime errors:
  - `GET /health` -> `200` (`status=ok`, `data_mode=SIMULATED`).
  - `POST /intake/text` (fallback, no Gemini key) -> `201` (`INC-8485A3D6`), `used_fallback=true`, `model_used=null`, `has_priority_key=false`, `victim_count=5`, `5` assignments (`V1 -> SIM-A01 -> SIM-H08`).
  - Same-lane duplicate (`NORTHBOUND`, count `4 < 5`) -> `200`, `merged=true`, `victim_count=5`, `report_count=2`, `count_conflict=true`. Opposite lane (`SOUTHBOUND`, count `2`) -> `201`, `merged=false`, new incident (`INC-E5D401CE`).
  - `POST /victims/{id}/triage` (`PARAMEDIC`) -> `200`, `priority=RED`, `provisional=false`, `unstable=true`, `triage_source=PARAMEDIC`.
  - `POST /hospitals/SIM-H08/respond` (`CT_DOWN`) -> `200`, `ct_available=false`, `status=ACCEPT`; `V1` rerouted `SIM-H08 -> SIM-H01`.
  - `POST /ambulances/SIM-A01/status` (`EN_ROUTE_HOSPITAL`, `eta_hospital_remaining_min=2.5`) -> `200`, `route_locked=true`; re-fired `POST /chaos` `CT_DOWN` on `SIM-H01` -> `200`, `rerouted_victims=[]`, `V1` stayed locked at `SIM-H01`.
  - `POST /chaos` `HOSPITAL_SILENT` on `SIM-H01` -> `200`, `status=UNKNOWN` (never `FULL`), `v1_call_hospital=true`, `v1_stayed_locked=true`.
  - `POST /chaos` `ROAD_JAM` (`SIM-H01`, `+25 min`) -> `200`.
  - `GET /audit/overrides` -> `200`, `4` immutable entries (`ROAD_JAM`, `UNKNOWN`, `CT_DOWN`, `CT_DOWN`).
  - `WS /live` -> `CONNECTED` (`data_mode=SIMULATED`).
- **Frontend clean `npm install` + `npm run build` (`C:\Users\Admin\golden-hour\frontend`, Next.js `15.5.31`, Node `v24.21.0`):** exit code `0` (`added 29 packages`, `Compiled successfully in 37.5s`, `9/9` static pages generated: `/`, `/_not-found`, `/caller`, `/command`, `/crew`, `/hospital`, `/replay`).
- **Read-only compliance checks:** `data/first_aid.json` contains `9` entries (`fallback` + `8` protocols), all strictly `TODO_VERIFIED_TEXT` with `source_name=null` and `source_url=null`.

**Still Open Before `T13` Sign-Off:**
- **Missing `.env` / secrets:** no `.env` exists in the repo root (`GEMINI_API_KEY`, `GEMINI_MODEL`, optional `TELEGRAM_BOT_TOKEN` & `TELEGRAM_HOSPITAL_CHAT_IDS_JSON` unset; fallback intake tested).
- **Human-verified first-aid text pending:** `data/first_aid.json` still has `TODO_VERIFIED_TEXT` placeholders (must be pasted by humans from WHO / Indian Red Cross with source URLs before any medical-text claim).
- **Pending `T01` sign-off:** `docs/TASKS.md` still shows `T01` as `IN_PROGRESS` (Pushpit's approval pending).
- **3× live browser+server stage runs (`T13`):** still unchecked `[ ]` pending a human stage walkthrough with `.env` configured.
