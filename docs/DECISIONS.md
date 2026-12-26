# Architecture & Design Decisions (ADRs)

Record every non-obvious trade-off, simplification, or human ER feedback change (`T26`) here.

---

## ADR-001: Hybrid design — AI parses input only; deterministic code handles safety & optimization
- **Date:** 2026-12-26
- **Status:** Accepted
- **Decision:** Gemini converts messy text into `IntakeReport` (no `priority`, no medical text). `core/triage.py` computes `priority` and `provisional`; `core/optimizer.py` (OR-Tools CP-SAT) picks ambulance and hospital.
- **Why:** Prevents medical hallucinations, eliminates unpredictable LLM latency in dispatch, and keeps decisions auditable and unit-testable.

## ADR-002: Verified static first-aid JSON (`TODO_VERIFIED_TEXT`) instead of AI-generated advice
- **Date:** 2026-12-26
- **Status:** Accepted
- **Decision:** `data/first_aid.json` contains only `TODO_VERIFIED_TEXT` placeholders in git until humans paste verified content from a named source (WHO / Indian Red Cross) with a source URL.
- **Why:** Zero hallucination risk on life-safety guidance. Coding agents must never author or edit medical text.

## ADR-003: `ct_available` stays boolean in v1; neuro/CT bottleneck uses 20 min queue heuristic
- **Date:** 2026-12-26
- **Status:** Accepted (known v1 simplification)
- **Decision:** Do not model `ct_count` separately in v1. Each extra head-injury victim at the same hospital incurs the same configurable `20 min` queue penalty (`QUEUE_PENALTY_MIN`), even if resus bays are free.
- **Limitation:** Over-simplifies hospitals with multiple CT scanners; revisit only after `T13` / `T26` feedback.

## ADR-004: Silent hospital is `UNKNOWN` (not `FULL`) after 45s
- **Date:** 2026-12-26
- **Status:** Accepted
- **Decision:** Silence does not prove a hospital is full. Mark `status=UNKNOWN`, flag `call_hospital=true`, apply `UNKNOWN_HOSPITAL_PENALTY_MIN`, and re-plan.
- **Why:** Matches real dispatch operations where staff may be busy rather than out of capacity.

## ADR-005: Green-corridor traffic signal preemption is out of scope (future slide only)
- **Date:** 2026-12-26
- **Status:** Accepted
- **Decision:** Exclude signal preemption from Phase 1 and Phase 2 builds; mention only as future integration potential on the roadmap slide (e.g., smart ATCS/ITMS controllers).
- **Why:** Keeps hackathon scope focused, real, and reliably demonstrable.

## ADR-006: `ACCEPT` clearing `CT_DOWN` / `NO_NEURO` overrides
- **Date:** 2026-12-26
- **Status:** Accepted — Option (b)
- **Decision:** `ACCEPT` clears only `no_bay` and `unknown`; `ct_down` and `no_neuro` persist until an explicit reset (`clear_hospital_override` / future `CT_UP` / `NEURO_UP`). Implemented in `T05` (`backend/app/core/state.py`).
- **Why:** If a hospital taps `CT_DOWN` and later taps `ACCEPT` for an ortho/fracture victim, clearing `CT_DOWN` automatically would wrongly mark the CT scanner as working again.

## ADR-007: `BLACK` priority requires paramedic airway-opened confirmation
- **Date:** 2026-12-26
- **Status:** Accepted
- **Decision:** In `core/triage.py`, return `BLACK` only when `triage_source == PARAMEDIC` and `breathing_after_airway is False`. Bystander-only reports of abnormal/absent breathing stay `RED` (`provisional=True`).
- **Why:** Untrained bystanders cannot reliably perform airway positioning and apnea confirmation.

## ADR-008: Privacy-by-design (zero permanent PII / Aadhaar)
- **Date:** 2026-12-26
- **Status:** Accepted
- **Decision:** No Aadhaar, patient names, or permanent medical records; Telegram pings contain zero patient identity.

## ADR-009: Planned Phase 2 ML stack (`T22` Whisper + `T24` fine-tuned YOLO)
- **Date:** 2026-12-26
- **Status:** Proposed (Phase 2 — start only after `T13` passes)
- **Decision:**
  - **`T22` (Hinglish voice intake):** Use Whisper (`faster-whisper`) for offline Hinglish/Hindi voice-to-text, with text/button fallback (`T09`) always available (optional Gemini audio fallback when online). Handle both Devanagari and Roman Hinglish outputs.
  - **`T24` (Photo hazard check):** Fine-tune a pre-trained YOLO model on free Colab/Kaggle T4 GPU for `fire`, `smoke`, and `rollover` using licensed/own images only (no real victim faces/number plates). Keep `trapped` hint secondary (dispatcher confirmation required; optional Gemini Vision hint). Non-diagnostic only; delete media immediately after use.
- **Why:** Applies ML strictly to uncertain perception tasks while keeping life-safety decisions rule-based and auditable. Hotspot pre-positioning and custom traffic-ETA ML are intentionally excluded (real-world fleet scarcity; use existing routing APIs like OSRM/Google Routes as ETA inputs and Google Maps for turn-by-turn navigation).

## ADR-010: Auto Telegram re-ping on paramedic triage update (`T13` note)
- **Date:** 2026-12-26
- **Status:** Proposed (`T13` integration)
- **Decision:** In addition to live `WS /live` updates on the Hospital Response Card (`T11`), consider triggering a zero-PII follow-up Telegram alert when paramedic START triage updates priority, `UNSTABLE` flag, or required capabilities during `T13` wiring.
- **Why:** Keeps hospital ER staff notified in advance even if they are not watching the web dashboard.

## ADR-011: Golden Hour 2.0 Judge-Critique Upgrades
- **Date:** 2026-12-27
- **Status:** Accepted
- **Decision:** Address real-world legal, clinical, and Indian ground-reality gaps surfaced during adversarial review (keeping all Phase 1 contracts backwards-compatible):
  1. **Shift Readiness Heartbeat + un-rejectable pre-alert:** Add `POST /hospitals/{id}/heartbeat` (`er_load`: `GREEN`/`AMBER`/`RED`, `ct_available`, `neuro_mode`: `IN_HOUSE`/`ON_CALL`/`UNAVAILABLE`, `shift_updated_at`). User-facing button labels change from `"NO BAY"` / care-denial wording to `"ER LOAD RED (Audited)"` — emergency stabilization cannot be refused. Enum value `NO_BAY` remains temporarily for backwards compatibility. Optional ACK never blocks dispatch.
  2. **Immutable Override Audit Log (anti-dumping):** Add append-only `override_audit_log` SQLite table and `GET /audit/overrides` summarizing per-hospital surge/fault toggles (`who, when, action, note`) alongside zero-PII pre-alerts and `PM-RAHAT` flag.
  3. **Carriageway-aware deduplication:** Implement `backend/app/core/dedup.py` checking GPS radius, time window, and conflicting highway `direction`/`carriageway` (`NORTHBOUND` vs `SOUTHBOUND`, `EASTBOUND` vs `WESTBOUND`, `SERVICE_LANE`) while keeping `max(victim_count)` (never summing).
  4. **Two-Tier Stabilization Routing + `<5 min` Route Lock:** In `backend/app/core/optimizer.py`, `UNSTABLE` victims may route to a faster `trauma`-capable stabilization ER (with secondary transfer for definitive care) instead of bypassing a close ER solely for `ct`/`neuro` when full care is far/unavailable. Assignments `EN_ROUTE_HOSPITAL` with `eta_hospital_remaining_min < 5.0` are hospital-locked (`route_locked=True`) — warn ER/dispatcher instead of mid-transit re-routing.
  5. **1-EMT Big-Button Mode:** Add 1-tap preset chips on `/crew` (pre-filled, editable) and collapse detailed START vitals inside an optional drawer so a solo EMT is never blocked by a long form.
  6. **Telegram framed strictly as demo adapter:** Production hospital notification uses the shift-synced `/hospital` web kiosk (with audio chime toggle and future HIS/WhatsApp API).
- **Why:** Fixes genuine clinical (`UNSTABLE` bypass, mid-transit reroute), legal (care-denial button wording), accountability (dumping audit), and UX (opposite-lane U-turn, solo EMT) gaps without breaking Phase 1 tests.
