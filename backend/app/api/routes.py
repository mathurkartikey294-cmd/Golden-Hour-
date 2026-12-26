"""FastAPI REST & WebSocket routes (T05).

Owner: Pushpit (`T05`, `T07`).
Note: `POST /incidents/{id}/split` and `POST /chaos` return 501 until T07 (held for T04 merge).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect, status

from backend.app.api.ws import LiveConnectionManager, build_live_event
from backend.app.core.state import OptimizerFn, StateStore, stub_optimize
from contracts.schemas import (
    AmbulanceStatusRequest,
    ChaosRequest,
    HospitalHeartbeatRequest,
    HospitalRespondAction,
    HospitalRespondRequest,
    IntakeReport,
    Priority,
    SplitIncidentRequest,
    TriageUpdateRequest,
)


@dataclass
class AppServices:
    """Container attached to `app.state.services` for clean DI and T12 integration."""

    store: StateStore
    ws_manager: LiveConnectionManager
    optimizer_fn: OptimizerFn = stub_optimize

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


router = APIRouter()


@router.get("/health")
def health(request: Request) -> dict[str, str]:
    services = _get_services(request)
    return {"status": "ok", "data_mode": services.store.config.data_mode}


@router.post("/intake", status_code=status.HTTP_201_CREATED)
async def submit_intake(report: IntakeReport, request: Request) -> dict[str, Any]:
    services = _get_services(request)
    incident = services.store.create_incident_from_intake(report)
    incident, assignments, _ = services.store.reoptimize_incident(
        incident.id,
        optimizer_fn=services.optimizer_fn,
    )
    await services.emit_event(
        "INCIDENT_CREATED",
        incident_id=incident.id,
        payload={
            "victim_count": incident.victim_count,
            "hazards": incident.hazards,
            "provisional": True,
        },
    )
    await services.emit_event(
        "PLAN_UPDATED",
        incident_id=incident.id,
        payload={
            "reason": "initial_intake",
            "assignment_count": len(assignments),
            "rerouted_victims": [],
        },
    )
    return {
        "incident": incident.model_dump(mode="json"),
        "assignments": [a.model_dump(mode="json") for a in assignments],
    }


@router.get("/incidents")
def list_incidents(request: Request) -> list[dict[str, Any]]:
    services = _get_services(request)
    return [inc.model_dump(mode="json") for inc in services.store.list_incidents()]


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: str, request: Request) -> dict[str, Any]:
    services = _get_services(request)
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
async def optimize_incident(incident_id: str, request: Request) -> dict[str, Any]:
    services = _get_services(request)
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
def split_incident(incident_id: str, body: SplitIncidentRequest, request: Request) -> dict[str, Any]:
    del incident_id, body, request
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="POST /incidents/{id}/split is deferred to T07 (waiting for T04 optimizer).",
    )


@router.get("/hospitals")
def list_hospitals(request: Request) -> list[dict[str, Any]]:
    services = _get_services(request)
    return [h.model_dump(mode="json") for h in services.store.list_hospitals()]


@router.post("/hospitals/{hospital_id}/respond")
async def hospital_respond(
    hospital_id: str,
    body: HospitalRespondRequest,
    request: Request,
) -> dict[str, Any]:
    services = _get_services(request)
    try:
        services.store.get_incident(body.incident_id)
        hospital, override = services.store.apply_hospital_action(
            hospital_id,
            HospitalRespondAction(body.action),
            body.incident_id,
            note=body.note,
            actor_id=body.actor_id,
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
    try:
        hospital, override = services.store.apply_shift_heartbeat(hospital_id, body)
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
    return {
        "hospital": hospital.model_dump(mode="json"),
        "override": override.to_dict(),
    }


@router.get("/audit/overrides")
def get_override_audit(
    request: Request,
    hospital_id: str | None = None,
) -> dict[str, Any]:
    """Immutable surge/fault/heartbeat audit log for 112 / CMO anti-dumping oversight."""
    services = _get_services(request)
    return {
        "entries": services.store.list_override_audit(hospital_id=hospital_id),
        "summary_by_hospital": services.store.get_override_summary(),
    }


@router.get("/ambulances")
def list_ambulances(request: Request) -> list[dict[str, Any]]:
    services = _get_services(request)
    return [a.model_dump(mode="json") for a in services.store.list_ambulances()]


@router.post("/ambulances/{ambulance_id}/status")
async def update_ambulance_status(
    ambulance_id: str,
    body: AmbulanceStatusRequest,
    request: Request,
) -> dict[str, Any]:
    services = _get_services(request)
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
        for inc in services.store.list_incidents():
            if any(v.id == assignment.victim_id for v in inc.victims):
                incident_id = inc.id
                break

    await services.emit_event(
        "AMBULANCE_UPDATED",
        incident_id=incident_id,
        payload={
            "ambulance_id": amb.id,
            "status": body.status.value,
            "victim_id": assignment.victim_id if assignment else None,
            "lat": amb.lat,
            "lng": amb.lng,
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
    try:
        prev_victim = None
        for inc in services.store.list_incidents():
            for v in inc.victims:
                if v.id == victim_id:
                    prev_victim = v
                    break
            if prev_victim is not None:
                break
        victim, incident = services.store.update_victim_triage(victim_id, body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    deteriorated = False
    if prev_victim is not None:
        rank = {Priority.RED: 0, Priority.YELLOW: 1, Priority.GREEN: 2, Priority.BLACK: 3}
        if rank[victim.priority] < rank[prev_victim.priority] or (
            victim.unstable and not prev_victim.unstable
        ):
            deteriorated = True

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


@router.post("/chaos")
def inject_chaos(body: ChaosRequest, request: Request) -> dict[str, Any]:
    del body, request
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="POST /chaos is deferred to T07 (waiting for T04 optimizer).",
    )


@router.websocket("/live")
async def websocket_live(websocket: WebSocket) -> None:
    services: AppServices = websocket.app.state.services
    await services.ws_manager.connect(websocket)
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
