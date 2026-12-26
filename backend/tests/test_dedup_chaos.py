"""Tests for T07: carriageway-aware dedup, dispatcher SPLIT, chaos injection, and T03/T04 swap-in."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.main import create_app
from contracts.schemas import HospitalStatus, LiveEvent, Priority, TriageSource, TriageUpdateRequest


def _make_store(tmp_path: Path, name: str = "t07.db") -> StateStore:
    db_path = tmp_path / name
    cfg = RuntimeConfig(
        database_url=f"sqlite:///{db_path.as_posix()}",
        data_mode="SIMULATED",
        dedup_radius_m=250.0,
        dedup_window_sec=120.0,
    )
    return StateStore(cfg)


def _base_report(
    *,
    lat: float = 28.7495,
    lng: float = 77.1525,
    reported_at: str = "2026-12-27T01:00:00Z",
    victim_count: int = 5,
    direction: str | None = "NORTHBOUND",
    hazards: list[str] | None = None,
    observations: list[dict] | None = None,
) -> dict:
    return {
        "lat": lat,
        "lng": lng,
        "reported_at": reported_at,
        "victim_count": victim_count,
        "observations": observations
        if observations is not None
        else [
            {
                "label": "V1",
                "injury_tags": ["head_injury", "severe_bleeding"],
                "can_walk": False,
                "unresponsive": True,
                "airway_compromised": True,
                "uncontrolled_bleeding": True,
            },
            {
                "label": "V2",
                "injury_tags": ["limb_fracture"],
                "can_walk": False,
            },
        ],
        "hazards": hazards if hazards is not None else ["vehicle_collision"],
        "confidence": 0.85,
        "direction": direction,
    }


def test_intake_dedup_keeps_max_count_flags_conflict_and_adds_missing_victim(
    tmp_path: Path,
) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        with client.websocket_connect("/live") as ws:
            ws.receive_json()  # CONNECTED

            r1 = client.post("/intake", json=_base_report(victim_count=5))
            assert r1.status_code == 201
            assert r1.json()["merged"] is False
            inc_id = r1.json()["incident"]["id"]
            assert r1.json()["incident"]["victim_count"] == 5
            assert r1.json()["incident"]["report_count"] == 1
            assert r1.json()["incident"]["count_conflict"] is False

            # Duplicate report 120m away, 60s later, smaller count (4): keep max=5, flag conflict.
            r2 = client.post(
                "/intake",
                json=_base_report(
                    lat=28.7503,
                    lng=77.1525,
                    reported_at="2026-12-27T01:01:00Z",
                    victim_count=4,
                    hazards=["smoke"],
                ),
            )
            assert r2.status_code == 200
            body2 = r2.json()
            assert body2["merged"] is True
            assert body2["incident"]["id"] == inc_id
            assert body2["incident"]["victim_count"] == 5
            assert body2["incident"]["report_count"] == 2
            assert body2["incident"]["count_conflict"] is True
            assert len(body2["incident"]["victims"]) == 5
            assert "smoke" in body2["incident"]["hazards"]

            # Third conflicting report with larger count (6): max=6 (never 5+4+6=15), adds V6.
            r3 = client.post(
                "/intake",
                json=_base_report(
                    lat=28.7500,
                    lng=77.1526,
                    reported_at="2026-12-27T01:01:30Z",
                    victim_count=6,
                    hazards=["fuel_leak"],
                ),
            )
            assert r3.status_code == 200
            body3 = r3.json()
            assert body3["incident"]["id"] == inc_id
            assert body3["incident"]["victim_count"] == 6
            assert body3["incident"]["report_count"] == 3
            assert body3["incident"]["count_conflict"] is True
            assert len(body3["incident"]["victims"]) == 6
            assert body3["incident"]["victims"][-1]["priority"] == Priority.YELLOW.value
            assert body3["incident"]["victims"][-1]["provisional"] is True
            assert len(body3["assignments"]) == 6

            events = [LiveEvent.model_validate(ws.receive_json()) for _ in range(6)]
            assert any(e.type == "INCIDENT_MERGED" for e in events)
    store.close()


def test_intake_dedup_separates_opposite_lane_far_and_late_reports(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        r1 = client.post("/intake", json=_base_report(direction="NORTHBOUND", victim_count=2))
        assert r1.status_code == 201
        inc1 = r1.json()["incident"]["id"]

        # Opposite carriageway within 30m -> MUST stay separate.
        r_opp = client.post(
            "/intake",
            json=_base_report(
                lat=28.7497,
                reported_at="2026-12-27T01:00:30Z",
                direction="SOUTHBOUND",
                victim_count=2,
            ),
        )
        assert r_opp.status_code == 201
        assert r_opp.json()["merged"] is False
        assert r_opp.json()["incident"]["id"] != inc1

        # Service lane within 30m -> MUST stay separate.
        r_svc = client.post(
            "/intake",
            json=_base_report(
                lat=28.7496,
                reported_at="2026-12-27T01:00:40Z",
                direction="SERVICE_LANE",
                victim_count=1,
            ),
        )
        assert r_svc.status_code == 201
        assert r_svc.json()["merged"] is False

        # Outside 250m radius -> MUST stay separate.
        r_far = client.post(
            "/intake",
            json=_base_report(
                lat=28.7550,
                reported_at="2026-12-27T01:00:45Z",
                direction="NORTHBOUND",
                victim_count=1,
            ),
        )
        assert r_far.status_code == 201
        assert r_far.json()["merged"] is False

        # Outside 120s window -> MUST stay separate.
        r_late = client.post(
            "/intake",
            json=_base_report(
                lat=28.7496,
                reported_at="2026-12-27T01:05:00Z",
                direction="NORTHBOUND",
                victim_count=1,
            ),
        )
        assert r_late.status_code == 201
        assert r_late.json()["merged"] is False

        assert len(client.get("/incidents").json()) == 5
    store.close()


def test_dispatcher_split_incident_and_preserves_arrived(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        created = client.post("/intake", json=_base_report(victim_count=3)).json()
        inc_id = created["incident"]["id"]
        v1, v2, v3 = [v["id"] for v in created["incident"]["victims"]]

        # Mark v3 ARRIVED before splitting it off.
        a3 = next(a for a in created["assignments"] if a["victim_id"] == v3)
        arr = client.post(
            f"/ambulances/{a3['ambulance_id']}/status",
            json={"status": "ARRIVED", "victim_id": v3},
        )
        assert arr.status_code == 200

        # Cannot split unknown victim or all victims.
        assert (
            client.post(f"/incidents/{inc_id}/split", json={"victim_ids": ["NOPE"]}).status_code
            == 400
        )
        assert (
            client.post(
                f"/incidents/{inc_id}/split", json={"victim_ids": [v1, v2, v3]}
            ).status_code
            == 400
        )

        split = client.post(
            f"/incidents/{inc_id}/split",
            json={
                "victim_ids": [v2, v3],
                "lat": 28.7530,
                "lng": 77.1590,
                "reason": "Opposite-lane crash",
            },
        )
        assert split.status_code == 200
        body = split.json()
        parent = body["parent_incident"]
        child = body["child_incident"]

        assert parent["id"] == inc_id
        assert parent["victim_count"] == 1
        assert [v["id"] for v in parent["victims"]] == [v1]
        assert parent["count_conflict"] is False

        assert child["parent_incident_id"] == inc_id
        assert child["lat"] == 28.7530
        assert child["lng"] == 77.1590
        assert child["victim_count"] == 2
        assert {v["id"] for v in child["victims"]} == {v2, v3}

        # ARRIVED assignment stays locked on child with original hospital.
        child_a3 = next(a for a in body["child_assignments"] if a["victim_id"] == v3)
        assert child_a3["status"] == "ARRIVED"
        assert child_a3["hospital_id"] == a3["hospital_id"]

        # Both incidents persisted cleanly.
        assert len(client.get(f"/incidents/{inc_id}").json()["assignments"]) == 1
        assert len(client.get(f"/incidents/{child['id']}").json()["assignments"]) == 2
    store.close()


def test_chaos_ct_down_no_neuro_no_bay_and_silent(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    intake = _base_report(
        lat=28.6814,
        lng=77.2226,
        victim_count=2,
        observations=[
            {
                "label": "V1",
                "injury_tags": ["head_injury"],
                "can_walk": False,
                "unresponsive": True,
            },
            {
                "label": "V2",
                "injury_tags": ["burn"],
                "can_walk": False,
            },
        ],
    )
    with TestClient(app) as client:
        created = client.post("/intake", json=intake).json()
        inc_id = created["incident"]["id"]
        v1_id = created["incident"]["victims"][0]["id"]
        v2_id = created["incident"]["victims"][1]["id"]

        # 1. CT_DOWN reroutes head-injury V1 away from SIM-H05 while keeping burn V2.
        ct = client.post(
            "/chaos",
            json={"event_type": "CT_DOWN", "incident_id": inc_id, "hospital_id": "SIM-H05"},
        )
        assert ct.status_code == 200
        assert ct.json()["hospital"]["ct_available"] is False
        after_ct = {a["victim_id"]: a["hospital_id"] for a in ct.json()["assignments"]}
        assert after_ct[v1_id] != "SIM-H05"
        assert after_ct[v2_id] == "SIM-H05"

        # 2. NO_NEURO removes neuro capability.
        nn = client.post(
            "/chaos",
            json={"event_type": "NO_NEURO", "incident_id": inc_id, "hospital_id": "SIM-H05"},
        )
        assert nn.status_code == 200
        assert "neuro" not in nn.json()["hospital"]["capabilities"]

        # 3. NO_BAY marks hospital DIVERT and appends audit log.
        nb = client.post(
            "/chaos",
            json={"event_type": "NO_BAY", "incident_id": inc_id, "hospital_id": "SIM-H05"},
        )
        assert nb.status_code == 200
        assert nb.json()["hospital"]["status"] == HospitalStatus.DIVERT.value

        # 4. HOSPITAL_SILENT marks UNKNOWN (never FULL) and emits HOSPITAL_UNKNOWN.
        hs = client.post(
            "/chaos",
            json={
                "event_type": "HOSPITAL_SILENT",
                "incident_id": inc_id,
                "hospital_id": "SIM-H05",
            },
        )
        assert hs.status_code == 200
        assert hs.json()["hospital"]["status"] == HospitalStatus.UNKNOWN.value
        assert any(
            e.type == "HOSPITAL_UNKNOWN" and e.payload.get("message") == "call hospital"
            for e in store.list_events(inc_id)
        )
    store.close()


def test_chaos_deterioration_escalates_and_preserves_bystander_black_guard(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    intake = _base_report(
        victim_count=1,
        observations=[
            {
                "label": "V1",
                "injury_tags": ["limb_fracture"],
                "can_walk": True,
            }
        ],
    )
    with TestClient(app) as client:
        created = client.post("/intake", json=intake).json()
        inc_id = created["incident"]["id"]
        v1 = created["incident"]["victims"][0]
        assert v1["priority"] == Priority.GREEN.value
        assert v1["unstable"] is False

        det = client.post(
            "/chaos",
            json={
                "event_type": "DETERIORATION",
                "incident_id": inc_id,
                "victim_id": v1["id"],
                "new_resp_rate": 36,
                "new_airway_compromised": True,
                "new_uncontrolled_bleeding": True,
            },
        )
        assert det.status_code == 200
        updated = det.json()["victim"]
        assert updated["priority"] == Priority.RED.value
        assert updated["unstable"] is True
        assert updated["triage_source"] == TriageSource.BYSTANDER.value

        # ADR-007 safeguard via real T03 apply_triage_update:
        # partial paramedic update without breathing_after_airway must not emit BLACK.
        store.update_victim_triage(
            v1["id"],
            TriageUpdateRequest(
                triage_source=TriageSource.BYSTANDER,
                can_walk=False,
                breathing_after_airway=False,
            ),
        )
        para = client.post(
            f"/victims/{v1['id']}/triage",
            json={"triage_source": "PARAMEDIC", "can_walk": False},
        )
        assert para.status_code == 200
        assert para.json()["victim"]["priority"] == Priority.RED.value
        assert para.json()["victim"]["provisional"] is False
    store.close()


def test_chaos_road_jam_reroutes_and_persists_across_reload(tmp_path: Path) -> None:
    db_path = tmp_path / "road_jam.db"
    cfg = RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}")
    store1 = StateStore(cfg)
    app = create_app(state_store=store1)
    intake = _base_report(
        lat=28.7362,
        lng=77.1294,
        victim_count=1,
        observations=[
            {
                "label": "V1",
                "injury_tags": ["limb_fracture"],
                "can_walk": False,
            }
        ],
    )
    with TestClient(app) as client:
        created = client.post("/intake", json=intake).json()
        inc_id = created["incident"]["id"]
        v1_id = created["incident"]["victims"][0]["id"]
        assert created["assignments"][0]["hospital_id"] == "SIM-H01"

        jam = client.post(
            "/chaos",
            json={
                "event_type": "ROAD_JAM",
                "incident_id": inc_id,
                "hospital_id": "SIM-H01",
                "road_jam_extra_min": 30.0,
            },
        )
        assert jam.status_code == 200
        assert jam.json()["road_jam_extra_min"] == 30.0
        assert jam.json()["assignments"][0]["hospital_id"] != "SIM-H01"
        assert v1_id in jam.json()["rerouted_victims"]
    store1.close()

    # Re-open SQLite DB and verify jam override persists on re-optimization.
    store2 = StateStore(cfg)
    try:
        jams = store2.get_road_jam_overrides(inc_id)
        assert jams[(inc_id, "SIM-H01")] == 30.0
        _, assignments, _ = store2.reoptimize_incident(inc_id)
        assert assignments[0].hospital_id != "SIM-H01"
    finally:
        store2.close()


def test_chaos_validation_errors(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        assert client.post("/chaos", json={"event_type": "CT_DOWN"}).status_code == 400
        assert client.post("/chaos", json={"event_type": "ROAD_JAM"}).status_code == 400
        assert client.post("/chaos", json={"event_type": "DETERIORATION"}).status_code == 400
        assert (
            client.post(
                "/chaos", json={"event_type": "DETERIORATION", "victim_id": "V1"}
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/chaos",
                json={"event_type": "CT_DOWN", "hospital_id": "NOPE"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/chaos",
                json={
                    "event_type": "DETERIORATION",
                    "victim_id": "NOPE",
                    "new_resp_rate": 35,
                },
            ).status_code
            == 404
        )
    store.close()
