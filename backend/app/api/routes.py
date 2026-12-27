"""FastAPI REST & WebSocket routes (T05, T07).

Owner: Pushpit.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import JSONResponse

from backend.app.alerts.notifier import (
    MultiAgencyNotifier,
    build_incident_replay,
    should_alert_fire,
)
from backend.app.api.auth import (
    AuthManager,
    AuthPrincipal,
    Role,
    SlidingWindowRateLimiter,
    extract_principal_from_request,
)
from backend.app.api.ws import LiveConnectionManager, build_live_event
from backend.app.ai.first_aid import (
    get_first_aid_card,
    get_first_aid_cards,
    list_supported_tags,
)
from backend.app.ai.hazard import (
    ALLOWED_PHOTO_HAZARDS_SET,
    analyze_photo_hazards,
)
from backend.app.ai.intake import ButtonFallbackInput, extract_intake_from_text
from backend.app.ai.voice import process_voice_intake
from backend.app.core.state import OptimizerFn, StateStore, default_optimize
from pydantic import BaseModel, ConfigDict, Field
from contracts.schemas import (
    AmbulanceStatusRequest,
    ChaosEventType,
    ChaosRequest,
    HospitalHeartbeatRequest,
    HospitalRespondAction,
    HospitalRespondRequest,
    IncidentStatus,
    IntakeReport,
    Priority,
    SplitIncidentRequest,
    TriageSource,
    TriageUpdateRequest,
)

_DEFAULT_CHAOS_ROAD_JAM_MIN = 20.0


class TextIntakeRequest(BaseModel):
    """Free-text Hinglish/English/Hindi intake request routed through `T08`."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(default="", max_length=4000)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    direction: str | None = Field(default=None, max_length=32)
    victim_count: int | None = Field(default=None, ge=1, le=50)
    injury_tags: list[str] = Field(default_factory=list, max_length=20)
    hazards: list[str] = Field(default_factory=list, max_length=20)
    can_walk: bool | None = None
    unresponsive: bool | None = None
    abnormal_breathing: bool | None = None
    heavy_bleeding: bool | None = None
    airway_compromised: bool | None = None
    uncontrolled_bleeding: bool | None = None


class VoiceIntakeRequest(BaseModel):
    """Voice-to-IntakeReport request routed through `T22` with text/button fallback."""

    model_config = ConfigDict(extra="forbid")

    audio_base64: str | None = Field(default=None, max_length=15_000_000)
    mime_type: str = Field(default="audio/wav", max_length=100)
    fallback_text: str = Field(default="", max_length=4000)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    direction: str | None = None
    victim_count: int | None = Field(default=None, ge=1, le=50)
    injury_tags: list[str] = Field(default_factory=list)
    hazards: list[str] = Field(default_factory=list)
    can_walk: bool | None = None
    unresponsive: bool | None = None
    abnormal_breathing: bool | None = None
    heavy_bleeding: bool | None = None
    airway_compromised: bool | None = None
    uncontrolled_bleeding: bool | None = None


class HazardAnalyzeRequest(BaseModel):
    """Non-diagnostic photo hazard analysis request (`T24`; never auto-updates incident)."""

    model_config = ConfigDict(extra="forbid")

    image_base64: str = Field(..., min_length=1, max_length=7_500_000)


class ConfirmHazardsRequest(BaseModel):
    """Explicit dispatcher confirmation merging scene hazards onto an incident (`T24`)."""

    model_config = ConfigDict(extra="forbid")

    hazards: list[str] = Field(..., min_length=1, max_length=4)


class LoginRequest(BaseModel):
    """Credentials for `POST /auth/login` (T18)."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


@dataclass
class AppServices:
    """Container attached to `app.state.services` for clean DI and T12 integration."""

    store: StateStore
    ws_manager: LiveConnectionManager
    optimizer_fn: OptimizerFn = default_optimize
    auth: AuthManager | None = None
    intake_limiter: SlidingWindowRateLimiter | None = None

    async def emit_event(
        self,
        event_type: str,
        *,
        incident_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        event = build_live_event(
            event_type,
            incident_id=incident_id,
            payload=payload,
            data_mode=self.store.config.data_mode,
        )
        self.store.record_event(event)
        await self.ws_manager.broadcast(event)

    async def mark_hospital_unknown_and_replan(
        self,
        hospital_id: str,
        incident_id: str,
        note: str = "No response within 45s — call hospital",
    ) -> dict[str, Any]:
        """Mark silent hospital UNKNOWN (never FULL), flag call_hospital, and re-plan."""
        hospital, override = self.store.mark_hospital_unknown(hospital_id, incident_id, note=note)
        incident, assignments, rerouted = self.store.reoptimize_incident(
            incident_id,
            optimizer_fn=self.optimizer_fn,
        )
        await self.emit_event(
            "HOSPITAL_UNKNOWN",
            incident_id=incident.id,
            payload={
                "hospital_id": hospital_id,
                "status": hospital.status.value,
                "call_hospital": True,
                "message": "call hospital",
                "note": note,
            },
        )
        await self.emit_event(
            "PLAN_UPDATED",
            incident_id=incident.id,
            payload={
                "reason": "hospital_unknown_timeout",
                "hospital_id": hospital_id,
                "call_hospital": True,
                "rerouted_victims": rerouted,
            },
        )
        return {
            "hospital": hospital.model_dump(mode="json"),
            "override": override.to_dict(),
            "incident_id": incident.id,
            "assignments": [a.model_dump(mode="json") for a in assignments],
            "rerouted_victims": rerouted,
        }


def _get_services(request: Request) -> AppServices:
    return request.app.state.services


def _client_key(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


def _enforce_intake_rate_limit(request: Request, services: AppServices) -> None:
    limiter = services.intake_limiter
    if limiter is None:
        return
    allowed, retry_after = limiter.check(_client_key(request))
    if not allowed:
        services.store.record_override_audit(
            hospital_id="SYSTEM",
            action="RATE_LIMIT_BLOCKED",
            incident_id=None,
            actor_id=_client_key(request),
            note=f"path={request.url.path}",
            payload={"retry_after_sec": retry_after},
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Public intake rate limit exceeded. Try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )


def _require_roles(
    request: Request,
    services: AppServices,
    allowed_roles: set[Role],
    *,
    hospital_id: str | None = None,
    ambulance_id: str | None = None,
) -> AuthPrincipal:
    auth = services.auth
    if auth is None or not auth.enabled:
        return AuthPrincipal(actor_id="dev_mode", role=Role.DISPATCHER, authenticated=False)

    principal = extract_principal_from_request(auth, request)
    if principal.role not in allowed_roles:
        services.store.record_override_audit(
            hospital_id=hospital_id or "SYSTEM",
            action="AUTH_DENIED",
            incident_id=None,
            actor_id=principal.actor_id,
            note=f"role={principal.role.value};path={request.url.path}",
            payload={"allowed_roles": sorted(r.value for r in allowed_roles)},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Role '{principal.role.value}' is not authorized for this action.",
        )

    if (
        principal.role == Role.HOSPITAL
        and hospital_id is not None
        and (not principal.hospital_id or principal.hospital_id != hospital_id)
    ):
        services.store.record_override_audit(
            hospital_id=hospital_id,
            action="AUTH_DENIED",
            incident_id=None,
            actor_id=principal.actor_id,
            note=f"hospital_scope_mismatch:{principal.hospital_id}!={hospital_id}",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Hospital token scoped to '{principal.hospital_id}' cannot act on '{hospital_id}'.",
        )

    if (
        principal.role == Role.CREW
        and ambulance_id is not None
        and (not principal.ambulance_id or principal.ambulance_id != ambulance_id)
    ):
        services.store.record_override_audit(
            hospital_id="SYSTEM",
            action="AUTH_DENIED",
            incident_id=None,
            actor_id=principal.actor_id,
            note=f"ambulance_scope_mismatch:{principal.ambulance_id}!={ambulance_id}",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Crew token scoped to '{principal.ambulance_id}' cannot update '{ambulance_id}'.",
        )
    return principal


router = APIRouter()


@router.post("/auth/login")
def login(body: LoginRequest, request: Request) -> dict[str, Any]:
    """Issue a signed expiring bearer token for DISPATCHER, CREW, or HOSPITAL (T18)."""
    services = _get_services(request)
    _enforce_intake_rate_limit(request, services)
    auth = services.auth
    if auth is None or not auth.enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Authentication is disabled (set AUTH_ENABLED=true).",
        )
    principal = auth.authenticate(body.username, body.password)
    if principal is None:
        safe_actor = "redacted" if any(ch.isdigit() for ch in body.username) and len(body.username) >= 8 else body.username[:64]
        services.store.record_override_audit(
            hospital_id="SYSTEM",
            action="AUTH_LOGIN_FAILED",
            incident_id=None,
            actor_id=safe_actor,
            note=f"client={_client_key(request)}",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )
    token = auth.issue_token(principal)
    services.store.record_override_audit(
        hospital_id=principal.hospital_id or "SYSTEM",
        action="AUTH_LOGIN_OK",
        incident_id=None,
        actor_id=principal.actor_id,
        note=f"role={principal.role.value}",
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "actor_id": principal.actor_id,
        "role": principal.role.value,
        "hospital_id": principal.hospital_id,
        "ambulance_id": principal.ambulance_id,
        "expires_in_sec": auth.token_ttl_sec,
    }


@router.get("/auth/me")
def get_me(request: Request) -> dict[str, Any]:
    services = _get_services(request)
    principal = _require_roles(request, services, {Role.DISPATCHER, Role.CREW, Role.HOSPITAL})
    return {
        "actor_id": principal.actor_id,
        "role": principal.role.value,
        "hospital_id": principal.hospital_id,
        "ambulance_id": principal.ambulance_id,
        "authenticated": principal.authenticated,
    }


@router.get("/health")
def health(request: Request) -> dict[str, str]:
    services = _get_services(request)
    return {"status": "ok", "data_mode": services.store.config.data_mode}


@router.post("/intake", status_code=status.HTTP_201_CREATED)
async def submit_intake(report: IntakeReport, request: Request) -> JSONResponse:
    services = _get_services(request)
    _enforce_intake_rate_limit(request, services)
    incident, merged = services.store.ingest_intake(report)
    incident, assignments, rerouted = services.store.reoptimize_incident(
        incident.id,
        optimizer_fn=services.optimizer_fn,
    )
    if merged:
        await services.emit_event(
            "INCIDENT_MERGED",
            incident_id=incident.id,
            payload={
                "victim_count": incident.victim_count,
                "report_count": incident.report_count,
                "count_conflict": incident.count_conflict,
                "hazards": incident.hazards,
                "direction": incident.direction,
            },
        )
        plan_reason = "duplicate_report_merged"
        http_status = status.HTTP_200_OK
    else:
        await services.emit_event(
            "INCIDENT_CREATED",
            incident_id=incident.id,
            payload={
                "victim_count": incident.victim_count,
                "hazards": incident.hazards,
                "direction": incident.direction,
                "provisional": True,
            },
        )
        plan_reason = "initial_intake"
        http_status = status.HTTP_201_CREATED

    await services.emit_event(
        "PLAN_UPDATED",
        incident_id=incident.id,
        payload={
            "reason": plan_reason,
            "assignment_count": len(assignments),
            "rerouted_victims": rerouted,
        },
    )
    return JSONResponse(
        status_code=http_status,
        content={
            "incident": incident.model_dump(mode="json"),
            "assignments": [a.model_dump(mode="json") for a in assignments],
            "merged": merged,
        },
    )


@router.post("/intake/text", status_code=status.HTTP_201_CREATED)
async def submit_intake_text(body: TextIntakeRequest, request: Request) -> JSONResponse:
    """Extract `IntakeReport` via `T08` (Gemini + button fallback), dedup, triage, and optimize."""
    services = _get_services(request)
    _enforce_intake_rate_limit(request, services)
    buttons = ButtonFallbackInput(
        victim_count=body.victim_count,
        injury_tags=tuple(body.injury_tags),
        hazards=tuple(body.hazards),
        can_walk=body.can_walk,
        unresponsive=body.unresponsive,
        abnormal_breathing=body.abnormal_breathing,
        heavy_bleeding=body.heavy_bleeding,
        airway_compromised=body.airway_compromised,
        uncontrolled_bleeding=body.uncontrolled_bleeding,
    )
    extracted = extract_intake_from_text(
        body.text,
        lat=body.lat,
        lng=body.lng,
        buttons=buttons,
    )
    report = (
        extracted.report.model_copy(update={"direction": body.direction})
        if body.direction is not None
        else extracted.report
    )
    incident, merged = services.store.ingest_intake(report)
    incident, assignments, rerouted = services.store.reoptimize_incident(
        incident.id,
        optimizer_fn=services.optimizer_fn,
    )
    if merged:
        await services.emit_event(
            "INCIDENT_MERGED",
            incident_id=incident.id,
            payload={
                "victim_count": incident.victim_count,
                "report_count": incident.report_count,
                "count_conflict": incident.count_conflict,
                "hazards": incident.hazards,
                "direction": incident.direction,
                "used_fallback": extracted.used_fallback,
            },
        )
        plan_reason = "duplicate_report_merged"
        http_status = status.HTTP_200_OK
    else:
        await services.emit_event(
            "INCIDENT_CREATED",
            incident_id=incident.id,
            payload={
                "victim_count": incident.victim_count,
                "hazards": incident.hazards,
                "direction": incident.direction,
                "provisional": True,
                "used_fallback": extracted.used_fallback,
            },
        )
        plan_reason = "initial_text_intake"
        http_status = status.HTTP_201_CREATED

    await services.emit_event(
        "PLAN_UPDATED",
        incident_id=incident.id,
        payload={
            "reason": plan_reason,
            "assignment_count": len(assignments),
            "rerouted_victims": rerouted,
        },
    )
    return JSONResponse(
        status_code=http_status,
        content={
            "incident": incident.model_dump(mode="json"),
            "assignments": [a.model_dump(mode="json") for a in assignments],
            "merged": merged,
            "used_fallback": extracted.used_fallback,
            "model_used": extracted.model_used,
            "follow_up_questions": extracted.follow_up_questions,
        },
    )


@router.post("/intake/voice", status_code=status.HTTP_201_CREATED)
async def submit_intake_voice(body: VoiceIntakeRequest, request: Request) -> JSONResponse:
    """Transcribe Hinglish/Hindi/English audio (`T22`) with text/button fallback and optimize."""
    services = _get_services(request)
    _enforce_intake_rate_limit(request, services)
    buttons = ButtonFallbackInput(
        victim_count=body.victim_count,
        injury_tags=tuple(body.injury_tags),
        hazards=tuple(body.hazards),
        can_walk=body.can_walk,
        unresponsive=body.unresponsive,
        abnormal_breathing=body.abnormal_breathing,
        heavy_bleeding=body.heavy_bleeding,
        airway_compromised=body.airway_compromised,
        uncontrolled_bleeding=body.uncontrolled_bleeding,
    )
    voice_res = process_voice_intake(
        audio_base64=body.audio_base64,
        mime_type=body.mime_type,
        fallback_text=body.fallback_text,
        lat=body.lat,
        lng=body.lng,
        buttons=buttons,
    )
    extracted = voice_res.extraction
    report = (
        extracted.report.model_copy(update={"direction": body.direction})
        if body.direction is not None
        else extracted.report
    )
    incident, merged = services.store.ingest_intake(report)
    incident, assignments, rerouted = services.store.reoptimize_incident(
        incident.id,
        optimizer_fn=services.optimizer_fn,
    )
    if merged:
        await services.emit_event(
            "INCIDENT_MERGED",
            incident_id=incident.id,
            payload={
                "victim_count": incident.victim_count,
                "report_count": incident.report_count,
                "count_conflict": incident.count_conflict,
                "hazards": incident.hazards,
                "direction": incident.direction,
                "used_voice_fallback": voice_res.used_voice_fallback,
            },
        )
        plan_reason = "duplicate_voice_report_merged"
        http_status = status.HTTP_200_OK
    else:
        await services.emit_event(
            "INCIDENT_CREATED",
            incident_id=incident.id,
            payload={
                "victim_count": incident.victim_count,
                "hazards": incident.hazards,
                "direction": incident.direction,
                "provisional": True,
                "used_voice_fallback": voice_res.used_voice_fallback,
            },
        )
        plan_reason = "initial_voice_intake"
        http_status = status.HTTP_201_CREATED

    await services.emit_event(
        "PLAN_UPDATED",
        incident_id=incident.id,
        payload={
            "reason": plan_reason,
            "assignment_count": len(assignments),
            "rerouted_victims": rerouted,
        },
    )
    return JSONResponse(
        status_code=http_status,
        content={
            "incident": incident.model_dump(mode="json"),
            "assignments": [a.model_dump(mode="json") for a in assignments],
            "merged": merged,
            "transcript": voice_res.transcript,
            "transcription_provider": voice_res.transcription_provider,
            "used_voice_fallback": voice_res.used_voice_fallback,
            "media_deleted": voice_res.media_deleted,
            "voice_error": voice_res.voice_error,
            "warnings": voice_res.warnings,
            "used_fallback": extracted.used_fallback,
            "model_used": extracted.model_used,
            "follow_up_questions": extracted.follow_up_questions,
        },
    )


@router.post("/hazards/analyze")
def analyze_hazards(body: HazardAnalyzeRequest, request: Request) -> dict[str, Any]:
    """Analyze a scene photo for 4 non-diagnostic hazards (`T24`); discards media immediately."""
    services = _get_services(request)
    _enforce_intake_rate_limit(request, services)
    return analyze_photo_hazards(body.image_base64).to_dict()


@router.post("/incidents/{incident_id}/hazards/confirm")
async def confirm_incident_hazards(
    incident_id: str,
    body: ConfirmHazardsRequest,
    request: Request,
) -> dict[str, Any]:
    """Merge dispatcher-confirmed non-diagnostic hazards onto an incident (`T24`)."""
    services = _get_services(request)
    principal = _require_roles(request, services, {Role.DISPATCHER})
    normalized = [h.strip().lower() for h in body.hazards if h.strip()]
    invalid = [h for h in normalized if h not in ALLOWED_PHOTO_HAZARDS_SET]
    if not normalized or invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Only allowed scene hazards can be confirmed: {sorted(ALLOWED_PHOTO_HAZARDS_SET)}.",
        )
    try:
        incident = services.store.add_confirmed_hazards(
            incident_id,
            normalized,
            actor_id=principal.actor_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await services.emit_event(
        "HAZARDS_CONFIRMED",
        incident_id=incident.id,
        payload={
            "hazards": normalized,
            "actor_id": principal.actor_id,
        },
    )
    return {
        "incident": incident.model_dump(mode="json"),
        "fire_alert_rule": should_alert_fire(incident),
    }


_REPO_ROOT = Path(__file__).resolve().parents[3]


@router.get("/benchmarks/summary")
def get_benchmarks_summary() -> dict[str, Any]:
    """Serve verified T06 & T17 simulated benchmark summaries for the Replay Dashboard (T25)."""
    t06_path = _REPO_ROOT / "sim" / "report.json"
    t17_path = _REPO_ROOT / "sim" / "stress_report.json"
    t06_summary: dict[str, Any] | None = None
    t17_summary: dict[str, Any] | None = None
    if t06_path.is_file():
        try:
            t06_raw = json.loads(t06_path.read_text(encoding="utf-8"))
            t06_summary = {
                "metadata": t06_raw.get("metadata", {}),
                "all_scenarios": t06_raw.get("all_scenarios", {}),
            }
        except (OSError, ValueError):
            t06_summary = None
    if t17_path.is_file():
        try:
            t17_raw = json.loads(t17_path.read_text(encoding="utf-8"))
            t17_summary = {
                "metadata": t17_raw.get("metadata", {}),
                "modes": t17_raw.get("modes", []),
                "findings": t17_raw.get("findings", []),
            }
        except (OSError, ValueError):
            t17_summary = None
    return {
        "data_mode": "SIMULATED",
        "t06": t06_summary,
        "t17": t17_summary,
    }


@router.get("/incidents")
def list_incidents(request: Request) -> list[dict[str, Any]]:
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER, Role.CREW, Role.HOSPITAL})
    return [inc.model_dump(mode="json") for inc in services.store.list_incidents()]


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: str, request: Request) -> dict[str, Any]:
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER, Role.CREW, Role.HOSPITAL})
    try:
        incident = services.store.get_incident(incident_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    assignments = services.store.get_assignments(incident_id)
    return {
        "incident": incident.model_dump(mode="json"),
        "assignments": [a.model_dump(mode="json") for a in assignments],
    }


@router.post("/incidents/{incident_id}/optimize")
async def optimize_incident_route(incident_id: str, request: Request) -> dict[str, Any]:
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER})
    try:
        incident, assignments, rerouted = services.store.reoptimize_incident(
            incident_id,
            optimizer_fn=services.optimizer_fn,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    await services.emit_event(
        "PLAN_UPDATED",
        incident_id=incident.id,
        payload={
            "reason": "manual_optimize",
            "rerouted_victims": rerouted,
            "assignment_count": len(assignments),
        },
    )
    return {
        "incident": incident.model_dump(mode="json"),
        "assignments": [a.model_dump(mode="json") for a in assignments],
        "rerouted_victims": rerouted,
    }


@router.post("/incidents/{incident_id}/split")
async def split_incident(
    incident_id: str,
    body: SplitIncidentRequest,
    request: Request,
) -> dict[str, Any]:
    """Dispatcher SPLIT (Rule 9): move selected victims into a new child incident."""
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER})
    try:
        parent, child, moved_ids = services.store.split_incident(incident_id, body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    parent, parent_assignments, parent_rerouted = services.store.reoptimize_incident(
        parent.id,
        optimizer_fn=services.optimizer_fn,
    )
    child, child_assignments, _ = services.store.reoptimize_incident(
        child.id,
        optimizer_fn=services.optimizer_fn,
    )

    await services.emit_event(
        "INCIDENT_SPLIT",
        incident_id=parent.id,
        payload={
            "parent_incident_id": parent.id,
            "child_incident_id": child.id,
            "moved_victim_ids": moved_ids,
            "reason": body.reason,
        },
    )
    await services.emit_event(
        "PLAN_UPDATED",
        incident_id=parent.id,
        payload={
            "reason": "incident_split_parent",
            "child_incident_id": child.id,
            "rerouted_victims": parent_rerouted,
        },
    )
    await services.emit_event(
        "PLAN_UPDATED",
        incident_id=child.id,
        payload={
            "reason": "incident_split_child",
            "parent_incident_id": parent.id,
            "assignment_count": len(child_assignments),
        },
    )
    return {
        "parent_incident": parent.model_dump(mode="json"),
        "parent_assignments": [a.model_dump(mode="json") for a in parent_assignments],
        "child_incident": child.model_dump(mode="json"),
        "child_assignments": [a.model_dump(mode="json") for a in child_assignments],
        "moved_victim_ids": moved_ids,
    }


@router.get("/hospitals")
def list_hospitals(request: Request) -> list[dict[str, Any]]:
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER, Role.CREW, Role.HOSPITAL})
    return [h.model_dump(mode="json") for h in services.store.list_hospitals()]


@router.post("/hospitals/{hospital_id}/respond")
async def hospital_respond(
    hospital_id: str,
    body: HospitalRespondRequest,
    request: Request,
) -> dict[str, Any]:
    services = _get_services(request)
    principal = _require_roles(
        request,
        services,
        {Role.HOSPITAL, Role.DISPATCHER},
        hospital_id=hospital_id,
    )
    effective_actor = principal.actor_id if principal.authenticated else body.actor_id
    try:
        services.store.get_incident(body.incident_id)
        hospital, override = services.store.apply_hospital_action(
            hospital_id,
            HospitalRespondAction(body.action),
            body.incident_id,
            note=body.note,
            actor_id=effective_actor,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    incident, assignments, rerouted = services.store.reoptimize_incident(
        body.incident_id,
        optimizer_fn=services.optimizer_fn,
    )
    await services.emit_event(
        "HOSPITAL_UPDATED",
        incident_id=incident.id,
        payload={
            "hospital_id": hospital.id,
            "action": body.action.value,
            "status": hospital.status.value,
            "free_resus_bays": hospital.free_resus_bays,
            "ct_available": hospital.ct_available,
            "capabilities": hospital.capabilities,
            "override": override.to_dict(),
        },
    )
    await services.emit_event(
        "PLAN_UPDATED",
        incident_id=incident.id,
        payload={
            "reason": f"hospital_{body.action.value.lower()}",
            "hospital_id": hospital.id,
            "rerouted_victims": rerouted,
        },
    )
    return {
        "hospital": hospital.model_dump(mode="json"),
        "override": override.to_dict(),
        "incident_id": incident.id,
        "assignments": [a.model_dump(mode="json") for a in assignments],
        "rerouted_victims": rerouted,
    }


@router.post("/hospitals/{hospital_id}/heartbeat")
async def hospital_heartbeat(
    hospital_id: str,
    body: HospitalHeartbeatRequest,
    request: Request,
) -> dict[str, Any]:
    """6-8 hr Shift Readiness Heartbeat (ADR-011): baseline ER load, CT, neuro mode."""
    services = _get_services(request)
    principal = _require_roles(
        request,
        services,
        {Role.HOSPITAL, Role.DISPATCHER},
        hospital_id=hospital_id,
    )
    effective_body = (
        body.model_copy(update={"actor_id": principal.actor_id})
        if principal.authenticated
        else body
    )
    try:
        hospital, override = services.store.apply_shift_heartbeat(hospital_id, effective_body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    await services.emit_event(
        "HOSPITAL_UPDATED",
        incident_id=None,
        payload={
            "hospital_id": hospital.id,
            "action": "SHIFT_HEARTBEAT",
            "er_load": hospital.er_load.value,
            "ct_available": hospital.ct_available,
            "neuro_mode": hospital.neuro_mode.value if hospital.neuro_mode else None,
            "free_resus_bays": hospital.free_resus_bays,
            "shift_updated_at": (
                hospital.shift_updated_at.isoformat() if hospital.shift_updated_at else None
            ),
            "override": override.to_dict(),
        },
    )
    affected_ids = [
        inc.id
        for inc in services.store.list_incidents()
        if inc.status in {IncidentStatus.OPEN, IncidentStatus.ACTIVE}
    ]
    all_rerouted: list[str] = []
    for inc_id in affected_ids:
        _, _, rerouted = services.store.reoptimize_incident(
            inc_id,
            optimizer_fn=services.optimizer_fn,
        )
        all_rerouted.extend(rerouted)
        await services.emit_event(
            "PLAN_UPDATED",
            incident_id=inc_id,
            payload={
                "reason": "shift_heartbeat",
                "hospital_id": hospital.id,
                "rerouted_victims": rerouted,
            },
        )
    return {
        "hospital": hospital.model_dump(mode="json"),
        "override": override.to_dict(),
        "affected_incidents": affected_ids,
        "rerouted_victims": all_rerouted,
    }


@router.get("/audit/overrides")
def get_override_audit(
    request: Request,
    hospital_id: str | None = None,
) -> dict[str, Any]:
    """Immutable surge/fault/heartbeat audit log for 112 / CMO anti-dumping oversight."""
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER})
    return {
        "entries": services.store.list_override_audit(hospital_id=hospital_id),
        "summary_by_hospital": services.store.get_override_summary(),
    }


@router.get("/ambulances")
def list_ambulances(request: Request) -> list[dict[str, Any]]:
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER, Role.CREW, Role.HOSPITAL})
    return [a.model_dump(mode="json") for a in services.store.list_ambulances()]


@router.post("/ambulances/{ambulance_id}/status")
async def update_ambulance_status(
    ambulance_id: str,
    body: AmbulanceStatusRequest,
    request: Request,
) -> dict[str, Any]:
    services = _get_services(request)
    _require_roles(
        request,
        services,
        {Role.CREW, Role.DISPATCHER},
        ambulance_id=ambulance_id,
    )
    try:
        amb, assignment = services.store.update_ambulance_status(ambulance_id, body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    incident_id: str | None = None
    if assignment is not None:
        try:
            _, incident_id = services.store.get_victim(assignment.victim_id)
        except KeyError:
            incident_id = None

    await services.emit_event(
        "AMBULANCE_UPDATED",
        incident_id=incident_id,
        payload={
            "ambulance_id": amb.id,
            "status": body.status.value,
            "victim_id": assignment.victim_id if assignment else None,
            "lat": amb.lat,
            "lng": amb.lng,
            "route_locked": assignment.route_locked if assignment else False,
        },
    )
    return {
        "ambulance": amb.model_dump(mode="json"),
        "assignment": assignment.model_dump(mode="json") if assignment else None,
    }


@router.post("/victims/{victim_id}/triage")
async def update_victim_triage(
    victim_id: str,
    body: TriageUpdateRequest,
    request: Request,
) -> dict[str, Any]:
    services = _get_services(request)
    principal = _require_roles(request, services, {Role.CREW, Role.DISPATCHER})
    try:
        prev_victim, victim_inc_id = services.store.get_victim(victim_id)
        if principal.role == Role.CREW:
            inc_assignments = services.store.get_assignments(victim_inc_id)
            assigned = next((a for a in inc_assignments if a.victim_id == victim_id), None)
            if assigned is not None and assigned.ambulance_id != principal.ambulance_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Crew token cannot triage a victim assigned to another ambulance.",
                )
        victim, incident = services.store.update_victim_triage(victim_id, body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    rank = {Priority.RED: 0, Priority.YELLOW: 1, Priority.GREEN: 2, Priority.BLACK: 3}
    deteriorated = rank[victim.priority] < rank[prev_victim.priority] or (
        victim.unstable and not prev_victim.unstable
    )

    force = {victim.id} if deteriorated else set()
    incident, assignments, rerouted = services.store.reoptimize_incident(
        incident.id,
        optimizer_fn=services.optimizer_fn,
        force_reevaluate_victims=force,
    )
    await services.emit_event(
        "TRIAGE_UPDATED",
        incident_id=incident.id,
        payload={
            "victim_id": victim.id,
            "priority": victim.priority.value,
            "provisional": victim.provisional,
            "unstable": victim.unstable,
            "deteriorated": deteriorated,
            "triage_source": victim.triage_source.value if victim.triage_source else None,
        },
    )
    await services.emit_event(
        "PLAN_UPDATED",
        incident_id=incident.id,
        payload={
            "reason": "victim_triage_update",
            "victim_id": victim.id,
            "rerouted_victims": rerouted,
        },
    )
    return {
        "victim": victim.model_dump(mode="json"),
        "incident_id": incident.id,
        "assignments": [a.model_dump(mode="json") for a in assignments],
        "rerouted_victims": rerouted,
    }


def _target_incident_ids(store: StateStore, incident_id: str | None) -> list[str]:
    if incident_id is not None:
        store.get_incident(incident_id)
        return [incident_id]
    return [
        inc.id
        for inc in store.list_incidents()
        if inc.status in {IncidentStatus.OPEN, IncidentStatus.ACTIVE}
    ]


@router.post("/chaos")
async def inject_chaos(body: ChaosRequest, request: Request) -> dict[str, Any]:
    """Inject simulated chaos events (T07) and automatically re-optimize affected incidents."""
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER})
    store = services.store
    event_type = body.event_type

    hospital_payload: dict[str, Any] | None = None
    victim_payload: dict[str, Any] | None = None
    road_jam_extra_min: float | None = None
    force_by_incident: dict[str, set[str]] = {}

    try:
        if event_type in {
            ChaosEventType.CT_DOWN,
            ChaosEventType.NO_NEURO,
            ChaosEventType.NO_BAY,
            ChaosEventType.HOSPITAL_SILENT,
        }:
            if not body.hospital_id:
                raise HTTPException(
                    status_code=400,
                    detail=f"hospital_id is required for chaos event {event_type.value}.",
                )
            affected_ids = _target_incident_ids(store, body.incident_id)
            audit_inc_id = body.incident_id or (affected_ids[0] if affected_ids else "CHAOS")

            if event_type == ChaosEventType.HOSPITAL_SILENT:
                hospital, override = store.mark_hospital_unknown(
                    body.hospital_id,
                    audit_inc_id,
                    note="chaos:HOSPITAL_SILENT — call hospital",
                )
                hospital_payload = hospital.model_dump(mode="json")
                await services.emit_event(
                    "HOSPITAL_UNKNOWN",
                    incident_id=body.incident_id,
                    payload={
                        "hospital_id": hospital.id,
                        "status": hospital.status.value,
                        "call_hospital": True,
                        "message": "call hospital",
                        "override": override.to_dict(),
                    },
                )
            else:
                action = HospitalRespondAction(event_type.value)
                hospital, override = store.apply_hospital_action(
                    body.hospital_id,
                    action,
                    audit_inc_id,
                    note=f"chaos:{event_type.value}",
                    actor_id="chaos",
                )
                hospital_payload = hospital.model_dump(mode="json")
                await services.emit_event(
                    "HOSPITAL_UPDATED",
                    incident_id=body.incident_id,
                    payload={
                        "hospital_id": hospital.id,
                        "action": action.value,
                        "status": hospital.status.value,
                        "free_resus_bays": hospital.free_resus_bays,
                        "ct_available": hospital.ct_available,
                        "capabilities": hospital.capabilities,
                        "override": override.to_dict(),
                    },
                )

        elif event_type == ChaosEventType.DETERIORATION:
            if not body.victim_id:
                raise HTTPException(
                    status_code=400,
                    detail="victim_id is required for chaos event DETERIORATION.",
                )
            if (
                body.new_resp_rate is None
                and body.new_airway_compromised is None
                and body.new_uncontrolled_bleeding is None
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Provide at least one deterioration field (new_resp_rate, new_airway_compromised, or new_uncontrolled_bleeding).",
                )
            prev_victim, victim_inc_id = store.get_victim(body.victim_id)
            if body.incident_id is not None and body.incident_id != victim_inc_id:
                raise HTTPException(
                    status_code=400,
                    detail=f"Victim '{body.victim_id}' belongs to '{victim_inc_id}', not '{body.incident_id}'.",
                )
            update_req = TriageUpdateRequest(
                triage_source=prev_victim.triage_source or TriageSource.BYSTANDER,
                resp_rate=body.new_resp_rate,
                airway_compromised=body.new_airway_compromised,
                uncontrolled_bleeding=body.new_uncontrolled_bleeding,
            )
            victim, inc = store.update_victim_triage(body.victim_id, update_req)
            victim_payload = victim.model_dump(mode="json")
            affected_ids = [inc.id]
            force_by_incident[inc.id] = {victim.id}
            await services.emit_event(
                "TRIAGE_UPDATED",
                incident_id=inc.id,
                payload={
                    "victim_id": victim.id,
                    "priority": victim.priority.value,
                    "provisional": victim.provisional,
                    "unstable": victim.unstable,
                    "deteriorated": True,
                    "triage_source": victim.triage_source.value if victim.triage_source else None,
                },
            )

        elif event_type == ChaosEventType.ROAD_JAM:
            if not body.hospital_id:
                raise HTTPException(
                    status_code=400,
                    detail="hospital_id is required for chaos event ROAD_JAM.",
                )
            affected_ids = _target_incident_ids(store, body.incident_id)
            road_jam_extra_min = (
                body.road_jam_extra_min
                if body.road_jam_extra_min is not None
                else _DEFAULT_CHAOS_ROAD_JAM_MIN
            )
            store.set_road_jam(
                body.hospital_id,
                road_jam_extra_min,
                incident_id=body.incident_id,
            )
            store.record_override_audit(
                hospital_id=body.hospital_id,
                action="ROAD_JAM",
                incident_id=body.incident_id,
                actor_id="chaos",
                note=f"chaos:ROAD_JAM (+{road_jam_extra_min:g} min)",
                payload={"road_jam_extra_min": road_jam_extra_min},
            )
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported chaos event: {event_type}")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    all_assignments: dict[str, list[dict[str, Any]]] = {}
    all_rerouted: list[str] = []
    for inc_id in affected_ids:
        _, assignments, rerouted = store.reoptimize_incident(
            inc_id,
            optimizer_fn=services.optimizer_fn,
            force_reevaluate_victims=force_by_incident.get(inc_id),
        )
        all_assignments[inc_id] = [a.model_dump(mode="json") for a in assignments]
        all_rerouted.extend(rerouted)
        await services.emit_event(
            "PLAN_UPDATED",
            incident_id=inc_id,
            payload={
                "reason": f"chaos_{event_type.value.lower()}",
                "hospital_id": body.hospital_id,
                "victim_id": body.victim_id,
                "road_jam_extra_min": road_jam_extra_min,
                "rerouted_victims": rerouted,
            },
        )

    await services.emit_event(
        "CHAOS_INJECTED",
        incident_id=body.incident_id or (affected_ids[0] if len(affected_ids) == 1 else None),
        payload={
            "event_type": event_type.value,
            "hospital_id": body.hospital_id,
            "victim_id": body.victim_id,
            "road_jam_extra_min": road_jam_extra_min,
            "affected_incidents": affected_ids,
            "rerouted_victims": all_rerouted,
        },
    )

    primary_assignments = (
        all_assignments[body.incident_id]
        if body.incident_id is not None and body.incident_id in all_assignments
        else (
            all_assignments[affected_ids[0]]
            if len(affected_ids) == 1
            else []
        )
    )
    return {
        "event_type": event_type.value,
        "incident_id": body.incident_id or (affected_ids[0] if len(affected_ids) == 1 else None),
        "hospital_id": body.hospital_id,
        "victim_id": body.victim_id,
        "road_jam_extra_min": road_jam_extra_min,
        "affected_incidents": affected_ids,
        "assignments": primary_assignments,
        "assignments_by_incident": all_assignments,
        "rerouted_victims": all_rerouted,
        "hospital": hospital_payload,
        "victim": victim_payload,
    }


@router.get("/first-aid")
def get_first_aid_list(tags: str | None = None) -> dict[str, Any]:
    """Return supported tags and deduplicated verified cards from `data/first_aid.json`."""
    if tags is not None and len(tags) > 500:
        raise HTTPException(status_code=400, detail="tags query parameter exceeds 500 characters.")
    tag_list = [t.strip() for t in tags.split(",") if t.strip()][:20] if tags else []
    try:
        cards = get_first_aid_cards(tag_list) if tags is not None else []
        supported = list_supported_tags()
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="First-aid catalog temporarily unavailable.") from exc
    return {
        "supported_tags": supported,
        "cards": [c.model_dump(mode="json") for c in cards],
    }


@router.get("/first-aid/{injury_tag}")
def get_first_aid_by_tag(injury_tag: str) -> dict[str, Any]:
    """Return verbatim verified protocol card (or safe fallback) from `data/first_aid.json`."""
    if len(injury_tag) > 64:
        raise HTTPException(status_code=400, detail="injury_tag too long.")
    try:
        return get_first_aid_card(injury_tag).model_dump(mode="json")
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="First-aid catalog temporarily unavailable.") from exc

@router.get("/events")
def list_events(
    request: Request,
    incident_id: str | None = None,
    event_type: str | None = None,
) -> list[dict[str, Any]]:
    """Return ordered event log entries for replay and auditing (T20)."""
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER})
    events = services.store.list_events(incident_id=incident_id)
    if event_type is not None:
        events = [e for e in events if e.type == event_type]
    return [e.model_dump(mode="json") for e in events]


@router.get("/incidents/{incident_id}/events")
def get_incident_replay(incident_id: str, request: Request) -> dict[str, Any]:
    """Return chronological replay timeline reconstructed from the event log (T20)."""
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER, Role.CREW, Role.HOSPITAL})
    events = services.store.list_events(incident_id=incident_id)
    if not events:
        try:
            services.store.get_incident(incident_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    return build_incident_replay(events, incident_id)


@router.post("/incidents/{incident_id}/alerts/evaluate")
async def evaluate_incident_alerts(incident_id: str, request: Request) -> dict[str, Any]:
    """Evaluate zero-PII blood bank and fire/police alert rules (dry-run without send_fn)."""
    services = _get_services(request)
    _require_roles(request, services, {Role.DISPATCHER})
    try:
        incident = services.store.get_incident(incident_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    notifier = MultiAgencyNotifier(data_mode=services.store.config.data_mode)
    alerts = [a.to_dict() for a in await notifier.notify(incident)]
    await services.emit_event(
        "AGENCY_ALERTS_EVALUATED",
        incident_id=incident.id,
        payload={"alerts": alerts},
    )
    return {"incident_id": incident.id, "alerts": alerts}


@router.post("/demo/reset")
async def reset_demo(request: Request) -> dict[str, Any]:
    """Reset runtime SQLite demo state back to clean seeds (dev/test/local allowlist only)."""
    services = _get_services(request)
    app_env = os.getenv("APP_ENV", "development").strip().lower()
    if app_env not in {"development", "dev", "test", "local"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Demo reset is permitted only in development/dev/test/local environments.",
        )
    principal = _require_roles(request, services, {Role.DISPATCHER})
    counts = services.store.reset_demo_state(actor_id=principal.actor_id)
    await services.emit_event(
        "DEMO_RESET",
        incident_id=None,
        payload={"counts": counts, "actor_id": principal.actor_id},
    )
    return {
        "status": "reset",
        "data_mode": services.store.config.data_mode,
        **counts,
    }


@router.websocket("/live")
async def websocket_live(websocket: WebSocket) -> None:
    services: AppServices = websocket.app.state.services
    if services.auth is not None and services.auth.enabled:
        auth_header = websocket.headers.get("authorization", "")
        token = (
            auth_header[len("Bearer ") :].strip()
            if auth_header.startswith("Bearer ")
            else websocket.query_params.get("token", "").strip()
        )
        try:
            services.auth.verify_token(token)
        except Exception:
            await websocket.close(code=1008)
            return
    accepted = await services.ws_manager.connect(websocket)
    if not accepted:
        await websocket.close(code=1013)
        return
    try:
        welcome = build_live_event(
            "CONNECTED",
            payload={"message": "Connected to Golden Hour live stream"},
            data_mode=services.store.config.data_mode,
        )
        await websocket.send_json(welcome.model_dump(mode="json"))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        await services.ws_manager.disconnect(websocket)
    except Exception:
        await services.ws_manager.disconnect(websocket)
