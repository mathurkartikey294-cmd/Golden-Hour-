"""Unit and scenario tests for OR-Tools CP-SAT optimizer (T04)."""

from __future__ import annotations

import inspect
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.app.core.optimizer import optimize, optimize_incident
from backend.app.core.routing import HaversineRouter, RouteEstimate, RoutingProvider
from backend.app.core.state import OptimizerFn, RuntimeConfig, StateStore
from backend.app.core.triage import triage_victim
from backend.tests.test_seed_data import (
    load_mci_scenario,
    load_seed_ambulances,
    load_seed_hospitals,
)
from contracts.schemas import (
    Ambulance,
    AmbulanceType,
    Assignment,
    AssignmentStatus,
    Hospital,
    HospitalRespondAction,
    HospitalStatus,
    Incident,
    Priority,
    TriageSource,
    Victim,
)

BASE_TIME = datetime(2026, 12, 26, 17, 12, 0, tzinfo=timezone.utc)
SCENE_LAT = 28.7495
SCENE_LNG = 77.1525


def _cfg(**overrides: object) -> RuntimeConfig:
    defaults: dict[str, object] = {
        "database_url": "sqlite:///:memory:",
        "data_mode": "SIMULATED",
        "queue_penalty_min": 20.0,
        "loading_time_min": 3.0,
        "reroute_min_saving_min": 5.0,
        "hospital_timeout_sec": 45,
        "unknown_hospital_penalty_min": 25.0,
        "als_max_extra_wait_min": 8.0,
    }
    defaults.update(overrides)
    return RuntimeConfig(**defaults)  # type: ignore[arg-type]


def _make_hospital(
    hid: str,
    *,
    lat: float = SCENE_LAT,
    lng: float = SCENE_LNG,
    capabilities: list[str] | None = None,
    free_resus_bays: int = 2,
    ct_available: bool = True,
    designated: bool = False,
    status: HospitalStatus = HospitalStatus.ACCEPT,
) -> Hospital:
    return Hospital(
        id=hid,
        name=f"{hid} (Simulated)",
        lat=lat,
        lng=lng,
        capabilities=list(capabilities if capabilities is not None else ["trauma", "ct", "neuro", "ortho", "burns", "icu"]),
        free_resus_bays=free_resus_bays,
        ct_available=ct_available,
        designated=designated,
        status=status,
        updated_at=BASE_TIME,
        simulated=True,
    )


def _make_ambulance(
    aid: str,
    amb_type: AmbulanceType = AmbulanceType.ALS,
    *,
    lat: float = SCENE_LAT,
    lng: float = SCENE_LNG,
    available_offset_min: float = 0.0,
) -> Ambulance:
    return Ambulance(
        id=aid,
        type=amb_type,
        lat=lat,
        lng=lng,
        available_at=BASE_TIME + timedelta(minutes=available_offset_min),
        simulated=True,
    )


def _make_victim(
    vid: str,
    priority: Priority = Priority.RED,
    *,
    unstable: bool = False,
    injury_tags: list[str] | None = None,
    required_capabilities: list[str] | None = None,
    provisional: bool = True,
) -> Victim:
    return Victim(
        id=vid,
        priority=priority,
        provisional=provisional,
        unstable=unstable,
        injury_tags=list(injury_tags or []),
        required_capabilities=list(required_capabilities if required_capabilities is not None else ["trauma"]),
        triage_source=TriageSource.PARAMEDIC if not provisional else TriageSource.BYSTANDER,
    )


def _make_incident(
    victims: list[Victim],
    *,
    incident_id: str = "INC-TEST",
    lat: float = SCENE_LAT,
    lng: float = SCENE_LNG,
) -> Incident:
    return Incident(
        id=incident_id,
        lat=lat,
        lng=lng,
        reported_at=BASE_TIME,
        victim_count=max(1, len(victims)),
        victims=victims,
        hazards=[],
        confidence=0.95,
    )


class _MatrixRouter:
    """Deterministic RoutingProvider backed by an explicit `(origin_id, dest_id)` duration map."""

    def __init__(self, times: dict[tuple[str, str], float], default_min: float = 5.0) -> None:
        self._times = dict(times)
        self._default_min = default_min
        self.calls: list[tuple[str | None, str | None, str | None]] = []

    def estimate(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: dict | None = None,
    ) -> RouteEstimate:
        del origin, destination
        self.calls.append((origin_id, dest_id, route_key))
        base = self._times.get((origin_id or "", dest_id or ""))
        if base is None:
            base = self._times.get((dest_id or "", origin_id or ""), self._default_min)
        extra = 0.0
        if road_jam_extra_min:
            if (origin_id, dest_id) in road_jam_extra_min:
                extra = float(road_jam_extra_min[(origin_id, dest_id)])
            elif route_key is not None and route_key in road_jam_extra_min:
                extra = float(road_jam_extra_min[route_key])
            elif dest_id is not None and dest_id in road_jam_extra_min:
                extra = float(road_jam_extra_min[dest_id])
            elif origin_id is not None and origin_id in road_jam_extra_min:
                extra = float(road_jam_extra_min[origin_id])
        return RouteEstimate(
            distance_km=1.0,
            duration_min=round(base + extra, 2),
            jam_extra_min=extra,
            provider="matrix",
            used_fallback=False,
        )

    def travel_time_min(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: dict | None = None,
    ) -> float:
        return self.estimate(
            origin,
            destination,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
            road_jam_extra_min=road_jam_extra_min,
        ).duration_min


def _build_mci_104() -> tuple[Incident, list[Hospital], list[Ambulance]]:
    scenario = load_mci_scenario()
    hospitals = load_seed_hospitals()
    ambulances = load_seed_ambulances()
    victims = [
        triage_victim(
            victim_id=raw["id"],
            injury_tags=raw.get("injury_tags", []),
            triage_source=TriageSource(raw["triage_source"]),
            can_walk=raw.get("can_walk"),
            breathing_after_airway=raw.get("breathing_after_airway"),
            resp_rate=raw.get("resp_rate"),
            radial_pulse_present=raw.get("radial_pulse_present"),
            cap_refill_gt_2s=raw.get("cap_refill_gt_2s"),
            obeys_commands=raw.get("obeys_commands"),
            airway_compromised=raw.get("airway_compromised"),
            uncontrolled_bleeding=raw.get("uncontrolled_bleeding"),
        )
        for raw in scenario["victims"]
    ]
    reported_at = datetime.fromisoformat(scenario["reported_at"].replace("Z", "+00:00"))
    incident = Incident(
        id=scenario["id"],
        lat=scenario["lat"],
        lng=scenario["lng"],
        reported_at=reported_at,
        victim_count=scenario["victim_count"],
        victims=victims,
        hazards=[],
        confidence=0.9,
    )
    return incident, hospitals, ambulances


# --- 1. MCI-104 end-to-end ---


def test_mci_104_end_to_end_and_deterministic() -> None:
    incident, hospitals, ambulances = _build_mci_104()
    hosp_map = {h.id: h for h in hospitals}
    vic_map = {v.id: v for v in incident.victims}
    cfg = _cfg()

    run1 = optimize(incident, hospitals, ambulances, [], cfg, set())
    run2 = optimize(incident, hospitals, ambulances, [], cfg, set())

    # Deterministic repeat run and incident-victim ordering.
    assert run1 == run2
    assert [a.victim_id for a in run1] == ["V1", "V2", "V3", "V4", "V5"]
    assert len({a.victim_id for a in run1}) == 5

    # Only 4 ambulances for 5 victims -> multi-trip must be triggered.
    assert any(a.trip_number >= 2 for a in run1)
    by_vic = {a.victim_id: a for a in run1}
    assert by_vic["V1"].ambulance_id == "SIM-A01"  # ALS within 8 min of SIM-A03 BLS

    # Every assignment validates schema, respects capabilities, and computes pure total_min.
    for assignment in run1:
        Assignment.model_validate(assignment.model_dump())
        v = vic_map[assignment.victim_id]
        h = hosp_map[assignment.hospital_id]
        for cap in v.required_capabilities:
            assert cap in h.capabilities
            if cap == "ct":
                assert h.ct_available is True
        assert assignment.total_min == pytest.approx(
            round(
                assignment.eta_scene_min
                + assignment.loading_min
                + assignment.drive_min
                + assignment.queue_min,
                2,
            ),
            abs=1e-9,
        )
        assert assignment.call_hospital is False
        assert "CP-SAT optimal" in assignment.reason

    # SIM-H06 (basic, 0 bays) must never receive trauma/neuro/ortho/burns victims.
    for vid in ("V1", "V2", "V3", "V4"):
        assert by_vic[vid].hospital_id != "SIM-H06"

    # Head-injury victims (V1, V2) should spread across hospitals to avoid 20 min CT queue.
    assert by_vic["V1"].hospital_id != by_vic["V2"].hospital_id


# --- 2. Capability filtering & CT_DOWN / NO_NEURO scoping ---


def test_ct_down_and_no_neuro_affect_only_requiring_victims() -> None:
    h_main = _make_hospital(
        "H-MAIN",
        capabilities=["trauma", "ct", "neuro", "ortho"],
        free_resus_bays=3,
        ct_available=True,
    )
    h_alt = _make_hospital(
        "H-ALT",
        capabilities=["trauma", "ct", "neuro", "ortho"],
        free_resus_bays=3,
        ct_available=True,
    )
    router = _MatrixRouter({("INC-TEST", "H-MAIN"): 3.0, ("INC-TEST", "H-ALT"): 12.0})
    v_head = _make_victim(
        "V-HEAD",
        Priority.RED,
        injury_tags=["head_injury"],
        required_capabilities=["trauma", "ct", "neuro"],
    )
    v_ortho = _make_victim(
        "V-ORTHO",
        Priority.YELLOW,
        injury_tags=["limb_fracture"],
        required_capabilities=["trauma", "ortho"],
    )
    incident = _make_incident([v_head, v_ortho])
    ambs = [_make_ambulance("A1"), _make_ambulance("A2")]
    cfg = _cfg()

    initial = optimize_incident(incident, [h_main, h_alt], ambs, [], cfg, routing_provider=router)
    assert {a.victim_id: a.hospital_id for a in initial} == {
        "V-HEAD": "H-MAIN",
        "V-ORTHO": "H-MAIN",
    }

    # CT_DOWN blocks only V-HEAD; V-ORTHO stays at H-MAIN.
    h_main_ct_down = h_main.model_copy(update={"ct_available": False})
    after_ct = optimize_incident(
        incident, [h_main_ct_down, h_alt], ambs, initial, cfg, routing_provider=router
    )
    after_ct_map = {a.victim_id: a for a in after_ct}
    assert after_ct_map["V-HEAD"].hospital_id == "H-ALT"
    assert "capability/status lost" in after_ct_map["V-HEAD"].reason
    assert after_ct_map["V-ORTHO"].hospital_id == "H-MAIN"

    # NO_NEURO blocks only V-HEAD; V-ORTHO stays at H-MAIN.
    h_main_no_neuro = h_main.model_copy(update={"capabilities": ["trauma", "ct", "ortho"]})
    after_neuro = optimize_incident(
        incident, [h_main_no_neuro, h_alt], ambs, initial, cfg, routing_provider=router
    )
    after_neuro_map = {a.victim_id: a for a in after_neuro}
    assert after_neuro_map["V-HEAD"].hospital_id == "H-ALT"
    assert after_neuro_map["V-ORTHO"].hospital_id == "H-MAIN"


def test_no_capable_hospital_unstable_falls_back_stable_skipped() -> None:
    h_trauma = _make_hospital("H-TR", capabilities=["trauma"], free_resus_bays=1)
    h_basic = _make_hospital("H-BA", capabilities=["basic"], free_resus_bays=1)
    router = _MatrixRouter({("INC-TEST", "H-TR"): 8.0, ("INC-TEST", "H-BA"): 2.0})
    v_unstable = _make_victim(
        "V-UNS",
        Priority.RED,
        unstable=True,
        injury_tags=["burn"],
        required_capabilities=["trauma", "burns"],
    )
    v_stable = _make_victim(
        "V-STB",
        Priority.YELLOW,
        unstable=False,
        injury_tags=["burn"],
        required_capabilities=["trauma", "burns"],
    )
    incident = _make_incident([v_unstable, v_stable])
    result = optimize_incident(
        incident, [h_trauma, h_basic], [_make_ambulance("A1"), _make_ambulance("A2")], [], _cfg(), routing_provider=router
    )
    assert [a.victim_id for a in result] == ["V-UNS"]
    assert result[0].hospital_id == "H-TR"  # Prefers trauma hospital over basic
    assert "UNSTABLE fallback hospital" in result[0].reason


# --- 3. Resus bay overflow & head-injury CT queue ---


def test_resus_bay_overflow_and_red_gets_zero_queue_slot() -> None:
    h1 = _make_hospital("H1", free_resus_bays=1)
    router = _MatrixRouter({("H1", "INC-TEST"): 4.0, ("INC-TEST", "H1"): 4.0, ("A1", "INC-TEST"): 2.0, ("A2", "INC-TEST"): 2.0})
    v_red = _make_victim("V-RED", Priority.RED, required_capabilities=["trauma"])
    v_green = _make_victim("V-GRN", Priority.GREEN, required_capabilities=["trauma"])
    incident = _make_incident([v_green, v_red])
    ambs = [_make_ambulance("A1"), _make_ambulance("A2")]

    result = optimize_incident(incident, [h1], ambs, [], _cfg(queue_penalty_min=20.0), routing_provider=router)
    by_vid = {a.victim_id: a for a in result}
    # CP-SAT must assign the 0-min bay slot to RED and the 20-min overflow slot to GREEN.
    assert by_vid["V-RED"].queue_min == 0.0
    assert by_vid["V-GRN"].queue_min == 20.0


def test_head_injury_ct_queue_applies_even_with_free_bays() -> None:
    h1 = _make_hospital("H1", free_resus_bays=5)
    h2 = _make_hospital("H2", free_resus_bays=5)
    # Single hospital test: 2 head-injury victims with 5 free bays still incur 20 min queue.
    router_single = _MatrixRouter({("INC-TEST", "H1"): 4.0, ("A1", "INC-TEST"): 2.0, ("A2", "INC-TEST"): 2.0})
    v1 = _make_victim("V1", Priority.RED, injury_tags=["head_injury"], required_capabilities=["trauma", "ct", "neuro"])
    v2 = _make_victim("V2", Priority.YELLOW, injury_tags=["head_injury"], required_capabilities=["trauma", "ct", "neuro"])
    single = optimize_incident(_make_incident([v1, v2]), [h1], [_make_ambulance("A1"), _make_ambulance("A2")], [], _cfg(), routing_provider=router_single)
    single_map = {a.victim_id: a for a in single}
    assert single_map["V1"].queue_min == 0.0
    assert single_map["V2"].queue_min == 20.0

    # Two hospitals: H2 is 10 min farther, still faster than paying H1's 20 min head-injury queue.
    router_two = _MatrixRouter({("INC-TEST", "H1"): 4.0, ("INC-TEST", "H2"): 14.0, ("A1", "INC-TEST"): 2.0, ("A2", "INC-TEST"): 2.0})
    spread = optimize_incident(_make_incident([v1, v2]), [h1, h2], [_make_ambulance("A1"), _make_ambulance("A2")], [], _cfg(), routing_provider=router_two)
    spread_map = {a.victim_id: a for a in spread}
    assert spread_map["V1"].hospital_id == "H1"
    assert spread_map["V2"].hospital_id == "H2"
    assert spread_map["V2"].queue_min == 0.0


# --- 4. UNSTABLE overrides DIVERT ---


def test_unstable_overrides_divert_while_stable_avoids_divert() -> None:
    h_divert = _make_hospital("H-DIV", status=HospitalStatus.DIVERT, free_resus_bays=2)
    h_accept = _make_hospital("H-ACC", status=HospitalStatus.ACCEPT, free_resus_bays=2)
    router = _MatrixRouter({("INC-TEST", "H-DIV"): 3.0, ("INC-TEST", "H-ACC"): 15.0})
    v_unstable = _make_victim("V-UNS", Priority.RED, unstable=True, required_capabilities=["trauma"])
    v_stable = _make_victim("V-STB", Priority.YELLOW, unstable=False, required_capabilities=["trauma"])
    result = optimize_incident(
        _make_incident([v_unstable, v_stable]),
        [h_divert, h_accept],
        [_make_ambulance("A1"), _make_ambulance("A2")],
        [],
        _cfg(),
        routing_provider=router,
    )
    by_vid = {a.victim_id: a for a in result}
    assert by_vid["V-UNS"].hospital_id == "H-DIV"
    assert "UNSTABLE overrides DIVERT" in by_vid["V-UNS"].reason
    assert by_vid["V-STB"].hospital_id == "H-ACC"


# --- 5. UNKNOWN hospital penalty & call_hospital ---


def test_unknown_hospital_penalty_and_pure_total_min() -> None:
    h_unk = _make_hospital("H-UNK", status=HospitalStatus.UNKNOWN, free_resus_bays=2)
    h_acc_close = _make_hospital("H-ACC-20", status=HospitalStatus.ACCEPT, free_resus_bays=2)
    h_acc_far = _make_hospital("H-ACC-35", status=HospitalStatus.ACCEPT, free_resus_bays=2)
    v = _make_victim("V1", Priority.RED, required_capabilities=["trauma"])
    ambs = [_make_ambulance("A1")]
    cfg = _cfg(unknown_hospital_penalty_min=25.0, loading_time_min=3.0)

    # H-UNK (5) + 25 = 30 > H-ACC-20 (20) -> chooses H-ACC-20.
    router_prefer_accept = _MatrixRouter(
        {("A1", "INC-TEST"): 2.0, ("INC-TEST", "H-UNK"): 5.0, ("INC-TEST", "H-ACC-20"): 20.0}
    )
    res_accept = optimize_incident(_make_incident([v]), [h_unk, h_acc_close], ambs, [], cfg, routing_provider=router_prefer_accept)
    assert res_accept[0].hospital_id == "H-ACC-20"
    assert res_accept[0].call_hospital is False

    # H-UNK (5) + 25 = 30 < H-ACC-35 (35) -> chooses H-UNK, sets call_hospital=True,
    # and excludes the 25 min UNKNOWN penalty from physical total_min!
    router_pick_unk = _MatrixRouter(
        {("A1", "INC-TEST"): 2.0, ("INC-TEST", "H-UNK"): 5.0, ("INC-TEST", "H-ACC-35"): 35.0}
    )
    res_unk = optimize_incident(_make_incident([v]), [h_unk, h_acc_far], ambs, [], cfg, routing_provider=router_pick_unk)
    assert res_unk[0].hospital_id == "H-UNK"
    assert res_unk[0].call_hospital is True
    assert "call hospital" in res_unk[0].reason
    assert res_unk[0].total_min == 10.0  # 2 (scene) + 3 (load) + 5 (drive) + 0 (queue)


# --- 6. Ambulance.available_at & multi-trip round-trip chaining ---


def test_ambulance_available_at_and_multi_trip_round_trip() -> None:
    h = _make_hospital("H1", free_resus_bays=3)
    router = _MatrixRouter(
        {
            ("A1", "INC-TEST"): 2.0,
            ("INC-TEST", "H1"): 6.0,
            ("H1", "INC-TEST"): 7.0,  # Asymmetric return leg to prove return_drive uses H->scene!
        }
    )
    a1 = _make_ambulance("A1", AmbulanceType.ALS, available_offset_min=10.0)
    v1 = _make_victim("V1", Priority.RED, required_capabilities=["trauma"])
    v2 = _make_victim("V2", Priority.YELLOW, required_capabilities=["trauma"])

    result = optimize_incident(_make_incident([v1, v2]), [h], [a1], [], _cfg(loading_time_min=3.0), routing_provider=router)
    by_vid = {a.victim_id: a for a in result}

    # Trip 1: initial wait 10 + amb->scene 2 = 12.
    assert by_vid["V1"].trip_number == 1
    assert by_vid["V1"].eta_scene_min == 12.0
    assert by_vid["V1"].total_min == 21.0  # 12 + 3 + 6 + 0

    # Trip 2: ready at 12 + loading 3 + drive 6 + return 7 = 28 (NO extra amb->scene!).
    assert by_vid["V2"].trip_number == 2
    assert by_vid["V2"].eta_scene_min == 28.0
    assert by_vid["V2"].total_min == 37.0  # 28 + 3 + 6 + 0
    assert "trip #2" in by_vid["V2"].reason
    assert ("H1", "INC-TEST", "H1->INC-TEST") in router.calls


# --- 7. ALS / BLS 8-min rule ---


@pytest.mark.parametrize(
    "als_eta,expected_amb,expected_type",
    [
        (9.0, "A-ALS", AmbulanceType.ALS),   # 7 min slower <= 8 -> ALS
        (10.0, "A-ALS", AmbulanceType.ALS),  # 8 min slower (boundary) <= 8 -> ALS
        (10.01, "A-BLS", AmbulanceType.BLS), # 8.01 min slower > 8 -> BLS
        (11.0, "A-BLS", AmbulanceType.BLS),  # 9 min slower > 8 -> BLS
    ],
)
def test_als_bls_8_min_rule_and_boundary(
    als_eta: float, expected_amb: str, expected_type: AmbulanceType
) -> None:
    h = _make_hospital("H1", free_resus_bays=2)
    router = _MatrixRouter(
        {("A-BLS", "INC-TEST"): 2.0, ("A-ALS", "INC-TEST"): als_eta, ("INC-TEST", "H1"): 4.0}
    )
    ambs = [_make_ambulance("A-BLS", AmbulanceType.BLS), _make_ambulance("A-ALS", AmbulanceType.ALS)]
    v = _make_victim("V1", Priority.RED, required_capabilities=["trauma"])
    result = optimize_incident(_make_incident([v]), [h], ambs, [], _cfg(als_max_extra_wait_min=8.0), routing_provider=router)
    assert result[0].ambulance_id == expected_amb
    if expected_type == AmbulanceType.ALS:
        assert "ALS preferred" in result[0].reason
    else:
        assert "BLS fallback" in result[0].reason


def test_als_bls_no_als_fleet_and_no_gaming_multi_trip() -> None:
    h1 = _make_hospital("H1", free_resus_bays=3)
    h2 = _make_hospital("H2", free_resus_bays=3)
    v_red1 = _make_victim("V1", Priority.RED, required_capabilities=["trauma"])
    v_red2 = _make_victim("V2", Priority.RED, required_capabilities=["trauma"])

    # No ALS in fleet -> BLS handles RED cleanly.
    bls_only = optimize_incident(
        _make_incident([v_red1]),
        [h1],
        [_make_ambulance("B1", AmbulanceType.BLS)],
        [],
        _cfg(),
        routing_provider=_MatrixRouter({("B1", "INC-TEST"): 3.0, ("INC-TEST", "H1"): 4.0}),
    )
    assert bls_only[0].ambulance_id == "B1"

    # Multi-trip ALS close (trip 2 ready at 1 + 3 + 1 + 1 = 6 <= BLS(4) + 8 = 12)
    # -> V1 takes A1 trip 1, V2 takes A1 trip 2 (ALS within 2 extra min of BLS!).
    router_close = _MatrixRouter(
        {
            ("A1", "INC-TEST"): 1.0,
            ("B1", "INC-TEST"): 4.0,
            ("INC-TEST", "H1"): 1.0,
            ("H1", "INC-TEST"): 1.0,
            ("INC-TEST", "H2"): 4.5,
            ("H2", "INC-TEST"): 4.5,
        }
    )
    res_close = optimize_incident(
        _make_incident([v_red1, v_red2]),
        [h1, h2],
        [_make_ambulance("A1", AmbulanceType.ALS), _make_ambulance("B1", AmbulanceType.BLS)],
        [],
        _cfg(loading_time_min=3.0, als_max_extra_wait_min=8.0),
        routing_provider=router_close,
    )
    by_vid = {a.victim_id: a for a in res_close}
    assert by_vid["V1"].ambulance_id == "A1" and by_vid["V1"].trip_number == 1
    assert by_vid["V1"].hospital_id == "H1"  # Never diverted to H2 just to delay trip 2!
    assert by_vid["V2"].ambulance_id == "A1" and by_vid["V2"].trip_number == 2
    assert by_vid["V2"].eta_scene_min == 6.0

    # Far ALS trip 2 (1 + 3 + 6 + 6 = 16 > BLS(4) + 8 = 12) -> V2 must get B1 (BLS), not wait!
    router_far = _MatrixRouter(
        {("A1", "INC-TEST"): 1.0, ("B1", "INC-TEST"): 4.0, ("INC-TEST", "H1"): 6.0, ("H1", "INC-TEST"): 6.0}
    )
    res_far = optimize_incident(
        _make_incident([v_red1, v_red2]),
        [h1],
        [_make_ambulance("A1", AmbulanceType.ALS), _make_ambulance("B1", AmbulanceType.BLS)],
        [],
        _cfg(loading_time_min=3.0, als_max_extra_wait_min=8.0),
        routing_provider=router_far,
    )
    by_vid_far = {a.victim_id: a for a in res_far}
    assert by_vid_far["V1"].ambulance_id == "A1"
    assert by_vid_far["V2"].ambulance_id == "B1"


def test_als_not_stolen_by_green_and_red_not_trapped_by_slow_als() -> None:
    h = _make_hospital("H1", free_resus_bays=3)
    v_red = _make_victim("V-RED", Priority.RED, required_capabilities=["trauma"])
    v_green = _make_victim("V-GRN", Priority.GREEN, required_capabilities=["trauma"])
    ambs = [_make_ambulance("A-ALS", AmbulanceType.ALS), _make_ambulance("A-BLS", AmbulanceType.BLS)]

    # ALS is 7 min slower (<= 8): RED must get ALS, GREEN gets BLS.
    res_within = optimize_incident(
        _make_incident([v_red, v_green]),
        [h],
        ambs,
        [],
        _cfg(als_max_extra_wait_min=8.0),
        routing_provider=_MatrixRouter({("A-ALS", "INC-TEST"): 9.0, ("A-BLS", "INC-TEST"): 2.0}),
    )
    m_within = {a.victim_id: a.ambulance_id for a in res_within}
    assert m_within == {"V-RED": "A-ALS", "V-GRN": "A-BLS"}

    # ALS is 8.5 min slower (> 8): RED gets BLS, GREEN gets ALS.
    res_over = optimize_incident(
        _make_incident([v_red, v_green]),
        [h],
        ambs,
        [],
        _cfg(als_max_extra_wait_min=8.0),
        routing_provider=_MatrixRouter({("A-ALS", "INC-TEST"): 10.5, ("A-BLS", "INC-TEST"): 2.0}),
    )
    m_over = {a.victim_id: a.ambulance_id for a in res_over}
    assert m_over == {"V-RED": "A-BLS", "V-GRN": "A-ALS"}


# --- 8. PM-RAHAT designated flag (tie-breaker only) ---


def test_pm_rahat_is_tie_breaker_only() -> None:
    h_des = _make_hospital("H-DES", designated=True, capabilities=["trauma"], free_resus_bays=2)
    h_non = _make_hospital("H-NON", designated=False, capabilities=["trauma"], free_resus_bays=2)
    v = _make_victim("V1", Priority.YELLOW, required_capabilities=["trauma"])
    ambs = [_make_ambulance("A1")]

    # Exact tie -> designated=True wins.
    tie_res = optimize_incident(
        _make_incident([v]),
        [h_non, h_des],
        ambs,
        [],
        _cfg(),
        routing_provider=_MatrixRouter({("INC-TEST", "H-DES"): 5.0, ("INC-TEST", "H-NON"): 5.0}),
    )
    assert tie_res[0].hospital_id == "H-DES"
    assert "PM-RAHAT tie-breaker" in tie_res[0].reason

    # Non-designated faster by 0.5 min -> non-designated wins!
    faster_res = optimize_incident(
        _make_incident([v]),
        [h_non, h_des],
        ambs,
        [],
        _cfg(),
        routing_provider=_MatrixRouter({("INC-TEST", "H-DES"): 5.5, ("INC-TEST", "H-NON"): 5.0}),
    )
    assert faster_res[0].hospital_id == "H-NON"

    # Non-designated faster by 0.01 min -> STILL wins!
    tiny_res = optimize_incident(
        _make_incident([v]),
        [h_non, h_des],
        ambs,
        [],
        _cfg(),
        routing_provider=_MatrixRouter({("INC-TEST", "H-DES"): 5.01, ("INC-TEST", "H-NON"): 5.00}),
    )
    assert tiny_res[0].hospital_id == "H-NON"

    # Designated missing required capability -> non-designated with capability wins!
    v_neuro = _make_victim("V-N", Priority.RED, required_capabilities=["trauma", "neuro"])
    h_non_neuro = _make_hospital("H-NON-N", designated=False, capabilities=["trauma", "neuro"])
    cap_res = optimize_incident(
        _make_incident([v_neuro]),
        [h_des, h_non_neuro],
        ambs,
        [],
        _cfg(),
        routing_provider=_MatrixRouter({("INC-TEST", "H-DES"): 1.0, ("INC-TEST", "H-NON-N"): 20.0}),
    )
    assert cap_res[0].hospital_id == "H-NON-N"


# --- 9. >5 min reroute hysteresis ---


@pytest.mark.parametrize(
    "alt_drive,should_reroute",
    [
        (5.00, False),  # saving == 5.00 min (<= 5.0) -> KEEP
        (4.99, True),   # saving == 5.01 min (> 5.0) -> REROUTE
        (4.00, True),   # saving == 6.00 min (> 5.0) -> REROUTE
    ],
)
def test_reroute_hysteresis_boundary(alt_drive: float, should_reroute: bool) -> None:
    h_prev = _make_hospital("H-PREV", free_resus_bays=2)
    h_alt = _make_hospital("H-ALT", free_resus_bays=2)
    v = _make_victim("V1", Priority.RED, required_capabilities=["trauma"])
    existing = [
        Assignment(
            victim_id="V1",
            ambulance_id="A1",
            hospital_id="H-PREV",
            eta_scene_min=2.0,
            drive_min=10.0,
            queue_min=0.0,
            total_min=15.0,
            reason="initial",
            trip_number=1,
            status=AssignmentStatus.ASSIGNED,
            loading_min=3.0,
        )
    ]
    router = _MatrixRouter(
        {("A1", "INC-TEST"): 2.0, ("INC-TEST", "H-PREV"): 10.0, ("INC-TEST", "H-ALT"): alt_drive}
    )
    res = optimize_incident(
        _make_incident([v]),
        [h_prev, h_alt],
        [_make_ambulance("A1")],
        existing,
        _cfg(reroute_min_saving_min=5.0),
        routing_provider=router,
    )
    if should_reroute:
        assert res[0].hospital_id == "H-ALT"
        assert "rerouted (saved" in res[0].reason
    else:
        assert res[0].hospital_id == "H-PREV"
        assert "kept (saving" in res[0].reason


def test_force_reevaluate_and_inflight_ambulance_lock() -> None:
    h_prev = _make_hospital("H-PREV", free_resus_bays=2)
    h_alt = _make_hospital("H-ALT", free_resus_bays=2)
    v = _make_victim("V1", Priority.RED, required_capabilities=["trauma"])
    existing = [
        Assignment(
            victim_id="V1",
            ambulance_id="A-OLD",
            hospital_id="H-PREV",
            eta_scene_min=7.5,
            drive_min=10.0,
            queue_min=0.0,
            total_min=20.5,
            reason="in flight",
            trip_number=2,
            status=AssignmentStatus.EN_ROUTE_HOSPITAL,
            loading_min=3.0,
        )
    ]
    router = _MatrixRouter(
        {("A-OLD", "INC-TEST"): 20.0, ("A-NEW", "INC-TEST"): 1.0, ("INC-TEST", "H-PREV"): 10.0, ("INC-TEST", "H-ALT"): 7.0}
    )
    ambs = [_make_ambulance("A-OLD"), _make_ambulance("A-NEW")]

    # Saving is only 3 min: without force_reevaluate, keep H-PREV; keep A-OLD lock!
    kept = optimize_incident(_make_incident([v]), [h_prev, h_alt], ambs, existing, _cfg(), routing_provider=router)
    assert kept[0].hospital_id == "H-PREV"
    assert kept[0].ambulance_id == "A-OLD"
    assert kept[0].eta_scene_min == 7.5
    assert kept[0].trip_number == 2
    assert kept[0].status == AssignmentStatus.EN_ROUTE_HOSPITAL

    # With force_reevaluate_victims={"V1"}, reroutes to H-ALT while preserving A-OLD lock!
    forced = optimize_incident(
        _make_incident([v]), [h_prev, h_alt], ambs, existing, _cfg(), {"V1"}, routing_provider=router
    )
    assert forced[0].hospital_id == "H-ALT"
    assert forced[0].ambulance_id == "A-OLD"
    assert forced[0].eta_scene_min == 7.5
    assert forced[0].trip_number == 2
    assert forced[0].status == AssignmentStatus.EN_ROUTE_HOSPITAL
    assert "forced re-evaluation" in forced[0].reason


# --- 10. ARRIVED never rerouted & occupies slots + trip count ---


def test_arrived_never_rerouted_and_occupies_bay_head_and_trip() -> None:
    h1 = _make_hospital("H1", free_resus_bays=1, ct_available=False, capabilities=["trauma", "ortho"])
    h2 = _make_hospital("H2", free_resus_bays=2)
    v_arrived = _make_victim("V-ARR", Priority.RED, injury_tags=["head_injury"], required_capabilities=["trauma", "ct", "neuro"])
    v_new_head = _make_victim("V-NEW-HD", Priority.RED, injury_tags=["head_injury"], required_capabilities=["trauma", "ct", "neuro"])
    v_new_ortho = _make_victim("V-NEW-OR", Priority.YELLOW, injury_tags=["limb_fracture"], required_capabilities=["trauma", "ortho"])

    arrived_assignment = Assignment(
        victim_id="V-ARR",
        ambulance_id="A1",
        hospital_id="H1",
        eta_scene_min=2.0,
        drive_min=3.0,
        queue_min=0.0,
        total_min=8.0,
        reason="already arrived",
        trip_number=1,
        status=AssignmentStatus.ARRIVED,
        loading_min=3.0,
    )
    router = _MatrixRouter(
        {("A1", "INC-TEST"): 1.0, ("INC-TEST", "H1"): 2.0, ("INC-TEST", "H2"): 5.0}
    )
    res = optimize_incident(
        _make_incident([v_arrived, v_new_head, v_new_ortho]),
        [h1, h2],
        [_make_ambulance("A1")],
        [arrived_assignment],
        _cfg(),
        {"V-ARR"},  # Even forced re-evaluation must NOT reroute ARRIVED!
        routing_provider=router,
    )
    by_vid = {a.victim_id: a for a in res}
    assert by_vid["V-ARR"] == arrived_assignment
    # H1 has 1 bay occupied by V-ARR -> V-NEW-OR gets H2 (5 min) instead of H1 (2 + 20 queue = 22 min).
    assert by_vid["V-NEW-OR"].hospital_id == "H2"
    # Ambulance A1 had ARRIVED trip #1 -> new assignments start at trip #2 and #3.
    assert sorted([by_vid["V-NEW-HD"].trip_number, by_vid["V-NEW-OR"].trip_number]) == [2, 3]

    # Head-injury slot check: if H1 still has CT & 5 free bays, ARRIVED head-injury adds +20 min to a second head-injury victim there.
    h1_ct = _make_hospital("H1", free_resus_bays=5, ct_available=True)
    res_head = optimize_incident(
        _make_incident([v_arrived, v_new_head]),
        [h1_ct],
        [_make_ambulance("A1")],
        [arrived_assignment],
        _cfg(),
        routing_provider=router,
    )
    by_vid_head = {a.victim_id: a for a in res_head}
    assert by_vid_head["V-NEW-HD"].queue_min == 20.0
    assert by_vid_head["V-NEW-HD"].trip_number == 2


# --- 11. BLACK victims skipped ---


def test_black_victim_skipped_and_empty_inputs_safe() -> None:
    h = _make_hospital("H1")
    amb = _make_ambulance("A1")
    v_black = _make_victim("V-BLK", Priority.BLACK, provisional=False, required_capabilities=["trauma", "icu"])
    v_yellow = _make_victim("V-YEL", Priority.YELLOW, required_capabilities=["trauma"])
    res = optimize(_make_incident([v_black, v_yellow]), [h], [amb], [], _cfg(), set())
    assert [a.victim_id for a in res] == ["V-YEL"]

    # Empty hospitals/ambulances returns only locked ARRIVED assignments.
    arr = Assignment(
        victim_id="V-YEL",
        ambulance_id="A1",
        hospital_id="H1",
        eta_scene_min=1.0,
        drive_min=1.0,
        queue_min=0.0,
        total_min=5.0,
        reason="arrived",
        status=AssignmentStatus.ARRIVED,
    )
    assert optimize(_make_incident([v_yellow]), [], [amb], [arr], _cfg(), set()) == [arr]
    assert optimize(_make_incident([v_yellow]), [h], [], [arr], _cfg(), set()) == [arr]


# --- 12. Routing integration (road_jam_extra_min + custom RoutingProvider) ---


def test_road_jam_extra_min_and_custom_routing_provider() -> None:
    h1 = _make_hospital("H1", lat=28.7362, lng=77.1294, free_resus_bays=2)
    h2 = _make_hospital("H2", lat=28.7185, lng=77.1142, free_resus_bays=2)
    v = _make_victim("V1", Priority.RED, required_capabilities=["trauma"])
    amb = _make_ambulance("A1", lat=28.7420, lng=77.1390)
    incident = _make_incident([v])
    hrouter = HaversineRouter()
    assert isinstance(hrouter, RoutingProvider)

    base = optimize_incident(incident, [h1, h2], [amb], [], _cfg(), routing_provider=hrouter)
    assert base[0].hospital_id == "H1"

    jammed = optimize_incident(
        incident,
        [h1, h2],
        [amb],
        [],
        _cfg(),
        routing_provider=hrouter,
        road_jam_extra_min={"INC-TEST->H1": 25.0},
    )
    assert jammed[0].hospital_id == "H2"

    # Custom RoutingProvider overrides haversine completely.
    custom = _MatrixRouter({("A1", "INC-TEST"): 1.5, ("INC-TEST", "H1"): 40.0, ("INC-TEST", "H2"): 2.5})
    assert isinstance(custom, RoutingProvider)
    custom_res = optimize_incident(incident, [h1, h2], [amb], [], _cfg(loading_time_min=3.0), routing_provider=custom)
    assert custom_res[0].hospital_id == "H2"
    assert custom_res[0].eta_scene_min == 1.5
    assert custom_res[0].drive_min == 2.5
    assert custom_res[0].total_min == 7.0


# --- 13. StateStore OptimizerFn compatibility & env weights ---


def test_state_store_optimizer_fn_compatibility(tmp_path: Path) -> None:
    sig_opt = inspect.signature(optimize)
    assert list(sig_opt.parameters.keys()) == [
        "incident",
        "hospitals",
        "ambulances",
        "existing_assignments",
        "config",
        "force_reevaluate_victims",
    ]
    fn: OptimizerFn = optimize  # Static signature check.

    db_path = tmp_path / "opt_state.db"
    store = StateStore(_cfg(database_url=f"sqlite:///{db_path.as_posix()}"))
    try:
        from contracts.schemas import IntakeReport

        example_path = Path(__file__).resolve().parents[2] / "contracts" / "examples" / "intake_report.json"
        report = IntakeReport.model_validate(json.loads(example_path.read_text(encoding="utf-8")))
        inc = store.create_incident_from_intake(report, incident_id="INC-OPT")
        _, assignments, _ = store.reoptimize_incident(inc.id, optimizer_fn=fn)
        assert len(assignments) == len(inc.victims)
        assert all("CP-SAT optimal" in a.reason for a in assignments)

        # Applying CT_DOWN on the head-injury victim's hospital reroutes head injury while preserving ortho/minor.
        v_head = next(v for v in inc.victims if "head_injury" in v.injury_tags)
        head_hosp = next(a.hospital_id for a in assignments if a.victim_id == v_head.id)
        store.apply_hospital_action(head_hosp, HospitalRespondAction.CT_DOWN, inc.id)
        _, after, rerouted = store.reoptimize_incident(inc.id, optimizer_fn=fn)
        new_head_hosp = next(a.hospital_id for a in after if a.victim_id == v_head.id)
        assert new_head_hosp != head_hosp
        assert v_head.id in rerouted
    finally:
        store.close()


def test_env_weights_and_greedy_fallback_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEIGHT_RED", "12")
    monkeypatch.setenv("WEIGHT_YELLOW", "4")
    monkeypatch.setenv("WEIGHT_GREEN", "2")
    h1 = _make_hospital("H1", free_resus_bays=1)
    v_red = _make_victim("V-R", Priority.RED, required_capabilities=["trauma"])
    v_grn = _make_victim("V-G", Priority.GREEN, required_capabilities=["trauma"])
    res = optimize_incident(
        _make_incident([v_red, v_grn]),
        [h1],
        [_make_ambulance("A1"), _make_ambulance("A2")],
        [],
        _cfg(),
        routing_provider=_MatrixRouter({("INC-TEST", "H1"): 3.0}),
    )
    by_vid = {a.victim_id: a for a in res}
    assert by_vid["V-R"].queue_min == 0.0
    assert by_vid["V-G"].queue_min == 20.0

    # Invalid negative time limit raises ValueError cleanly.
    with pytest.raises(ValueError, match="time_limit_sec"):
        optimize_incident(_make_incident([v_red]), [h1], [_make_ambulance("A1")], [], _cfg(), time_limit_sec=0.0)


def test_two_tier_unstable_prefers_much_closer_stabilization_er() -> None:
    h_close_er = _make_hospital("H-ER-3M", capabilities=["trauma"], free_resus_bays=2)
    h_far_neuro = _make_hospital(
        "H-NEURO-15M", capabilities=["trauma", "ct", "neuro"], free_resus_bays=2
    )
    router = _MatrixRouter({("INC-TEST", "H-ER-3M"): 3.0, ("INC-TEST", "H-NEURO-15M"): 15.0})
    v_unstable = _make_victim(
        "V-UNS-HEAD",
        Priority.RED,
        unstable=True,
        injury_tags=["head_injury", "severe_bleeding"],
        required_capabilities=["trauma", "ct", "neuro"],
    )
    v_stable = _make_victim(
        "V-STB-HEAD",
        Priority.RED,
        unstable=False,
        injury_tags=["head_injury"],
        required_capabilities=["trauma", "ct", "neuro"],
    )
    result = optimize_incident(
        _make_incident([v_unstable, v_stable]),
        [h_close_er, h_far_neuro],
        [_make_ambulance("A1"), _make_ambulance("A2")],
        [],
        _cfg(),
        routing_provider=router,
    )
    by_vid = {a.victim_id: a for a in result}
    assert by_vid["V-UNS-HEAD"].hospital_id == "H-ER-3M"
    assert "two-tier: nearest stabilization ER" in by_vid["V-UNS-HEAD"].reason
    assert by_vid["V-STB-HEAD"].hospital_id == "H-NEURO-15M"


def test_mid_transit_under_5min_route_lock_prevents_reroute_on_ct_down() -> None:
    h_main = _make_hospital("H-MAIN", capabilities=["trauma", "ct", "neuro"], free_resus_bays=2)
    h_alt = _make_hospital("H-ALT", capabilities=["trauma", "ct", "neuro"], free_resus_bays=2)
    router = _MatrixRouter({("INC-TEST", "H-MAIN"): 3.0, ("INC-TEST", "H-ALT"): 14.0})
    v_head = _make_victim(
        "V-HEAD",
        Priority.RED,
        injury_tags=["head_injury"],
        required_capabilities=["trauma", "ct", "neuro"],
    )
    existing = [
        Assignment(
            victim_id="V-HEAD",
            ambulance_id="A1",
            hospital_id="H-MAIN",
            eta_scene_min=2.0,
            drive_min=3.0,
            queue_min=0.0,
            total_min=8.0,
            reason="initial",
            trip_number=1,
            status=AssignmentStatus.EN_ROUTE_HOSPITAL,
            eta_hospital_remaining_min=2.5,
        )
    ]
    h_main_ct_down = h_main.model_copy(update={"ct_available": False})
    after = optimize_incident(
        _make_incident([v_head]),
        [h_main_ct_down, h_alt],
        [_make_ambulance("A1")],
        existing,
        _cfg(),
        routing_provider=router,
    )
    assert after[0].hospital_id == "H-MAIN"
    assert after[0].route_locked is True
    assert "ROUTE LOCKED (<5m to gate)" in after[0].reason


def test_warm_start_never_loses_to_greedy_on_short_time_limit() -> None:
    """Warm-starting CP-SAT with greedy prevents timeouts from returning worse plans."""
    from sim.run_comparison import BenchmarkConfig, generate_scenarios, greedy

    cfg_bench = BenchmarkConfig()
    sc = next(s for s in generate_scenarios(count=100, seed=42, config=cfg_bench) if s.id == "BENCH-025")
    g_res = greedy(sc.incident, sc.planning_hospitals, sc.ambulances, [], cfg_bench, set())
    cp_res = optimize_incident(
        sc.incident,
        sc.planning_hospitals,
        sc.ambulances,
        [],
        _cfg(),
        routing_provider=HaversineRouter(),
        time_limit_sec=0.05,
    )
    assert len(cp_res) == len(g_res)
    from sim.run_comparison import evaluate_assignments

    ev_g = evaluate_assignments(
        sc.incident, sc.planning_hospitals, sc.planning_hospitals, sc.ambulances, g_res, cfg_bench
    )
    ev_cp = evaluate_assignments(
        sc.incident, sc.planning_hospitals, sc.planning_hospitals, sc.ambulances, cp_res, cfg_bench
    )
    assert ev_cp.objective <= ev_g.objective + 1e-6
    assert ev_cp.unexpected_capability_mismatch_count == 0

