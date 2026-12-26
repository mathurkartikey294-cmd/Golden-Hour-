"""Shared Pydantic v2 schemas for Golden Hour.

Any modification to this file requires approval from all three team members
(Kartikey, Pushpit, and Attishay) in the pull request.

Hard rules reflected here:
- IntakeReport (AI output) MUST NOT carry `priority`, medical advice, or hospital choices.
- First-aid entries store only verified human-sourced text (or `TODO_VERIFIED_TEXT`).
- No Aadhaar, patient names, or permanent patient records.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Priority(str, Enum):
    RED = "RED"
    YELLOW = "YELLOW"
    GREEN = "GREEN"
    BLACK = "BLACK"


class TriageSource(str, Enum):
    BYSTANDER = "BYSTANDER"
    PARAMEDIC = "PARAMEDIC"


class HospitalStatus(str, Enum):
    ACCEPT = "ACCEPT"
    DIVERT = "DIVERT"
    UNKNOWN = "UNKNOWN"


class HospitalRespondAction(str, Enum):
    ACCEPT = "ACCEPT"
    NO_BAY = "NO_BAY"
    CT_DOWN = "CT_DOWN"
    NO_NEURO = "NO_NEURO"


class AmbulanceType(str, Enum):
    BLS = "BLS"
    ALS = "ALS"


class AssignmentStatus(str, Enum):
    ASSIGNED = "ASSIGNED"
    EN_ROUTE_SCENE = "EN_ROUTE_SCENE"
    AT_SCENE = "AT_SCENE"
    EN_ROUTE_HOSPITAL = "EN_ROUTE_HOSPITAL"
    ARRIVED = "ARRIVED"


class IncidentStatus(str, Enum):
    OPEN = "OPEN"
    ACTIVE = "ACTIVE"
    RESOLVED = "RESOLVED"
    SPLIT = "SPLIT"


class ERLoad(str, Enum):
    GREEN = "GREEN"
    AMBER = "AMBER"
    RED = "RED"


class NeuroMode(str, Enum):
    IN_HOUSE = "IN_HOUSE"
    ON_CALL = "ON_CALL"
    UNAVAILABLE = "UNAVAILABLE"


class ChaosEventType(str, Enum):
    CT_DOWN = "CT_DOWN"
    NO_NEURO = "NO_NEURO"
    NO_BAY = "NO_BAY"
    DETERIORATION = "DETERIORATION"
    ROAD_JAM = "ROAD_JAM"
    HOSPITAL_SILENT = "HOSPITAL_SILENT"


class VictimObservation(BaseModel):
    """Structured observation extracted from messy caller input (NO priority)."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(..., description="Anonymous local label, e.g. V1 (never a name).")
    injury_tags: list[str] = Field(default_factory=list)
    can_walk: bool | None = None
    unresponsive: bool | None = None
    abnormal_breathing: bool | None = None
    heavy_bleeding: bool | None = None
    airway_compromised: bool | None = None
    uncontrolled_bleeding: bool | None = None


class IntakeReport(BaseModel):
    """AI extraction output (T08). Explicitly forbids priority / medical advice."""

    model_config = ConfigDict(extra="forbid")

    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    reported_at: datetime
    victim_count: int = Field(..., ge=1)
    observations: list[VictimObservation] = Field(default_factory=list)
    hazards: list[str] = Field(default_factory=list)
    confidence: float = Field(..., ge=0.0, le=1.0)
    raw_text: str | None = None
    direction: str | None = Field(
        default=None,
        description="Optional carriageway/side tag (e.g. NORTHBOUND, SOUTHBOUND, SERVICE_LANE).",
    )


class Victim(BaseModel):
    """Triaged victim entity. `priority` is set only by `backend/app/core/triage.py`."""

    model_config = ConfigDict(extra="forbid")

    id: str
    priority: Priority
    provisional: bool = True
    unstable: bool = False
    injury_tags: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    # Optional START & observation inputs (None means unknown, never normal)
    can_walk: bool | None = None
    breathing_after_airway: bool | None = None
    resp_rate: int | None = Field(default=None, ge=0, le=120)
    radial_pulse_present: bool | None = None
    cap_refill_gt_2s: bool | None = None
    obeys_commands: bool | None = None
    airway_compromised: bool | None = None
    uncontrolled_bleeding: bool | None = None
    triage_source: TriageSource | None = None


class Incident(BaseModel):
    """Merged incident cluster. `victim_count` is max across callers, never summed."""

    model_config = ConfigDict(extra="forbid")

    id: str
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    reported_at: datetime
    victim_count: int = Field(..., ge=1)
    victims: list[Victim] = Field(default_factory=list)
    hazards: list[str] = Field(default_factory=list)
    confidence: float = Field(..., ge=0.0, le=1.0)
    status: IncidentStatus = IncidentStatus.OPEN
    report_count: int = Field(default=1, ge=1)
    count_conflict: bool = False
    parent_incident_id: str | None = None
    direction: str | None = Field(
        default=None,
        description="Optional carriageway/side tag to avoid merging opposite highway lanes.",
    )


class Hospital(BaseModel):
    """Hospital capacity snapshot. Live capacity is SIMULATED until connected."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    capabilities: list[str] = Field(default_factory=list)
    free_resus_bays: int = Field(..., ge=0)
    ct_available: bool = True
    designated: bool = Field(
        default=False,
        description="PM-RAHAT designated flag; tie-breaker only, never above capability.",
    )
    status: HospitalStatus = HospitalStatus.ACCEPT
    updated_at: datetime
    simulated: bool = True
    source_url: str | None = None
    source_date: str | None = None
    er_load: ERLoad = ERLoad.GREEN
    neuro_mode: NeuroMode | None = None
    shift_updated_at: datetime | None = None


class Ambulance(BaseModel):
    """Simulated ambulance unit."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: AmbulanceType
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    available_at: datetime
    simulated: bool = True


class Assignment(BaseModel):
    """Optimizer output linking a victim, ambulance, and hospital."""

    model_config = ConfigDict(extra="forbid")

    victim_id: str
    ambulance_id: str
    hospital_id: str
    eta_scene_min: float = Field(..., ge=0.0)
    drive_min: float = Field(..., ge=0.0)
    queue_min: float = Field(..., ge=0.0)
    total_min: float = Field(..., ge=0.0)
    reason: str
    trip_number: int = Field(default=1, ge=1)
    status: AssignmentStatus = AssignmentStatus.ASSIGNED
    call_hospital: bool = False
    loading_min: float = Field(default=3.0, ge=0.0)
    eta_hospital_remaining_min: float | None = Field(default=None, ge=0.0)
    route_locked: bool = Field(
        default=False,
        description="True when ARRIVED or EN_ROUTE_HOSPITAL within <5 min gate lock.",
    )


# --- API Request / Event Schemas ---


class HospitalRespondRequest(BaseModel):
    """Payload for `POST /hospitals/{id}/respond` (temporary timestamped override)."""

    model_config = ConfigDict(extra="forbid")

    action: HospitalRespondAction
    incident_id: str
    note: str | None = None
    actor_id: str | None = Field(
        default=None,
        description="Optional anonymous shift/role identifier recorded in immutable audit log.",
    )


class HospitalHeartbeatRequest(BaseModel):
    """Payload for `POST /hospitals/{id}/heartbeat` (6-8 hr Shift Readiness Heartbeat)."""

    model_config = ConfigDict(extra="forbid")

    er_load: ERLoad = ERLoad.GREEN
    ct_available: bool = True
    neuro_mode: NeuroMode = NeuroMode.IN_HOUSE
    free_resus_bays: int | None = Field(default=None, ge=0)
    actor_id: str | None = None
    note: str | None = None


class ChaosRequest(BaseModel):
    """Payload for `POST /chaos`."""

    model_config = ConfigDict(extra="forbid")

    event_type: ChaosEventType
    incident_id: str | None = None
    hospital_id: str | None = None
    victim_id: str | None = None
    road_jam_extra_min: float | None = Field(default=None, ge=0.0)
    new_resp_rate: int | None = Field(default=None, ge=0, le=120)
    new_airway_compromised: bool | None = None
    new_uncontrolled_bleeding: bool | None = None


class TriageUpdateRequest(BaseModel):
    """Payload for `POST /victims/{id}/triage` (paramedic START override)."""

    model_config = ConfigDict(extra="forbid")

    triage_source: TriageSource = TriageSource.PARAMEDIC
    can_walk: bool | None = None
    breathing_after_airway: bool | None = None
    resp_rate: int | None = Field(default=None, ge=0, le=120)
    radial_pulse_present: bool | None = None
    cap_refill_gt_2s: bool | None = None
    obeys_commands: bool | None = None
    airway_compromised: bool | None = None
    uncontrolled_bleeding: bool | None = None
    injury_tags: list[str] | None = None


class AmbulanceStatusRequest(BaseModel):
    """Payload for `POST /ambulances/{id}/status`."""

    model_config = ConfigDict(extra="forbid")

    status: AssignmentStatus
    victim_id: str | None = None
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    available_at: datetime | None = None
    eta_hospital_remaining_min: float | None = Field(default=None, ge=0.0)


class SplitIncidentRequest(BaseModel):
    """Payload for `POST /incidents/{id}/split` (Rule 9)."""

    model_config = ConfigDict(extra="forbid")

    victim_ids: list[str] = Field(..., min_length=1)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    reason: str | None = None


class LiveEvent(BaseModel):
    """WebSocket `/live` broadcast envelope."""

    model_config = ConfigDict(extra="forbid")

    type: str
    timestamp: datetime
    incident_id: str | None = None
    data_mode: str = "SIMULATED"
    payload: dict[str, Any] = Field(default_factory=dict)
