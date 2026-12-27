# Shared Contracts & API Specification

Source of truth for data models: [`contracts/schemas.py`](../contracts/schemas.py).
Mock JSON fixtures: [`contracts/examples/`](../contracts/examples/).
Any modification to `contracts/` requires approval from **Kartikey, Pushpit, and Attishay**.

## 0. Contract Freeze Sign-Off (`T01`)

| Member | Status | Date | Notes |
|---|---|---|---|
| **Kartikey** | **APPROVED** | 2026-12-27 | Core schemas + ADR-006b + ADR-007 + ADR-011 verified |
| **Attishay** | **APPROVED (delegated by Kartikey)** | 2026-12-27 | `IntakeReport` (`T08`) + frontend TS types synced |
| **Pushpit** | **APPROVED** | 2026-12-27 | Verified schemas, examples, ADR-006b, ADR-007, ADR-011, `POST /intake/text`, `/heartbeat`, `/audit/overrides`, `/split`, and `/chaos`; frozen pending Kartikey merge |

---

## 1. Core Schemas

### `IntakeReport` (AI Output — `T08`)
AI **never** emits `priority`, `provisional`, medical advice, or hospital choices (`extra="forbid"`).
- `lat: float`, `lng: float`, `reported_at: datetime`
- `victim_count: int` (>= 1)
- `observations: list[VictimObservation]` (`label`, `injury_tags[]`, `can_walk`, `unresponsive`, `abnormal_breathing`, `heavy_bleeding`, `airway_compromised`, `uncontrolled_bleeding`)
- `hazards: list[str]`
- `confidence: float` (`0.0..1.0`)
- `raw_text: str | None`
- `direction: str | None` *(ADR-011 — optional carriageway tag: `NORTHBOUND`, `SOUTHBOUND`, `EASTBOUND`, `WESTBOUND`, `SERVICE_LANE`)*

### `Victim`
- `id: str`
- `priority: Priority` (`RED` | `YELLOW` | `GREEN` | `BLACK`) — computed solely by `core/triage.py`
- `provisional: bool` (`true` for bystander input, `false` after paramedic START)
- `unstable: bool` (`airway_compromised` or `uncontrolled_bleeding`)
- `injury_tags: list[str]`
- `required_capabilities: list[str]`
- Optional START / observation fields: `can_walk`, `breathing_after_airway`, `resp_rate`, `radial_pulse_present`, `cap_refill_gt_2s`, `obeys_commands`, `airway_compromised`, `uncontrolled_bleeding`, `triage_source` (`BYSTANDER` | `PARAMEDIC`)

### `Incident`
- `id: str`
- `lat: float`, `lng: float`
- `reported_at: datetime`
- `victim_count: int` (max across merged reports, **never** summed)
- `victims: list[Victim]`
- `hazards: list[str]`
- `confidence: float`
- `status: IncidentStatus` (`OPEN` | `ACTIVE` | `RESOLVED` | `SPLIT`)
- `report_count: int` (default `1`)
- `count_conflict: bool` (default `false`)
- `parent_incident_id: str | None` (set when created via dispatcher `SPLIT`)
- `direction: str | None` *(ADR-011 — prevents merging opposite highway lanes)*

### `Hospital`
- `id: str`, `name: str`
- `lat: float`, `lng: float`
- `capabilities: list[str]` (e.g. `trauma`, `ct`, `neuro`, `ortho`, `burns`, `icu`)
- `free_resus_bays: int` (>= 0)
- `ct_available: bool`
- `designated: bool` (PM-RAHAT flag; tie-breaker only, never overrides medical capability)
- `status: HospitalStatus` (`ACCEPT` | `DIVERT` | `UNKNOWN`)
- `updated_at: datetime`
- Metadata: `simulated: bool = true`, `source_url: str | None`, `source_date: str | None`
- Shift readiness *(ADR-011)*: `er_load: ERLoad = GREEN` (`GREEN` | `AMBER` | `RED`), `neuro_mode: NeuroMode | None` (`IN_HOUSE` | `ON_CALL` | `UNAVAILABLE`), `shift_updated_at: datetime | None`

### `Ambulance`
- `id: str`
- `type: AmbulanceType` (`BLS` | `ALS`)
- `lat: float`, `lng: float`
- `available_at: datetime`
- Metadata: `simulated: bool = true`

### `Assignment`
- `victim_id: str`, `ambulance_id: str`, `hospital_id: str`
- `eta_scene_min: float`, `drive_min: float`, `queue_min: float`, `total_min: float`
- `reason: str`
- `trip_number: int` (>= 1; supports second trips)
- `status: AssignmentStatus` (`ASSIGNED` | `EN_ROUTE_SCENE` | `AT_SCENE` | `EN_ROUTE_HOSPITAL` | `ARRIVED`) — `ARRIVED` is never rerouted
- `call_hospital: bool` (`true` when assigned hospital is `UNKNOWN` after 45s silence)
- `loading_min: float = 3.0`
- Gate lock *(ADR-011)*: `eta_hospital_remaining_min: float | None = None`, `route_locked: bool = false` (`true` when `EN_ROUTE_HOSPITAL` and remaining ETA `< 5.0 min`)

## 2. REST & WebSocket API
| Endpoint | Purpose | Request / Notes |
|---|---|---|
| `GET /health` | Liveness check | Returns status + `data_mode: "SIMULATED"` |
| `POST /intake` | Submit structured caller report | Body: `IntakeReport`. Carriageway-aware dedup (`201` created / `200` merged), runs `T03` triage & `T04` optimize. |
| `POST /intake/text` | Submit free-text Hinglish report (`T08` + `T13`) | Body: `{text, lat, lng, direction?, buttons?}`. Runs Gemini `extract_intake_from_text` with strict validation & button fallback, then dedup + triage + optimize. |
| `GET /incidents` | List incidents | Returns `Incident[]` ordered by `updated_at DESC`. |
| `GET /incidents/{id}` | Fetch incident state | Returns `{incident, assignments}`. |
| `POST /incidents/{id}/optimize` | Trigger optimizer | Re-runs CP-SAT respecting Rule 5 (`UNSTABLE` + two-tier stabilization), Rule 6 (`UNKNOWN`), Rule 7 (multi-trip), Rule 8 (`>5 min` / capability / deterioration), and `<5 min` gate lock. |
| `POST /incidents/{id}/split` | Dispatcher `SPLIT` (Rule 9) | Body: `SplitIncidentRequest` (`victim_ids[]`, optional `lat`, `lng`, `reason`). Preserves `ARRIVED` on child. |
| `GET /hospitals` | List hospitals | Effective state with temporary overrides applied (seed JSON untouched). |
| `POST /hospitals/{id}/respond` | Hospital Telegram / UI action | Body: `HospitalRespondRequest` (`action: ACCEPT \| NO_BAY \| CT_DOWN \| NO_NEURO`, `incident_id`, optional `note`, `actor_id`). Immutable audit log entry; never edits seed files. |
| `POST /hospitals/{id}/heartbeat` | Shift Readiness Heartbeat *(ADR-011)* | Body: `HospitalHeartbeatRequest` (`er_load`, `ct_available`, `neuro_mode`, optional `free_resus_bays`, `actor_id`, `note`). Logs to audit table and re-optimizes active incidents. |
| `GET /audit/overrides` | Anti-dumping audit log *(ADR-011)* | Query: optional `hospital_id`. Returns `{entries, summary_by_hospital}`. |
| `POST /chaos` | Inject demo chaos event (`T07`) | Body: `ChaosRequest` (`CT_DOWN`, `NO_NEURO`, `NO_BAY`, `DETERIORATION`, `ROAD_JAM`, `HOSPITAL_SILENT`). Persists `ROAD_JAM` in SQLite. |
| `POST /victims/{id}/triage` | Paramedic START override | Body: `TriageUpdateRequest` (`triage_source=PARAMEDIC` + START vitals). Overrides provisional priority & re-plans. |
| `GET /ambulances` | List ambulances | Returns `Ambulance[]`. |
| `POST /ambulances/{id}/status` | Ambulance lifecycle update | Body: `AmbulanceStatusRequest` (`status`, optional `victim_id`, `lat`, `lng`, `available_at`, `eta_hospital_remaining_min`). |
| `WS /live` | Real-time broadcast | Emits `LiveEvent` JSON (`type`, `timestamp`, `incident_id`, `data_mode`, `payload`). |

## 3. Binding Contract Clarifications
- Missing START inputs never count as normal. Bystander-only victims with unknown vitals are at least `YELLOW`, and `RED` if unresponsive, not breathing normally, or bleeding heavily. Only `PARAMEDIC` with `breathing_after_airway=false` (and `can_walk is not true`) returns `BLACK` (ADR-007).
- `ACCEPT` clears only `no_bay` and `unknown`; `ct_down` and `no_neuro` persist until explicit reset / heartbeat (ADR-006 Option b).
- `NO_BAY` (labelled **`ER LOAD RED (Audited)`** in UI / Telegram demo adapter) sets `free_resus_bays=0`, `er_load=RED`, `status=DIVERT`. Emergency stabilization cannot be refused (ADR-011).
- `UNSTABLE` victims may route to a faster `trauma`-capable stabilization ER (with secondary transfer for definitive care) when definitive care is much farther away (`STABILIZE_TRANSFER_PENALTY_MIN`, default `4.0`). Exact-tie `ALS` prefers `UNSTABLE` over stable `RED`.
- `EN_ROUTE_HOSPITAL` with `eta_hospital_remaining_min < 5.0` locks the hospital (`route_locked=true`), preventing mid-transit auto-reroute even if `CT_DOWN` fires.
- `RED` or `unstable` prefers `ALS`. Fallback to `BLS` if no `ALS` can reach within **8 extra minutes** (configurable heuristic).
- Neuro/CT bottleneck (v1): each extra head-injury victim at the same hospital gets the same `20 min` queue penalty, even if resus bays are free. `ct_available` remains boolean (ADR-003).
- `T06` benchmark: CP-SAT cannot lose on its own proven optimal objective; also report unweighted average time, worst single-victim time, solver runtime, and results under stale/`UNKNOWN` hospital data (including cases where optimal does worse).
