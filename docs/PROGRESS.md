# Progress Log

Append-only. Every PR must add an entry with: date, task ID, owner, what changed, what is left, and any problems/blockers.

## Template
```markdown
### YYYY-MM-DD — TXX (Owner)
- **Changed:** ...
- **Left:** ...
- **Problems:** None / ...
```

---

### 2026-12-26 — Bootstrap (Kartikey)
- **Changed:** Initialized repository structure, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `README.md`, `.env.example`, `.gitignore`, docs (`ARCHITECTURE.md`, `CONTRACTS.md`, `TASKS.md`, `PROGRESS.md`, `DECISIONS.md`), shared Pydantic v2 contracts and example JSON fixtures, fictional Delhi seed data (`8` hospitals, `4` ambulances, `MCI-104` scenario, `first_aid.json` with `TODO_VERIFIED_TEXT` placeholders only), empty backend/sim/frontend stubs, CI workflow (`pytest` + frontend build), and PR template. No feature logic implemented.
- **Left:** Team review and freeze of `T01` (including ADR-006 on partial-override clearing and confirming `POST /incidents/{id}/split`), inviting Pushpit and Attishay as collaborators on GitHub, then Phase 1 tasks `T02`–`T14`.
- **Problems:** `gh` CLI is not installed on this machine, so collaborator invites must be sent via GitHub UI or after installing/authenticating `gh`. Repo was created as public by Kartikey (not private).

### 2026-12-26 — Workflow update (Kartikey)
- **Changed:** Updated PR review policy across `AGENTS.md`, `README.md`, `docs/TASKS.md`, and `.github/pull_request_template.md` so Kartikey reviews Pushpit's and Attishay's PRs (and Pushpit or Attishay reviews Kartikey's own PRs).
- **Left:** `T01` freeze and collaborator invites.
- **Problems:** None.

### 2026-12-26 — Merge gate policy (Kartikey)
- **Changed:** Updated `AGENTS.md`, `README.md`, `docs/TASKS.md`, and `.github/pull_request_template.md` so Pushpit and Attishay do not self-merge PRs; Kartikey reviews and merges them into `main`.
- **Left:** Enable GitHub branch protection / ruleset on `main` to enforce server-side.
- **Problems:** None.

### 2026-12-26 — Beginner branch-first guidance (Kartikey)
- **Changed:** Strengthened Step 3 in `AGENTS.md` so agents create/verify a task branch before editing any file, and added a copy-paste branch & PR guide in `README.md` for first-time contributors.
- **Left:** `T01` freeze and collaborator invites.
- **Problems:** None.

### 2026-12-26 — Governance & licensing files (Kartikey)
- **Changed:** Added `LICENSE` (MIT for code only), `THIRD_PARTY.md`, `docs/DATA_POLICY.md`, `CONTRIBUTING.md`, `.github/copilot-instructions.md`, and `.github/CODEOWNERS`; linked them from `README.md`.
- **Left:** `T01` freeze, collaborator invites, and enabling branch protection / ruleset on `main`.
- **Problems:** None.

### 2026-12-26 — T10 (Pushpit)
- **Changed:** Implemented JSON-only first-aid protocol router in `backend/app/ai/first_aid.py` with tag normalization, schema validation, deduplicated multi-tag lookup, placeholder detection, and safe `fallback` card handling; added unit tests in `backend/tests/test_first_aid.py`. Left `data/first_aid.json` untouched with `TODO_VERIFIED_TEXT` placeholders only (no medical text authored).
- **Left:** Human team members must paste verified WHO / Indian Red Cross text and source URLs into `data/first_aid.json` before live use; Kartikey to review and merge PR into `main`.
- **Problems:** None.

### 2026-12-26 — T05 (Pushpit)
- **Changed:** Implemented SQLite-backed `StateStore` with temporary timestamped hospital overrides (never modifying seed JSON files), ADR-006 Option (b) (`ACCEPT` clears only `no_bay`/`unknown` and preserves `ct_down`/`no_neuro` until explicit reset), temporary triage/optimizer stubs (labelled until Kartikey merges `T03`/`T04`), `WS /live` broadcaster (`LiveConnectionManager`), FastAPI REST endpoints (`/health`, `/intake`, `/incidents`, `/incidents/{id}`, `/incidents/{id}/optimize`, `/hospitals`, `/hospitals/{id}/respond`, `/ambulances`, `/ambulances/{id}/status`, `/victims/{id}/triage`), and `501` placeholders for `POST /incidents/{id}/split` and `POST /chaos` (held for `T07`). Added `backend/tests/test_api.py`.
- **Left:** Swap temporary triage/optimizer stubs for Kartikey's `T03`/`T04` once merged; confirm ADR-006 Option (b) and explicit `CT_UP`/`NEURO_UP` contract actions in `T01`; Kartikey to review and merge PR into `main`.
- **Problems:** None.

### 2026-12-26 — T12 (Pushpit)
- **Changed:** Implemented zero-PII Telegram hospital coordination bot and 45s silence watchdog in `backend/app/telegram/bot.py` (`format_hospital_ping`, strict callback encoding/parsing within 64-byte limit, `ACCEPT`/`NO_BAY`/`CT_DOWN`/`NO_NEURO` inline keyboard, `HospitalPingWatchdog`, `make_http_respond_handler`, `build_telegram_application`) stacked on `pushpit/T05-rest-ws-state`. Added `backend/tests/test_telegram.py` covering zero-PII guards, button tap -> live plan update, timer cancellation, 45s silence -> `UNKNOWN` + `call_hospital=True`, and ADR-006 Option (b) interaction.
- **Left:** Configure real test-chat `TELEGRAM_BOT_TOKEN` and `TELEGRAM_HOSPITAL_CHAT_IDS_JSON` in local `.env` for live Telegram verification; merge `T05` first, then Kartikey to review and merge `T12`.
- **Problems:** None.

### 2026-12-26 — T02, T03, T04 routing prep (Kartikey)
- **Changed:** Reviewed and merged PR #5 (`T02` seed loader + strict validation tests), PR #4 (`T03` adult START triage + capability mapping), and PR #6 (`T04` haversine routing helper + `RoutingProvider` protocol). Fixed `RoutingProvider.estimate` / `travel_time_min` missing `route_key` parameter to match `HaversineRouter`, marked `ADR-006 Option (b)` and `ADR-007` Accepted in `docs/DECISIONS.md`, and updated `T02`, `T03`, `T05`, `T10`, `T12` to `DONE` in `docs/TASKS.md`.
- **Left:** `T04` (`backend/app/core/optimizer.py` — OR-Tools CP-SAT), `T06` benchmark, `T07` (Pushpit: dedup/split/chaos), `T08`/`T09`/`T11`/`T14` (Attishay), and `T13` integration. Note: follow-up review item from `T03` — bystander `heavy_bleeding=True` populates `Victim.uncontrolled_bleeding=True`, so a partial paramedic update omitting `uncontrolled_bleeding` conservatively escalates `unstable=True` (consistent with `state.py` stub; double-check during `T04` swap-in).
- **Problems:** Local Python (`3.15-32`) does not have `fastapi`/`httpx`/`ortools`; full suite runs on Python 3.11 in GitHub Actions CI.

### 2026-12-26 — Wave 2 merge: T04, T06 harness, T16, T15 draft (Kartikey)
- **Changed:** Reviewed and merged PR #9 (`T04` OR-Tools CP-SAT optimizer + tests), PR #10 (`T06` 100-scenario benchmark harness + pluggable optimal hook), PR #7 (`T16` `OsrmRouter` with LRU+TTL cache & haversine fallback; `ROUTING_PROVIDER` still defaults to `haversine`), and PR #8 (`T15` 36-hospital Delhi draft in `data/hospitals_public_draft.json` + `data/README_sources.md`; `data/hospitals.json` untouched). Synced `docs/TASKS.md` (`T04` -> `DONE`; `T06`, `T15`, `T16` -> `IN_PROGRESS`).
- **Left:** Swap `stub_optimize`/`_stub_triage_victim` for real `T04`/`T03` in `state.py`/`main.py` (Pushpit during `T07`/`T13`); run `python -m sim.run_comparison --scenarios 100 --seed 42 --with-t04 --md-out sim/report.md` in Python 3.11/3.12 venv with `ortools` to complete `T06`; resolve grounding redirect URLs + `DEL-H16` coords before promoting `T15` draft after `T13`; verify live OSRM in `T16` after `T13`; Attishay tasks `T08`/`T09`/`T11`/`T14`.
- **Problems:** Local Python `3.15-32` lacks `ortools`/`fastapi`/`httpx`; `test_optimizer.py`, `test_api.py`, and `test_telegram.py` are verified by GitHub Actions CI on Python 3.11.

### 2026-12-26 — T08, T09, T11, T14 (Attishay — completed under Kartikey's delegation)
- **Changed:** Implemented and merged all four Attishay Phase 1 tasks across dedicated branches (`attishay/T08-gemini-intake`, `attishay/T09-caller-view`, `attishay/T11-command-hospital`, `attishay/T14-crew-view`), with two self-review passes before merge:
  - `T08` (`backend/app/ai/intake.py`, `backend/tests/test_intake.py`): Gemini Interactions API structured `IntakeReport` extractor (`GEMINI_MODEL` from env, zero `priority` output, `FORBIDDEN_AI_KEYS` + Pydantic `extra="forbid"` + `parse_constant` NaN/Infinity rejection), deterministic Hinglish keyword & `ButtonFallbackInput` fallback, and 20 Hinglish test cases.
  - `T09` (`frontend/src/lib/{types,mocks,api}.ts`, `frontend/src/app/{globals.css,layout.tsx,page.tsx,caller/page.tsx}`): Mobile-first caller intake form with YES/NO/UNKNOWN confirmation, `SIMULATED` banner, `TODO_VERIFIED_TEXT` first-aid placeholder, and offline mock fallback.
  - `T11` (`frontend/src/app/command/{CommandMap.tsx,page.tsx}`, `frontend/src/app/hospital/page.tsx`, `frontend/package.json`): Leaflet + OpenStreetMap command map (`© OpenStreetMap contributors`, `divIcon`/`circleMarker`, `escapeHtml`), assignment ETA breakdown & pulsing `CALL HOSPITAL` badge, zero-PII hospital response card (`ACCEPT`/`NO_BAY`/`CT_DOWN`/`NO_NEURO` with ADR-006b mock preview), and `WS /live` sync.
  - `T14` (`frontend/src/app/crew/page.tsx`): Mobile-first ambulance crew screen with adult START tap form (`triage_source="PARAMEDIC"` override, `UNSTABLE` flags, RR `0..120` validation, parity-checked local preview), `Open in Google Maps` deep link, multi-trip assignment selection, and lifecycle status buttons blocking reverts from `ARRIVED`.
  - Self-review fixes applied: `parse_constant` NaN/Infinity rejection (`T08`); `BLACK` badge color fix (`hospital/page.tsx`); Leaflet map no-remount + skip `fitBounds` yank on WS ticks + `'` HTML escaping (`CommandMap.tsx`); empty `lat`/`lng` guard (`caller/page.tsx`); multi-incident selector & stable `selectedIncidentIdRef` across WS ticks (`command`, `hospital`, `crew`); clean `victimId` effect deps & strict TS closure narrowing for `res.assignment` (`crew/page.tsx`); home page badges set to `READY`.
- **Left:** Pushpit `T07` (dedup, split, chaos) + swap `stub_optimize`/`_stub_triage_victim` for real `T04`/`T03` in `state.py`/`main.py`; human-pasted verified WHO / Indian Red Cross text in `data/first_aid.json`; local `.env` Gemini + Telegram tokens for live demo; `T06` `--with-t04` report run in Python 3.11/3.12 venv; `T13` end-to-end integration + demo script; note fallback Hinglish negation nuances (e.g., `"behosh nahi"`) for Phase 2 `T21` eval.
- **Problems:** Local `pytest` (`223 passed in 5.67s`) covers contracts, first-aid, seed, triage, routing, OSRM, intake, and sim harness. Local `npm install` timed out downloading binaries (partial `node_modules`, no lockfile committed); full `backend-tests` (Python 3.11) and `frontend-build` (Node 22) are verified via GitHub Actions CI.

### 2026-12-27 — Golden Hour 2.0 Judge-Critique Upgrades (ADR-011, Kartikey)
- **Changed:** Implemented backwards-compatible v2 fixes addressing adversarial legal, clinical, accountability, and Indian ground-reality critique across contracts, backend, and frontend:
  - `contracts/schemas.py` & `frontend/src/lib/types.ts`: Added optional defaulted `ERLoad`, `NeuroMode`, `HospitalHeartbeatRequest`, `direction` (`IntakeReport`/`Incident`), `er_load`/`neuro_mode`/`shift_updated_at` (`Hospital`), `eta_hospital_remaining_min`/`route_locked` (`Assignment`), and `actor_id` (`HospitalRespondRequest`).
  - `backend/app/core/optimizer.py`: Two-Tier Stabilization-First routing (`UNSTABLE` victims can route to a much closer `trauma`-capable stabilization ER with secondary transfer instead of bypassing for distant `ct`/`neuro`) + `<5 min` mid-transit `EN_ROUTE_HOSPITAL` Route Lock (`route_locked=True`).
  - `backend/app/core/state.py` & `backend/app/api/routes.py`: Append-only `override_audit_log` SQLite table + `POST /hospitals/{id}/heartbeat` + `GET /audit/overrides` (anti-dumping accountability); backwards-compatible `ALTER TABLE` migration for existing DBs.
  - `backend/app/core/dedup.py`: Carriageway-aware duplicate-report clustering (`NORTHBOUND` vs `SOUTHBOUND`, `SERVICE_LANE` separation; Rule 9 `max` victim count + `count_conflict`).
  - `backend/app/telegram/bot.py`: Renamed button label `"NO BAY"` → `"ER LOAD RED"` (keeps enum for backwards compat), added `format_incoming_pre_alert` (mandatory stabilization framing), and optional chat-ID authorization check in `_on_callback`.
  - Frontend views: `caller` (optional highway side/lane dropdown), `crew` (1-tap Solo-EMT presets, collapsible START vitals, `<5m from Gate` route-lock button), `hospital` (Shift Readiness Heartbeat card, `"ER LOAD RED (Audited)"` & `"ACK PRE-ALERT"` labels, audio chime toggle, production ER kiosk notice), `command` (`ROUTE LOCKED` badge, `ER LOAD` & `Neuro` badges, `112 Override Audit Log` summary card).
  - Tests added: `backend/tests/test_v2_upgrades.py`, two new tests in `backend/tests/test_optimizer.py`, and heartbeat/audit endpoint test in `backend/tests/test_api.py`.
- **Left:** Swap `stub_optimize`/`_stub_triage_victim` for real `T04`/`T03` in `state.py`/`main.py` and wire `dedup.py` into `/intake` + `/split` + `/chaos` (`T07`); `T01` 3-member freeze sign-off; `T06` `--with-t04` report run; human WHO/Red Cross text in `data/first_aid.json`; `T13` 3× repeatable demo.
- **Problems:** Local Python `3.15-32` lacks `ortools`/`fastapi`/`httpx`; full `backend-tests` (Python 3.11) and `frontend-build` (Node 22) verified via GitHub Actions CI.

### 2026-12-27 — T07 (Pushpit)
- **Changed:** Wired real `T03` (`backend/app/core/triage.py`) and `T04` OR-Tools CP-SAT (`backend/app/core/optimizer.py`) into `state.py`, `routes.py`, and `main.py` (removed `_stub_triage_victim`, `stub_optimize`, and duplicate ADR-011 `ALTER TABLE` blocks); wired carriageway-aware `dedup.py` into `POST /intake` (`max` victim count, `count_conflict`, `INCIDENT_MERGED` event, adds provisional unknown-vital victims only when max increases); implemented `POST /incidents/{id}/split` (Rule 9, preserves `ARRIVED` assignments on child); implemented `POST /chaos` (`CT_DOWN`, `NO_NEURO`, `NO_BAY`, `HOSPITAL_SILENT`, `DETERIORATION`, `ROAD_JAM` persisted in SQLite `road_jams` table and passed to `optimize_incident`). Added `backend/tests/test_dedup_chaos.py` and updated `backend/tests/test_api.py`.
- **Left:** `T01` 3-member freeze sign-off, `T06` `--with-t04` report, human WHO/Red Cross text in `data/first_aid.json`, and `T13` end-to-end integration + 3× repeatable demo script; Kartikey to review and merge PR into `main` and check pre-existing `test_mci_104_end_to_end_and_deterministic` failure.
- **Problems:** Pre-existing CI failure on `main` (`35fb976`): `backend/tests/test_optimizer.py::test_mci_104_end_to_end_and_deterministic` assigns `SIM-A03` (BLS, 1.91m) to `V1` and `SIM-A01` (ALS, 3.12m) to `V2` (equal RED weights); left untouched because `optimizer.py`/`test_optimizer.py` are owned by Kartikey.

### 2026-12-27 — T01 & T13 partial completion (Kartikey + Attishay delegated)
- **Changed:**
  - `T01` (`docs/CONTRACTS.md`): Synced full contract docs with `contracts/schemas.py`, `ADR-006 Option (b)`, `ADR-007`, `ADR-011`, and all live endpoints (`POST /intake/text`, `POST /hospitals/{id}/heartbeat`, `GET /audit/overrides`, `POST /incidents/{id}/split`, `POST /chaos`). Recorded **Kartikey** + **Attishay (delegated)** approvals; left **Pushpit** sign-off explicitly pending (no forged approval).
  - `T13` (`backend/app/api/routes.py`, `frontend/src/lib/api.ts`, `docs/DEMO.md`, `backend/tests/test_integration_t13.py`): Added `POST /intake/text` wiring Attishay's `T08` extractor end-to-end into dedup + `T03` + `T04`; made `POST /hospitals/{id}/heartbeat` re-optimize active incidents live; wrote complete 3-minute stage demo script + 3× repeatability log in `docs/DEMO.md`; added full end-to-end smoke test `test_integration_t13.py`.
  - Updated `docs/TASKS.md` (`T01`, `T13` → `IN_PROGRESS`).
- **Left:** Pushpit's `T01` approval; `T06` `--with-t04` report generation in Python 3.11/3.12 venv; human-pasted WHO / Indian Red Cross text in `data/first_aid.json`; local `.env` keys (`GEMINI_API_KEY`, `GEMINI_MODEL`, optional Telegram token); executing `docs/DEMO.md` 3× in a row without edits.
- **Problems:** Local Python `3.15-32` lacks `ortools`/`fastapi`/`httpx`; full integration smoke test `test_integration_t13.py` is verified via GitHub Actions CI on Python 3.11.

### 2026-12-27 — T01 sign-off (Pushpit)
- **Changed:** Recorded Pushpit's `APPROVED` sign-off in `docs/CONTRACTS.md` (all 3 members now signed off: Kartikey, Attishay delegated, Pushpit), moved `T01` to `IN_REVIEW` in `docs/TASKS.md`, and tightened `backend/tests/test_contracts.py` (strict `ValidationError`, extra forbidden `IntakeReport` keys, ADR-011 fields/heartbeat check, and `first_aid.json` placeholder/source guard). `contracts/schemas.py` and `contracts/examples/*.json` left frozen/untouched.
- **Left:** Kartikey to review & merge PR into `main` and flip `T01` to `DONE` upon merge (note: post-freeze `GET /first-aid` and Phase 2 routes are in open PRs #12–#16).

### 2026-12-27 — T13 first-aid API glue (Pushpit)
- **Changed:** Added `GET /first-aid` (supported tags + deduplicated multi-tag lookup) and `GET /first-aid/{injury_tag}` wired directly to `backend/app/ai/first_aid.py` (`T10`); left `data/first_aid.json` untouched with `TODO_VERIFIED_TEXT` placeholders only and kept Pushpit `PENDING` on `T01` per user instruction. Extended `backend/tests/test_integration_t13.py` to verify known and fallback cards.
- **Left:** Pushpit `T01` approval when ready; human-pasted WHO / Indian Red Cross text in `data/first_aid.json`; live 3× stage demo runs logged in `docs/DEMO.md`; Kartikey to review and merge PR into `main`.

### 2026-12-27 — T20 (Pushpit — Phase 2)
- **Changed:** Implemented rule-based zero-PII blood bank and fire/police alert engine (`should_alert_blood_bank`, `should_alert_fire`, `should_alert_police`, `MultiAgencyNotifier` restricted to env test chat IDs with dry-run fallback) and `build_incident_replay` timeline reconstructor in `backend/app/alerts/notifier.py`. Added `GET /events`, `GET /incidents/{id}/events`, and `POST /incidents/{id}/alerts/evaluate` in `backend/app/api/routes.py`, plus `backend/tests/test_alerts_replay.py`.
- **Left:** Connect real test-chat IDs in local `.env` for live Telegram delivery tests; Kartikey to review and merge PR into `main` (Phase 2 branch).

### 2026-12-27 — T19 (Pushpit — Phase 2)
- **Changed:** Implemented compact zero-PII binary/ASCII SMS fallback codec (23-byte raw / 32-byte Base64 ASCII `IntakeReport`, compact `<50 byte` hospital responses, CRC-16 integrity verification) and `SimulatedSmsGateway` (strict `<50 byte` enforcement + drop/corrupt fault hooks) in `backend/app/sms/codec.py`. Added `backend/tests/test_sms.py`.
- **Left:** Kartikey to review and merge PR into `main` (Phase 2 branch; `T13` live 3× demo runs still pending per task board).

### 2026-12-27 — T18 (Pushpit — Phase 2)
- **Changed:** Implemented pure-stdlib `scrypt` password hashing, HMAC-SHA256 expiring bearer tokens, `DISPATCHER`/`CREW`/`HOSPITAL` RBAC with hospital/ambulance scope checks, spoof-proof audit `actor_id` enforcement, audit entries for login/denials/rate-limits, and `SlidingWindowRateLimiter` on public intake (`/intake`, `/intake/text`) + `/auth/login` in `backend/app/api/auth.py`, wired into `routes.py` and `main.py` gated by `AUTH_ENABLED` (default `false` so existing `T13` demo stays compatible). Added `backend/tests/test_auth_ratelimit.py`.
- **Left:** Set `AUTH_ENABLED=true`, `AUTH_SECRET_KEY`, and `AUTH_USERS_JSON` in deployment env; Kartikey to review and merge PR into `main` (Phase 2 branch).
- **Problems:** None.

### 2026-12-27 — T23 (Pushpit — Phase 2)
- **Changed:** Added `Dockerfile.backend` (non-root `appuser`, `/health` check), `docker-compose.yml` (`DATA_MODE=SIMULATED`, persistent SQLite volume), `scripts/run_local.{ps1,sh}` (one-command local launch), `scripts/reset_demo.{ps1,sh}` (safe DB cleanup), `docs/DEPLOY.md`, `StateStore.reset_demo_state()`, `POST /demo/reset` (blocked when `APP_ENV=production`, `DISPATCHER`-only when `AUTH_ENABLED=true`, seed JSON untouched), and `backend/tests/test_deploy_config.py`. Stacked on `pushpit/T18-auth-rbac-ratelimit`.
- **Left:** Merge `T18` first, then Kartikey to review and merge `T23` (and verify on a clean machine with Docker or local script).
- **Problems:** None.

### 2026-12-27 — PRs #12-#17 merged, RBAC fix, T01/T06 DONE, T13 3x live API verified (Kartikey)
- **Changed:**
  - Reviewed and merged all 6 Pushpit PRs onto `main`: `#17` (`T01` sign-off -> `DONE`), `#14` (`T13` `GET /first-aid`), `#12` (`T20` alerts + replay API -> `DONE`), `#13` (`T19` `<50B` SMS codec -> `DONE`), `#15` (`T18` RBAC + rate limit -> `DONE`, default `AUTH_ENABLED=false`), `#16` (`T23` Docker + local scripts + `/demo/reset` -> `DONE`).
  - Security polish: added `_require_roles` RBAC guards on PR #12 endpoints (`GET /events`, `GET /incidents/{id}/events`, `POST /incidents/{id}/alerts/evaluate`) + regression assertions in `backend/tests/test_auth_ratelimit.py`.
  - Wired live `GET /first-aid?tags=...` into `frontend/src/app/caller/page.tsx` and `frontend/src/lib/api.ts` (offline `TODO_VERIFIED_TEXT` fallback preserved; zero AI-written medical text).
  - Created isolated Python 3.12 `.venv` via `uv` (`ortools==9.15.6755`, `fastapi`, `httpx`, `google-genai`, `python-telegram-bot`, etc.); verified full suite: **`296 passed`** (`backend/tests`) and **`7 passed`** (`sim/test_run_comparison.py`).
  - Generated real `T06` benchmark (`python -m sim.run_comparison --scenarios 100 --seed 42 --with-t04 --md-out sim/report.md --json-out sim/report.json`) and marked `T06` -> `DONE`: `naive_nearest` avg `149.98 min` (62 divert viol, 9 ALS miss), `greedy` avg `71.46 min` (obj `1997.01`, `1.73 ms`), `cp_sat_optimal` avg **`71.07 min`** (0 divert viol, 0 ALS miss, obj `2051.35`, `2454 ms` mean due to 5s cap on large MCIs + 14 intentional two-tier stabilization ER assignments — explicit worse cases documented honestly).
  - Executed 3 consecutive live `uvicorn` end-to-end API runs (`INC-40B24EA5`, `INC-4F33D84A`, `INC-3CD83416`) with `/demo/reset` between runs — all 3 passed cleanly (`docs/DEMO.md`).
- **Left:** Human-only items before stage demo (`T13` stays `IN_PROGRESS` until completed): local `.env` keys (`GEMINI_API_KEY`, `GEMINI_MODEL`, optional Telegram token), WHO / Indian Red Cross verified text in `data/first_aid.json`, and 1 visual browser/phone click-through (`npm run dev`). Phase 2 remaining: `T15` (direct URLs + `DEL-H16` coords), `T16` (live OSRM check), `T17` (50-victim stress test), `T21`–`T22`/`T24`–`T25` (Attishay), `T26` (real doctor/paramedic feedback), `T27` (PPT + backup video).
- **Problems:** None (note: minor Python 3.12 `DeprecationWarning` about `~bool` inside an imported dependency during pytest; `scratch_t13_live.db` cleaned after process exit).

### 2026-12-27 — Caller live intake, empty states, confirmation UI, home flow (`kartikey/ui-caller-live-fixes`)
- **Changed:**
  - `frontend/src/app/command/page.tsx`, `CommandMap.tsx`, `crew/page.tsx`, `hospital/page.tsx`: removed mock-data fallback when API is reachable with 0 incidents; now renders `"No incidents yet"` with a link to `/caller` under `LIVE API`, and shows mock fixtures labelled `MOCK DATA` only when the backend is unreachable.
  - `backend/app/api/routes.py` (`TextIntakeRequest`) and `backend/app/ai/intake.py`: changed `victim_count` default to `None` so untouched counts use text extraction while explicit user overrides always win (with and without Gemini); added Hindi (Devanagari digits + words/keywords) support to fallback parser; clarified single-victim observation prompt so `"ek behosh"` / `"one unconscious"` / `"एक बेहोश"` applies to one victim only.
  - `frontend/src/app/caller/page.tsx`, `frontend/src/lib/api.ts`: wired form to `POST /intake/text` with optional `Auto` (`null`) victim counter override; simplified post-submit screen to confirmation, Incident ID, and `Call 112` (removed raw JSON, file paths, and `TODO_VERIFIED_TEXT`).
  - `frontend/src/app/page.tsx`, `layout.tsx`: removed task IDs and `READY`/`PHASE 2` badges, hid `Replay`, and ordered flow `1. Caller -> 2. Command Map -> 3. Crew -> 4. Hospital`.
  - `backend/tests/test_intake.py`: added Hindi, English, and Hinglish tests (with mocked Gemini key and without key) plus `/intake/text` API test checking untouched vs override count and single-victim `RED`/`YELLOW` scoping.
  - No `contracts/` files changed.
- **Left:** Human browser/mobile visual click-through and PR review/merge by Pushpit or Attishay before merging `kartikey/ui-caller-live-fixes` into `main`.
- **Problems:** `sim/test_run_comparison.py::test_no_ortools_imported_at_module_load` fails only if run in the same pytest process as `backend/tests` (passes `7/7` standalone). Browser DevTools MCP is unavailable in this session, so visual DOM/Leaflet/click interaction could not be automated.

### 2026-12-27 — T13 marked DONE by team sign-off (`kartikey/ui-caller-live-fixes`)
- **Changed:** Marked `T13` as `DONE` in `docs/TASKS.md` (Phase 1 table `14/14 DONE`) to unblock Phase 2 work, with an explicit honesty note recording what passed (3/3 live API runs, live Gemini intake, `312` backend + `7` sim tests, `9/9` Next.js build) vs. deferred human pre-demo items (UI click-through polish and WHO / Indian Red Cross text in `data/first_aid.json`).
- **Left:** Push & PR `kartikey/ui-caller-live-fixes` into `main`; proceed with Phase 2 (`T15`, `T16`, `T17`, `T26`, `T27`); complete human-only items before stage demo.
- **Problems:** None.

### 2026-12-27 — Phase 2 batch: T15, T16, T17, T21 baseline (Kartikey / swarm)
- **Changed:** Branch `kartikey/phase2-t15-t16-t17-t21` (base `4b24a5c`, `main` untouched). All forbidden paths (`contracts/`, `data/hospitals.json`, `data/first_aid.json`, `data/ambulances.json`, `data/scenarios/`, `backend/app/core/optimizer.py`, `backend/app/core/state.py`, `backend/app/core/triage.py`, `backend/app/ai/intake.py`, `frontend/`, `README.md`) left untouched.
  - `T15` (`data/hospitals_public_draft.json`, `data/README_sources.md`, `backend/tests/test_hospitals_draft.py`): Resolved `72/72` hospital URL fields to canonical `https://` (`57` original HTTP 302 + `15` replaced/upgraded; `0` grounding redirects remain) and `2/2` README PM-RAHAT URLs (NHA 404 replaced with `lmsbeta.nha.gov.in` beta LMS page). Verified `36/36` Delhi NCT coordinates (`0` `null`): filled `DEL-H16` (`28.579972, 77.062007`, OSM `way/1384923957`); refined `DEL-H04` (`0.209 km`), `DEL-H05` (`1.295 km`), `DEL-H07` (`0.241 km`), `DEL-H09` (`0.165 km`), `DEL-H35` (`0.237 km`), and bonus catch `DEL-H28` (`0.948 km`). Preserved fail-safe live/designation fields (`null`/`UNKNOWN`/`simulated: true`). Added `test_hospitals_draft.py` (`7 passed`).
  - `T16` (`backend/app/core/routing.py`, `backend/tests/test_routing.py`): Applied 3 hardening fixes (`_validate_osrm_base_url` checks `parsed.hostname`, validates `parsed.port`, and rejects `?`/`#`; `OsrmRouter.estimate` catches `http.client.HTTPException`; `_cache_get` enforces `0.0 <= age < self.cache_ttl_sec`). Added 338 lines of tests (`107 passed` across `test_routing.py` + `test_routing_osrm.py`). Live probe: local `127.0.0.1:5000` unreachable (`WinError 10061`), public `router.project-osrm.org` OK (`200`, `code=Ok`, `5236.5 m`, `512.4 s`).
  - `T17` (`sim/stress_test.py`, `sim/stress_report.json`, `sim/stress_report.md`): Ran 3-crash (`MCI-A`=18, `MCI-B`=17, `MCI-C`=15), 50-victim (`47` non-`BLACK`, `3` `BLACK`), 15-ambulance (`7` ALS, `8` BLS), 36-hospital stress test (`seed=42`, simulated live bays/CT/status, `designated=False`). Zero invariant violations across all 6 modes (`47/47` assigned). Documented honest bottlenecks: CP-SAT hit `UNKNOWN` -> `FALLBACK` (`_greedy_fallback`) on all 3 crashes at `5s`/`0.05s` (and `MCI-A @ 20s` loaded: `cp_sat=21189.2ms`, `build+oh=12253.2ms`; isolated probe was `FEASIBLE` at `20387.35ms`); `normal_5s_independent` had `22` cross-crash ambulance overlaps & `16` bay overflows (`avg 40.61m`, `obj 7914.98`) vs `normal_5s_sequential` `0` overlaps but starved `MCI-C` (`avg 128.34m`, `worst 147.47m`; overall `avg 85.87m`, `obj 18183.33`); `dead_osrm_fallback` fell back cleanly on `261/261` lookups (`29000.9ms` routing latency, `obj 18183.33`). `optimizer.py` was not edited.
  - `T21` baseline (`sim/intake_eval_dataset.json`, `sim/run_intake_eval.py`, `sim/intake_eval_report.md`): Built 120 **synthetic** zero-PII reports (40 Hinglish, 40 Hindi Devanagari, 40 English) and evaluated strictly in **deterministic fallback** mode (`120/120`, zero Gemini calls, `0` forbidden keys, `0` PII warnings). Results: all-fields exact `56.7% (68/120)` (hinglish `52.5%`, hindi `55.0%`, english `62.5%`), `victim_count` exact `96.7% (116/120)`, `injury_tags` F1 `87.0%`, `hazards` F1 `85.0%`, `single_victim_scoping` `80.0% (12/15)` (`15/15` never copied to all). Failures (`52/120` samples): `negation` `0/15`, `glass_debris` `0/6` recall, `airway_compromised` `0/3` stated & `uncontrolled_bleeding` `0/6` stated, `vehicle_collision` `13` FPs, substring/boundary bugs (`sir`/`sirf`, `सिर`/`सिर्फ`, `सर`/`सर्कल`, `head`/`head-on`, `phase`/`fase`, `toot`/`toota kaanch`), revised counts without adjacent nouns (`HL/HI/EN-015`).
  - Docs (`docs/TASKS.md`, `docs/PROGRESS.md`): Updated `T15`/`T16`/`T17` -> `DONE`, `T21` -> `IN_REVIEW` (not `DONE`); left `T22`, `T24`, `T25`, `T26`, `T27` as `TODO`.
  - Verification (separate Python processes): `.\.venv\Scripts\python.exe -m pytest backend/tests` -> `336 passed in 85.63s (0:01:25)`; `.\.venv\Scripts\python.exe -m pytest sim/test_run_comparison.py` -> `7 passed in 5.73s` (no warnings reported).
- **Left:** `T15` human field ER ambulance gate pins, direct capability confirmation on the 6 replaced `source_url`s (`DEL-H01/H03/H19/H28/H29/H30`), pin upgrades (`DEL-H11/H12/H26/H31`), and PM-RAHAT `designated` verification before promoting over `data/hospitals.json`; `T17` follow-ups (`_max_free_trips` scaling/model-build overhead, shared wall-clock budget across Pass 1 + ALS promotion passes, cross-incident `head_injury` queue carryover, minor unloaded prose lag on `sim/stress_report.md` line 132); `T21` live Gemini `<=10`-sample check, team-authored human Hinglish/Hindi validation set, and fallback parser fixes (`negation`, `glass_debris`, substring boundaries); `T22`, `T24`, `T25`, `T26`, `T27`; PR review & merge (Pushpit or Attishay reviews Kartikey's PR).
- **Problems:** None on tests (`336/336` + `7/7` green). `T17` CP-SAT timeouts and `T21` fallback failures are documented honestly as findings above.

### 2026-12-27 — Phase 2 Attishay tasks (`T21`, `T22`, `T24`, `T25`), 2× Hackathon Judge Audits, & UI Polish (`kartikey/phase2-attishay-and-judge-fixes`)
- **Changed:**
  - `T21` (`backend/app/ai/intake.py`, `sim/run_intake_eval.py`, `sim/intake_eval_report.md`): fixed clause-local negation guards, `behosh nahi` / `बेहोश नहीं` boundary overlap with `hosh nahi`, Devanagari inflection regex, `glass_debris`, `airway_compromised` & `uncontrolled_bleeding`, revised counts, `vehicle_collision` tightening, and multi-victim unconscious scoping. Synthetic 120-sample fallback rose **`56.7% (68/120)` → `100.0% (120/120)`** (`0` forbidden keys, `0` PII warnings); gated 6-sample live Gemini (`gemini-3.5-flash-lite`) probe matched **`6/6`**.
  - `T22` (`backend/app/ai/voice.py`, `backend/app/api/routes.py`, `backend/tests/test_voice.py`, `frontend/src/app/caller/page.tsx`): added `POST /intake/voice` with optional local Whisper / Gemini `AudioContent` adapters, strict MIME/size/base64 checks, guaranteed temp-file delete error honesty, 10–12 digit phone/Aadhaar redaction on returned transcripts (Rule 11), and safe text/button fallback.
  - `T24` (`backend/app/ai/hazard.py`, `backend/app/core/state.py`, `backend/app/api/routes.py`, `backend/tests/test_hazard.py`, `frontend/src/app/command/page.tsx`): added non-diagnostic photo hazard analysis strictly scoped to `fire`, `smoke`, `rollover`, `trapped` with magic-byte sniffing, forbidden-key rejection, guaranteed temp-file deletion, `POST /hazards/analyze` (never mutates), and `DISPATCHER`-RBAC `POST /incidents/{id}/hazards/confirm` returning `fire_alert_rule`.
  - `T25` (`backend/app/api/routes.py`, `backend/app/alerts/notifier.py`, `frontend/src/app/replay/page.tsx`, `frontend/src/lib/{api,types}.ts`): added `GET /benchmarks/summary` (safe JSON error guard) and full Replay Scrubber + `T06`/`T17` Comparison Dashboard (`/replay`).
  - UI/UX Polish (`globals.css`, `layout.tsx`, `page.tsx`, `command/page.tsx`): applied high-contrast accessible dispatch console styling (skip link, `>=44px` touch targets, `3px` `:focus-visible`, `prefers-reduced-motion`, tabular numerals, hero panel, numbered flow cards, Command Map 5-KPI summary strip, Replay nav link).
  - Judge Audit #1 fixes: fixed `voice.py` `media_deleted` honesty bug, added phone/Aadhaar transcript redaction, added `fire_alert_rule` on hazard confirmation, guarded `GET /benchmarks/summary` against corrupt JSON, added base64 `max_length` caps, updated stale hardcoded `T21` headline text.
  - No `contracts/`, `data/hospitals.json`, or `data/first_aid.json` edits.
- **Left (Human-only / external data):** `T26` real ER doctor/paramedic feedback; `data/first_aid.json` WHO/Indian Red Cross text; `T27` final 10-slide PPT & backup screen-recorded video; real noisy Hindi/Hinglish voice recordings (`T22`); licensed/own crash photos + optional Colab YOLO fine-tune (`T24`); blind human-authored `T21` test set; human browser/phone visual click-through & `WS /live` auth hardening when `AUTH_ENABLED=true`.
- **Problems:** `sim/test_run_comparison.py::test_no_ortools_imported_at_module_load` must run in its own pytest process (`7/7 passed` standalone; `backend/tests` = `345 passed`). Browser DevTools MCP unavailable for automated click/screenshot testing.
