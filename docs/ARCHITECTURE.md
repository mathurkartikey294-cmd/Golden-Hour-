# Architecture

## Overview
Golden Hour is a **hybrid decision-support coordination layer** for emergency dispatchers. AI is restricted strictly to extracting structured fields from messy human input; deterministic rules and optimization handle triage, deduplication, routing, and hospital load balancing.

> All ambulance and live hospital capacity data is **SIMULATED** and labelled so in the UI. Seed hospitals are fictional until `T15` adds publicly sourced metadata.

## Flow
```text
[Caller / Bystander] (text / YES-NO buttons)
        |
        v
[ai/intake.py]  --->  IntakeReport (NO priority, NO medical advice)
        |
        v
[core/dedup.py] --->  Incident (max victim count, conflict flag, SPLIT support)
        |
        +--> [ai/first_aid.py] ---> data/first_aid.json (TODO_VERIFIED_TEXT placeholders)
        |
        v
[core/triage.py] -->  Victim.priority (PROVISIONAL for bystander; PARAMEDIC START overrides)
        |
        v
[core/optimizer.py] (OR-Tools CP-SAT) + [core/routing.py] (haversine now, OSRM in T16)
        |
        v
[core/state.py] (SQLite + temporary hospital overrides)
        |
        +--> [telegram/bot.py] (ACCEPT / NO_BAY / CT_DOWN / NO_NEURO; 45s UNKNOWN timeout)
        |
        v
[api/routes.py + api/ws.py] ---> WebSocket /live
        |
        v
[frontend/]  caller | crew | hospital | command | replay
```

## Module Responsibilities
- `contracts/`: Shared Pydantic v2 schemas and mock JSON examples (requires all 3 approvals to modify).
- `backend/app/core/routing.py`: Distance/ETA estimation (haversine v1, OSRM + jam injection in `T16`).
- `backend/app/core/triage.py`: Deterministic adult START triage, missing-vital safety rules, `UNSTABLE` flag.
- `backend/app/core/optimizer.py`: OR-Tools CP-SAT assignment minimizing severity-weighted total time (`scene + loading + drive + queue`), multi-trip ambulances, capability filtering, `PM-RAHAT` tie-breaker, reroute threshold (>5 min / capability loss / deterioration).
- `backend/app/core/dedup.py`: Duplicate-report clustering using max (never sum) victim counts, conflict flagging, incident `SPLIT`.
- `backend/app/core/state.py`: Incident/victim/hospital/ambulance state, temporary timestamped hospital overrides, 45s timeout tracking, SQLite persistence.
- `backend/app/api/`: FastAPI REST endpoints and WebSocket `/live` broadcaster.
- `backend/app/ai/intake.py`: Gemini structured extraction -> `IntakeReport` with strict validation and button fallback.
- `backend/app/ai/hazard.py`: Phase 2 (`T24`) non-diagnostic photo hazard detection (fire, smoke, rollover, trapped).
- `backend/app/ai/first_aid.py`: Safe JSON protocol lookup with unknown-tag fallback (never LLM-generated text).
- `backend/app/telegram/`: Hospital 1-tap `ACCEPT` / `NO_BAY` / `CT_DOWN` / `NO_NEURO` bot (no patient identity).
- `backend/app/sms/`, `backend/app/alerts/`: Phase 2 compact `<50 byte` SMS fallback (`T19`) and blood bank / fire / police rule-based alerts (`T20`).
- `sim/`: Benchmark comparing naive nearest vs greedy vs CP-SAT optimal on 100 seeded scenarios (`T06`) and stress tests (`T17`).
- `frontend/`: Next.js TypeScript views — `caller`, `crew`, `hospital`, `command`, `replay`.

## Phase 2 & Future Scope
- **Phase 2 (only after `T13` passes):** `T15`–`T27` (real public-source hospitals, OSRM, stress test, auth/RBAC, SMS, multi-agency alerts + event replay log, 100+ Hinglish eval, voice, photo hazards, human ER feedback, deck).
- **Out of scope / future slide only:** Green-corridor traffic signal preemption (potential future integration with smart ATCS/ITMS controllers), medical diagnosis, AI-written first aid, storing patient identity.
