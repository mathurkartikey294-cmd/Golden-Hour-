"""Tests for T20 blood bank & fire/police alerts + event log replay API."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.alerts.notifier import (
    MultiAgencyNotifier,
    build_incident_replay,
    should_alert_blood_bank,
    should_alert_fire,
    should_alert_police,
)
from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.main import create_app
from contracts.schemas import Incident, LiveEvent, Priority, Victim


def _incident(
    *,
    victim_count: int = 1,
    hazards: list[str] | None = None,
    victims: list[Victim] | None = None,
) -> Incident:
    return Incident(
        id="INC-T20",
        lat=28.7495,
        lng=77.1525,
        reported_at=datetime(2026, 12, 27, 6, 0, 0, tzinfo=timezone.utc),
        victim_count=victim_count,
        victims=victims or [],
        hazards=hazards or [],
        confidence=0.9,
    )


def test_alert_rules_fire_only_when_defined_conditions_match() -> None:
    minor = _incident(
        victim_count=1,
        hazards=[],
        victims=[Victim(id="V1", priority=Priority.GREEN, injury_tags=["minor_cut"])],
    )
    assert should_alert_blood_bank(minor) is None
    assert should_alert_fire(minor) is None
    assert should_alert_police(minor) is None

    bleed = _incident(
        victim_count=1,
        hazards=[],
        victims=[
            Victim(
                id="V1",
                priority=Priority.RED,
                unstable=True,
                injury_tags=["severe_bleeding"],
                uncontrolled_bleeding=True,
            )
        ],
    )
    assert should_alert_blood_bank(bleed) is not None
    assert should_alert_fire(bleed) is None
    assert should_alert_police(bleed) is None

    fire_only = _incident(
        victim_count=1,
        hazards=["fire", "smoke"],
        victims=[Victim(id="V1", priority=Priority.YELLOW, injury_tags=["burn"])],
    )
    assert should_alert_blood_bank(fire_only) is None
    assert should_alert_fire(fire_only) is not None
    assert should_alert_police(fire_only) is None

    crash_multi = _incident(
        victim_count=3,
        hazards=["vehicle_collision"],
        victims=[Victim(id="V1", priority=Priority.YELLOW, injury_tags=["limb_fracture"])],
    )
    assert should_alert_blood_bank(crash_multi) is None
    assert should_alert_fire(crash_multi) is None
    assert should_alert_police(crash_multi) is not None


def test_notifier_sends_only_to_test_chats_and_dry_runs_without_ids() -> None:
    inc = _incident(
        victim_count=2,
        hazards=["fire", "vehicle_collision"],
        victims=[
            Victim(
                id="V1",
                priority=Priority.RED,
                unstable=True,
                injury_tags=["severe_bleeding"],
            )
        ],
    )
    sent: list[tuple[str, str]] = []

    async def _send(chat_id: str, text: str) -> None:
        sent.append((chat_id, text))

    async def _run() -> None:
        dry = MultiAgencyNotifier(blood_bank_chat_id="", multi_agency_chat_id="")
        dry_alerts = await dry.notify(inc)
        assert {a.agency for a in dry_alerts} == {"BLOOD_BANK", "FIRE", "POLICE"}
        assert all(a.dispatched is False and a.mode == "dry_run_no_chat_id" for a in dry_alerts)

        live = MultiAgencyNotifier(
            blood_bank_chat_id="TEST-BB-1",
            multi_agency_chat_id="TEST-MA-1",
            send_fn=_send,
        )
        alerts = await live.notify(inc)
        assert all(a.dispatched is True and a.mode == "sent_test_chat" for a in alerts)
        assert ("TEST-BB-1", alerts[0].message) in sent
        assert all("[SIMULATED]" in text and "zero PII" in text for _, text in sent)

    asyncio.run(_run())


def test_event_log_replay_and_alerts_api(tmp_path: Path) -> None:
    db_path = tmp_path / "t20.db"
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}"))
    app = create_app(state_store=store)
    try:
        with TestClient(app) as client:
            # 1. Create incident with severe bleeding + fire + multi-victim.
            r1 = client.post(
                "/intake",
                json={
                    "lat": 28.7495,
                    "lng": 77.1525,
                    "reported_at": "2026-12-27T06:00:00Z",
                    "victim_count": 2,
                    "observations": [
                        {
                            "label": "V1",
                            "injury_tags": ["head_injury", "severe_bleeding"],
                            "can_walk": False,
                            "uncontrolled_bleeding": True,
                        }
                    ],
                    "hazards": ["vehicle_collision", "fire"],
                    "confidence": 0.9,
                    "direction": "NORTHBOUND",
                },
            )
            assert r1.status_code == 201
            inc_id = r1.json()["incident"]["id"]
            v1_id = r1.json()["incident"]["victims"][0]["id"]

            # 2. Duplicate merge + chaos + paramedic triage.
            client.post(
                "/intake",
                json={
                    "lat": 28.7498,
                    "lng": 77.1526,
                    "reported_at": "2026-12-27T06:00:45Z",
                    "victim_count": 3,
                    "observations": [],
                    "hazards": ["smoke"],
                    "confidence": 0.85,
                    "direction": "NORTHBOUND",
                },
            )
            client.post(
                "/chaos",
                json={"event_type": "CT_DOWN", "incident_id": inc_id, "hospital_id": "SIM-H01"},
            )
            client.post(
                f"/victims/{v1_id}/triage",
                json={"triage_source": "PARAMEDIC", "resp_rate": 35, "can_walk": False},
            )

            # 3. Rule-based agency alert evaluation endpoint (dry-run without env chat IDs).
            al = client.post(f"/incidents/{inc_id}/alerts/evaluate")
            assert al.status_code == 200
            assert {a["agency"] for a in al.json()["alerts"]} == {"BLOOD_BANK", "FIRE", "POLICE"}

            # 4. Event log filter & replay timeline reconstruction.
            ev_res = client.get(f"/events?incident_id={inc_id}&event_type=INCIDENT_MERGED")
            assert ev_res.status_code == 200
            assert len(ev_res.json()) == 1

            replay_res = client.get(f"/incidents/{inc_id}/events")
            assert replay_res.status_code == 200
            replay = replay_res.json()
            assert replay["incident_id"] == inc_id
            assert replay["event_count"] >= 7
            assert replay["steps"][0]["offset_sec"] == 0.0
            state = replay["replayed_state"]
            assert state["victim_count"] == 3
            assert state["report_count"] == 2
            assert state["count_conflict"] is True
            assert "CT_DOWN" in state["chaos_events"]
            assert state["victim_priorities"][v1_id] == "RED"

            assert client.get("/incidents/UNKNOWN_ID/events").status_code == 404
    finally:
        store.close()


def test_build_incident_replay_direct_empty() -> None:
    empty = build_incident_replay([], "INC-NONE")
    assert empty["event_count"] == 0
    assert empty["steps"] == []
    sample = LiveEvent(
        type="INCIDENT_CREATED",
        timestamp=datetime(2026, 12, 27, 6, 0, 0, tzinfo=timezone.utc),
        incident_id="INC-1",
        payload={"victim_count": 2},
    )
    assert build_incident_replay([sample], "INC-OTHER")["event_count"] == 0
