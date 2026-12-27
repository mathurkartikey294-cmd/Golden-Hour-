"""Contract fixture and seed schema validation tests (T01 baseline)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from contracts.schemas import (
    Ambulance,
    AmbulanceStatusRequest,
    Assignment,
    ChaosRequest,
    ERLoad,
    Hospital,
    HospitalHeartbeatRequest,
    HospitalRespondRequest,
    Incident,
    IntakeReport,
    LiveEvent,
    NeuroMode,
    SplitIncidentRequest,
    TriageUpdateRequest,
    Victim,
)

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "contracts" / "examples"
DATA = ROOT / "data"

EXAMPLE_MODELS = {
    "intake_report.json": IntakeReport,
    "victim.json": Victim,
    "incident.json": Incident,
    "hospital.json": Hospital,
    "ambulance.json": Ambulance,
    "assignment.json": Assignment,
    "hospital_respond_request.json": HospitalRespondRequest,
    "chaos_request.json": ChaosRequest,
    "triage_update_request.json": TriageUpdateRequest,
    "ambulance_status_request.json": AmbulanceStatusRequest,
    "split_incident_request.json": SplitIncidentRequest,
    "live_event.json": LiveEvent,
}


@pytest.mark.parametrize("filename,model", EXAMPLE_MODELS.items())
def test_example_validates(filename: str, model: type) -> None:
    payload = json.loads((EXAMPLES / filename).read_text(encoding="utf-8"))
    model.model_validate(payload)


@pytest.mark.parametrize("forbidden_key,value", [
    ("priority", "RED"),
    ("provisional", True),
    ("unstable", True),
    ("hospital_id", "SIM-H01"),
])
def test_intake_report_forbids_priority(forbidden_key: str, value: object) -> None:
    payload = json.loads((EXAMPLES / "intake_report.json").read_text(encoding="utf-8"))
    payload[forbidden_key] = value
    with pytest.raises(ValidationError):
        IntakeReport.model_validate(payload)


def test_adr011_optional_fields_and_heartbeat_validate() -> None:
    hb = HospitalHeartbeatRequest(
        er_load=ERLoad.AMBER,
        ct_available=False,
        neuro_mode=NeuroMode.ON_CALL,
        free_resus_bays=2,
        actor_id="shift_lead",
    )
    assert hb.er_load == ERLoad.AMBER
    assert hb.neuro_mode == NeuroMode.ON_CALL

    intake_payload = json.loads((EXAMPLES / "intake_report.json").read_text(encoding="utf-8"))
    intake_payload["direction"] = "NORTHBOUND"
    report = IntakeReport.model_validate(intake_payload)
    assert report.direction == "NORTHBOUND"

    assignment_payload = json.loads((EXAMPLES / "assignment.json").read_text(encoding="utf-8"))
    assignment_payload["eta_hospital_remaining_min"] = 3.2
    assignment_payload["route_locked"] = True
    assignment = Assignment.model_validate(assignment_payload)
    assert assignment.route_locked is True


def test_seed_hospitals_and_ambulances_validate() -> None:
    hospitals = json.loads((DATA / "hospitals.json").read_text(encoding="utf-8"))
    ambulances = json.loads((DATA / "ambulances.json").read_text(encoding="utf-8"))

    assert len(hospitals) == 8
    assert len(ambulances) == 4

    for item in hospitals:
        h = Hospital.model_validate(item)
        assert h.simulated is True

    for item in ambulances:
        a = Ambulance.model_validate(item)
        assert a.simulated is True


def test_first_aid_contains_only_placeholders_during_bootstrap() -> None:
    data = json.loads((DATA / "first_aid.json").read_text(encoding="utf-8"))
    assert "fallback" in data
    assert "protocols" in data and len(data["protocols"]) > 0
    for name, entry in [("fallback", data["fallback"]), *data["protocols"].items()]:
        if entry["title"] == "TODO_VERIFIED_TEXT":
            assert entry["steps"] == ["TODO_VERIFIED_TEXT"], f"{name} mixed placeholder state"
            assert entry["do_not"] == ["TODO_VERIFIED_TEXT"], f"{name} mixed placeholder state"
        else:
            assert entry.get("source_url"), f"{name} non-placeholder entry must cite source_url"
