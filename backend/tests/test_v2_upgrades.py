"""Tests for ADR-011 Golden Hour 2.0 upgrades (dedup carriageway, audit log, heartbeat)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.app.core.dedup import (
    directions_conflict,
    find_matching_incident,
    merge_report_into_incident,
    should_merge_report,
)
from backend.app.core.state import RuntimeConfig, StateStore
from contracts.schemas import (
    ERLoad,
    HospitalHeartbeatRequest,
    HospitalRespondAction,
    HospitalStatus,
    Incident,
    IntakeReport,
    NeuroMode,
)

BASE_TIME = datetime(2026, 12, 27, 0, 30, 0, tzinfo=timezone.utc)


def _incident(*, direction: str | None = "NORTHBOUND", victim_count: int = 5) -> Incident:
    return Incident(
        id="INC-HWY-1",
        lat=28.7495,
        lng=77.1525,
        reported_at=BASE_TIME,
        victim_count=victim_count,
        victims=[],
        hazards=["vehicle_collision"],
        confidence=0.8,
        direction=direction,
    )


def _report(
    *,
    lat: float = 28.7498,
    lng: float = 77.1526,
    minutes_later: float = 2.0,
    victim_count: int = 6,
    direction: str | None = "NORTHBOUND",
    hazards: list[str] | None = None,
) -> IntakeReport:
    return IntakeReport(
        lat=lat,
        lng=lng,
        reported_at=BASE_TIME + timedelta(minutes=minutes_later),
        victim_count=victim_count,
        observations=[],
        hazards=hazards or ["smoke"],
        confidence=0.9,
        direction=direction,
    )


def test_directions_conflict_blocks_opposite_carriageway_and_service_lane() -> None:
    assert directions_conflict("NORTHBOUND", "SOUTHBOUND") is True
    assert directions_conflict("eastbound", "WESTBOUND") is True
    assert directions_conflict("SERVICE_LANE", "NORTHBOUND") is True
    assert directions_conflict("NORTHBOUND", "NORTHBOUND") is False
    assert directions_conflict("NORTHBOUND", None) is False
    assert directions_conflict(None, "SOUTHBOUND") is False


def test_dedup_merges_same_lane_using_max_count_and_keeps_opposite_lane_separate() -> None:
    inc = _incident(direction="NORTHBOUND", victim_count=5)

    same_lane = _report(victim_count=6, direction="NORTHBOUND", hazards=["fire"])
    assert should_merge_report(inc, same_lane) is True
    assert find_matching_incident([inc], same_lane) is inc

    merged = merge_report_into_incident(inc, same_lane)
    assert merged.victim_count == 6  # Rule 9: max, never 5 + 6 = 11
    assert merged.report_count == 2
    assert merged.count_conflict is True
    assert "fire" in merged.hazards and "vehicle_collision" in merged.hazards

    opposite_lane = _report(victim_count=3, direction="SOUTHBOUND")
    assert should_merge_report(inc, opposite_lane) is False
    assert find_matching_incident([inc], opposite_lane) is None

    service_lane = _report(victim_count=2, direction="SERVICE_LANE")
    assert should_merge_report(inc, service_lane) is False

    too_far = _report(lat=28.7600, direction="NORTHBOUND")
    assert should_merge_report(inc, too_far) is False

    too_late = _report(minutes_later=30.0, direction="NORTHBOUND")
    assert should_merge_report(inc, too_late) is False


def test_state_store_shift_heartbeat_and_immutable_override_audit_log(tmp_path: Path) -> None:
    db_path = tmp_path / "v2_audit.db"
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}"))
    try:
        hosp, _ = store.apply_shift_heartbeat(
            "SIM-H01",
            HospitalHeartbeatRequest(
                er_load=ERLoad.AMBER,
                ct_available=True,
                neuro_mode=NeuroMode.ON_CALL,
                free_resus_bays=3,
                actor_id="er_shift_lead",
                note="night_shift_start",
            ),
        )
        assert hosp.er_load == ERLoad.AMBER
        assert hosp.neuro_mode == NeuroMode.ON_CALL
        assert hosp.free_resus_bays == 3
        assert hosp.shift_updated_at is not None

        # Fire two separate overrides + ACCEPT — audit log must retain EVERY entry (never overwrite).
        store.apply_hospital_action(
            "SIM-H01",
            HospitalRespondAction.NO_BAY,
            "INC-1",
            note="mci_surge",
            actor_id="triage_desk_1",
        )
        store.apply_hospital_action(
            "SIM-H01",
            HospitalRespondAction.CT_DOWN,
            "INC-1",
            note="tube_fault",
            actor_id="radiology",
        )
        store.apply_hospital_action(
            "SIM-H01",
            HospitalRespondAction.ACCEPT,
            "INC-1",
            note="ack_prep",
            actor_id="triage_desk_1",
        )
        store.mark_hospital_unknown("SIM-H01", "INC-1")

        entries = store.list_override_audit(hospital_id="SIM-H01")
        assert len(entries) == 5
        actions = [e["action"] for e in entries]
        assert actions.count("SHIFT_HEARTBEAT") == 1
        assert actions.count("NO_BAY") == 1
        assert actions.count("CT_DOWN") == 1
        assert actions.count("ACCEPT") == 1
        assert actions.count("UNKNOWN") == 1
        assert any(e["actor_id"] == "er_shift_lead" for e in entries)

        summary = store.get_override_summary()
        assert summary["SIM-H01"]["NO_BAY"] == 1
        assert summary["SIM-H01"]["CT_DOWN"] == 1

        # UNKNOWN status never marks FULL
        assert store.get_hospital("SIM-H01").status == HospitalStatus.UNKNOWN
    finally:
        store.close()
