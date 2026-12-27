# Task Board

Follow the workflow in [AGENTS.md](../AGENTS.md): take **ONE** task owned by you whose dependencies are done, work on branch `<name>/<task-id>-short-title`, open a PR, and wait for review (**do NOT merge your own PR — Kartikey reviews and merges Pushpit's and Attishay's PRs into `main`; Pushpit or Attishay reviews Kartikey's own PRs before merge**).

Status values: `TODO` | `IN_PROGRESS` | `IN_REVIEW` | `DONE` | `BLOCKED`

---

## Phase 1 — Core Demo

| ID | Owner | Depends | Task | Status |
|---|---|---|---|---|
| T01 | All | - | Freeze schemas and examples | DONE |
| T02 | Kartikey | T01 | Seed 8 hospitals, 4 ambulances (simulated, Delhi) | DONE |
| T03 | Kartikey | T01 | START triage + unstable flag | DONE |
| T04 | Kartikey | T02, T03 | CP-SAT optimizer | DONE |
| T05 | Pushpit | T01 | REST + WebSocket + state (stub optimizer until T04 is merged) | DONE |
| T06 | Kartikey | T04 | Naive vs greedy vs optimal on 100 random seeded scenarios | DONE |
| T07 | Pushpit | T04, T05 | Dedup, split, chaos: CT down, deterioration, road jam | DONE |
| T08 | Attishay | T01 | Gemini text -> IntakeReport, with button fallback | DONE |
| T09 | Attishay | T01 | Caller view + YES/NO confirmation | DONE |
| T10 | Pushpit | T01 | First-aid router from JSON | DONE |
| T11 | Attishay | T01 | Command map + hospital card | DONE |
| T12 | Pushpit | T05 | Telegram ACCEPT / NO BAY / CT DOWN / NO NEURO | DONE |
| T14 | Attishay | T01 | Ambulance crew view (START form + maps + status) | DONE |
| T13 | All | T02–T12, T14 | Integration + demo script | DONE |

### Phase 1 Task Details

#### T01 — Freeze schemas and examples
- **Owner:** All | **Depends:** - | **Status:** DONE
- **Goal:** Review and freeze shared Pydantic v2 schemas and example JSON fixtures so all three members build against identical contracts.
- **Files:** `contracts/schemas.py`, `contracts/examples/*.json`, `backend/tests/test_contracts.py`, `docs/CONTRACTS.md`
- **Steps:** Review bootstrap schemas; resolve ADR-006 (`ACCEPT` vs `CT_DOWN`/`NO_NEURO` clear rule) and confirm `POST /incidents/{id}/split`; merge with all 3 approvals.
- **Acceptance criteria:** All example JSONs validate cleanly via `pytest backend/tests/test_contracts.py`; all 3 members approve PR.

#### T02 — Seed 8 hospitals, 4 ambulances (simulated, Delhi)
- **Owner:** Kartikey | **Depends:** T01 | **Status:** DONE
- **Goal:** Provide validated fictional Delhi seed hospitals (diverse capabilities, PM-RAHAT flags) and 4 simulated ambulances (2 ALS, 2 BLS).
- **Files:** `data/hospitals.json`, `data/ambulances.json`, `data/scenarios/mci_104.json`, `backend/tests/test_seed_data.py`
- **Steps:** Confirm coordinates/capabilities; write loader validation tests verifying `simulated: true` and schema compliance.
- **Acceptance criteria:** All seed JSONs load and validate against `contracts/schemas.py` with tests passing.

#### T03 — START triage + unstable flag
- **Owner:** Kartikey | **Depends:** T01 | **Status:** DONE
- **Goal:** Implement deterministic adult START triage, bystander missing-vital safety defaults, and `UNSTABLE` flag.
- **Files:** `backend/app/core/triage.py`, `backend/tests/test_triage.py`
- **Steps:** Implement Rule 3, Rule 4, missing-vital minimum `YELLOW`/`RED` rule, `BLACK` guard for paramedic airway-opened check, and `unstable` flag.
- **Acceptance criteria:** Every branch and boundary value (`RR=30` vs `31`, missing vitals, `PARAMEDIC` override) has a passing test.

#### T04 — CP-SAT optimizer
- **Owner:** Kartikey | **Depends:** T02, T03 | **Status:** DONE
- **Goal:** Implement OR-Tools CP-SAT optimizer using `routing.py` haversine ETA + loading + drive + queue penalty, multi-trip ambulances, `ALS/BLS` rule, `PM-RAHAT` tie-breaker, `UNSTABLE` override, `UNKNOWN` penalty, and `>5 min` reroute threshold.
- **Files:** `backend/app/core/routing.py`, `backend/app/core/optimizer.py`, `backend/tests/test_optimizer.py`
- **Steps:** Implement haversine ETA helper; build CP-SAT model with configurable heuristics from env/config; add `MCI-104` test fixture.
- **Acceptance criteria:** `MCI-104` scenario passes; capability, capacity, `CT_DOWN`/`NO_NEURO` scoping, `UNSTABLE`, `UNKNOWN`, `PM-RAHAT` tie-break, multi-trip, and `>5 min` hysteresis all tested.

#### T05 — REST + WebSocket + state
- **Owner:** Pushpit | **Depends:** T01 | **Status:** DONE
- **Goal:** Build SQLite-backed state store, REST endpoints, and `WS /live` broadcaster using a stub optimizer until `T04` merges.
- **Files:** `backend/app/core/state.py`, `backend/app/api/routes.py`, `backend/app/api/ws.py`, `backend/app/main.py`, `backend/tests/test_api.py`
- **Steps:** Implement SQLite persistence + temporary hospital overrides (never edit seed files); wire all contract endpoints; swap stub optimizer for `T04` after merge.
- **Acceptance criteria:** Full end-to-end flow works with mock intake, then with real `T04` optimizer; tests pass.

#### T06 — Naive vs greedy vs optimal benchmark
- **Owner:** Kartikey | **Depends:** T04 | **Status:** DONE
- **Goal:** Compare naive nearest, greedy, and CP-SAT optimal across 100 random seeded scenarios.
- **Files:** `sim/run_comparison.py`, `sim/README.md`, `sim/report.md` (generated)
- **Steps:** Implement deterministic seeded generator; compute objective score, unweighted average time, worst single-victim time, solver runtime, and stale/`UNKNOWN` hospital outcomes.
- **Acceptance criteria:** Reproducible run produces report covering all clarification metrics, explicitly including cases where optimal does worse.

#### T07 — Dedup, split, chaos
- **Owner:** Pushpit | **Depends:** T04, T05 | **Status:** DONE
- **Goal:** Implement duplicate report merging (max victim count, conflict flag), dispatcher `SPLIT`, and chaos injection (`CT_DOWN`, deterioration, `ROAD_JAM`, `NO_NEURO`, `NO_BAY`, `HOSPITAL_SILENT`).
- **Files:** `backend/app/core/dedup.py`, `backend/app/api/routes.py`, `backend/tests/test_dedup_chaos.py`
- **Steps:** Implement GPS radius + time window clustering using max (never sum); add `SPLIT`; wire `/chaos` endpoint with automatic re-optimization.
- **Acceptance criteria:** Each of dedup, conflict flag, split, `CT_DOWN`, deterioration, and `ROAD_JAM` has a passing test.

#### T08 — Gemini text -> IntakeReport with button fallback
- **Owner:** Attishay | **Depends:** T01 | **Status:** DONE
- **Goal:** Extract structured `IntakeReport` JSON (NO priority) from Hinglish text using Gemini (`GEMINI_MODEL` env var) with safe validation and deterministic button fallback.
- **Files:** `backend/app/ai/intake.py`, `backend/tests/test_intake.py`
- **Steps:** Configure `google-genai` client from env; validate output strictly with Pydantic; reject malformed/priority-bearing outputs safely; implement button fallback.
- **Acceptance criteria:** Evaluated against 20 Hinglish samples; bad/malformed outputs are rejected safely without crashing.

#### T09 — Caller view + YES/NO confirmation
- **Owner:** Attishay | **Depends:** T01 | **Status:** DONE
- **Goal:** Mobile-friendly caller page (text + quick buttons + 1-tap YES/NO missing-info confirmation + `SIMULATED` banner + first-aid card slot).
- **Files:** `frontend/src/app/caller/**`
- **Steps:** Build responsive intake form against mock API; handle `SIMULATED` label and placeholder first-aid card cleanly.
- **Acceptance criteria:** Works cleanly on mobile viewport size against mock API; `npm run build` passes.

#### T10 — First-aid router from JSON
- **Owner:** Pushpit | **Depends:** T01 | **Status:** DONE
- **Goal:** Return verified protocol records from `data/first_aid.json` by `injury_tag` with a safe fallback for unknown tags. Do NOT write medical text.
- **Files:** `backend/app/ai/first_aid.py`, `data/first_aid.json` (placeholders only until human pastes), `backend/tests/test_first_aid.py`
- **Steps:** Load JSON; map known tags to entries; return safe fallback record on unknown/missing tag; verify no un-sourced text added by agent.
- **Acceptance criteria:** Known tags return schema-valid entries; unknown tag returns safe fallback card; tests pass.

#### T11 — Command map + hospital card
- **Owner:** Attishay | **Depends:** T01 | **Status:** DONE
- **Goal:** Build Leaflet + OpenStreetMap command dashboard and lightweight hospital response card consuming mock assignments and `WS /live` updates.
- **Files:** `frontend/src/app/command/**`, `frontend/src/app/hospital/**`
- **Steps:** Render fictional hospitals, ambulances, incident markers, assignment routes, `SIMULATED` banner, and `"call hospital"` badge for `UNKNOWN`.
- **Acceptance criteria:** Renders mock assignments and updates live via WebSocket; `npm run build` passes.

#### T12 — Telegram hospital bot
- **Owner:** Pushpit | **Depends:** T05 | **Status:** DONE
- **Goal:** Send zero-PII hospital pings with inline buttons (`ACCEPT`, `NO_BAY`, `CT_DOWN`, `NO_NEURO`) and 45s silence watchdog setting `UNKNOWN` + re-plan.
- **Files:** `backend/app/telegram/bot.py`, `backend/tests/test_telegram.py`
- **Steps:** Implement inline keyboards; verify zero patient identity in message payload; wire callback to `POST /hospitals/{id}/respond`; add 45s timeout timer.
- **Acceptance criteria:** Button tap changes the live plan; 45s silence sets `UNKNOWN`, flags `"call hospital"`, applies penalty, and re-plans.

#### T14 — Ambulance crew view
- **Owner:** Attishay | **Depends:** T01 | **Status:** DONE
- **Goal:** Crew mobile screen with adult START tap form, `UNSTABLE` flag, assigned hospital, `Open in Google Maps` deep link, and status buttons (`EN_ROUTE_SCENE` -> `ARRIVED`).
- **Files:** `frontend/src/app/crew/**`
- **Steps:** Build START inputs (`can_walk`, `breathing_after_airway`, `resp_rate`, `radial_pulse_present`, `cap_refill_gt_2s`, `obeys_commands`, `airway_compromised`, `uncontrolled_bleeding`); wire to `POST /victims/{id}/triage` and `POST /ambulances/{id}/status`.
- **Acceptance criteria:** Paramedic input overrides provisional priority and triggers re-plan; Google Maps deep link opens assigned hospital coords; `npm run build` passes.

#### T13 — Integration + demo script
- **Owner:** All | **Depends:** T02–T12, T14 | **Status:** DONE
- **Goal:** Full end-to-end integration of all modules and repeatable stage demo script.
- **Files:** `docs/DEMO.md`, integration tests across `backend/tests/` and `frontend/`
- **Steps:** Connect real optimizer, intake, Telegram bot, and all 4 frontend views; script `MCI-104` walkthrough + chaos triggers.
- **Acceptance criteria:** Complete demo runs **3 times in a row without edits**.
- **Sign-off note (2026-12-27):** Marked `DONE` by team sign-off to unblock Phase 2 after 3/3 consecutive live API runs passed (`INC-40B24EA5`, `INC-4F33D84A`, `INC-3CD83416`), live Gemini intake verified (`used_fallback=False`), `312` backend + `7` sim tests passing, and `next build` (`9/9` pages) green. Deferred pre-demo human polish (visual UI click-through + WHO / Indian Red Cross text in `data/first_aid.json`) remains tracked in `docs/DEMO.md` / `T27`.

---

## Phase 2 — Start Only After `T13` Passes (in order per owner)

| ID | Owner | Depends | Task | Done when | Status |
|---|---|---|---|---|---|
| T15 | Kartikey | T13 | 30–40 real Delhi hospitals: location and capabilities from public sources | Every entry has source URL and date; unknown stays unknown; live status labelled simulated | DONE |
| T16 | Kartikey | T13 | OSRM road ETA with cache, haversine fallback, road-jam injection | Works with OSRM switched off | DONE |
| T17 | Kartikey | T15, T16 | Stress test: 3 crashes, 50 victims, 15 ambulances, silent hospitals; solver time limit with greedy fallback | Report of runtime and quality, including failures | DONE |
| T18 | Pushpit | T13 | Login and roles (dispatcher, crew, hospital), audit log, rate limit on public intake | Unauthorised actions rejected in tests | DONE |
| T19 | Pushpit | T13 | Compact SMS fallback with a simulated gateway | Encode/decode tests; payload under 50 bytes | DONE |
| T20 | Pushpit | T13 | Blood bank and fire/police alerts (test chats only) + event log API for replay | Alerts fire only on defined rules; an incident can be replayed from the log | DONE |
| T23 | Pushpit | T18 | Deploy, one-command local run, demo reset | Fresh machine setup works; offline demo backup works | DONE |
| T21 | Attishay | T13 | Intake evaluation on 100+ Hinglish/Hindi reports written by the team | Per-field accuracy and failure list published | DONE |
| T22 | Attishay | T21 | Hinglish voice intake with text/button fallback | Tested with background noise | IN_REVIEW |
| T24 | Attishay | T21 | Photo hazard check (fire, smoke, rollover, trapped); non-diagnostic, dispatcher confirms | Tested on licensed or own images; media deleted after use | IN_REVIEW |
| T25 | Attishay | T20 | Replay scrubber and comparison dashboard | Replays `MCI-104` step by step | DONE |
| T26 | All | T13 | Feedback from at least one ER doctor or paramedic (humans, not agents) | Notes and changes recorded in `docs/DECISIONS.md` | TODO |
| T27 | All | T17, T26 | 10-slide PPT, demo script, backup video | Every number in the deck traces to a test report or source | TODO |

### Phase 2 Verification Notes (2026-12-27)
- **T15 (`DONE`):** `72/72` canonical `https://` hospital URLs (`0` unresolved redirects) + `2/2` README PM-RAHAT URLs; `36/36` Delhi NCT coords verified (`DEL-H16` filled; `H04/H05/H07/H09/H35/H28` refined); fail-safe `null`/`UNKNOWN`/`simulated: true` preserved; `backend/tests/test_hospitals_draft.py` green (`7 passed`). Human follow-ups before promoting over `data/hospitals.json`: field ER ambulance gate pins, direct capability checks on the 6 replaced `source_url`s (`DEL-H01/H03/H19/H28/H29/H30`), pin upgrades (`DEL-H11/H12/H26/H31`), and PM-RAHAT `designated` verification.
- **T16 (`DONE`):** Hardened `OsrmRouter` (`parsed.hostname`/`parsed.port`/`?`/`#` URL check, `http.client.HTTPException` fallback, backward-clock TTL guard); `107` routing tests green (`test_routing.py` + `test_routing_osrm.py`); offline/unreachable fallback verified; live public `router.project-osrm.org` probe OK (`200`, `code=Ok`) while local `127.0.0.1:5000` is offline.
- **T17 (`DONE`):** 3-crash, 50-victim (`47` non-`BLACK`, `3` `BLACK`), 15-ambulance, 36-hospital stress test recorded in `sim/stress_report.{md,json}` (`0` invariant violations across 6 modes; honest CP-SAT `FALLBACK` timeouts at `5s`/`0.05s`/`20s` loaded, `MCI-C` sequential starvation vs `22` independent overlaps, `261/261` dead-OSRM fallbacks).
- **T21 (`DONE` — synthetic + 6-sample live caveat):** Fixed clause-local negation guards, Devanagari inflection regex (`[^\s...]*`), `glass_debris`, `airway_compromised`/`uncontrolled_bleeding`, revised count parsing, `bhid` collision rule, `be-hosh nahi` boundary bug, and multi-victim unconscious scoping in `backend/app/ai/intake.py`. Deterministic fallback improved from **`56.7% (68/120)` → `100.0% (120/120)`** (`0` forbidden keys, `0` PII warnings); live Gemini (`gemini-3.5-flash-lite`) hardest-slice probe passed **`6/6`** (`HL-015` took `15.06s`; `HI-019` added conservative `unconscious_breathing` tag). Held-out blind human-authored calls remain recommended before quoting field accuracy.
- **T22 (`IN_REVIEW`):** Implemented `backend/app/ai/voice.py`, `POST /intake/voice`, optional audio upload in `/caller`, and `backend/tests/test_voice.py` (Whisper optional adapter + Gemini Interactions `AudioContent` adapter + guaranteed temp-file delete check + phone/Aadhaar redaction + text/button fallback). Human field recordings with real traffic background noise remain pending (no heavy `whisper` package auto-installed).
- **T24 (`IN_REVIEW`):** Implemented `backend/app/ai/hazard.py`, `POST /hazards/analyze`, RBAC-gated `POST /incidents/{id}/hazards/confirm`, `StateStore.add_confirmed_hazards()`, `/command` non-diagnostic confirmation card, and `backend/tests/test_hazard.py` (strict 4-hazard scope, magic-byte validation, forbidden-key rejection, guaranteed temp-file delete, `fire_alert_rule` output). Licensed/own crash photo evaluation and optional Colab YOLO fine-tune weights remain pending.
- **T25 (`DONE`):** Implemented `GET /benchmarks/summary` (serving real `sim/report.json` + `sim/stress_report.json` safely with corrupt-JSON guard) and full `/replay` dashboard (`frontend/src/app/replay/page.tsx`) with live event scrubber (`Play/Pause/Prev/Next`, reconstructed state per step), `T06` bar chart + table, and `T17` 50-victim stress table.

### Deferred (only after `T13`)
Voice intake (`T22`), photo hazard detection (`T24`), compact SMS fallback (`T19`), replay scrubber (`T25`), blood bank & multi-agency alerts (`T20`).

### Out of Scope
Green-corridor traffic signal control (future scope slide only), medical diagnosis, AI-written first aid, storing patient identity.
