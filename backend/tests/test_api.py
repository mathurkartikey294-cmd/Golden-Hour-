"""Integration and unit tests for T05 (SQLite state store, REST API, WS /live)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.main import create_app
from contracts.schemas import HospitalRespondAction, HospitalStatus, LiveEvent, Priority

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "contracts" / "examples"
HOSPITALS_SEED = ROOT / "data" / "hospitals.json"


def _make_store(tmp_path: Path, db_name: str = "test.db") -> StateStore:
    db_path = tmp_path / db_name
    cfg = RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}", data_mode="SIMULATED")
    return StateStore(cfg)


def _sample_intake() -> dict:
    return json.loads((EXAMPLES / "intake_report.json").read_text(encoding="utf-8"))


def test_health_endpoint(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        res = client.get("/health")
    store.close()
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "data_mode": "SIMULATED"}


def test_intake_creates_incident_persists_in_sqlite_and_assigns(tmp_path: Path) -> None:
    db_path = tmp_path / "persist.db"
    cfg = RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}")
    store1 = StateStore(cfg)
    app = create_app(state_store=store1)

    with TestClient(app) as client:
        res = client.post("/intake", json=_sample_intake())
        assert res.status_code == 201
        body = res.json()
        inc_id = body["incident"]["id"]
        assert body["incident"]["victim_count"] == 5
        assert len(body["incident"]["victims"]) == 5
        assert all(v["provisional"] is True for v in body["incident"]["victims"])
        # Bystander V1 is unresponsive/bleeding -> RED; unknown vitals -> YELLOW minimum
        v1 = body["incident"]["victims"][0]
        v3 = body["incident"]["victims"][2]
        assert v1["priority"] == Priority.RED.value
        assert v1["unstable"] is True
        assert v3["priority"] == Priority.YELLOW.value
        assert len(body["assignments"]) == 5
        assert all("CP-SAT" in a["reason"] or "greedy fallback" in a["reason"] for a in body["assignments"])

        get_res = client.get(f"/incidents/{inc_id}")
        assert get_res.status_code == 200
        assert get_res.json()["incident"]["id"] == inc_id
    store1.close()

    # Re-open a fresh StateStore against the same SQLite file to verify persistence.
    store2 = StateStore(cfg)
    try:
        reloaded = store2.get_incident(inc_id)
        assert reloaded.id == inc_id
        assert len(store2.get_assignments(inc_id)) == 5
    finally:
        store2.close()


def test_intake_rejects_priority_field(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    bad = _sample_intake()
    bad["priority"] = "RED"
    with TestClient(app) as client:
        res = client.post("/intake", json=bad)
    store.close()
    assert res.status_code == 422


def test_hospital_respond_adr006_option_b_and_seed_unchanged(tmp_path: Path) -> None:
    seed_bytes_before = HOSPITALS_SEED.read_bytes()
    store = _make_store(tmp_path)
    app = create_app(state_store=store)

    with TestClient(app) as client:
        created = client.post("/intake", json=_sample_intake()).json()
        inc_id = created["incident"]["id"]

        # Trigger CT_DOWN, NO_NEURO, NO_BAY, and UNKNOWN on SIM-H01.
        r1 = client.post(
            "/hospitals/SIM-H01/respond",
            json={"action": "CT_DOWN", "incident_id": inc_id, "note": "scanner down"},
        )
        assert r1.status_code == 200
        assert r1.json()["hospital"]["ct_available"] is False

        r2 = client.post(
            "/hospitals/SIM-H01/respond",
            json={"action": "NO_NEURO", "incident_id": inc_id, "note": "neuro surgeon out"},
        )
        assert r2.status_code == 200
        assert "neuro" not in r2.json()["hospital"]["capabilities"]

        r3 = client.post(
            "/hospitals/SIM-H01/respond",
            json={"action": "NO_BAY", "incident_id": inc_id},
        )
        assert r3.status_code == 200
        assert r3.json()["hospital"]["free_resus_bays"] == 0
        assert r3.json()["hospital"]["status"] == HospitalStatus.DIVERT.value

        # Simulate silence -> UNKNOWN (never FULL)
        h_unk, _ = store.mark_hospital_unknown("SIM-H01", inc_id)
        assert h_unk.status == HospitalStatus.UNKNOWN

        # ADR-006 Option (b): ACCEPT clears ONLY NO_BAY and UNKNOWN; preserves CT_DOWN & NO_NEURO.
        r_acc = client.post(
            "/hospitals/SIM-H01/respond",
            json={"action": "ACCEPT", "incident_id": inc_id},
        )
        assert r_acc.status_code == 200
        hosp = r_acc.json()["hospital"]
        ov = r_acc.json()["override"]
        assert hosp["status"] == HospitalStatus.ACCEPT.value
        assert hosp["free_resus_bays"] == 1
        assert ov["no_bay"] is False
        assert ov["unknown"] is False
        assert ov["ct_down"] is True
        assert ov["no_neuro"] is True
        assert hosp["ct_available"] is False
        assert "neuro" not in hosp["capabilities"]

        # Explicit reset restores CT_DOWN and NO_NEURO cleanly.
        h_reset, ov_reset = store.clear_hospital_override("SIM-H01")
        assert h_reset.ct_available is True
        assert "neuro" in h_reset.capabilities
        assert ov_reset.ct_down is False
        assert ov_reset.no_neuro is False
    store.close()

    assert HOSPITALS_SEED.read_bytes() == seed_bytes_before


def test_ct_down_affects_only_victims_needing_ct(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    # SIM-H05 has 2 free resus bays plus trauma, ct, neuro, burns, icu.
    intake = {
        "lat": 28.6814,
        "lng": 77.2226,
        "reported_at": "2026-12-26T17:12:00Z",
        "victim_count": 2,
        "observations": [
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
        "hazards": [],
        "confidence": 0.9,
    }
    with TestClient(app) as client:
        created = client.post("/intake", json=intake).json()
        inc_id = created["incident"]["id"]
        v1_id = created["incident"]["victims"][0]["id"]
        v2_id = created["incident"]["victims"][1]["id"]
        before = {a["victim_id"]: a["hospital_id"] for a in created["assignments"]}
        assert before[v1_id] == "SIM-H05"
        assert before[v2_id] == "SIM-H05"

        res = client.post(
            "/hospitals/SIM-H05/respond",
            json={"action": "CT_DOWN", "incident_id": inc_id},
        )
        assert res.status_code == 200
        after = {a["victim_id"]: a["hospital_id"] for a in res.json()["assignments"]}
        # Head injury requires CT -> must leave SIM-H05. Burn does not -> stays at SIM-H05.
        assert after[v1_id] != "SIM-H05"
        assert after[v2_id] == "SIM-H05"
    store.close()


def test_unstable_victim_not_blocked_by_divert(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    intake = {
        "lat": 28.7362,
        "lng": 77.1294,
        "reported_at": "2026-12-26T17:12:00Z",
        "victim_count": 1,
        "observations": [
            {
                "label": "V1",
                "injury_tags": ["head_injury", "severe_bleeding"],
                "can_walk": False,
                "airway_compromised": True,
                "uncontrolled_bleeding": True,
            }
        ],
        "hazards": [],
        "confidence": 0.95,
    }
    with TestClient(app) as client:
        created = client.post("/intake", json=intake).json()
        inc_id = created["incident"]["id"]
        for h in store.list_hospitals():
            store.apply_hospital_action(h.id, HospitalRespondAction.NO_BAY, inc_id)
        opt = client.post(f"/incidents/{inc_id}/optimize")
        assert opt.status_code == 200
        assignments = opt.json()["assignments"]
        assert len(assignments) == 1
        assert "UNSTABLE overrides DIVERT" in assignments[0]["reason"]
    store.close()


def test_unknown_hospital_sets_call_hospital_flag_when_only_option(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        created = client.post("/intake", json=_sample_intake()).json()
        inc_id = created["incident"]["id"]
        for h in store.list_hospitals():
            store.mark_hospital_unknown(h.id, inc_id)
        opt = client.post(f"/incidents/{inc_id}/optimize")
        assert opt.status_code == 200
        assignments = opt.json()["assignments"]
        assert assignments
        assert all(a["call_hospital"] is True for a in assignments)
    store.close()


def test_paramedic_triage_override_and_black_rule(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        created = client.post("/intake", json=_sample_intake()).json()
        v2_id = created["incident"]["victims"][1]["id"]
        v3_id = created["incident"]["victims"][2]["id"]

        # Bystander cannot produce BLACK even if breathing_after_airway=False.
        bystander_res = client.post(
            f"/victims/{v3_id}/triage",
            json={"triage_source": "BYSTANDER", "breathing_after_airway": False},
        )
        assert bystander_res.status_code == 200
        assert bystander_res.json()["victim"]["priority"] != Priority.BLACK.value
        assert bystander_res.json()["victim"]["provisional"] is True

        # Paramedic RR > 30 overrides provisional priority to RED.
        para_red = client.post(
            f"/victims/{v2_id}/triage",
            json={
                "triage_source": "PARAMEDIC",
                "can_walk": False,
                "breathing_after_airway": True,
                "resp_rate": 34,
                "radial_pulse_present": True,
                "cap_refill_gt_2s": False,
                "obeys_commands": True,
            },
        )
        assert para_red.status_code == 200
        assert para_red.json()["victim"]["priority"] == Priority.RED.value
        assert para_red.json()["victim"]["provisional"] is False

        # Paramedic breathing_after_airway=False returns BLACK.
        para_black = client.post(
            f"/victims/{v3_id}/triage",
            json={"triage_source": "PARAMEDIC", "breathing_after_airway": False},
        )
        assert para_black.status_code == 200
        assert para_black.json()["victim"]["priority"] == Priority.BLACK.value
        assert para_black.json()["victim"]["provisional"] is False
    store.close()


def test_ambulance_status_and_arrived_never_rerouted(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        created = client.post("/intake", json=_sample_intake()).json()
        inc_id = created["incident"]["id"]
        first = created["assignments"][0]
        amb_id = first["ambulance_id"]
        vic_id = first["victim_id"]
        orig_hospital = first["hospital_id"]

        arrived = client.post(
            f"/ambulances/{amb_id}/status",
            json={"status": "ARRIVED", "victim_id": vic_id, "lat": 28.7362, "lng": 77.1294},
        )
        assert arrived.status_code == 200
        assert arrived.json()["assignment"]["status"] == "ARRIVED"

        # Reverting ARRIVED must be rejected.
        revert = client.post(
            f"/ambulances/{amb_id}/status",
            json={"status": "EN_ROUTE_SCENE", "victim_id": vic_id},
        )
        assert revert.status_code == 409

        # Even if hospital marks CT_DOWN & NO_NEURO, ARRIVED assignment is preserved.
        client.post(
            f"/hospitals/{orig_hospital}/respond",
            json={"action": "CT_DOWN", "incident_id": inc_id},
        )
        inc_state = client.get(f"/incidents/{inc_id}").json()
        updated = next(a for a in inc_state["assignments"] if a["victim_id"] == vic_id)
        assert updated["hospital_id"] == orig_hospital
        assert updated["status"] == "ARRIVED"
    store.close()


def test_websocket_live_receives_connected_and_intake_events(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        with client.websocket_connect("/live") as ws:
            welcome = LiveEvent.model_validate(ws.receive_json())
            assert welcome.type == "CONNECTED"
            assert welcome.data_mode == "SIMULATED"

            res = client.post("/intake", json=_sample_intake())
            assert res.status_code == 201
            ev1 = LiveEvent.model_validate(ws.receive_json())
            ev2 = LiveEvent.model_validate(ws.receive_json())
            assert {ev1.type, ev2.type} == {"INCIDENT_CREATED", "PLAN_UPDATED"}
    store.close()


def test_split_and_chaos_active_after_t07(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        split_res = client.post("/incidents/NOPE/split", json={"victim_ids": ["V1"]})
        chaos_res = client.post(
            "/chaos",
            json={"event_type": "ROAD_JAM", "incident_id": "NOPE", "hospital_id": "SIM-H01"},
        )
    store.close()
    assert split_res.status_code == 404
    assert chaos_res.status_code == 404


def test_not_found_errors(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        assert client.get("/incidents/NOPE").status_code == 404
        assert client.post("/incidents/NOPE/optimize").status_code == 404
        assert (
            client.post(
                "/hospitals/NOPE/respond",
                json={"action": "ACCEPT", "incident_id": "NOPE"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/victims/NOPE/triage",
                json={"triage_source": "PARAMEDIC", "can_walk": True},
            ).status_code
            == 404
        )
        assert (
            client.post("/ambulances/NOPE/status", json={"status": "AT_SCENE"}).status_code == 404
        )
    store.close()


def test_shift_heartbeat_and_override_audit_endpoints(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    with TestClient(app) as client:
        created = client.post("/intake", json=_sample_intake()).json()
        inc_id = created["incident"]["id"]

        hb = client.post(
            "/hospitals/SIM-H01/heartbeat",
            json={
                "er_load": "AMBER",
                "ct_available": True,
                "neuro_mode": "ON_CALL",
                "actor_id": "er_lead",
            },
        )
        assert hb.status_code == 200
        assert hb.json()["hospital"]["er_load"] == "AMBER"
        assert hb.json()["hospital"]["neuro_mode"] == "ON_CALL"

        r_red = client.post(
            "/hospitals/SIM-H01/respond",
            json={"action": "NO_BAY", "incident_id": inc_id, "actor_id": "desk_1"},
        )
        assert r_red.status_code == 200

        audit = client.get("/audit/overrides?hospital_id=SIM-H01")
        assert audit.status_code == 200
        body = audit.json()
        assert body["summary_by_hospital"]["SIM-H01"]["SHIFT_HEARTBEAT"] == 1
        assert body["summary_by_hospital"]["SIM-H01"]["NO_BAY"] == 1
        assert len(body["entries"]) == 2
    store.close()
