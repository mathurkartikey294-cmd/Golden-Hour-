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
| 1 | 2026-12-27 | Automated live `uvicorn` (API only) | Backend PASS (UI build verified in PR #19; human click-through pending) | [x] | `inc=INC-40B24EA5`, `locked=SIM-H08`, `events=10`, `alerts=2`, fallback intake, dedup max/conflict, opposite-lane separate, `/first-aid` placeholders, START override, `<5m` lock + heartbeat CT=OFF, `HOSPITAL_SILENT`→`UNKNOWN`, `ROAD_JAM`, `/audit/overrides`, `/demo/reset` |
| 2 | 2026-12-27 | Automated live `uvicorn` (API only) | Backend PASS (UI pending human click-through) | [x] | `inc=INC-4F33D84A`, `locked=SIM-H08`, `events=10`, `alerts=2` |
| 3 | 2026-12-27 | Automated live `uvicorn` (API only) | Backend PASS (UI pending human click-through) | [x] | `inc=INC-3CD83416`, `locked=SIM-H08`, `events=10`, `alerts=2` |

### Local Verification Snapshot (2026-12-27)

- **Post-merge (`PRs #12-#17` + RBAC polish) full backend `pytest` (Python `3.12.15` `.venv`, `ortools==9.15.6755`, `fastapi==0.168.5`, `google-genai==3.12.0`, `python-telegram-bot==22.8`):** **`296 passed`** (`backend/tests`) + **`7 passed`** (`sim/test_run_comparison.py`).
- **Pre-merge (`0d2e867`, PR #19) live `uvicorn` + `WS /live` + frontend `next build`:** `278 passed`, `WS /live -> CONNECTED (SIMULATED)`, `npm install && npm run build` (`Next.js 15.5.31`, `Compiled successfully in 37.5s`, `9/9` static pages generated).
- **Read-only compliance check:** `data/first_aid.json` contains `9` entries (`fallback` + `8` protocols), all strictly `TODO_VERIFIED_TEXT`.
- **`T01` status:** **DONE** (Kartikey, Attishay delegated, and Pushpit via PR #17 all approved).

**Still Open Before Final Stage `T13` Sign-Off (Human-Only):**
- **Missing `.env` / secrets:** copy `.env.example` → `.env` for live Gemini/Telegram (offline fallback tested and working).
- **Human-verified first-aid text:** replace `TODO_VERIFIED_TEXT` in `data/first_aid.json` with WHO / Indian Red Cross text + source URLs before making any medical-text claim.
- **1 human browser/phone click-through (`npm run dev`)** with live devices before going on stage.
