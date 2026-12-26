# Shared Contracts & API Specification

Source of truth for data models: [`contracts/schemas.py`](../contracts/schemas.py).
Mock JSON fixtures: [`contracts/examples/`](../contracts/examples/).
Any modification to `contracts/` requires approval from **Kartikey, Pushpit, and Attishay**.

## 1. Core Schemas

### `IntakeReport` (AI Output — `T08`)
AI **never** emits `priority`, `provisional`, medical advice, or hospital choices.
- `lat: float`, `lng: float`, `reported_at: datetime`
- `victim_count: int` (>= 1)
- `observations: list[VictimObservation]` (`label`, `injury_tags[]`, optional raw bystander observations such as `can_walk`, `breathing_after_airway`, `resp_rate`, `radial_pulse_present`, `cap_refill_gt_2s`, `obeys_commands`, `airway_compromised`, `uncontrolled_bleeding`, `unresponsive`, `abnormal_breathing`, `heavy_bleeding`)
- `hazards: list[str]`
- `confidence: float` (`0.0..1.0`)
- `raw_text: str | None`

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

### `Hospital`
- `id: str`, `name: str`
- `lat: float`, `lng: float`
- `capabilities: list[str]` (e.g. `trauma`, `ct`, `neuro`, `ortho`, `burns`, `icu`)
- `free_resus_bays: int` (>= 0)
- `ct_available: bool`
- `designated: bool` (PM-RAHAT flag; tie-breaker only, never overrides medical capability)
- `status: HospitalStatus` (`ACCEPT` | `DIVERT` | `UNKNOWN`)
- `updated_at: datetime`
- Optional metadata: `simulated: bool = true`, `source_url: str | None`, `source_date: str | None`

### `Ambulance`
- `id: str`
- `type: AmbulanceType` (`BLS` | `ALS`)
- `lat: float`, `lng: float`
- `available_at: datetime`
- Optional metadata: `simulated: bool = true`

### `Assignment`
- `victim_id: str`, `ambulance_id: str`, `hospital_id: str`
- `eta_scene_min: float`, `drive_min: float`, `queue_min: float`, `total_min: float`
- `reason: str`
- `trip_number: int` (>= 1; supports second trips)
- `status: AssignmentStatus` (`ASSIGNED` | `EN_ROUTE_SCENE` | `AT_SCENE` | `EN_ROUTE_HOSPITAL` | `ARRIVED`) — `ARRIVED` is never rerouted
- `call_hospital: bool` (`true` when assigned hospital is `UNKNOWN` after 45s silence)
- Optional: `loading_min: float = 3.0`

## 2. REST & WebSocket API
| Endpoint | Purpose | Request / Notes |
|---|---|---|
| `GET /health` | Liveness check | Returns status + `data_mode: "SIMULATED"` |
| `POST /intake` | Submit caller report | Body: `IntakeReport` (or raw text processed via `T08`). Creates/merges `Incident`, runs triage & optimize. |
| `GET /incidents/{id}` | Fetch incident state | Returns `Incident` + current `Assignment[]`. |
| `POST /incidents/{id}/optimize` | Trigger optimizer | Re-runs CP-SAT respecting Rule 5 (`UNSTABLE`), Rule 6 (`UNKNOWN`), Rule 7 (multi-trip), Rule 8 (`>5 min` / capability / deterioration). |
| `POST /incidents/{id}/split` | Dispatcher `SPLIT` (Rule 9) | Body: `SplitIncidentRequest` (`new_victim_ids` or `report_indices`, optional new coords). *(Planned contract addition — confirm with team.)* |
| `POST /hospitals/{id}/respond` | Hospital Telegram / UI action | Body: `HospitalRespondRequest` (`action: ACCEPT \| NO_BAY \| CT_DOWN \| NO_NEURO`, `incident_id`). Applies temporary timestamped override; never edits seed files. |
| `POST /chaos` | Inject demo chaos event | Body: `ChaosRequest` (`CT_DOWN`, `NO_NEURO`, `NO_BAY`, `DETERIORATION`, `ROAD_JAM`, `HOSPITAL_SILENT`). |
| `POST /victims/{id}/triage` | Paramedic START override | Body: `TriageUpdateRequest` (`triage_source=PARAMEDIC` + START vitals). Overrides provisional priority & re-plans. |
| `POST /ambulances/{id}/status` | Ambulance lifecycle update | Body: `AmbulanceStatusRequest` (`status`, optional `lat`, `lng`, `available_at`). |
| `WS /live` | Real-time broadcast | Emits `LiveEvent` JSON (`type`, `timestamp`, `incident_id`, `payload`). |

## 3. Binding Contract Clarifications
- Missing START inputs never count as normal. Bystander-only victims with unknown vitals are at least `YELLOW`, and `RED` if unresponsive, not breathing normally, or bleeding heavily.
- `NO_BAY` sets `free_resus_bays=0`; `CT_DOWN` sets `ct_available=false`; `NO_NEURO` marks `neuro` unavailable. `CT_DOWN` and `NO_NEURO` affect only victims who need them. Overrides clear on a later `ACCEPT` (see ADR-006 in `DECISIONS.md` to review partial-override clearing before `T12`).
- `RED` or `unstable` prefers `ALS`. Fallback to `BLS` if no `ALS` can reach within **8 extra minutes** (configurable heuristic). Never leave a `RED` victim waiting only for `ALS`.
- Neuro/CT bottleneck (v1): each extra head-injury victim at the same hospital gets the same `20 min` queue penalty, even if resus bays are free. `ct_available` remains boolean.
- `T06` benchmark: CP-SAT cannot lose on its own proven optimal objective; also report unweighted average time, worst single-victim time, solver runtime, and results under stale/`UNKNOWN` hospital data (including cases where optimal does worse).
