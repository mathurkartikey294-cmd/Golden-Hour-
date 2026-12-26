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

## ADR-006: `ACCEPT` clearing `CT_DOWN` / `NO_NEURO` overrides (open question for `T01` / `T12`)
- **Date:** 2026-12-26
- **Status:** Proposed (confirm during `T01` review)
- **Context:** Contract clarifications currently say overrides clear on a later `ACCEPT`. Edge case: if a hospital taps `CT_DOWN` and later taps `ACCEPT` for an ortho/fracture victim, clearing `CT_DOWN` automatically would wrongly mark the CT scanner as working again.
- **Options:** (a) Keep simple clearing on `ACCEPT` for v1 and document it, or (b) have `ACCEPT` clear only `NO_BAY`/`UNKNOWN` and add explicit `CT_UP`/`NEURO_UP` actions before `T12`.

## ADR-007: `BLACK` priority requires paramedic airway-opened confirmation
- **Date:** 2026-12-26
- **Status:** Proposed (confirm during `T01` review)
- **Decision:** In `core/triage.py`, return `BLACK` only when `triage_source == PARAMEDIC` and `breathing_after_airway is False`. Bystander-only reports of abnormal/absent breathing stay `RED` (`provisional=True`).
- **Why:** Untrained bystanders cannot reliably perform airway positioning and apnea confirmation.

## ADR-008: Privacy-by-design (zero permanent PII / Aadhaar)
- **Date:** 2026-12-26
- **Status:** Accepted
- **Decision:** No Aadhaar, patient names, or permanent medical records; Telegram pings contain zero patient identity.
