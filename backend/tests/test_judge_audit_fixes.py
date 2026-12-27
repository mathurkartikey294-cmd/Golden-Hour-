"""Regression tests for whole-repo Judge Audit P0/P1 fixes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.ai.first_aid import _is_placeholder_entry
from backend.app.alerts.notifier import AgencyAlert, _assert_zero_pii
from backend.app.api.auth import AuthManager, Role, SlidingWindowRateLimiter
from backend.app.core.dedup import should_merge_report
from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.core.triage import apply_triage_update, triage_victim
from backend.app.main import create_app
from backend.app.sms.codec import (
    SimulatedSmsGateway,
    decode_intake_ascii,
    decode_intake_report,
    encode_intake_report,
)
from backend.app.telegram.bot import HospitalPingWatchdog
from contracts.schemas import (
    AmbulanceStatusRequest,
    AssignmentStatus,
    HospitalHeartbeatRequest,
    HospitalRespondAction,
    Incident,
    IncidentStatus,
    IntakeReport,
    Priority,
    SplitIncidentRequest,
    TriageSource,
    TriageUpdateRequest,
    VictimObservation,
)

NOW = datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc)


def test_triage_clears_stale_black_and_blocks_bystander_override() -> None:
    black_v = triage_victim(
        victim_id="V1",
        triage_source=TriageSource.PARAMEDIC,
        breathing_after_airway=False,
    )
    assert black_v.priority == Priority.BLACK

    # Living vital signs without restating breathing_after_airway must NOT stay BLACK.
    revived = apply_triage_update(
        black_v,
        TriageUpdateRequest(triage_source=TriageSource.PARAMEDIC, resp_rate=22, obeys_commands=True),
    )
    assert revived.priority != Priority.BLACK
    assert revived.breathing_after_airway is None

    # Bystander must NEVER overwrite finalized PARAMEDIC triage (Rule 3).
    untouched = apply_triage_update(
        revived,
        TriageUpdateRequest(triage_source=TriageSource.BYSTANDER, can_walk=True),
    )
    assert untouched.triage_source == TriageSource.PARAMEDIC
    assert untouched.provisional is False


def test_dedup_handles_naive_and_aware_timestamps() -> None:
    inc = Incident(
        id="INC-TZ",
        lat=28.75,
        lng=77.15,
        reported_at=NOW,
        victim_count=1,
        victims=[],
        hazards=[],
        confidence=0.8,
        status=IncidentStatus.ACTIVE,
    )
    naive_report = IntakeReport(
        lat=28.7501,
        lng=77.1501,
        reported_at=datetime(2026, 12, 27, 12, 1, 0),  # naive!
        victim_count=1,
        observations=[],
        hazards=[],
        confidence=0.7,
    )
    assert should_merge_report(inc, naive_report) is True


def test_partial_heartbeat_preserves_ct_down_and_no_neuro(tmp_path: Path) -> None:
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{(tmp_path / 'hb.db').as_posix()}"))
    try:
        store.apply_hospital_action("SIM-H01", HospitalRespondAction.CT_DOWN, "INC-1")
        store.apply_hospital_action("SIM-H01", HospitalRespondAction.NO_NEURO, "INC-1")
        # Partial heartbeat setting ONLY er_load must preserve CT_DOWN and NO_NEURO!
        hosp, _ = store.apply_shift_heartbeat(
            "SIM-H01",
            HospitalHeartbeatRequest.model_validate({"er_load": "AMBER"}),
        )
        assert hosp.ct_available is False
        assert "neuro" not in hosp.capabilities
    finally:
        store.close()


def test_ambulance_rollback_atomicity_and_split_preserves_inflight(tmp_path: Path) -> None:
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{(tmp_path / 'tx.db').as_posix()}"))
    try:
        rep = IntakeReport(
            lat=28.7495,
            lng=77.1525,
            reported_at=NOW,
            victim_count=2,
            observations=[],
            hazards=["vehicle_collision"],
            confidence=0.7,
        )
        inc, _ = store.ingest_intake(rep)
        inc, assigns, _ = store.reoptimize_incident(inc.id)
        v1 = assigns[0]
        orig_amb = store.get_ambulance(v1.ambulance_id)

        # Invalid explicit victim_id must roll back lat/lng mutation atomically.
        with pytest.raises(KeyError):
            store.update_ambulance_status(
                v1.ambulance_id,
                AmbulanceStatusRequest(
                    status=AssignmentStatus.EN_ROUTE_SCENE,
                    victim_id="MISSING-V99",
                    lat=28.9999,
                    lng=77.9999,
                ),
            )
        after_amb = store.get_ambulance(v1.ambulance_id)
        assert after_amb.lat == orig_amb.lat
        assert after_amb.lng == orig_amb.lng

        # Lock v1 <5m from gate, then split v1 -> child must retain in-flight locked assignment!
        store.update_ambulance_status(
            v1.ambulance_id,
            AmbulanceStatusRequest(
                status=AssignmentStatus.EN_ROUTE_HOSPITAL,
                victim_id=v1.victim_id,
                eta_hospital_remaining_min=3.0,
            ),
        )
        _, child, _ = store.split_incident(
            inc.id,
            SplitIncidentRequest(victim_ids=[v1.victim_id], reason="test_split"),
        )
        child_assigns = store.get_assignments(child.id)
        assert len(child_assigns) == 1
        assert child_assigns[0].victim_id == v1.victim_id
        assert child_assigns[0].route_locked is True
    finally:
        store.close()


def test_sms_aggregates_all_victims_danger_flags_and_rejects_short_frame() -> None:
    rep = IntakeReport(
        lat=28.75,
        lng=77.15,
        reported_at=NOW,
        victim_count=2,
        observations=[
            VictimObservation(label="V1", can_walk=True),
            VictimObservation(label="V2", unresponsive=True, uncontrolled_bleeding=True),
        ],
        hazards=["vehicle_collision"],
        confidence=0.8,
    )
    decoded = decode_intake_report(encode_intake_report(rep))
    assert decoded.observations[0].unresponsive is True
    assert decoded.observations[0].uncontrolled_bleeding is True
    assert decoded.observations[0].can_walk is None

    gw = SimulatedSmsGateway()
    with pytest.raises(ValueError, match="bytes"):
        gw.send_raw(sender="a", recipient="b", payload=b"\x01")
    with pytest.raises(ValueError):
        decode_intake_ascii("!!!AAAA!!!")


def test_notifier_redacts_chat_id_and_catches_spaced_aadhaar() -> None:
    alert = AgencyAlert(
        agency="FIRE",
        incident_id="INC-1",
        rule_triggered="hazards:fire",
        target_chat_id="999888777",
        message="ok",
        dispatched=True,
        mode="sent_test_chat",
    )
    d = alert.to_dict()
    assert "target_chat_id" not in d
    assert d["configured"] is True

    with pytest.raises(ValueError, match="phone/Aadhaar"):
        _assert_zero_pii("Victim id 1234 5678 9012 reported")


def test_first_aid_placeholder_substring_and_url_scheme_guard() -> None:
    assert _is_placeholder_entry(
        {
            "title": "TODO_VERIFIED_TEXT: draft",
            "steps": ["step 1"],
            "do_not": [],
            "source_url": "https://example.org/guide",
        }
    ) is True
    assert _is_placeholder_entry(
        {
            "title": "Verified Title",
            "steps": ["step 1"],
            "do_not": [],
            "source_url": "javascript:alert(1)",
        }
    ) is True


def test_demo_reset_allowlist_and_ws_auth_and_rate_limiter_eviction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = SlidingWindowRateLimiter(max_requests=5, window_sec=10.0, max_keys=4)
    for i in range(4):
        assert limiter.check(f"ip-{i}", now=1.0)[0] is True
    # New key at cap before expiry rejected cleanly (bounded memory).
    assert limiter.check("ip-overflow", now=1.0)[0] is False
    # After expiry, evicted automatically and allowed.
    assert limiter.check("ip-after", now=20.0)[0] is True

    auth = AuthManager(enabled=True, secret_key="super-secret-unit-test-key-val", users={})
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{(tmp_path / 'sec.db').as_posix()}"))
    app = create_app(state_store=store, auth_manager=auth)
    try:
        monkeypatch.setenv("APP_ENV", "staging")
        with TestClient(app) as client:
            r_reset = client.post("/demo/reset")
            assert r_reset.status_code == 403

            # Unauthenticated WS /live rejected when AUTH_ENABLED=true.
            with pytest.raises(Exception):
                with client.websocket_connect("/live"):
                    pass
    finally:
        store.close()


def test_watchdog_stale_timeout_does_not_overwrite_ack() -> None:
    calls: list[str] = []

    async def _run() -> None:
        async def _on_respond(h: str, i: str, a: HospitalRespondAction, _n: str | None) -> None:
            calls.append(f"respond:{a.value}")

        async def _on_timeout(h: str, i: str, _n: str) -> None:
            calls.append("timeout")

        wd = HospitalPingWatchdog(on_respond=_on_respond, on_timeout=_on_timeout, timeout_sec=0.05)
        wd.start_ping("SIM-H01", "INC-1")
        await wd.handle_response("SIM-H01", "INC-1", HospitalRespondAction.ACCEPT)
        await asyncio.sleep(0.08)

    asyncio.run(_run())
    assert calls == ["respond:ACCEPT"]
