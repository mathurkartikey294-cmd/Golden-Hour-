"""End-to-end backend smoke test for T13 integration (no live Gemini/Telegram required)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.main import create_app


def test_t13_end_to_end_demo_flow_without_external_keys(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    db_path = tmp_path / "t13_demo.db"
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}"))
    app = create_app(state_store=store)
    try:
        with TestClient(app) as client:
            # 1. Free-text Hinglish intake via POST /intake/text (safe fallback when no Gemini key).
            r1 = client.post(
                "/intake/text",
                json={
                    "text": "Mukarba flyover pe takkar, 5 log ghayal, ek behosh, sar se khoon beh raha",
                    "lat": 28.7495,
                    "lng": 77.1525,
                    "direction": "NORTHBOUND",
                },
            )
            assert r1.status_code == 201
            b1 = r1.json()
            assert b1["merged"] is False
            assert b1["used_fallback"] is True
            assert "priority" not in b1
            assert isinstance(b1["follow_up_questions"], list)
            inc_id = b1["incident"]["id"]
            assert b1["incident"]["victim_count"] == 5
            assert len(b1["assignments"]) == 5

            # 2. Same-lane duplicate merges with max=5 and count_conflict=True (never sums).
            r2 = client.post(
                "/intake/text",
                json={
                    "text": "Same accident 4 log ghayal",
                    "lat": 28.7501,
                    "lng": 77.1526,
                    "direction": "NORTHBOUND",
                    "victim_count": 4,
                },
            )
            assert r2.status_code == 200
            assert r2.json()["merged"] is True
            assert r2.json()["incident"]["id"] == inc_id
            assert r2.json()["incident"]["victim_count"] == 5
            assert r2.json()["incident"]["count_conflict"] is True

            # 3. Opposite carriageway stays separate.
            r_opp = client.post(
                "/intake/text",
                json={
                    "text": "Opposite side bike crash",
                    "lat": 28.7497,
                    "lng": 77.1525,
                    "direction": "SOUTHBOUND",
                    "victim_count": 2,
                },
            )
            assert r_opp.status_code == 201
            assert r_opp.json()["incident"]["id"] != inc_id

            # 4. Paramedic 1-tap override flips provisional -> False.
            v1_id = b1["incident"]["victims"][0]["id"]
            triage_res = client.post(
                f"/victims/{v1_id}/triage",
                json={
                    "triage_source": "PARAMEDIC",
                    "can_walk": False,
                    "breathing_after_airway": True,
                    "obeys_commands": True,
                    "airway_compromised": False,
                    "uncontrolled_bleeding": True,
                },
            )
            assert triage_res.status_code == 200
            assert triage_res.json()["victim"]["provisional"] is False
            assert triage_res.json()["victim"]["unstable"] is True

            # 5. <5 min gate lock prevents mid-transit reroute even on heartbeat CT=OFF.
            assigned_v1 = next(
                a for a in triage_res.json()["assignments"] if a["victim_id"] == v1_id
            )
            locked_hosp = assigned_v1["hospital_id"]
            lock_res = client.post(
                f"/ambulances/{assigned_v1['ambulance_id']}/status",
                json={
                    "status": "EN_ROUTE_HOSPITAL",
                    "victim_id": v1_id,
                    "eta_hospital_remaining_min": 2.5,
                },
            )
            assert lock_res.status_code == 200
            assert lock_res.json()["assignment"]["route_locked"] is True

            hb_res = client.post(
                f"/hospitals/{locked_hosp}/heartbeat",
                json={
                    "er_load": "AMBER",
                    "ct_available": False,
                    "neuro_mode": "ON_CALL",
                    "actor_id": "er_lead",
                },
            )
            assert hb_res.status_code == 200
            assert inc_id in hb_res.json()["affected_incidents"]

            after_hb = client.get(f"/incidents/{inc_id}").json()
            v1_after = next(a for a in after_hb["assignments"] if a["victim_id"] == v1_id)
            assert v1_after["hospital_id"] == locked_hosp
            assert v1_after["route_locked"] is True

            # 6. Audit log recorded shift heartbeat immutably.
            audit = client.get(f"/audit/overrides?hospital_id={locked_hosp}").json()
            assert audit["summary_by_hospital"][locked_hosp]["SHIFT_HEARTBEAT"] == 1

            # 7. First-aid JSON router endpoints return verbatim placeholder or fallback card.
            fa_list = client.get("/first-aid?tags=head_injury,Head%20Injury,unknown_tag")
            assert fa_list.status_code == 200
            fa_body = fa_list.json()
            assert "head_injury" in fa_body["supported_tags"]
            assert [c["tag"] for c in fa_body["cards"]] == ["head_injury", "fallback"]
            assert all(c["is_placeholder"] is True for c in fa_body["cards"])

            fa_one = client.get("/first-aid/severe_bleeding")
            assert fa_one.status_code == 200
            assert fa_one.json()["matched"] is True
            assert fa_one.json()["title"] == "TODO_VERIFIED_TEXT"

            fa_fb = client.get("/first-aid/nonexistent_injury")
            assert fa_fb.status_code == 200
            assert fa_fb.json()["matched"] is False
            assert fa_fb.json()["tag"] == "fallback"
    finally:
        store.close()
