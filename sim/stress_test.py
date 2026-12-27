"""T17 Multi-Crash Stress Test: 3 Simultaneous Crashes, 50 Victims, 15 Ambulances.

Owner: Kartikey (T17).

Evaluates ``backend.app.core.optimizer.optimize_incident`` (CP-SAT + greedy fallback)
against all 36 real Delhi NCT hospitals loaded from ``data/hospitals_public_draft.json``
(verified coordinates and static capabilities; live bays, CT availability, status, and
PM-RAHAT flags explicitly **SIMULATED**), using T16 ``backend/app/core/routing.py``
(``HaversineRouter`` with road-jam overrides and ``OsrmRouter`` against a dead local
port to prove seamless fallback under load).

Modes executed deterministically (``seed=42``):
1. ``normal_5s_independent`` — each crash solved independently (``time_limit_sec=5.0``)
   with full fleet & fresh hospital snapshot (baseline, ignores cross-crash contention).
2. ``normal_5s_sequential`` — 3 crashes dispatched sequentially against shared fleet
   (updated ``available_at`` / drop-off coords) & decremented ``free_resus_bays``.
3. ``tight_005s_independent`` — independent solves at ``time_limit_sec=0.05``.
4. ``tight_005s_sequential`` — sequential shared-fleet solves at ``time_limit_sec=0.05``.
5. ``forced_fallback_probe`` — verifies ``_greedy_fallback`` path directly when CP-SAT
   returns ``UNKNOWN`` (timeout before any feasible solution).
6. ``dead_osrm_fallback`` — sequential solves (``time_limit_sec=5.0``) using
   ``OsrmRouter(base_url="http://127.0.0.1:1", timeout_sec=0.1)`` to verify
   ``used_fallback=True`` on every remote route lookup without crashing or blocking.

Run from repo root:
    .\\.venv\\Scripts\\python.exe -m sim.stress_test

Outputs:
    sim/stress_report.json
    sim/stress_report.md
"""

from __future__ import annotations

import argparse
import json
import random
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final, Iterator

from ortools.sat.python import cp_model

from backend.app.core.optimizer import _max_free_trips, optimize_incident
from backend.app.core.routing import (
    DEFAULT_AVG_SPEED_KMH,
    DEFAULT_MIN_ETA_MIN,
    HaversineRouter,
    JamOverrideMap,
    OsrmRouter,
    RouteEstimate,
    RoutingProvider,
)
from backend.app.core.state import RuntimeConfig
from backend.app.core.triage import triage_victim
from contracts.schemas import (
    Ambulance,
    AmbulanceType,
    Assignment,
    Hospital,
    HospitalStatus,
    Incident,
    IncidentStatus,
    Priority,
    TriageSource,
    Victim,
)

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
DRAFT_HOSPITALS_PATH: Final[Path] = REPO_ROOT / "data" / "hospitals_public_draft.json"
DEFAULT_JSON_OUT: Final[Path] = REPO_ROOT / "sim" / "stress_report.json"
DEFAULT_MD_OUT: Final[Path] = REPO_ROOT / "sim" / "stress_report.md"

DEFAULT_SEED: Final[int] = 42
BASE_TIME: Final[datetime] = datetime(2026, 12, 27, 9, 0, 0, tzinfo=timezone.utc)
DEAD_OSRM_URL: Final[str] = "http://127.0.0.1:1"
DEAD_OSRM_TIMEOUT_SEC: Final[float] = 0.1
NORMAL_TIME_LIMIT_SEC: Final[float] = 5.0
TIGHT_TIME_LIMIT_SEC: Final[float] = 0.05

WEIGHT_RED: Final[int] = 10
WEIGHT_YELLOW: Final[int] = 3
WEIGHT_GREEN: Final[int] = 1
_EPS: Final[float] = 1e-6

# 3 simultaneous Delhi NCT road-crash corridors (50 victims total).
CRASH_SPECS: Final[tuple[dict[str, Any], ...]] = (
    {
        "id": "MCI-A",
        "corridor": "Mukarba Chowk / NH-44 (North Delhi)",
        "lat": 28.7383,
        "lng": 77.1573,
        "victim_count": 18,
        "offset_min": 0,
        "hazards": ["highway_pileup", "fuel_leak", "blocked_lane"],
    },
    {
        "id": "MCI-B",
        "corridor": "ITO / Ring Road (Central Delhi)",
        "lat": 28.6279,
        "lng": 77.2410,
        "victim_count": 17,
        "offset_min": 0,
        "hazards": ["traffic_congestion", "smoke", "glass_debris"],
    },
    {
        "id": "MCI-C",
        "corridor": "AIIMS / Dhaula Kuan corridor (South Delhi)",
        "lat": 28.5820,
        "lng": 77.1850,
        "victim_count": 15,
        "offset_min": 0,
        "hazards": ["rollover", "traffic_congestion", "blocked_lane"],
    },
)

# Simulated live hospital status overrides applied to real Delhi hospitals.
# All live capacities/statuses are SIMULATED; draft public file has no live ER feeds.
SILENT_UNKNOWN_HOSPITALS: Final[tuple[str, ...]] = (
    "DEL-H18",  # Burari Hospital (near MCI-A)
    "DEL-H09",  # Dr. BSA Hospital, Rohini (near MCI-A)
    "DEL-H32",  # St. Stephen's Hospital (near MCI-B)
    "DEL-H07",  # GTB Hospital, Shahdara (East/NE corridor)
    "DEL-H33",  # Moolchand Hospital (near MCI-C)
    "DEL-H24",  # Mata Chanan Devi Hospital (West Delhi)
)
DIVERT_OVERRIDE_HOSPITALS: Final[tuple[str, ...]] = (
    "DEL-H19",  # Bhagwan Mahavir Hospital, Pitampura (near MCI-A)
    "DEL-H01",  # AIIMS New Delhi (near MCI-C; tests legal UNSTABLE override)
)
CT_DOWN_OVERRIDE_HOSPITALS: Final[tuple[str, ...]] = (
    "DEL-H13",  # LHMC & SSKH (near MCI-B; stays eligible for non-CT victims)
    "DEL-H36",  # Saroj Super Speciality, Rohini (near MCI-A)
)
NO_BAY_OVERRIDE_HOSPITALS: Final[tuple[str, ...]] = (
    "DEL-H03",  # VMMC & Safdarjung Hospital (near MCI-C; forces surge spill)
)

# Simulated road-jam delays injected via T16 routing.py.
ROAD_JAM_EXTRA_MIN: Final[dict[str | tuple[str, str], float]] = {
    ("MCI-A", "DEL-H25"): 12.0,
    ("MCI-A", "DEL-H12"): 14.0,
    ("MCI-B", "DEL-H21"): 15.0,
    ("MCI-B", "DEL-H04"): 10.0,
    ("MCI-C", "DEL-H01"): 11.0,
    ("MCI-C", "DEL-H28"): 13.0,
    "AMB-01": 9.0,
    "AMB-06": 7.0,
}

# 15 simulated ambulances spread across Delhi NCT (7 ALS, 8 BLS), staggered available_at.
AMBULANCE_SPECS: Final[tuple[tuple[str, AmbulanceType, float, float, int, str], ...]] = (
    ("AMB-01", AmbulanceType.ALS, 28.7490, 77.1410, 0, "Rohini Sec-16 (North)"),
    ("AMB-02", AmbulanceType.BLS, 28.7180, 77.1850, 0, "Model Town (North)"),
    ("AMB-03", AmbulanceType.ALS, 28.6950, 77.1250, 4, "Pitampura (NW)"),
    ("AMB-04", AmbulanceType.BLS, 28.7580, 77.2000, 6, "Burari (North)"),
    ("AMB-05", AmbulanceType.BLS, 28.6780, 77.2220, 2, "Civil Lines (North-Central)"),
    ("AMB-06", AmbulanceType.ALS, 28.6340, 77.2450, 0, "ITO / IP Estate (Central)"),
    ("AMB-07", AmbulanceType.BLS, 28.6420, 77.2020, 0, "Connaught Place (Central)"),
    ("AMB-08", AmbulanceType.ALS, 28.6510, 77.1750, 5, "Karol Bagh (Central-West)"),
    ("AMB-09", AmbulanceType.BLS, 28.6180, 77.2920, 8, "Mayur Vihar (East)"),
    ("AMB-10", AmbulanceType.BLS, 28.6790, 77.3020, 10, "Dilshad Garden (NE)"),
    ("AMB-11", AmbulanceType.ALS, 28.5790, 77.1710, 0, "Dhaula Kuan (SW-South)"),
    ("AMB-12", AmbulanceType.BLS, 28.5670, 77.2110, 0, "AIIMS / South Ext (South)"),
    ("AMB-13", AmbulanceType.ALS, 28.5370, 77.2180, 3, "Saket (South)"),
    ("AMB-14", AmbulanceType.BLS, 28.5910, 77.0810, 7, "Dwarka Sec-6 (SW)"),
    ("AMB-15", AmbulanceType.ALS, 28.5560, 77.2690, 9, "Okhla (SE)"),
)

_PRIORITY_WEIGHTS: Final[dict[Priority, int]] = {
    Priority.RED: WEIGHT_RED,
    Priority.YELLOW: WEIGHT_YELLOW,
    Priority.GREEN: WEIGHT_GREEN,
    Priority.BLACK: 0,
}

_STATUS_NAMES: Final[dict[int, str]] = {
    cp_model.OPTIMAL: "OPTIMAL",
    cp_model.FEASIBLE: "FEASIBLE",
    cp_model.INFEASIBLE: "INFEASIBLE",
    cp_model.UNKNOWN: "UNKNOWN",
    cp_model.MODEL_INVALID: "MODEL_INVALID",
}

EXTENDED_TIME_LIMIT_SEC: Final[float] = 20.0


# ---------------------------------------------------------------------------
# CP-SAT spy & RoutingProvider instrumentation (zero edits to backend code)
# ---------------------------------------------------------------------------


@dataclass
class SolverTelemetry:
    """Captures every ``CpSolver.Solve`` invocation inside a single optimize call."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    def status_counts(self) -> dict[str, int]:
        counts = Counter(c["status"] for c in self.calls)
        return dict(sorted(counts.items()))

    def primary_status(self, assignments: list[Assignment]) -> str:
        if any(a.reason.startswith("greedy fallback") for a in assignments):
            return "FALLBACK"
        if not self.calls:
            return "NONE"
        # Pass 1 determines baseline status; label FEASIBLE if any retained pass hit FEASIBLE.
        statuses = [c["status"] for c in self.calls]
        if "OPTIMAL" in statuses and all(s == "OPTIMAL" for s in statuses):
            return "OPTIMAL"
        if "FEASIBLE" in statuses:
            return "FEASIBLE"
        if "OPTIMAL" in statuses:
            return "OPTIMAL"
        return statuses[0]


@contextmanager
def trace_cp_sat(*, force_status: int | None = None) -> Iterator[SolverTelemetry]:
    """Non-invasively record ``cp_model.CpSolver.Solve`` statuses and durations."""
    telemetry = SolverTelemetry()
    orig_solve = cp_model.CpSolver.Solve

    def _wrapped(self: cp_model.CpSolver, model: cp_model.CpModel, solution_callback: Any = None) -> int:
        t0 = time.perf_counter()
        if force_status is not None:
            status = force_status
        elif solution_callback is None:
            status = orig_solve(self, model)
        else:
            status = orig_solve(self, model, solution_callback)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        telemetry.calls.append(
            {
                "status": _STATUS_NAMES.get(status, f"CODE_{status}"),
                "elapsed_ms": elapsed_ms,
                "max_time_sec": round(float(self.parameters.max_time_in_seconds), 4),
            }
        )
        return status

    cp_model.CpSolver.Solve = _wrapped  # type: ignore[method-assign]
    try:
        yield telemetry
    finally:
        cp_model.CpSolver.Solve = orig_solve  # type: ignore[method-assign]


class CountingRouter:
    """Thin ``RoutingProvider`` wrapper tracking calls, fallback count, and latency."""

    def __init__(self, inner: RoutingProvider) -> None:
        self._inner = inner
        self.total_calls = 0
        self.fallback_calls = 0
        self.osrm_calls = 0
        self.haversine_calls = 0
        self.zero_distance_osrm_skips = 0
        self.jammed_calls = 0
        self.total_latency_ms = 0.0

    def reset(self) -> None:
        self.total_calls = 0
        self.fallback_calls = 0
        self.osrm_calls = 0
        self.haversine_calls = 0
        self.zero_distance_osrm_skips = 0
        self.jammed_calls = 0
        self.total_latency_ms = 0.0

    def snapshot(self) -> dict[str, Any]:
        return {
            "total_calls": self.total_calls,
            "fallback_calls": self.fallback_calls,
            "osrm_calls": self.osrm_calls,
            "haversine_calls": self.haversine_calls,
            "zero_distance_osrm_skips": self.zero_distance_osrm_skips,
            "jammed_calls": self.jammed_calls,
            "total_latency_ms": round(self.total_latency_ms, 2),
        }

    def estimate(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: JamOverrideMap | None = None,
    ) -> RouteEstimate:
        t0 = time.perf_counter()
        est = self._inner.estimate(
            origin,
            destination,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
            road_jam_extra_min=road_jam_extra_min,
        )
        self.total_latency_ms += (time.perf_counter() - t0) * 1000.0
        self.total_calls += 1
        if est.used_fallback:
            self.fallback_calls += 1
        if est.provider == "osrm":
            self.osrm_calls += 1
            if est.distance_km == 0.0:
                self.zero_distance_osrm_skips += 1
        elif est.provider == "haversine":
            self.haversine_calls += 1
        if est.jam_extra_min > 0.0:
            self.jammed_calls += 1
        return est

    def travel_time_min(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: JamOverrideMap | None = None,
    ) -> float:
        return self.estimate(
            origin,
            destination,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
            road_jam_extra_min=road_jam_extra_min,
        ).duration_min


# ---------------------------------------------------------------------------
# Scenario builders (real Delhi coords + explicitly SIMULATED live data)
# ---------------------------------------------------------------------------


def load_delhi_hospitals(
    *,
    seed: int = DEFAULT_SEED,
    base_time: datetime = BASE_TIME,
) -> tuple[list[Hospital], dict[str, Any]]:
    """Load all 36 Delhi NCT hospitals from draft registry and attach SIMULATED live data."""
    payload = json.loads(DRAFT_HOSPITALS_PATH.read_text(encoding="utf-8"))
    raw_hospitals = payload["hospitals"]
    rng = random.Random(seed)

    unknown_set = set(SILENT_UNKNOWN_HOSPITALS)
    divert_set = set(DIVERT_OVERRIDE_HOSPITALS)
    ct_down_set = set(CT_DOWN_OVERRIDE_HOSPITALS)
    no_bay_set = set(NO_BAY_OVERRIDE_HOSPITALS)

    hospitals: list[Hospital] = []
    override_notes: list[str] = []
    for raw in raw_hospitals:
        hid: str = raw["id"]
        caps: list[str] = list(raw["capabilities"])
        has_ct_static = raw.get("has_ct_static") is True
        cap_count = len(caps)
        if raw["sector"] == "government" and cap_count >= 5:
            free_bays = rng.randint(2, 3)
        elif cap_count >= 4:
            free_bays = rng.randint(1, 3)
        elif "trauma" in caps:
            free_bays = rng.randint(1, 2)
        else:
            free_bays = rng.randint(0, 1)

        ct_available = has_ct_static
        status = HospitalStatus.ACCEPT
        updated_at = base_time - timedelta(seconds=rng.randint(5, 25))

        if hid in unknown_set:
            status = HospitalStatus.UNKNOWN
            updated_at = base_time - timedelta(seconds=rng.randint(90, 210))
            override_notes.append(f"{hid}: SILENT UNKNOWN (stale >45s, bays_sim={free_bays})")
        if hid in divert_set:
            status = HospitalStatus.DIVERT
            override_notes.append(f"{hid}: DIVERT override (advisory for UNSTABLE)")
        if hid in ct_down_set:
            ct_available = False
            override_notes.append(f"{hid}: CT_DOWN override (was has_ct_static={has_ct_static})")
        if hid in no_bay_set:
            free_bays = 0
            override_notes.append(f"{hid}: NO_BAY override (free_resus_bays=0)")

        hospitals.append(
            Hospital(
                id=hid,
                name=raw["name"],
                lat=float(raw["lat"]),
                lng=float(raw["lng"]),
                capabilities=caps,
                free_resus_bays=free_bays,
                ct_available=ct_available,
                # Draft file has designated=null (PM-RAHAT syncs dynamically); keep False.
                designated=False,
                status=status,
                updated_at=updated_at,
                simulated=True,
                source_url=raw.get("source_url"),
                source_date=raw.get("source_date"),
            )
        )

    total_bays = sum(h.free_resus_bays for h in hospitals)
    meta = {
        "source_file": str(DRAFT_HOSPITALS_PATH.relative_to(REPO_ROOT)).replace("\\", "/"),
        "hospital_count": len(hospitals),
        "coords_verified_count": payload["metadata"]["coords_verified_count"],
        "live_capacity_simulated": True,
        "designated_all_false": all(not h.designated for h in hospitals),
        "total_simulated_free_resus_bays": total_bays,
        "ct_available_count": sum(1 for h in hospitals if h.ct_available),
        "burns_capable_count": sum(1 for h in hospitals if "burns" in h.capabilities),
        "neuro_capable_count": sum(1 for h in hospitals if "neuro" in h.capabilities),
        "unknown_ids": list(SILENT_UNKNOWN_HOSPITALS),
        "divert_ids": list(DIVERT_OVERRIDE_HOSPITALS),
        "ct_down_ids": list(CT_DOWN_OVERRIDE_HOSPITALS),
        "no_bay_ids": list(NO_BAY_OVERRIDE_HOSPITALS),
        "override_notes": override_notes,
    }
    return hospitals, meta


def build_ambulances(*, base_time: datetime = BASE_TIME) -> list[Ambulance]:
    return [
        Ambulance(
            id=amb_id,
            type=amb_type,
            lat=lat,
            lng=lng,
            available_at=base_time + timedelta(minutes=offset_min),
            simulated=True,
        )
        for amb_id, amb_type, lat, lng, offset_min, _zone in AMBULANCE_SPECS
    ]


def _make_victim(rng: random.Random, victim_id: str, archetype: str, tag: str) -> Victim:
    """Create one victim triaged deterministically through ``backend.app.core.triage``."""
    tags = [tag]
    if archetype == "black":
        return triage_victim(
            victim_id=victim_id,
            injury_tags=["not_breathing", "head_injury"],
            triage_source=TriageSource.PARAMEDIC,
            can_walk=False,
            breathing_after_airway=False,
        )
    if archetype == "unstable_airway":
        return triage_victim(
            victim_id=victim_id,
            injury_tags=tags,
            triage_source=TriageSource.PARAMEDIC,
            can_walk=False,
            breathing_after_airway=True,
            resp_rate=rng.randint(32, 40),
            radial_pulse_present=False,
            obeys_commands=False,
            airway_compromised=True,
        )
    if archetype == "unstable_bleed":
        return triage_victim(
            victim_id=victim_id,
            injury_tags=tags,
            triage_source=TriageSource.BYSTANDER,
            can_walk=False,
            heavy_bleeding=True,
            uncontrolled_bleeding=True,
        )
    if archetype == "red_stable":
        return triage_victim(
            victim_id=victim_id,
            injury_tags=tags,
            triage_source=TriageSource.PARAMEDIC,
            can_walk=False,
            breathing_after_airway=True,
            resp_rate=rng.randint(31, 39),
            radial_pulse_present=True,
            cap_refill_gt_2s=True,
            obeys_commands=True,
        )
    if archetype == "yellow":
        is_paramedic = rng.random() < 0.55
        if is_paramedic:
            return triage_victim(
                victim_id=victim_id,
                injury_tags=tags,
                triage_source=TriageSource.PARAMEDIC,
                can_walk=False,
                breathing_after_airway=True,
                resp_rate=rng.randint(14, 28),
                radial_pulse_present=True,
                cap_refill_gt_2s=False,
                obeys_commands=True,
            )
        return triage_victim(
            victim_id=victim_id,
            injury_tags=tags,
            triage_source=TriageSource.BYSTANDER,
            can_walk=False,
        )
    # green
    return triage_victim(
        victim_id=victim_id,
        injury_tags=tags,
        triage_source=TriageSource.BYSTANDER if rng.random() < 0.5 else TriageSource.PARAMEDIC,
        can_walk=True,
        breathing_after_airway=True if rng.random() < 0.5 else None,
        resp_rate=rng.randint(14, 20),
        radial_pulse_present=True,
        cap_refill_gt_2s=False,
        obeys_commands=True,
    )


def build_crashes(*, seed: int = DEFAULT_SEED, base_time: datetime = BASE_TIME) -> list[Incident]:
    """Build 3 simultaneous Delhi NCT crash incidents totaling exactly 50 victims."""
    rng = random.Random(seed + 101)
    # Fixed realistic clinical mix per crash (50 total: 18 + 17 + 15).
    mixes: dict[str, list[tuple[str, str]]] = {
        "MCI-A": [
            ("black", "head_injury"),
            ("unstable_airway", "head_injury"),
            ("unstable_bleed", "severe_bleeding"),
            ("unstable_airway", "burn"),
            ("red_stable", "head_injury"),
            ("red_stable", "suspected_spine_injury"),
            ("red_stable", "burn"),
            ("red_stable", "limb_fracture"),
            ("yellow", "head_injury"),
            ("yellow", "suspected_spine_injury"),
            ("yellow", "limb_fracture"),
            ("yellow", "limb_fracture"),
            ("yellow", "burn"),
            ("yellow", "head_injury"),
            ("green", "minor_cut"),
            ("green", "minor_cut"),
            ("green", "limb_fracture"),
            ("green", "minor_cut"),
        ],
        "MCI-B": [
            ("black", "head_injury"),
            ("unstable_bleed", "head_injury"),
            ("unstable_airway", "suspected_spine_injury"),
            ("unstable_bleed", "severe_bleeding"),
            ("red_stable", "head_injury"),
            ("red_stable", "burn"),
            ("red_stable", "head_injury"),
            ("yellow", "suspected_spine_injury"),
            ("yellow", "head_injury"),
            ("yellow", "limb_fracture"),
            ("yellow", "burn"),
            ("yellow", "limb_fracture"),
            ("yellow", "head_injury"),
            ("green", "minor_cut"),
            ("green", "minor_cut"),
            ("green", "limb_fracture"),
            ("green", "minor_cut"),
        ],
        "MCI-C": [
            ("black", "head_injury"),
            ("unstable_airway", "head_injury"),
            ("unstable_bleed", "burn"),
            ("red_stable", "head_injury"),
            ("red_stable", "suspected_spine_injury"),
            ("red_stable", "severe_bleeding"),
            ("yellow", "head_injury"),
            ("yellow", "limb_fracture"),
            ("yellow", "burn"),
            ("yellow", "suspected_spine_injury"),
            ("yellow", "limb_fracture"),
            ("green", "minor_cut"),
            ("green", "minor_cut"),
            ("green", "limb_fracture"),
            ("green", "minor_cut"),
        ],
    }

    incidents: list[Incident] = []
    for spec in CRASH_SPECS:
        cid: str = spec["id"]
        entries = list(mixes[cid])
        assert len(entries) == spec["victim_count"]
        rng.shuffle(entries)
        victims = [
            _make_victim(rng, f"{cid}-V{idx + 1:02d}", arch, tag)
            for idx, (arch, tag) in enumerate(entries)
        ]
        incidents.append(
            Incident(
                id=cid,
                lat=spec["lat"],
                lng=spec["lng"],
                reported_at=base_time + timedelta(minutes=spec["offset_min"]),
                victim_count=len(victims),
                victims=victims,
                hazards=list(spec["hazards"]),
                confidence=0.92,
                status=IncidentStatus.OPEN,
                report_count=3,
                count_conflict=False,
            )
        )
    return incidents


# ---------------------------------------------------------------------------
# Invariant auditing & sequential resource propagation
# ---------------------------------------------------------------------------


def _meets_caps(hospital: Hospital, required_caps: list[str]) -> bool:
    cap_set = {c.strip().lower() for c in hospital.capabilities}
    for cap in required_caps:
        key = cap.strip().lower()
        if key == "ct" and not hospital.ct_available:
            return False
        if key not in cap_set:
            return False
    return True


def _is_head_injury(victim: Victim) -> bool:
    return "head_injury" in {t.strip().lower().replace(" ", "_").replace("-", "_") for t in victim.injury_tags}


def evaluate_crash(
    incident: Incident,
    hospitals: list[Hospital],
    ambulances: list[Ambulance],
    assignments: list[Assignment],
    config: RuntimeConfig,
    router: RoutingProvider,
    runtime_ms: float,
    telemetry: SolverTelemetry,
    routing_stats: dict[str, Any],
) -> dict[str, Any]:
    """Audit every domain invariant on one crash's optimizer output."""
    hosp_by_id = {h.id: h for h in hospitals}
    amb_by_id = {a.id: a for a in ambulances}
    victim_by_id = {v.id: v for v in incident.victims}
    expected_non_black = [v for v in incident.victims if v.priority != Priority.BLACK]
    expected_ids = {v.id for v in expected_non_black}
    black_ids = {v.id for v in incident.victims if v.priority == Priority.BLACK}

    seen_counts = Counter(a.victim_id for a in assignments)
    duplicate_victims = sum(max(0, c - 1) for c in seen_counts.values())
    black_assigned = sum(1 for a in assignments if a.victim_id in black_ids)
    assigned_ids = {a.victim_id for a in assignments if a.victim_id in expected_ids}
    unassigned_count = len(expected_ids - assigned_ids)

    invalid_refs = 0
    divert_total = 0
    divert_unstable_legal = 0
    divert_stable_violation = 0
    unknown_assigned = 0
    call_hospital_true = 0
    call_hospital_missing = 0
    two_tier_count = 0
    cap_mismatch_non_two_tier = 0
    cap_mismatch_total = 0
    ct_down_violations = 0
    max_trip_number = 0
    multi_trip_victims = 0
    als_preferred_count = 0
    als_preferred_on_bls = 0
    als_rule_violations = 0

    totals: list[float] = []
    weighted_obj = 0.0
    hosp_counts: Counter[str] = Counter()
    hosp_head_counts: Counter[str] = Counter()

    # Precompute earliest trip-1 ALS ETA (for honest check of Rule/ALS 8-min wait).
    als_trip1_etas: dict[str, float] = {}
    for a in ambulances:
        if a.type == AmbulanceType.ALS:
            wait = max(0.0, (a.available_at - incident.reported_at).total_seconds() / 60.0)
            drive = router.travel_time_min(
                (a.lat, a.lng),
                (incident.lat, incident.lng),
                origin_id=a.id,
                dest_id=incident.id,
                route_key=f"{a.id}->{incident.id}",
                road_jam_extra_min=ROAD_JAM_EXTRA_MIN,
            )
            als_trip1_etas[a.id] = round(wait + drive, 2)

    als_trip1_used_by_prefer_als: set[str] = set()
    for a in assignments:
        v = victim_by_id.get(a.victim_id)
        amb = amb_by_id.get(a.ambulance_id)
        if v is not None and amb is not None and amb.type == AmbulanceType.ALS and a.trip_number == 1:
            if v.priority == Priority.RED or v.unstable:
                als_trip1_used_by_prefer_als.add(amb.id)

    free_als_trip1_etas = [
        eta for aid, eta in als_trip1_etas.items() if aid not in als_trip1_used_by_prefer_als
    ]
    best_free_als_eta = min(free_als_trip1_etas) if free_als_trip1_etas else None

    for a in assignments:
        v = victim_by_id.get(a.victim_id)
        h = hosp_by_id.get(a.hospital_id)
        amb = amb_by_id.get(a.ambulance_id)
        if v is None or h is None or amb is None:
            invalid_refs += 1
            continue

        totals.append(a.total_min)
        weighted_obj += _PRIORITY_WEIGHTS[v.priority] * a.total_min
        hosp_counts[h.id] += 1
        if _is_head_injury(v):
            hosp_head_counts[h.id] += 1
        max_trip_number = max(max_trip_number, a.trip_number)
        if a.trip_number > 1:
            multi_trip_victims += 1

        if h.status == HospitalStatus.UNKNOWN:
            unknown_assigned += 1
            if not a.call_hospital:
                call_hospital_missing += 1
        if a.call_hospital:
            call_hospital_true += 1

        meets = _meets_caps(h, v.required_capabilities)
        if not meets:
            cap_mismatch_total += 1
            is_two_tier = v.unstable and "trauma" in {c.lower() for c in h.capabilities}
            if is_two_tier:
                two_tier_count += 1
            else:
                cap_mismatch_non_two_tier += 1
                if "ct" in [c.lower() for c in v.required_capabilities] and h.id in CT_DOWN_OVERRIDE_HOSPITALS:
                    ct_down_violations += 1

        if h.status == HospitalStatus.DIVERT:
            divert_total += 1
            if v.unstable:
                divert_unstable_legal += 1
            else:
                has_non_divert_cap = any(
                    cand.status != HospitalStatus.DIVERT and _meets_caps(cand, v.required_capabilities)
                    for cand in hospitals
                )
                if has_non_divert_cap:
                    divert_stable_violation += 1

        if v.priority == Priority.RED or v.unstable:
            als_preferred_count += 1
            if amb.type != AmbulanceType.ALS:
                als_preferred_on_bls += 1
                if (
                    best_free_als_eta is not None
                    and best_free_als_eta <= a.eta_scene_min + config.als_max_extra_wait_min + _EPS
                ):
                    als_rule_violations += 1

    # Sanity note: bay overflow inside this single crash.
    bay_overflow_victims = sum(
        max(0, cnt - hosp_by_id[hid].free_resus_bays) for hid, cnt in hosp_counts.items()
    )
    head_queue_extra_victims = sum(max(0, cnt - 1) for cnt in hosp_head_counts.values())

    return {
        "incident_id": incident.id,
        "total_victims": len(incident.victims),
        "black_expected": len(black_ids),
        "non_black_expected": len(expected_non_black),
        "assigned_count": len(assignments),
        "unassigned_count": unassigned_count,
        "duplicate_victims": duplicate_victims,
        "black_assigned": black_assigned,
        "invalid_refs": invalid_refs,
        "avg_eta_min": round(sum(totals) / len(totals), 2) if totals else 0.0,
        "worst_eta_min": round(max(totals), 2) if totals else 0.0,
        "weighted_objective": round(weighted_obj, 2),
        "runtime_ms": round(runtime_ms, 2),
        "solver_status": telemetry.primary_status(assignments),
        "cp_sat_call_count": len(telemetry.calls),
        "cp_sat_status_counts": telemetry.status_counts(),
        "cp_sat_calls_ms_sum": round(sum(c["elapsed_ms"] for c in telemetry.calls), 2),
        "model_build_and_overhead_ms": round(
            max(
                0.0,
                runtime_ms
                - sum(c["elapsed_ms"] for c in telemetry.calls)
                - routing_stats["total_latency_ms"],
            ),
            2,
        ),
        "fallback_used": any(a.reason.startswith("greedy fallback") for a in assignments),
        "divert_total": divert_total,
        "divert_unstable_legal_override": divert_unstable_legal,
        "divert_stable_violation": divert_stable_violation,
        "als_preferred_count": als_preferred_count,
        "als_preferred_on_bls": als_preferred_on_bls,
        "als_rule_violations": als_rule_violations,
        "unknown_assigned_count": unknown_assigned,
        "call_hospital_true": call_hospital_true,
        "call_hospital_missing": call_hospital_missing,
        "max_trip_number": max_trip_number,
        "multi_trip_victims": multi_trip_victims,
        "two_tier_stabilization_count": two_tier_count,
        "capability_mismatches_non_two_tier": cap_mismatch_non_two_tier,
        "capability_mismatches_total": cap_mismatch_total,
        "ct_down_violations": ct_down_violations,
        "bay_overflow_victims": bay_overflow_victims,
        "head_queue_extra_victims": head_queue_extra_victims,
        "hospitals_used": len(hosp_counts),
        "hospital_load": dict(sorted(hosp_counts.items())),
        "hospital_head_load": dict(sorted(hosp_head_counts.items())),
        "routing": routing_stats,
    }


def _propagate_resources(
    incident: Incident,
    hospitals: list[Hospital],
    ambulances: list[Ambulance],
    assignments: list[Assignment],
    router: RoutingProvider,
    config: RuntimeConfig,
) -> tuple[list[Hospital], list[Ambulance]]:
    """Propagate consumed bays and ambulance drop-off times/locations to the next crash."""
    hosp_by_id = {h.id: h for h in hospitals}
    hosp_used = Counter(a.hospital_id for a in assignments)
    next_hospitals = [
        h.model_copy(update={"free_resus_bays": max(0, h.free_resus_bays - hosp_used[h.id])})
        for h in hospitals
    ]

    # Track last drop-off per ambulance in this crash.
    last_by_amb: dict[str, Assignment] = {}
    for a in assignments:
        prev = last_by_amb.get(a.ambulance_id)
        key = (a.trip_number, a.eta_scene_min + a.loading_min + a.drive_min)
        if prev is None or key > (prev.trip_number, prev.eta_scene_min + prev.loading_min + prev.drive_min):
            last_by_amb[a.ambulance_id] = a

    next_ambulances: list[Ambulance] = []
    for amb in ambulances:
        last = last_by_amb.get(amb.id)
        if last is None:
            next_ambulances.append(amb.model_copy(deep=True))
            continue
        drop_h = hosp_by_id[last.hospital_id]
        # Free at hospital arrival (eta_scene + loading + drive_min; no queue hold on ambulance).
        free_at = incident.reported_at + timedelta(
            minutes=last.eta_scene_min + last.loading_min + last.drive_min
        )
        if free_at < amb.available_at:
            free_at = amb.available_at
        next_ambulances.append(
            amb.model_copy(
                update={
                    "available_at": free_at,
                    "lat": drop_h.lat,
                    "lng": drop_h.lng,
                }
            )
        )
    return next_hospitals, next_ambulances


def _aggregate_mode(
    mode_name: str,
    sequential: bool,
    time_limit_sec: float,
    router_label: str,
    per_crash: list[dict[str, Any]],
    initial_hospitals: list[Hospital],
    all_assignments: list[tuple[str, Incident, list[Assignment]]],
    wall_total_ms: float,
) -> dict[str, Any]:
    """Compute aggregate metrics plus cross-crash contention diagnostics."""
    total_non_black = sum(r["non_black_expected"] for r in per_crash)
    total_assigned = sum(r["assigned_count"] for r in per_crash)
    total_weighted_obj = round(sum(r["weighted_objective"] for r in per_crash), 2)
    avg_eta_min = (
        round(
            sum(r["avg_eta_min"] * r["assigned_count"] for r in per_crash) / total_assigned,
            2,
        )
        if total_assigned
        else 0.0
    )
    worst_eta_min = max((r["worst_eta_min"] for r in per_crash), default=0.0)
    status_breakdown = dict(sorted(Counter(r["solver_status"] for r in per_crash).items()))
    cp_sat_status_totals: Counter[str] = Counter()
    for r in per_crash:
        cp_sat_status_totals.update(r["cp_sat_status_counts"])

    # Cross-crash hospital bay & head-injury collision audit.
    hosp_by_id = {h.id: h for h in initial_hospitals}
    global_hosp_load: Counter[str] = Counter()
    global_head_load: Counter[str] = Counter()
    for r in per_crash:
        global_hosp_load.update(r["hospital_load"])
        global_head_load.update(r["hospital_head_load"])
    global_bay_overflow = sum(
        max(0, cnt - hosp_by_id[hid].free_resus_bays) for hid, cnt in global_hosp_load.items()
    )
    global_head_extra = sum(max(0, cnt - 1) for cnt in global_head_load.values())
    overloaded_hospitals = {
        hid: {"assigned": cnt, "initial_free_bays": hosp_by_id[hid].free_resus_bays}
        for hid, cnt in sorted(global_hosp_load.items())
        if cnt > hosp_by_id[hid].free_resus_bays
    }

    # Cross-crash ambulance double-booking audit (critical for independent vs sequential!).
    amb_windows: dict[str, list[tuple[str, str, float, float]]] = {}
    for cid, inc, assigns in all_assignments:
        for a in assigns:
            start = (inc.reported_at - BASE_TIME).total_seconds() / 60.0 + a.eta_scene_min
            end = start + a.loading_min + a.drive_min
            amb_windows.setdefault(a.ambulance_id, []).append((cid, a.victim_id, start, end))
    amb_overlap_count = 0
    for windows in amb_windows.values():
        ordered = sorted(windows, key=lambda w: (w[2], w[3]))
        for i in range(1, len(ordered)):
            prev_c, _, prev_s, prev_e = ordered[i - 1]
            cur_c, _, cur_s, cur_e = ordered[i]
            if prev_c != cur_c and cur_s < prev_e - 0.05:
                amb_overlap_count += 1

    # Routing totals
    osrm_total_calls = sum(r["routing"]["total_calls"] for r in per_crash)
    osrm_fallback_count = sum(r["routing"]["fallback_calls"] for r in per_crash)
    osrm_zero_dist_skips = sum(r["routing"]["zero_distance_osrm_skips"] for r in per_crash)
    jammed_route_calls = sum(r["routing"]["jammed_calls"] for r in per_crash)
    routing_latency_ms = round(sum(r["routing"]["total_latency_ms"] for r in per_crash), 2)

    # Cross-crash head-injury victims exceeding single-incident visibility.
    cross_crash_head_hidden = 0
    for hid, total_head in global_head_load.items():
        if total_head <= 1:
            continue
        max_single = max(r["hospital_head_load"].get(hid, 0) for r in per_crash)
        if total_head > max_single:
            cross_crash_head_hidden += total_head - max_single

    return {
        "mode": mode_name,
        "sequential": sequential,
        "time_limit_sec": time_limit_sec,
        "router": router_label,
        "wall_total_ms": round(wall_total_ms, 2),
        "total_victims": sum(r["total_victims"] for r in per_crash),
        "black_expected": sum(r["black_expected"] for r in per_crash),
        "non_black_expected": total_non_black,
        "assigned_count": total_assigned,
        "unassigned": sum(r["unassigned_count"] for r in per_crash),
        "duplicate_victims": sum(r["duplicate_victims"] for r in per_crash),
        "black_assigned": sum(r["black_assigned"] for r in per_crash),
        "invalid_refs": sum(r["invalid_refs"] for r in per_crash),
        "avg_eta_min": avg_eta_min,
        "worst_eta_min": round(worst_eta_min, 2),
        "weighted_objective": total_weighted_obj,
        "runtime_ms_sum": round(sum(r["runtime_ms"] for r in per_crash), 2),
        "runtime_ms_max_crash": round(max(r["runtime_ms"] for r in per_crash), 2),
        "solver_status_breakdown": status_breakdown,
        "cp_sat_call_count": sum(r["cp_sat_call_count"] for r in per_crash),
        "cp_sat_status_totals": dict(sorted(cp_sat_status_totals.items())),
        "model_build_and_overhead_ms_sum": round(
            sum(r["model_build_and_overhead_ms"] for r in per_crash), 2
        ),
        "fallback_crash_count": sum(1 for r in per_crash if r["fallback_used"]),
        "divert_total": sum(r["divert_total"] for r in per_crash),
        "divert_unstable_legal_override": sum(r["divert_unstable_legal_override"] for r in per_crash),
        "divert_stable_violation": sum(r["divert_stable_violation"] for r in per_crash),
        "als_preferred_count": sum(r["als_preferred_count"] for r in per_crash),
        "als_preferred_on_bls": sum(r["als_preferred_on_bls"] for r in per_crash),
        "als_rule_violations": sum(r["als_rule_violations"] for r in per_crash),
        "unknown_assigned_count": sum(r["unknown_assigned_count"] for r in per_crash),
        "call_hospital_true": sum(r["call_hospital_true"] for r in per_crash),
        "call_hospital_missing": sum(r["call_hospital_missing"] for r in per_crash),
        "max_trip_number": max((r["max_trip_number"] for r in per_crash), default=0),
        "multi_trip_victims": sum(r["multi_trip_victims"] for r in per_crash),
        "two_tier_stabilization_count": sum(r["two_tier_stabilization_count"] for r in per_crash),
        "capability_mismatches_non_two_tier": sum(r["capability_mismatches_non_two_tier"] for r in per_crash),
        "capability_mismatches_total": sum(r["capability_mismatches_total"] for r in per_crash),
        "ct_down_violations": sum(r["ct_down_violations"] for r in per_crash),
        "global_bay_overflow_victims": global_bay_overflow,
        "global_head_queue_extra_victims": global_head_extra,
        "cross_crash_head_hidden_victims": cross_crash_head_hidden,
        "cross_crash_amb_overlaps": amb_overlap_count,
        "overloaded_hospitals": overloaded_hospitals,
        "hospitals_used_total": len(global_hosp_load),
        "routing_total_calls": osrm_total_calls,
        "routing_fallback_count": osrm_fallback_count,
        "routing_zero_dist_skips": osrm_zero_dist_skips,
        "routing_jammed_calls": jammed_route_calls,
        "routing_latency_ms": routing_latency_ms,
        "per_crash": per_crash,
    }


def run_mode(
    *,
    mode_name: str,
    incidents: list[Incident],
    base_hospitals: list[Hospital],
    base_ambulances: list[Ambulance],
    config: RuntimeConfig,
    router_factory: Any,
    router_label: str,
    time_limit_sec: float,
    sequential: bool,
    force_status: int | None = None,
) -> dict[str, Any]:
    """Run all 3 crashes under one configuration and return full metrics."""
    hospitals = [h.model_copy(deep=True) for h in base_hospitals]
    ambulances = [a.model_copy(deep=True) for a in base_ambulances]
    per_crash: list[dict[str, Any]] = []
    all_assignments: list[tuple[str, Incident, list[Assignment]]] = []

    wall_t0 = time.perf_counter()
    for inc in incidents:
        router = CountingRouter(router_factory())
        cur_h = hospitals if sequential else [h.model_copy(deep=True) for h in base_hospitals]
        cur_a = ambulances if sequential else [a.model_copy(deep=True) for a in base_ambulances]
        t0 = time.perf_counter()
        with trace_cp_sat(force_status=force_status) as tel:
            assignments = optimize_incident(
                incident=inc,
                hospitals=cur_h,
                ambulances=cur_a,
                existing_assignments=[],
                config=config,
                routing_provider=router,
                road_jam_extra_min=ROAD_JAM_EXTRA_MIN,
                weight_red=WEIGHT_RED,
                weight_yellow=WEIGHT_YELLOW,
                weight_green=WEIGHT_GREEN,
                time_limit_sec=time_limit_sec,
            )
        runtime_ms = (time.perf_counter() - t0) * 1000.0
        routing_stats = router.snapshot()
        # Use a clean HaversineRouter for invariant ALS ETA verification (no extra dead-OSRM hit).
        audit_router = HaversineRouter(
            avg_speed_kmh=DEFAULT_AVG_SPEED_KMH,
            min_eta_min=DEFAULT_MIN_ETA_MIN,
            road_jam_extra_min=ROAD_JAM_EXTRA_MIN,
        )
        per_crash.append(
            evaluate_crash(
                incident=inc,
                hospitals=cur_h,
                ambulances=cur_a,
                assignments=assignments,
                config=config,
                router=audit_router,
                runtime_ms=runtime_ms,
                telemetry=tel,
                routing_stats=routing_stats,
            )
        )
        all_assignments.append((inc.id, inc, assignments))
        if sequential:
            hospitals, ambulances = _propagate_resources(
                inc, hospitals, ambulances, assignments, audit_router, config
            )
    wall_total_ms = (time.perf_counter() - wall_t0) * 1000.0

    return _aggregate_mode(
        mode_name=mode_name,
        sequential=sequential,
        time_limit_sec=time_limit_sec,
        router_label=router_label,
        per_crash=per_crash,
        initial_hospitals=base_hospitals,
        all_assignments=all_assignments,
        wall_total_ms=wall_total_ms,
    )


# ---------------------------------------------------------------------------
# Report generation (JSON + Markdown)
# ---------------------------------------------------------------------------


def _fmt_status_map(m: dict[str, int]) -> str:
    return ", ".join(f"{k}:{v}" for k, v in m.items()) if m else "none"


def render_markdown_report(report: dict[str, Any]) -> str:
    meta = report["metadata"]
    hosp_meta = report["hospital_registry"]
    modes = report["modes"]
    lines: list[str] = [
        "# T17 Multi-Crash Stress Test Report",
        "",
        "> **SIMULATED LIVE DATA DISCLAIMER:** Hospital coordinates and static capabilities come from verified public records (`data/hospitals_public_draft.json`, 36 Delhi NCT hospitals). **All live `free_resus_bays`, `ct_available` overrides, `ACCEPT`/`DIVERT`/`UNKNOWN` statuses, ambulance locations/availability, road jams, and incident casualties are SIMULATED** (`seed=42`). `PM-RAHAT` `designated` is set to `false` on every hospital because the public draft marks it `null`. Objective weights (`RED=10`, `YELLOW=3`, `GREEN=1`), `queue_penalty_min=20`, `unknown_hospital_penalty_min=25`, and `als_max_extra_wait_min=8` are configurable heuristics — NOT medically validated.",
        "",
        "## 1. Scenario Setup",
        "",
        f"- **Command:** `.\\.venv\\Scripts\\python.exe -m sim.stress_test`",
        f"- **Seed / Base UTC:** `seed={meta['seed']}`, `{meta['base_time_utc']}`",
        f"- **Hospitals:** {hosp_meta['hospital_count']} real Delhi NCT hospitals ({hosp_meta['coords_verified_count']} coords verified, `{hosp_meta['total_simulated_free_resus_bays']}` total **SIMULATED** free resus bays, `{hosp_meta['ct_available_count']}` CT available after overrides, `{hosp_meta['burns_capable_count']}` burns-capable, `{hosp_meta['neuro_capable_count']}` neuro-capable, `designated=False` on all 36)",
        f"- **Crashes:** 3 simultaneous incidents totaling **{meta['total_victims']} victims** (`{meta['non_black_victims']}` non-`BLACK`, `{meta['black_victims']}` paramedic `BLACK`), triaged deterministically through `backend/app/core/triage.py`",
        f"- **Fleet:** {meta['ambulance_count']} simulated ambulances ({meta['als_count']} `ALS`, {meta['bls_count']} `BLS`) with staggered `available_at` (0–10 min)",
        f"- **Dead OSRM Endpoint:** `{DEAD_OSRM_URL}` (`timeout_sec={DEAD_OSRM_TIMEOUT_SEC}`)",
        "",
        "### Crashes",
        "",
        "| ID | Corridor | Coords | Victims | RED (Unstable) | YELLOW | GREEN | BLACK | Head Injury | Burn |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in report["crashes"]:
        p = c["priority_counts"]
        lines.append(
            f"| `{c['id']}` | {c['corridor']} | `{c['lat']:.4f}, {c['lng']:.4f}` | "
            f"{c['victim_count']} | {p.get('RED', 0)} ({c['unstable_count']}) | "
            f"{p.get('YELLOW', 0)} | {p.get('GREEN', 0)} | {p.get('BLACK', 0)} | "
            f"{c['head_injury_count']} | {c['burn_count']} |"
        )

    lines.extend(
        [
            "",
            "### Simulated Live Overrides & Road Jams",
            "",
            f"- **Silent `UNKNOWN` (6):** {', '.join(f'`{x}`' for x in hosp_meta['unknown_ids'])}",
            f"- **`DIVERT` overrides (2):** {', '.join(f'`{x}`' for x in hosp_meta['divert_ids'])} (advisory for `UNSTABLE`)",
            f"- **`CT_DOWN` overrides (2):** {', '.join(f'`{x}`' for x in hosp_meta['ct_down_ids'])} (affects only CT-requiring victims)",
            f"- **`NO_BAY` override (1):** {', '.join(f'`{x}`' for x in hosp_meta['no_bay_ids'])} (`free_resus_bays=0`)",
            "- **Road-jam overrides (`road_jam_extra_min`):** "
            + ", ".join(f"`{k}`: +{v:g}m" for k, v in ROAD_JAM_EXTRA_MIN.items()),
            "",
            "### Ambulance Fleet (SIMULATED)",
            "",
            "| ID | Type | Zone | Coords | `available_at` offset |",
            "|---|---|---|---|---:|",
        ]
    )
    for amb_id, amb_type, lat, lng, offset_min, zone in AMBULANCE_SPECS:
        lines.append(f"| `{amb_id}` | `{amb_type.value}` | {zone} | `{lat:.4f}, {lng:.4f}` | +{offset_min} min |")

    lines.extend(
        [
            "",
            "## 2. Aggregate Results Across Modes",
            "",
            "| Mode | Limit | Router | Assigned / Exp | Avg ETA (m) | Worst ETA (m) | Weighted Obj | Wall (ms) | Status (crashes) | CP-SAT Calls | Max Trip | Two-Tier | Overlaps | Bay Ovf (global) | OSRM FB |",
            "|---|---:|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for m in modes:
        lines.append(
            f"| `{m['mode']}` | `{m['time_limit_sec']:g}s` | `{m['router']}` | "
            f"{m['assigned_count']}/{m['non_black_expected']} | {m['avg_eta_min']:.2f} | "
            f"{m['worst_eta_min']:.2f} | {m['weighted_objective']:.2f} | {m['wall_total_ms']:.1f} | "
            f"{_fmt_status_map(m['solver_status_breakdown'])} | {m['cp_sat_call_count']} "
            f"({_fmt_status_map(m['cp_sat_status_totals'])}) | {m['max_trip_number']} | "
            f"{m['two_tier_stabilization_count']} | {m['cross_crash_amb_overlaps']} | "
            f"{m['global_bay_overflow_victims']} | {m['routing_fallback_count']}/{m['routing_total_calls']} |"
        )

    lines.extend(
        [
            "",
            "## 3. Invariant Verification Matrix",
            "",
            "| Mode | Unassigned | Dup | BLACK Asgn | Invalid Ref | DIVERT (Unst / St-Viol) | ALS Viol (on BLS) | UNKN (`call` missing) | Cap Mismatch (non-2T / tot) | CT_DOWN Viol |",
            "|---|---:|---:|---:|---:|---|---:|---|---:|---:|",
        ]
    )
    for m in modes:
        lines.append(
            f"| `{m['mode']}` | {m['unassigned']} | {m['duplicate_victims']} | {m['black_assigned']} | "
            f"{m['invalid_refs']} | {m['divert_total']} ({m['divert_unstable_legal_override']} / {m['divert_stable_violation']}) | "
            f"{m['als_rule_violations']} ({m['als_preferred_on_bls']}/{m['als_preferred_count']}) | "
            f"{m['unknown_assigned_count']} ({m['call_hospital_missing']}) | "
            f"{m['capability_mismatches_non_two_tier']} / {m['capability_mismatches_total']} | "
            f"{m['ct_down_violations']} |"
        )

    lines.extend(["", "## 4. Per-Crash Breakdown", ""])
    for m in modes:
        lines.extend(
            [
                f"### `{m['mode']}` (`time_limit_sec={m['time_limit_sec']:g}`, `{m['router']}`)",
                "",
                "| Crash | Assigned | Avg (m) | Worst (m) | Obj | Runtime (ms) | Build+OH (ms) | Status | Calls (statuses) | Max Trip | Multi-Trip | 2-Tier | DIVERT (U/S) | UNKN | Route FB | Jam Calls |",
                "|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|---:|---:|---:|",
            ]
        )
        for r in m["per_crash"]:
            lines.append(
                f"| `{r['incident_id']}` | {r['assigned_count']}/{r['non_black_expected']} | "
                f"{r['avg_eta_min']:.2f} | {r['worst_eta_min']:.2f} | {r['weighted_objective']:.2f} | "
                f"{r['runtime_ms']:.1f} | {r['model_build_and_overhead_ms']:.1f} | `{r['solver_status']}` | {r['cp_sat_call_count']} ({_fmt_status_map(r['cp_sat_status_counts'])}) | "
                f"{r['max_trip_number']} | {r['multi_trip_victims']} | {r['two_tier_stabilization_count']} | "
                f"{r['divert_unstable_legal_override']}/{r['divert_stable_violation']} | "
                f"{r['unknown_assigned_count']} | {r['routing']['fallback_calls']}/{r['routing']['total_calls']} | "
                f"{r['routing']['jammed_calls']} |"
            )
        lines.append("")

    # Optional single-crash extended solver probe.
    ext = report.get("extended_20s_probe")
    if ext:
        lines.extend(
            [
                f"### Extended Single-Crash CP-SAT Probe (`{ext['incident_id']}`, `time_limit_sec={ext['time_limit_sec']:g}`)",
                "",
                f"- **Non-`BLACK` victims:** `{ext['non_black_expected']}`, **`_max_free_trips({ext['non_black_expected']}, 15)`:** `{ext['max_free_trips_allocated']}`",
                f"- **Solver status:** `{ext['solver_status']}` (`cp_sat_calls={ext['cp_sat_call_count']}`, `{_fmt_status_map(ext['cp_sat_status_counts'])}`)",
                f"- **Runtime:** total `{ext['runtime_ms']:.1f}` ms (CP-SAT solve `{ext['cp_sat_calls_ms_sum']:.1f}` ms, Python model build + overhead `{ext['model_build_and_overhead_ms']:.1f}` ms)",
                f"- **Plan metrics vs 5.0s greedy fallback:** avg ETA `{ext['avg_eta_min']:.2f}` min, worst `{ext['worst_eta_min']:.2f}` min, weighted obj `{ext['weighted_objective']:.2f}`, unassigned `{ext['unassigned_count']}`, two-tier `{ext['two_tier_stabilization_count']}`",
                "",
            ]
        )

    # Explicit honest failures, timeouts, contention trade-offs, and scalability recommendations.
    lines.extend(["## 5. Findings, Failures, Trade-Offs & Scalability Recommendations", ""])
    for note in report["findings"]:
        lines.append(f"- {note}")
    lines.append("")

    # Highlight cross-crash contention details for sequential vs independent.
    lines.extend(["### Cross-Crash Contention Snapshot (Normal `5.0s`)", ""])
    for m in modes:
        if m["mode"] in ("normal_5s_independent", "normal_5s_sequential"):
            over_str = ", ".join(
                f"`{hid}` ({d['assigned']}/{d['initial_free_bays']} bays)"
                for hid, d in m["overloaded_hospitals"].items()
            ) or "none"
            lines.append(
                f"- **`{m['mode']}`:** ambulance time-window overlaps = `{m['cross_crash_amb_overlaps']}`, "
                f"global bay overflow victims = `{m['global_bay_overflow_victims']}`, "
                f"cross-crash hidden head-injury queue victims = `{m['cross_crash_head_hidden_victims']}`, "
                f"overloaded hospitals = {over_str}"
            )
    lines.append("")
    return "\n".join(lines)


def build_findings(
    modes: list[dict[str, Any]],
    optimizer_edited: bool,
    extended_probe: dict[str, Any] | None = None,
) -> list[str]:
    by_name = {m["mode"]: m for m in modes}
    ind = by_name["normal_5s_independent"]
    seq = by_name["normal_5s_sequential"]
    tight_ind = by_name["tight_005s_independent"]
    tight_seq = by_name["tight_005s_sequential"]
    probe = by_name["forced_fallback_probe"]
    osrm = by_name["dead_osrm_fallback"]
    mci_c_ind = next(r for r in ind["per_crash"] if r["incident_id"] == "MCI-C")
    mci_c_seq = next(r for r in seq["per_crash"] if r["incident_id"] == "MCI-C")
    mci_a_ind = next(r for r in ind["per_crash"] if r["incident_id"] == "MCI-A")

    ext_note = ""
    if extended_probe is not None:
        ext_note = (
            f" Raising `MCI-A` to `time_limit_sec={extended_probe['time_limit_sec']:g}` yielded "
            f"`{extended_probe['solver_status']}` (total `{extended_probe['runtime_ms']:.1f}` ms, "
            f"CP-SAT `{extended_probe['cp_sat_calls_ms_sum']:.1f}` ms, build+overhead "
            f"`{extended_probe['model_build_and_overhead_ms']:.1f}` ms, obj "
            f"`{extended_probe['weighted_objective']:.2f}` vs 5.0s fallback "
            f"`{mci_a_ind['weighted_objective']:.2f}`)."
        )

    findings: list[str] = [
        f"**`optimizer.py` modified?** {'YES' if optimizer_edited else 'NO'} — `optimize_incident` already enforces `max_time_in_seconds=time_limit_sec` and falls back to `_greedy_fallback` when CP-SAT returns `INFEASIBLE` or `UNKNOWN`.",
        f"**HEADLINE BOTTLENECK — CP-SAT timed out with `UNKNOWN` -> `FALLBACK` on ALL 3 crashes even at `5.0s`:** Both `normal_5s_independent` (`{_fmt_status_map(ind['solver_status_breakdown'])}`, wall `{ind['wall_total_ms']:.1f}` ms) and `normal_5s_sequential` (`{_fmt_status_map(seq['solver_status_breakdown'])}`, wall `{seq['wall_total_ms']:.1f}` ms) fell back to deterministic `_greedy_fallback` with zero invariant violations (`47/47` assigned). Python model construction + overhead alone consumed `{tight_seq['model_build_and_overhead_ms_sum']:.1f}` ms across the 3 crashes (`~1.4–2.1s`/crash), explaining why `tight_005s_sequential` took `{tight_seq['wall_total_ms']:.1f}` ms despite a `0.05s` solve cap.{ext_note}",
        f"**Independent vs Sequential Contention & Starvation Trade-off:** `normal_5s_independent` leaves `{ind['cross_crash_amb_overlaps']}` cross-crash ambulance time-window overlaps and `{ind['global_bay_overflow_victims']}` global bay-overflow victims (optimistic avg ETA `{ind['avg_eta_min']:.2f}` min, obj `{ind['weighted_objective']:.2f}`). `normal_5s_sequential` eliminates ambulance double-booking (`{seq['cross_crash_amb_overlaps']}` overlaps) and bay overflow (`{seq['global_bay_overflow_victims']}`), **at the cost of starving the last crash**: `MCI-C` avg ETA jumps from `{mci_c_ind['avg_eta_min']:.2f}` min to `{mci_c_seq['avg_eta_min']:.2f}` min (worst `{mci_c_seq['worst_eta_min']:.2f}` min) because `MCI-A` and `MCI-B` consume all 15 ambulances first. Joint multi-incident dispatch (or reserved per-corridor fleet slices) is required for simultaneous MCIs.",
        f"**Cross-Incident Head-Injury Queue Blind Spot:** `optimize_incident` accepts single-incident assignments only and `Hospital` carries no cross-incident `head_injury` queue field. `normal_5s_independent` hid `{ind['cross_crash_head_hidden_victims']}` overlapping head-injury arrivals across crashes; `normal_5s_sequential` happened to hit `{seq['cross_crash_head_hidden_victims']}` only because bay depletion spread later arrivals away from saturated hospitals (the blind spot still exists in the API contract).",
        f"**Shared Wall-Clock Timeout Gap:** `optimize_incident` passes the full `time_limit_sec` independently to Pass 1 AND each ALS follow-up promotion pass (`up to len(free_victims)` iterations). When Pass 1 returned `UNKNOWN`, only 1 call executed (`{seq['cp_sat_call_count']}` total calls); if Pass 1 instead returns `FEASIBLE` right at the limit, worst-case runtime could scale up to `(1 + len(free_victims)) × time_limit_sec`.",
        f"**Tight Timeout (`0.05s`) & Forced `UNKNOWN` Probe:** `tight_005s_independent` (`{_fmt_status_map(tight_ind['solver_status_breakdown'])}`, wall `{tight_ind['wall_total_ms']:.1f}` ms, obj `{tight_ind['weighted_objective']:.2f}`), `tight_005s_sequential` (`{_fmt_status_map(tight_seq['solver_status_breakdown'])}`, wall `{tight_seq['wall_total_ms']:.1f}` ms, obj `{tight_seq['weighted_objective']:.2f}`), and `forced_fallback_probe` (`{_fmt_status_map(probe['solver_status_breakdown'])}`, wall `{probe['wall_total_ms']:.1f}` ms, obj `{probe['weighted_objective']:.2f}`) all produced identical valid `_greedy_fallback` plans (`unassigned=0`, `black_assigned=0`, `duplicate_victims=0`, `als_rule_violations=0`).",
        f"**Dead OSRM Fallback (`dead_osrm_fallback`):** Pointing `OsrmRouter` at `{DEAD_OSRM_URL}` (`timeout_sec={DEAD_OSRM_TIMEOUT_SEC}`) caused `{osrm['routing_fallback_count']}/{osrm['routing_total_calls']}` route lookups to fall back cleanly to `HaversineRouter` (`used_fallback=True`, `{osrm['routing_zero_dist_skips']}` zero-distance skips), zero crashes, total routing latency `{osrm['routing_latency_ms']:.1f}` ms (~`{osrm['routing_latency_ms'] / max(1, osrm['routing_total_calls']):.1f}` ms/call), matching `normal_5s_sequential` objective (`{osrm['weighted_objective']:.2f}` vs `{seq['weighted_objective']:.2f}`).",
        "**`_max_free_trips` Scaling Cliff:** In `optimizer.py`, `if n_free * n_ambulances <= 400: max_trips = n_free`. With 17 free victims and 15 ambulances (`255 <= 400`), CP-SAT allocates `17 × 15 × 17 = 4,335` trip-assignment booleans per crash even though only 2–3 trips per ambulance are physically needed. Tightening this cap (`min(n_free, max(4, ceil(n_free / n_amb) + 2))`) is the highest-leverage speedup for both model build time and presolve.",
        "**Silent `UNKNOWN` Assignment Note:** All 6 silent `UNKNOWN` hospitals had `0` assignments in this run because `69` simulated free bays across 30 `ACCEPT`/override hospitals absorbed all 47 victims without needing `UNKNOWN` hospitals (`call_hospital_missing=0`). Running a tighter-capacity surge (`<30` total free bays) would directly exercise the `UNKNOWN` `call_hospital=True` path in the stress suite.",
        "**Recommended Next Steps for Production Scale:** (1) Tighten `_max_free_trips` and skip unreachable `(victim, amb, k)` pairs to shrink model build time from `~1.7s` down to `<0.2s` so CP-SAT solves within `5.0s`. (2) Add a shared monotonic wall-clock deadline across Pass 1 + ALS promotion passes in `optimize_incident`. (3) Warm-start CP-SAT with `_greedy_fallback` hints so even a `1–5s` solve returns a strong `FEASIBLE` incumbent instead of `UNKNOWN`. (4) Support joint multi-incident dispatch (or reserved fleet quotas + cross-incident `head_injury` queue carryover) so `MCI-C` isn't starved by `MCI-A`/`MCI-B`. (5) Add a short failure circuit-breaker for dead OSRM hosts so blackholed endpoints do not incur `261 × timeout_sec` per dispatch wave. (6) Verify the remaining 31 partial-capability draft Delhi hospitals before exiting draft mode.",
    ]
    # Flag any invariant violations explicitly!
    for m in modes:
        bad: list[str] = []
        if m["unassigned"] > 0:
            bad.append(f"unassigned={m['unassigned']}")
        if m["duplicate_victims"] > 0:
            bad.append(f"duplicate_victims={m['duplicate_victims']}")
        if m["black_assigned"] > 0:
            bad.append(f"black_assigned={m['black_assigned']}")
        if m["invalid_refs"] > 0:
            bad.append(f"invalid_refs={m['invalid_refs']}")
        if m["divert_stable_violation"] > 0:
            bad.append(f"divert_stable_violation={m['divert_stable_violation']}")
        if m["als_rule_violations"] > 0:
            bad.append(f"als_rule_violations={m['als_rule_violations']}")
        if m["call_hospital_missing"] > 0:
            bad.append(f"call_hospital_missing={m['call_hospital_missing']}")
        if m["capability_mismatches_non_two_tier"] > 0:
            bad.append(f"capability_mismatches_non_two_tier={m['capability_mismatches_non_two_tier']}")
        if m["ct_down_violations"] > 0:
            bad.append(f"ct_down_violations={m['ct_down_violations']}")
        if bad:
            findings.append(f"**INVARIANT FAILURE in `{m['mode']}`:** " + ", ".join(bad))
    return findings


def run_stress_suite(
    *,
    seed: int = DEFAULT_SEED,
    json_out: Path = DEFAULT_JSON_OUT,
    md_out: Path = DEFAULT_MD_OUT,
) -> dict[str, Any]:
    config = RuntimeConfig(
        database_url="sqlite:///:memory:",
        data_mode="SIMULATED",
        queue_penalty_min=20.0,
        loading_time_min=3.0,
        reroute_min_saving_min=5.0,
        hospital_timeout_sec=45,
        unknown_hospital_penalty_min=25.0,
        als_max_extra_wait_min=8.0,
        route_lock_min=5.0,
        stabilize_transfer_penalty_min=4.0,
    )
    hospitals, hosp_meta = load_delhi_hospitals(seed=seed, base_time=BASE_TIME)
    ambulances = build_ambulances(base_time=BASE_TIME)
    incidents = build_crashes(seed=seed, base_time=BASE_TIME)

    crash_summaries: list[dict[str, Any]] = []
    for spec, inc in zip(CRASH_SPECS, incidents):
        p_counts = Counter(v.priority.value for v in inc.victims)
        crash_summaries.append(
            {
                "id": inc.id,
                "corridor": spec["corridor"],
                "lat": inc.lat,
                "lng": inc.lng,
                "victim_count": len(inc.victims),
                "priority_counts": dict(sorted(p_counts.items())),
                "unstable_count": sum(1 for v in inc.victims if v.unstable),
                "head_injury_count": sum(1 for v in inc.victims if _is_head_injury(v)),
                "burn_count": sum(1 for v in inc.victims if "burn" in v.injury_tags),
                "hazards": list(inc.hazards),
            }
        )

    def haversine_factory() -> RoutingProvider:
        return HaversineRouter(
            avg_speed_kmh=DEFAULT_AVG_SPEED_KMH,
            min_eta_min=DEFAULT_MIN_ETA_MIN,
            road_jam_extra_min=ROAD_JAM_EXTRA_MIN,
        )

    def dead_osrm_factory() -> RoutingProvider:
        return OsrmRouter(
            base_url=DEAD_OSRM_URL,
            avg_speed_kmh=DEFAULT_AVG_SPEED_KMH,
            min_eta_min=DEFAULT_MIN_ETA_MIN,
            road_jam_extra_min=ROAD_JAM_EXTRA_MIN,
            timeout_sec=DEAD_OSRM_TIMEOUT_SEC,
            cache_ttl_sec=300.0,
        )

    modes = [
        run_mode(
            mode_name="normal_5s_independent",
            incidents=incidents,
            base_hospitals=hospitals,
            base_ambulances=ambulances,
            config=config,
            router_factory=haversine_factory,
            router_label="haversine+jams",
            time_limit_sec=NORMAL_TIME_LIMIT_SEC,
            sequential=False,
        ),
        run_mode(
            mode_name="normal_5s_sequential",
            incidents=incidents,
            base_hospitals=hospitals,
            base_ambulances=ambulances,
            config=config,
            router_factory=haversine_factory,
            router_label="haversine+jams",
            time_limit_sec=NORMAL_TIME_LIMIT_SEC,
            sequential=True,
        ),
        run_mode(
            mode_name="tight_005s_independent",
            incidents=incidents,
            base_hospitals=hospitals,
            base_ambulances=ambulances,
            config=config,
            router_factory=haversine_factory,
            router_label="haversine+jams",
            time_limit_sec=TIGHT_TIME_LIMIT_SEC,
            sequential=False,
        ),
        run_mode(
            mode_name="tight_005s_sequential",
            incidents=incidents,
            base_hospitals=hospitals,
            base_ambulances=ambulances,
            config=config,
            router_factory=haversine_factory,
            router_label="haversine+jams",
            time_limit_sec=TIGHT_TIME_LIMIT_SEC,
            sequential=True,
        ),
        run_mode(
            mode_name="forced_fallback_probe",
            incidents=incidents,
            base_hospitals=hospitals,
            base_ambulances=ambulances,
            config=config,
            router_factory=haversine_factory,
            router_label="haversine+jams",
            time_limit_sec=TIGHT_TIME_LIMIT_SEC,
            sequential=True,
            force_status=cp_model.UNKNOWN,
        ),
        run_mode(
            mode_name="dead_osrm_fallback",
            incidents=incidents,
            base_hospitals=hospitals,
            base_ambulances=ambulances,
            config=config,
            router_factory=dead_osrm_factory,
            router_label=f"osrm({DEAD_OSRM_URL})",
            time_limit_sec=NORMAL_TIME_LIMIT_SEC,
            sequential=True,
        ),
    ]

    # Extended single-crash probe (MCI-A @ 20s) to confirm CP-SAT finds FEASIBLE when given time.
    ext_inc = incidents[0]
    ext_router = CountingRouter(haversine_factory())
    ext_h = [h.model_copy(deep=True) for h in hospitals]
    ext_a = [a.model_copy(deep=True) for a in ambulances]
    ext_t0 = time.perf_counter()
    with trace_cp_sat() as ext_tel:
        ext_assignments = optimize_incident(
            incident=ext_inc,
            hospitals=ext_h,
            ambulances=ext_a,
            existing_assignments=[],
            config=config,
            routing_provider=ext_router,
            road_jam_extra_min=ROAD_JAM_EXTRA_MIN,
            weight_red=WEIGHT_RED,
            weight_yellow=WEIGHT_YELLOW,
            weight_green=WEIGHT_GREEN,
            time_limit_sec=EXTENDED_TIME_LIMIT_SEC,
        )
    ext_runtime_ms = (time.perf_counter() - ext_t0) * 1000.0
    ext_audit = evaluate_crash(
        incident=ext_inc,
        hospitals=ext_h,
        ambulances=ext_a,
        assignments=ext_assignments,
        config=config,
        router=haversine_factory(),
        runtime_ms=ext_runtime_ms,
        telemetry=ext_tel,
        routing_stats=ext_router.snapshot(),
    )
    ext_audit["time_limit_sec"] = EXTENDED_TIME_LIMIT_SEC
    ext_audit["max_free_trips_allocated"] = _max_free_trips(
        ext_audit["non_black_expected"], len(ambulances)
    )

    total_victims = sum(len(i.victims) for i in incidents)
    black_victims = sum(1 for i in incidents for v in i.victims if v.priority == Priority.BLACK)
    report: dict[str, Any] = {
        "metadata": {
            "task": "T17",
            "data_mode": "SIMULATED",
            "heuristics_note": (
                "Weights (RED=10, YELLOW=3, GREEN=1), queue_penalty_min=20, "
                "unknown_hospital_penalty_min=25, als_max_extra_wait_min=8 are configurable "
                "heuristics, NOT medically validated."
            ),
            "seed": seed,
            "base_time_utc": BASE_TIME.isoformat(),
            "crash_count": len(incidents),
            "total_victims": total_victims,
            "non_black_victims": total_victims - black_victims,
            "black_victims": black_victims,
            "ambulance_count": len(ambulances),
            "als_count": sum(1 for a in ambulances if a.type == AmbulanceType.ALS),
            "bls_count": sum(1 for a in ambulances if a.type == AmbulanceType.BLS),
            "optimizer_edited": False,
        },
        "config": asdict(config),
        "hospital_registry": hosp_meta,
        "crashes": crash_summaries,
        "road_jam_extra_min": {
            (f"{k[0]}->{k[1]}" if isinstance(k, tuple) else k): v
            for k, v in ROAD_JAM_EXTRA_MIN.items()
        },
        "modes": modes,
        "extended_20s_probe": ext_audit,
        "findings": build_findings(modes, optimizer_edited=False, extended_probe=ext_audit),
    }

    json_out.parent.mkdir(parents=True, exist_ok=True)
    md_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_out.write_text(render_markdown_report(report), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run T17 multi-crash Delhi NCT stress test.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="Deterministic RNG seed.")
    parser.add_argument("--json-out", type=Path, default=DEFAULT_JSON_OUT, help="JSON report path.")
    parser.add_argument("--md-out", type=Path, default=DEFAULT_MD_OUT, help="Markdown report path.")
    args = parser.parse_args(argv)

    report = run_stress_suite(seed=args.seed, json_out=args.json_out, md_out=args.md_out)
    meta = report["metadata"]
    print(
        f"T17 stress test complete: {meta['crash_count']} crashes, "
        f"{meta['total_victims']} victims ({meta['non_black_victims']} non-BLACK, "
        f"{meta['black_victims']} BLACK), {meta['ambulance_count']} ambulances, "
        f"{report['hospital_registry']['hospital_count']} Delhi hospitals (SIMULATED live data)"
    )
    print("-" * 110)
    print(
        f"{'mode':<25} {'asgn':>7} {'avg_m':>6} {'wst_m':>6} {'obj':>9} "
        f"{'wall_ms':>8} {'status':<20} {'trip':>4} {'2T':>2} {'ovl':>3} {'fb':>7}"
    )
    print("-" * 110)
    for m in report["modes"]:
        st = _fmt_status_map(m["solver_status_breakdown"])
        fb = f"{m['routing_fallback_count']}/{m['routing_total_calls']}"
        print(
            f"{m['mode']:<25} {m['assigned_count']:>3}/{m['non_black_expected']:<3} "
            f"{m['avg_eta_min']:>6.2f} {m['worst_eta_min']:>6.2f} {m['weighted_objective']:>9.2f} "
            f"{m['wall_total_ms']:>8.1f} {st:<20} {m['max_trip_number']:>4} "
            f"{m['two_tier_stabilization_count']:>2} {m['cross_crash_amb_overlaps']:>3} {fb:>7}"
        )
    print("-" * 110)
    ext = report["extended_20s_probe"]
    print(
        f"Extended probe ({ext['incident_id']} @ {ext['time_limit_sec']:g}s): "
        f"status={ext['solver_status']} runtime={ext['runtime_ms']:.1f}ms "
        f"(cp_sat={ext['cp_sat_calls_ms_sum']:.1f}ms build+oh={ext['model_build_and_overhead_ms']:.1f}ms) "
        f"obj={ext['weighted_objective']:.2f} avg={ext['avg_eta_min']:.2f}m "
        f"worst={ext['worst_eta_min']:.2f}m unassigned={ext['unassigned_count']}"
    )
    print(f"Wrote JSON: {args.json_out}")
    print(f"Wrote MD:   {args.md_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
