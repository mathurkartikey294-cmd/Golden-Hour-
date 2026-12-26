"""Contract fixture and seed schema validation tests (T01 baseline)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contracts.schemas import (
    Ambulance,
    AmbulanceStatusRequest,
    Assignment,
    ChaosRequest,
    Hospital,
    HospitalRespondRequest,
    Incident,
    IntakeReport,
    LiveEvent,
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


def test_intake_report_forbids_priority() -> None:
    payload = json.loads((EXAMPLES / "intake_report.json").read_text(encoding="utf-8"))
    payload["priority"] = "RED"
    with pytest.raises(Exception):
        IntakeReport.model_validate(payload)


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
