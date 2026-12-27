"""Deterministic benchmark harness: naive nearest vs greedy vs pluggable optimal (T06).

Owner: Kartikey (T06, T17).

Pure stdlib + ``contracts.schemas`` + ``backend.app.core.routing`` +
``backend.app.core.triage``. There is NO hard ``ortools`` import at module load;
T04's ``backend.app.core.optimizer.optimize`` plugs in via ``optimal_solver``
or lazily via the ``--with-t04`` CLI flag.

Binding rules & clarifications reflected here:
- Rule 6 / ADR-004: Silent hospitals are ``UNKNOWN`` (not ``FULL``); add
  ``unknown_hospital_penalty_min`` to the solver objective ONLY (never physical
  ``total_min``) and flag ``call_hospital=True``.
- Rule 7: Total physical time = ambulance-to-scene (incl. ``available_at`` /
  multi-trip round-trip waits) + loading + drive-to-hospital + queue.
- Rule 10: Weights (RED=10, YELLOW=3, GREEN=1), queue penalty (20 min per
  overflow bay / extra head-injury victim, ADR-003), and thresholds are
  configurable heuristics, not medically validated.
- Rule 13: PM-RAHAT ``designated`` status is a tie-breaker only, never above
  medical capability.
- Section 4 T06: With a proven optimal solve, CP-SAT cannot lose on its own
  weighted objective against the planning snapshot. Also report unweighted
  average time, worst single-victim time, solver runtime, and realized outcomes
  under stale / ``UNKNOWN`` hospital data — explicitly surfacing cases where
  a solver does worse.
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import random
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final

from backend.app.core.routing import (
    DEFAULT_AVG_SPEED_KMH,
    DEFAULT_MIN_ETA_MIN,
    HaversineRouter,
    RoutingProvider,
)
from backend.app.core.triage import triage_victim
from contracts.schemas import (
    Ambulance,
    AmbulanceType,
    Assignment,
    AssignmentStatus,
    Hospital,
    HospitalStatus,
    Incident,
    IncidentStatus,
    Priority,
    TriageSource,
    Victim,
)

# Fixed UTC reference timestamp so generated scenarios are identical across runs.
DEFAULT_BASE_TIME: Final[datetime] = datetime(2026, 12, 26, 17, 0, 0, tzinfo=timezone.utc)

# Delhi-area bounding box (consistent with fictional seed hospitals in data/hospitals.json).
DELHI_LAT_RANGE: Final[tuple[float, float]] = (28.55, 28.82)
DELHI_LNG_RANGE: Final[tuple[float, float]] = (77.05, 77.30)

_PRIORITY_RANK: Final[dict[Priority, int]] = {
    Priority.RED: 0,
    Priority.YELLOW: 1,
    Priority.GREEN: 2,
    Priority.BLACK: 3,
}

_EPS: Final[float] = 1e-6

_CAPABILITY_PROFILES: Final[tuple[tuple[str, tuple[str, ...], bool], ...]] = (
    ("Polytrauma Hub", ("trauma", "ct", "neuro", "ortho", "burns", "icu"), True),
    ("Neuro & Trauma Centre", ("trauma", "ct", "neuro", "ortho", "icu"), True),
    ("Ortho & Trauma Hospital", ("trauma", "ct", "ortho"), True),
    ("Burns & Acute Care", ("trauma", "ortho", "burns"), False),
    ("District Trauma Hospital", ("trauma", "ortho"), False),
    ("Emergency Clinic", ("basic",), False),
)

_DELHI_LOCALITIES: Final[tuple[str, ...]] = (
    "Rohini",
    "Pitampura",
    "Shalimar Bagh",
    "Model Town",
    "Civil Lines",
    "Jahangirpuri",
    "Dwarka",
    "Janakpuri",
    "Saket",
    "Lajpat Nagar",
    "Vasant Kunj",
    "Karol Bagh",
    "Preet Vihar",
    "Mayur Vihar",
    "Okhla",
    "Bawana",
)

_INJURY_TAGS_WEIGHTED: Final[tuple[str, ...]] = (
    "head_injury",
    "head_injury",
    "limb_fracture",
    "limb_fracture",
    "minor_cut",
    "minor_cut",
    "burn",
    "unconscious_breathing",
    "suspected_spine_injury",
    "severe_bleeding",
)

_HAZARD_POOL: Final[tuple[str, ...]] = (
    "traffic_congestion",
    "fuel_leak",
    "glass_debris",
    "smoke",
    "blocked_lane",
)


@dataclass(frozen=True)
class BenchmarkConfig:
    """Configurable benchmark heuristics; duck-types ``state.RuntimeConfig``."""

    database_url: str = "sqlite:///:memory:"
    data_mode: str = "SIMULATED"
    queue_penalty_min: float = 20.0
    loading_time_min: float = 3.0
    reroute_min_saving_min: float = 5.0
    hospital_timeout_sec: int = 45
    unknown_hospital_penalty_min: float = 25.0
    als_max_extra_wait_min: float = 8.0
    route_lock_min: float = 5.0
    stabilize_transfer_penalty_min: float = 4.0
    # Priority objective weights (Rule 10 configurable heuristics).
    weight_red: int = 10
    weight_yellow: int = 3
    weight_green: int = 1
    avg_speed_kmh: float = DEFAULT_AVG_SPEED_KMH
    min_eta_min: float = DEFAULT_MIN_ETA_MIN

    def priority_weight(self, priority: Priority) -> int:
        if priority == Priority.RED:
            return self.weight_red
        if priority == Priority.YELLOW:
            return self.weight_yellow
        if priority == Priority.GREEN:
            return self.weight_green
        return 0


SolverFn = Callable[
    [Incident, list[Hospital], list[Ambulance], list[Assignment], BenchmarkConfig, set[str]],
    list[Assignment],
]


@dataclass(frozen=True)
class Scenario:
    """A single deterministic benchmark scenario with planned vs ground-truth hospitals."""

    id: str
    seed: int
    incident: Incident
    planning_hospitals: list[Hospital]
    ground_truth_hospitals: list[Hospital]
    ambulances: list[Ambulance]
    has_stale_or_unknown: bool
    has_stale_mismatch: bool
    has_unknown: bool
    has_healthy_unknown: bool
    stale_hospital_ids: tuple[str, ...] = ()
    unknown_hospital_ids: tuple[str, ...] = ()
    stale_mutations: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvaluatedPlan:
    """Unified physical-clock evaluation of a solver's assignments against a snapshot."""

    objective: float
    unweighted_avg_min: float
    worst_victim_min: float
    total_victims_expected: int
    assigned_count: int
    unassigned_count: int
    capability_mismatch_count: int
    stabilization_stop_count: int
    unexpected_capability_mismatch_count: int
    divert_violation_count: int
    als_preferred_missed_count: int
    black_assigned_count: int
    duplicate_victim_count: int
    invalid_ref_count: int
    call_hospital_count: int
    call_hospital_missing_count: int
    max_trip_number: int
    solver_status: str = "other"
    per_victim_total_min: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class SolverScenarioResult:
    """Planned and realized outcomes for one solver on one scenario."""

    solver: str
    scenario_id: str
    runtime_ms: float
    planned: EvaluatedPlan
    realized: EvaluatedPlan
    assignments: list[Assignment]
    error: str | None = None

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "solver": self.solver,
            "scenario_id": self.scenario_id,
            "runtime_ms": self.runtime_ms,
            "planned": asdict(self.planned),
            "realized": asdict(self.realized),
            "assignment_count": len(self.assignments),
            "error": self.error,
        }


@dataclass(frozen=True)
class WorseCase:
    """Explicit record where a candidate solver did worse than a baseline."""

    scenario_id: str
    candidate_solver: str
    baseline_solver: str
    has_stale_or_unknown: bool
    has_healthy_unknown: bool
    reasons: tuple[str, ...]
    deltas: dict[str, float]
    stale_mutations: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "candidate_solver": self.candidate_solver,
            "baseline_solver": self.baseline_solver,
            "has_stale_or_unknown": self.has_stale_or_unknown,
            "has_healthy_unknown": self.has_healthy_unknown,
            "reasons": list(self.reasons),
            "deltas": self.deltas,
            "stale_mutations": list(self.stale_mutations),
        }


@dataclass(frozen=True)
class SolverAggregate:
    """Aggregate metrics across a slice of scenarios (all or stale/UNKNOWN subset)."""

    solver: str
    scenario_count: int
    mean_planned_objective: float
    mean_realized_objective: float
    mean_planned_unweighted_avg_min: float
    mean_realized_unweighted_avg_min: float
    mean_planned_worst_victim_min: float
    mean_realized_worst_victim_min: float
    max_planned_worst_victim_min: float
    max_realized_worst_victim_min: float
    runtime_mean_ms: float
    runtime_p95_ms: float
    runtime_max_ms: float
    total_unassigned: int
    total_planned_capability_mismatches: int
    total_realized_capability_mismatches: int
    total_planned_stabilization_stops: int
    total_realized_stabilization_stops: int
    total_planned_unexpected_mismatches: int
    total_realized_unexpected_mismatches: int
    total_divert_violations: int
    total_als_preferred_missed: int
    total_black_assigned: int
    total_duplicate_victims: int
    total_invalid_refs: int
    total_call_hospital: int
    total_call_hospital_missing: int
    max_trip_number: int
    optimal_status_count: int
    feasible_status_count: int
    fallback_status_count: int
    error_count: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BenchmarkResult:
    """Full output of a benchmark run across ``count`` seeded scenarios."""

    seed: int
    scenario_count: int
    stale_or_unknown_count: int
    stale_mismatch_count: int
    unknown_scenario_count: int
    healthy_unknown_count: int
    config: BenchmarkConfig
    solvers: tuple[str, ...]
    optimal_solver_name: str | None
    all_aggregates: dict[str, SolverAggregate]
    stale_aggregates: dict[str, SolverAggregate]
    optimal_worse_cases: list[WorseCase]
    greedy_vs_naive_worse_cases: list[WorseCase]
    per_scenario: list[dict[str, SolverScenarioResult]]
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "metadata": {
                "data_mode": self.config.data_mode,
                "heuristics_warning": (
                    "Weights, queue penalty (20 min), UNKNOWN penalty, and ALS wait threshold "
                    "are configurable heuristics — NOT medically validated."
                ),
                "seed": self.seed,
                "scenario_count": self.scenario_count,
                "stale_or_unknown_count": self.stale_or_unknown_count,
                "stale_mismatch_count": self.stale_mismatch_count,
                "unknown_scenario_count": self.unknown_scenario_count,
                "healthy_unknown_count": self.healthy_unknown_count,
                "base_time_utc": DEFAULT_BASE_TIME.isoformat(),
                "optimal_solver_name": self.optimal_solver_name,
                "solvers": list(self.solvers),
                "notes": list(self.notes),
            },
            "config": asdict(self.config),
            "all_scenarios": {k: v.to_dict() for k, v in self.all_aggregates.items()},
            "stale_or_unknown_subset": {k: v.to_dict() for k, v in self.stale_aggregates.items()},
            "optimal_worse_cases_summary": _summarize_worse_cases(self.optimal_worse_cases),
            "optimal_worse_cases": [wc.to_dict() for wc in self.optimal_worse_cases],
            "greedy_vs_naive_worse_cases_summary": _summarize_worse_cases(
                self.greedy_vs_naive_worse_cases
            ),
            "greedy_vs_naive_worse_cases": [
                wc.to_dict() for wc in self.greedy_vs_naive_worse_cases
            ],
            "per_scenario": [
                {solver: res.to_summary_dict() for solver, res in row.items()}
                for row in self.per_scenario
            ],
        }


# ---------------------------------------------------------------------------
# Shared domain helpers
# ---------------------------------------------------------------------------


def _normalize_tag(raw_tag: str) -> str:
    return raw_tag.strip().lower().replace(" ", "_").replace("-", "_")


def _is_head_injury(victim: Victim) -> bool:
    return "head_injury" in {_normalize_tag(tag) for tag in victim.injury_tags}


def _hospital_meets_capabilities(hospital: Hospital, required_caps: Sequence[str]) -> bool:
    cap_set = set(hospital.capabilities)
    for cap in required_caps:
        if cap == "ct" and not hospital.ct_available:
            return False
        if cap not in cap_set:
            return False
    return True


def _initial_wait_min(amb: Ambulance, reported_at: datetime) -> float:
    amb_dt = amb.available_at
    inc_dt = reported_at
    if amb_dt.tzinfo is None:
        amb_dt = amb_dt.replace(tzinfo=timezone.utc)
    if inc_dt.tzinfo is None:
        inc_dt = inc_dt.replace(tzinfo=timezone.utc)
    return max(0.0, (amb_dt - inc_dt).total_seconds() / 60.0)


def _compute_queue_penalty(
    hospital: Hospital,
    victim: Victim,
    assigned_total: int,
    assigned_head: int,
    config: BenchmarkConfig,
) -> float:
    """Queue penalty heuristic (ADR-003): 20 min per overflow bay and extra head-injury victim."""
    projected_total = assigned_total + 1
    bay_overflow = max(0, projected_total - hospital.free_resus_bays)
    queue_min = bay_overflow * config.queue_penalty_min
    if _is_head_injury(victim) and assigned_head >= 1:
        queue_min += assigned_head * config.queue_penalty_min
    return queue_min


def _build_router(config: BenchmarkConfig) -> RoutingProvider:
    return HaversineRouter(
        avg_speed_kmh=config.avg_speed_kmh,
        min_eta_min=config.min_eta_min,
    )


def _percentile(values: Sequence[float], q: float) -> float:
    """Compute linear-interpolated percentile ``q`` in ``[0, 100]`` (pure stdlib)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    pos = (q / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return round(ordered[lo], 3)
    frac = pos - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 3)


def _mean(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    return round(sum(values) / len(values), 3)


# ---------------------------------------------------------------------------
# Deterministic seeded scenario generator
# ---------------------------------------------------------------------------


def _rand_coord(rng: random.Random) -> tuple[float, float]:
    lat = round(rng.uniform(*DELHI_LAT_RANGE), 4)
    lng = round(rng.uniform(*DELHI_LNG_RANGE), 4)
    return lat, lng


def _generate_victim(rng: random.Random, victim_id: str, allow_black: bool) -> Victim:
    """Generate one anonymous victim and triage deterministically via ``core.triage``."""
    tag_count = 2 if rng.random() < 0.28 else 1
    chosen_tags: list[str] = []
    for _ in range(tag_count):
        tag = rng.choice(_INJURY_TAGS_WEIGHTED)
        if tag not in chosen_tags:
            chosen_tags.append(tag)

    roll = rng.random()
    is_paramedic = rng.random() < 0.45
    source = TriageSource.PARAMEDIC if is_paramedic else TriageSource.BYSTANDER

    if allow_black and is_paramedic and roll < 0.06:
        return triage_victim(
            victim_id=victim_id,
            injury_tags=chosen_tags or ["not_breathing"],
            triage_source=TriageSource.PARAMEDIC,
            can_walk=False,
            breathing_after_airway=False,
        )

    if roll < 0.20:
        # UNSTABLE RED (airway compromised or uncontrolled bleeding)
        airway = rng.random() < 0.5
        bleeding = not airway or rng.random() < 0.35
        return triage_victim(
            victim_id=victim_id,
            injury_tags=chosen_tags,
            triage_source=source,
            can_walk=False,
            breathing_after_airway=True if is_paramedic else None,
            resp_rate=rng.randint(24, 38) if is_paramedic else None,
            radial_pulse_present=False if (is_paramedic and rng.random() < 0.4) else None,
            obeys_commands=False if (is_paramedic and rng.random() < 0.35) else None,
            airway_compromised=airway,
            uncontrolled_bleeding=bleeding,
            heavy_bleeding=bleeding if not is_paramedic else None,
        )

    if roll < 0.42:
        # Non-unstable RED via START vitals or bystander red flags
        if is_paramedic:
            red_mode = rng.choice(("rr", "pulse", "cap", "commands"))
            return triage_victim(
                victim_id=victim_id,
                injury_tags=chosen_tags,
                triage_source=TriageSource.PARAMEDIC,
                can_walk=False,
                breathing_after_airway=True,
                resp_rate=rng.randint(31, 42) if red_mode == "rr" else rng.randint(14, 28),
                radial_pulse_present=False if red_mode == "pulse" else True,
                cap_refill_gt_2s=True if red_mode == "cap" else False,
                obeys_commands=False if red_mode == "commands" else True,
            )
        bystander_flag = rng.choice(("unresponsive", "abnormal_breathing", "heavy_bleeding"))
        return triage_victim(
            victim_id=victim_id,
            injury_tags=chosen_tags,
            triage_source=TriageSource.BYSTANDER,
            can_walk=False,
            unresponsive=True if bystander_flag == "unresponsive" else None,
            abnormal_breathing=True if bystander_flag == "abnormal_breathing" else None,
            heavy_bleeding=True if bystander_flag == "heavy_bleeding" else None,
        )

    if roll < 0.72:
        # YELLOW (non-walking normal vitals or bystander unknown vitals)
        if is_paramedic:
            return triage_victim(
                victim_id=victim_id,
                injury_tags=chosen_tags,
                triage_source=TriageSource.PARAMEDIC,
                can_walk=False,
                breathing_after_airway=True,
                resp_rate=rng.randint(12, 30),
                radial_pulse_present=True,
                cap_refill_gt_2s=False,
                obeys_commands=True,
            )
        return triage_victim(
            victim_id=victim_id,
            injury_tags=chosen_tags,
            triage_source=TriageSource.BYSTANDER,
            can_walk=False if rng.random() < 0.5 else None,
        )

    # GREEN (walking wounded without red flags)
    green_tags = ["minor_cut"] if rng.random() < 0.65 else ["limb_fracture"]
    return triage_victim(
        victim_id=victim_id,
        injury_tags=green_tags,
        triage_source=source,
        can_walk=True,
        breathing_after_airway=True if is_paramedic else None,
        resp_rate=rng.randint(12, 22) if is_paramedic else None,
        radial_pulse_present=True if is_paramedic else None,
        cap_refill_gt_2s=False if is_paramedic else None,
        obeys_commands=True if is_paramedic else None,
    )


def _generate_hospitals(
    rng: random.Random,
    scenario_id: str,
    reported_at: datetime,
) -> list[Hospital]:
    hospital_count = rng.randint(6, 10)
    hospitals: list[Hospital] = []
    for idx in range(hospital_count):
        hid = f"{scenario_id}-H{idx + 1:02d}"
        locality = _DELHI_LOCALITIES[idx % len(_DELHI_LOCALITIES)]
        lat, lng = _rand_coord(rng)

        if idx == 0:
            # Guarantee at least one healthy full-capability ACCEPT hub in planning snapshot.
            label, caps, default_ct = _CAPABILITY_PROFILES[0]
            free_bays = rng.randint(1, 3)
            ct_available = default_ct
            status = HospitalStatus.ACCEPT
            designated = rng.random() < 0.55
            age_sec = rng.randint(5, 25)
        elif idx == 1:
            # Guarantee a second strong neuro/CT hub to exercise spreading and congestion trade-offs.
            label, caps, default_ct = _CAPABILITY_PROFILES[rng.choice((0, 1))]
            free_bays = rng.randint(0, 3)
            ct_available = default_ct if rng.random() < 0.85 else False
            status = rng.choices(
                (HospitalStatus.ACCEPT, HospitalStatus.UNKNOWN, HospitalStatus.DIVERT),
                weights=(0.60, 0.25, 0.15),
                k=1,
            )[0]
            designated = rng.random() < 0.5
            age_sec = rng.randint(60, 180) if status == HospitalStatus.UNKNOWN else rng.randint(5, 35)
        else:
            label, caps, default_ct = rng.choice(_CAPABILITY_PROFILES)
            is_basic = caps == ("basic",)
            free_bays = 0 if is_basic else rng.randint(0, 3)
            ct_available = (default_ct and rng.random() < 0.80) if not is_basic else False
            status = rng.choices(
                (HospitalStatus.ACCEPT, HospitalStatus.UNKNOWN, HospitalStatus.DIVERT),
                weights=(0.65, 0.20, 0.15),
                k=1,
            )[0]
            designated = rng.random() < 0.45
            age_sec = rng.randint(60, 180) if status == HospitalStatus.UNKNOWN else rng.randint(5, 35)

        hospitals.append(
            Hospital(
                id=hid,
                name=f"{locality} Simulated {label} (Fictional)",
                lat=lat,
                lng=lng,
                capabilities=list(caps),
                free_resus_bays=free_bays,
                ct_available=ct_available,
                designated=designated,
                status=status,
                updated_at=reported_at - timedelta(seconds=age_sec),
                simulated=True,
            )
        )
    return hospitals


def _generate_ambulances(
    rng: random.Random,
    scenario_id: str,
    reported_at: datetime,
) -> list[Ambulance]:
    amb_count = rng.randint(3, 6)
    types = [AmbulanceType.ALS, AmbulanceType.BLS]
    for _ in range(amb_count - 2):
        types.append(rng.choice((AmbulanceType.ALS, AmbulanceType.BLS)))
    rng.shuffle(types)

    ambulances: list[Ambulance] = []
    for idx, amb_type in enumerate(types):
        lat, lng = _rand_coord(rng)
        offset_min = rng.randint(2, 12) if rng.random() < 0.40 else 0
        ambulances.append(
            Ambulance(
                id=f"{scenario_id}-A{idx + 1:02d}",
                type=amb_type,
                lat=lat,
                lng=lng,
                available_at=reported_at + timedelta(minutes=offset_min),
                simulated=True,
            )
        )
    return ambulances


def _apply_stale_mutations(
    rng: random.Random,
    incident: Incident,
    planning_hospitals: list[Hospital],
    router: RoutingProvider,
    force_stale_mode: str | None = None,
) -> tuple[list[Hospital], tuple[str, ...], tuple[str, ...], bool]:
    """Create paired ``ground_truth_hospitals`` reflecting stale/UNKNOWN reality."""
    truth = [h.model_copy(deep=True) for h in planning_hospitals]
    mutated_ids: list[str] = []
    notes: list[str] = []
    has_healthy_unknown = False

    # Sort indices by proximity to the incident so stale discrepancies materially affect choices.
    proximity_order = sorted(
        range(len(truth)),
        key=lambda i: router.travel_time_min(
            (incident.lat, incident.lng),
            (truth[i].lat, truth[i].lng),
            origin_id=incident.id,
            dest_id=truth[i].id,
        ),
    )

    unknown_indices = [i for i in proximity_order if truth[i].status == HospitalStatus.UNKNOWN]
    accept_indices = [i for i in proximity_order if truth[i].status == HospitalStatus.ACCEPT]

    def _mutate_degraded(h: Hospital, prefer_cap: bool = True) -> str:
        options = ["NO_BAY", "DIVERT"]
        if h.ct_available:
            options.append("CT_DOWN")
        if "neuro" in h.capabilities:
            options.append("NO_NEURO")
        if prefer_cap and ("CT_DOWN" in options or "NO_NEURO" in options):
            cap_opts = [o for o in options if o in ("CT_DOWN", "NO_NEURO")]
            action = rng.choice(cap_opts)
        else:
            action = rng.choice(options)

        prev_status = h.status.value
        if action == "NO_BAY":
            h.free_resus_bays = 0
            return f"{h.id}: {prev_status} -> actual NO_BAY (free_resus_bays=0)"
        if action == "CT_DOWN":
            h.ct_available = False
            return f"{h.id}: {prev_status} -> actual CT_DOWN"
        if action == "NO_NEURO":
            h.capabilities = [c for c in h.capabilities if c != "neuro"]
            return f"{h.id}: {prev_status} -> actual NO_NEURO"
        h.status = HospitalStatus.DIVERT
        return f"{h.id}: {prev_status} -> actual DIVERT"

    should_mutate = (force_stale_mode is not None) or (rng.random() < 0.45)
    if not should_mutate:
        return truth, (), (), False

    if force_stale_mode == "healthy_unknown" and unknown_indices:
        h = truth[unknown_indices[0]]
        h.status = HospitalStatus.ACCEPT
        h.free_resus_bays = max(1, h.free_resus_bays)
        mutated_ids.append(h.id)
        notes.append(f"{h.id}: UNKNOWN -> actual ACCEPT (healthy, bays={h.free_resus_bays})")
        has_healthy_unknown = True
        return truth, tuple(mutated_ids), tuple(notes), has_healthy_unknown

    if unknown_indices and (force_stale_mode == "degraded_unknown" or rng.random() < 0.55):
        h = truth[unknown_indices[0]]
        if rng.random() < 0.55 and force_stale_mode != "degraded_unknown":
            # Silent UNKNOWN hospital turns out to be healthy & ready (penalized unnecessarily).
            h.status = HospitalStatus.ACCEPT
            h.free_resus_bays = max(1, h.free_resus_bays)
            mutated_ids.append(h.id)
            notes.append(f"{h.id}: UNKNOWN -> actual ACCEPT (healthy, bays={h.free_resus_bays})")
            has_healthy_unknown = True
        else:
            # Silent UNKNOWN hospital turns out to be degraded in reality.
            note = _mutate_degraded(h, prefer_cap=rng.random() < 0.6)
            mutated_ids.append(h.id)
            notes.append(note)

    if accept_indices and (force_stale_mode == "stale_accept" or not mutated_ids or rng.random() < 0.50):
        # Mutate the nearest ACCEPT hospital(s) so solvers trusting stale ACCEPT feel real surprises.
        target = truth[accept_indices[0]]
        note = _mutate_degraded(target, prefer_cap=rng.random() < 0.65)
        if target.id not in mutated_ids:
            mutated_ids.append(target.id)
            notes.append(note)

    return truth, tuple(mutated_ids), tuple(notes), has_healthy_unknown


def generate_scenarios(
    count: int = 100,
    seed: int = 42,
    *,
    base_time: datetime = DEFAULT_BASE_TIME,
    config: BenchmarkConfig | None = None,
) -> list[Scenario]:
    """Generate ``count`` deterministic Delhi-area MCI benchmark scenarios."""
    if count < 1:
        raise ValueError(f"count must be >= 1, got {count}")

    rng = random.Random(seed)
    cfg = config or BenchmarkConfig()
    router = _build_router(cfg)
    scenarios: list[Scenario] = []

    for idx in range(count):
        scenario_seed = rng.randint(0, 2**31 - 1)
        s_rng = random.Random(scenario_seed)
        scenario_id = f"BENCH-{idx + 1:03d}"
        reported_at = base_time + timedelta(minutes=idx * 15)
        inc_lat, inc_lng = _rand_coord(s_rng)

        victim_total = s_rng.randint(3, 10)
        victims: list[Victim] = []
        non_black_count = 0
        for v_idx in range(victim_total):
            allow_black = non_black_count >= 2
            victim = _generate_victim(s_rng, f"{scenario_id}-V{v_idx + 1}", allow_black=allow_black)
            if victim.priority != Priority.BLACK:
                non_black_count += 1
            victims.append(victim)

        hazards: list[str] = []
        if s_rng.random() < 0.60:
            hazards = s_rng.sample(_HAZARD_POOL, k=s_rng.randint(1, 2))
        report_count = s_rng.randint(1, 3)
        count_conflict = report_count > 1 and s_rng.random() < 0.45

        incident = Incident(
            id=scenario_id,
            lat=inc_lat,
            lng=inc_lng,
            reported_at=reported_at,
            victim_count=len(victims),
            victims=victims,
            hazards=hazards,
            confidence=round(s_rng.uniform(0.65, 0.98), 2),
            status=IncidentStatus.OPEN,
            report_count=report_count,
            count_conflict=count_conflict,
        )

        planning_hospitals = _generate_hospitals(s_rng, scenario_id, reported_at)
        ambulances = _generate_ambulances(s_rng, scenario_id, reported_at)

        # Guarantee representative stale/UNKNOWN coverage in small runs too.
        force_stale_mode: str | None = None
        if count >= 5 and idx == 1:
            force_stale_mode = "healthy_unknown"
            if not any(h.status == HospitalStatus.UNKNOWN for h in planning_hospitals):
                planning_hospitals[1] = planning_hospitals[1].model_copy(
                    update={"status": HospitalStatus.UNKNOWN, "updated_at": reported_at - timedelta(seconds=90)}
                )
        elif count >= 5 and idx == 2:
            force_stale_mode = "stale_accept"

        ground_truth_hospitals, stale_ids, stale_notes, has_healthy_unknown = _apply_stale_mutations(
            s_rng,
            incident,
            planning_hospitals,
            router,
            force_stale_mode=force_stale_mode,
        )
        unknown_ids = tuple(h.id for h in planning_hospitals if h.status == HospitalStatus.UNKNOWN)

        scenarios.append(
            Scenario(
                id=scenario_id,
                seed=scenario_seed,
                incident=incident,
                planning_hospitals=planning_hospitals,
                ground_truth_hospitals=ground_truth_hospitals,
                ambulances=ambulances,
                has_stale_or_unknown=bool(stale_ids or unknown_ids),
                has_stale_mismatch=bool(stale_ids),
                has_unknown=bool(unknown_ids),
                has_healthy_unknown=has_healthy_unknown,
                stale_hospital_ids=stale_ids,
                unknown_hospital_ids=unknown_ids,
                stale_mutations=stale_notes,
            )
        )

    return scenarios


# ---------------------------------------------------------------------------
# Baseline solvers (pure stdlib + routing.py)
# ---------------------------------------------------------------------------


def naive_nearest(
    incident: Incident,
    hospitals: list[Hospital],
    ambulances: list[Ambulance],
    existing_assignments: list[Assignment],
    config: BenchmarkConfig,
    force_reevaluate_victims: set[str],
) -> list[Assignment]:
    """Pure nearest baseline: ignores available_at, multi-trip, ALS, queue, DIVERT, UNKNOWN, PM-RAHAT."""
    del existing_assignments, force_reevaluate_victims
    if not hospitals or not ambulances:
        return []

    router = _build_router(config)
    results: list[Assignment] = []

    for victim in incident.victims:
        if victim.priority == Priority.BLACK:
            continue

        # Geographically nearest ambulance (ignoring available_at, trips, and ALS/BLS rule).
        amb, eta_scene = min(
            (
                (
                    a,
                    router.travel_time_min(
                        (a.lat, a.lng),
                        (incident.lat, incident.lng),
                        origin_id=a.id,
                        dest_id=incident.id,
                    ),
                )
                for a in ambulances
            ),
            key=lambda pair: (pair[1], pair[0].id),
        )

        capable = [h for h in hospitals if _hospital_meets_capabilities(h, victim.required_capabilities)]
        if not capable:
            if victim.unstable:
                trauma_h = [h for h in hospitals if "trauma" in h.capabilities]
                pool = trauma_h if trauma_h else list(hospitals)
            else:
                continue
        else:
            pool = capable

        # Geographically nearest capable hospital (ignores queues, DIVERT, UNKNOWN, PM-RAHAT).
        chosen_h, drive_min = min(
            (
                (
                    h,
                    router.travel_time_min(
                        (incident.lat, incident.lng),
                        (h.lat, h.lng),
                        origin_id=incident.id,
                        dest_id=h.id,
                    ),
                )
                for h in pool
            ),
            key=lambda pair: (pair[1], pair[0].id),
        )

        call_hospital = chosen_h.status == HospitalStatus.UNKNOWN
        reasons = [
            "naive nearest (ignores available_at, ALS, queue, DIVERT, UNKNOWN penalty, PM-RAHAT)",
            f"caps={victim.required_capabilities or ['any']}",
        ]
        if call_hospital:
            reasons.append("UNKNOWN hospital — call hospital")
        if not capable and victim.unstable:
            reasons.append("UNSTABLE fallback (no fully capable hospital)")

        total_min = round(eta_scene + config.loading_time_min + drive_min, 2)
        results.append(
            Assignment(
                victim_id=victim.id,
                ambulance_id=amb.id,
                hospital_id=chosen_h.id,
                eta_scene_min=eta_scene,
                drive_min=drive_min,
                queue_min=0.0,
                total_min=total_min,
                reason="; ".join(reasons),
                trip_number=1,
                status=AssignmentStatus.ASSIGNED,
                call_hospital=call_hospital,
                loading_min=config.loading_time_min,
            )
        )

    return results


def greedy(
    incident: Incident,
    hospitals: list[Hospital],
    ambulances: list[Ambulance],
    existing_assignments: list[Assignment],
    config: BenchmarkConfig,
    force_reevaluate_victims: set[str],
) -> list[Assignment]:
    """Severity-ordered greedy heuristic respecting Rules 5, 6, 7, 10, 13, and ALS/BLS 8-min rule."""
    del force_reevaluate_victims
    if not hospitals or not ambulances:
        return [a.model_copy(deep=True) for a in existing_assignments if a.status == AssignmentStatus.ARRIVED]

    router = _build_router(config)
    victim_by_id = {v.id: v for v in incident.victims}
    results_by_victim: dict[str, Assignment] = {}
    assigned_total: dict[str, int] = {h.id: 0 for h in hospitals}
    assigned_head: dict[str, int] = {h.id: 0 for h in hospitals}
    amb_trips: dict[str, int] = {a.id: 0 for a in ambulances}
    amb_free_min: dict[str, float] = {
        a.id: _initial_wait_min(a, incident.reported_at) for a in ambulances
    }

    # Lock ARRIVED assignments first (never rerouted; occupy bays/CT and trips).
    for existing in existing_assignments:
        if existing.status == AssignmentStatus.ARRIVED:
            results_by_victim[existing.victim_id] = existing.model_copy(deep=True)
            if existing.hospital_id in assigned_total:
                assigned_total[existing.hospital_id] += 1
                v = victim_by_id.get(existing.victim_id)
                if v and _is_head_injury(v):
                    assigned_head[existing.hospital_id] += 1
            if existing.ambulance_id in amb_trips:
                amb_trips[existing.ambulance_id] = max(
                    amb_trips[existing.ambulance_id], existing.trip_number
                )
                return_min = round(
                    existing.eta_scene_min + existing.loading_min + 2.0 * existing.drive_min, 2
                )
                amb_free_min[existing.ambulance_id] = max(
                    amb_free_min[existing.ambulance_id], return_min
                )

    pending_victims = sorted(
        [
            v
            for v in incident.victims
            if v.id not in results_by_victim and v.priority != Priority.BLACK
        ],
        key=lambda v: (_PRIORITY_RANK[v.priority], 0 if v.unstable else 1, v.id),
    )

    for victim in pending_victims:
        # Select ambulance honoring available_at, multi-trip return, and ALS/BLS 8-min rule.
        candidates: list[tuple[Ambulance, float, int]] = []
        for amb in ambulances:
            trip_number = amb_trips[amb.id] + 1
            if trip_number == 1:
                drive_to_scene = router.travel_time_min(
                    (amb.lat, amb.lng),
                    (incident.lat, incident.lng),
                    origin_id=amb.id,
                    dest_id=incident.id,
                )
                eta_scene = round(amb_free_min[amb.id] + drive_to_scene, 2)
            else:
                eta_scene = round(amb_free_min[amb.id], 2)
            candidates.append((amb, eta_scene, trip_number))

        prefer_als = victim.priority == Priority.RED or victim.unstable
        chosen_amb, eta_scene, trip_number = min(
            candidates,
            key=lambda c: (c[1], 0 if c[0].type == AmbulanceType.ALS else 1, c[0].id),
        )
        als_note = ""
        if prefer_als:
            als_candidates = [c for c in candidates if c[0].type == AmbulanceType.ALS]
            if als_candidates:
                best_overall = chosen_amb, eta_scene, trip_number
                best_als = min(als_candidates, key=lambda c: (c[1], c[0].id))
                if best_als[1] - best_overall[1] <= config.als_max_extra_wait_min + _EPS:
                    chosen_amb, eta_scene, trip_number = best_als
                    als_note = "ALS preferred"
                else:
                    als_note = f"BLS fallback (ALS > {config.als_max_extra_wait_min:g} min extra)"
            else:
                als_note = "BLS fallback (no ALS)"

        capable = [h for h in hospitals if _hospital_meets_capabilities(h, victim.required_capabilities)]
        if victim.unstable:
            # ADR-011 Two-Tier Routing (matches optimizer.py): allow trauma-capable
            # stabilization ERs so both solvers optimize under the same rulebook.
            trauma_h = [
                h for h in hospitals if "trauma" in {c.strip().lower() for c in h.capabilities}
            ]
            if capable:
                capable_ids = {h.id for h in capable}
                pool = list(capable)
                for th in trauma_h:
                    if th.id not in capable_ids:
                        pool.append(th)
            else:
                pool = trauma_h if trauma_h else list(hospitals)
        else:
            if not capable:
                continue
            non_divert = [h for h in capable if h.status != HospitalStatus.DIVERT]
            pool = non_divert if non_divert else capable

        def _score_hospital(h: Hospital) -> tuple[float, float, int, str, float, float]:
            drive_min = router.travel_time_min(
                (incident.lat, incident.lng),
                (h.lat, h.lng),
                origin_id=incident.id,
                dest_id=h.id,
            )
            queue_min = _compute_queue_penalty(
                h, victim, assigned_total[h.id], assigned_head[h.id], config
            )
            unknown_pen = (
                config.unknown_hospital_penalty_min if h.status == HospitalStatus.UNKNOWN else 0.0
            )
            divert_pen = (
                config.queue_penalty_min
                if (h.status == HospitalStatus.DIVERT and not victim.unstable)
                else 0.0
            )
            transfer_pen = (
                config.stabilize_transfer_penalty_min
                if (
                    victim.unstable
                    and bool(capable)
                    and not _hospital_meets_capabilities(h, victim.required_capabilities)
                )
                else 0.0
            )
            total_min = round(eta_scene + config.loading_time_min + drive_min + queue_min, 2)
            effective_score = round(total_min + unknown_pen + divert_pen + transfer_pen, 2)
            # Rule 13: PM-RAHAT breaks exact ties only, never above capability or score.
            return (
                effective_score,
                total_min,
                0 if h.designated else 1,
                h.id,
                drive_min,
                queue_min,
            )

        best_h, (_, total_min, _, _, drive_min, queue_min) = min(
            ((h, _score_hospital(h)) for h in pool),
            key=lambda pair: pair[1],
        )

        call_hospital = best_h.status == HospitalStatus.UNKNOWN
        reasons = [
            "greedy severity-ordered",
            f"caps={victim.required_capabilities or ['any']}",
        ]
        if (
            victim.unstable
            and bool(capable)
            and not _hospital_meets_capabilities(best_h, victim.required_capabilities)
        ):
            reasons.append("two-tier: nearest stabilization ER (secondary transfer for definitive care)")
        elif not capable and victim.unstable:
            reasons.append("UNSTABLE fallback hospital")
        if als_note:
            reasons.append(als_note)
        if best_h.designated:
            reasons.append("PM-RAHAT tie-breaker")
        if victim.unstable and best_h.status == HospitalStatus.DIVERT:
            reasons.append("UNSTABLE overrides DIVERT (advisory)")
        if call_hospital:
            reasons.append("UNKNOWN hospital — call hospital")
        if trip_number > 1:
            reasons.append(f"trip #{trip_number}")

        results_by_victim[victim.id] = Assignment(
            victim_id=victim.id,
            ambulance_id=chosen_amb.id,
            hospital_id=best_h.id,
            eta_scene_min=eta_scene,
            drive_min=drive_min,
            queue_min=queue_min,
            total_min=total_min,
            reason="; ".join(reasons),
            trip_number=trip_number,
            status=AssignmentStatus.ASSIGNED,
            call_hospital=call_hospital,
            loading_min=config.loading_time_min,
        )
        assigned_total[best_h.id] += 1
        if _is_head_injury(victim):
            assigned_head[best_h.id] += 1
        amb_trips[chosen_amb.id] = trip_number
        amb_free_min[chosen_amb.id] = round(
            eta_scene + config.loading_time_min + 2.0 * drive_min, 2
        )

    return [results_by_victim[v.id] for v in incident.victims if v.id in results_by_victim]


# ---------------------------------------------------------------------------
# Unified physical-clock evaluator
# ---------------------------------------------------------------------------


def evaluate_assignments(
    incident: Incident,
    planning_hospitals: Sequence[Hospital],
    evaluated_hospitals: Sequence[Hospital],
    ambulances: Sequence[Ambulance],
    assignments: Sequence[Assignment],
    config: BenchmarkConfig,
    *,
    router: RoutingProvider | None = None,
) -> EvaluatedPlan:
    """Evaluate any solver's assignments on a single consistent physical timeline.

    - ``planning_hospitals`` determines whether ``call_hospital`` should have been set.
    - ``evaluated_hospitals`` determines physical bays, CT/neuro capability, queue
      delays, and objective penalties (pass ``planning_hospitals`` for *planned*
      metrics or ``ground_truth_hospitals`` for *realized* metrics).
    - ``unknown_hospital_penalty_min`` enters the weighted ``objective`` ONLY,
      never physical ``total_min`` (Rule 6 / ADR-004).
    """
    rt = router or _build_router(config)
    victim_by_id = {v.id: v for v in incident.victims}
    expected_victims = [v for v in incident.victims if v.priority != Priority.BLACK]
    plan_h_by_id = {h.id: h for h in planning_hospitals}
    eval_h_by_id = {h.id: h for h in evaluated_hospitals}
    amb_by_id = {a.id: a for a in ambulances}

    black_assigned = 0
    duplicate_victims = 0
    invalid_refs = 0
    seen_victims: set[str] = set()
    accepted: list[Assignment] = []

    for a in assignments:
        victim = victim_by_id.get(a.victim_id)
        if victim is None or a.hospital_id not in eval_h_by_id or a.ambulance_id not in amb_by_id:
            invalid_refs += 1
            continue
        if victim.priority == Priority.BLACK:
            black_assigned += 1
            continue
        if a.victim_id in seen_victims:
            duplicate_victims += 1
            continue
        seen_victims.add(a.victim_id)
        accepted.append(a)

    # Simulate physical ambulance timelines independently of solver self-reported ETAs.
    by_amb: dict[str, list[Assignment]] = {}
    for a in accepted:
        by_amb.setdefault(a.ambulance_id, []).append(a)

    # Compute earliest possible initial ETA per ambulance for fair ALS-miss evaluation.
    initial_etas = {
        a.id: round(
            _initial_wait_min(a, incident.reported_at)
            + rt.travel_time_min(
                (a.lat, a.lng),
                (incident.lat, incident.lng),
                origin_id=a.id,
                dest_id=incident.id,
            ),
            2,
        )
        for a in ambulances
    }
    als_first_trip_priority: dict[str, int] = {}
    for amb_id, amb_assignments in by_amb.items():
        if amb_by_id[amb_id].type != AmbulanceType.ALS:
            continue
        first_a = min(amb_assignments, key=lambda x: (x.trip_number, x.eta_scene_min, x.victim_id))
        als_first_trip_priority[amb_id] = _PRIORITY_RANK[victim_by_id[first_a.victim_id].priority]
    als_ids = [a.id for a in ambulances if a.type == AmbulanceType.ALS]

    timed: list[tuple[float, int, str, Assignment, float, float, float, int]] = []
    als_missed = 0

    for amb_id, amb_assignments in by_amb.items():
        amb = amb_by_id[amb_id]
        ordered_trips = sorted(amb_assignments, key=lambda x: (x.trip_number, x.eta_scene_min, x.victim_id))
        amb_free_min = _initial_wait_min(amb, incident.reported_at)
        drive_to_scene = rt.travel_time_min(
            (amb.lat, amb.lng),
            (incident.lat, incident.lng),
            origin_id=amb.id,
            dest_id=incident.id,
        )
        for trip_idx, a in enumerate(ordered_trips):
            victim = victim_by_id[a.victim_id]
            hospital = eval_h_by_id[a.hospital_id]
            eta_scene_min = (
                round(amb_free_min + drive_to_scene, 2)
                if trip_idx == 0
                else round(amb_free_min, 2)
            )
            loading_min = config.loading_time_min
            drive_min = rt.travel_time_min(
                (incident.lat, incident.lng),
                (hospital.lat, hospital.lng),
                origin_id=incident.id,
                dest_id=hospital.id,
            )
            arrival_min = round(eta_scene_min + loading_min + drive_min, 2)
            amb_free_min = round(eta_scene_min + loading_min + 2.0 * drive_min, 2)
            physical_trip = trip_idx + 1
            timed.append(
                (
                    arrival_min,
                    _PRIORITY_RANK[victim.priority],
                    victim.id,
                    a,
                    eta_scene_min,
                    loading_min,
                    drive_min,
                    physical_trip,
                )
            )
            # Flag an ALS miss only if a RED/unstable victim took BLS on trip 1 while an ALS
            # ambulance within als_max_extra_wait_min was unused or given a strictly lower-priority victim.
            if (
                trip_idx == 0
                and (victim.priority == Priority.RED or victim.unstable)
                and amb.type == AmbulanceType.BLS
            ):
                victim_rank = _PRIORITY_RANK[victim.priority]
                has_available_als = any(
                    (
                        aid not in als_first_trip_priority
                        or als_first_trip_priority[aid] > victim_rank
                    )
                    and initial_etas[aid] <= eta_scene_min + config.als_max_extra_wait_min + _EPS
                    for aid in als_ids
                )
                if has_available_als:
                    als_missed += 1

    # Compute hospital queues in arrival order.
    timed.sort(key=lambda item: (item[0], item[1], item[2]))
    total_at_h: dict[str, int] = {h.id: 0 for h in evaluated_hospitals}
    head_at_h: dict[str, int] = {h.id: 0 for h in evaluated_hospitals}

    objective = 0.0
    per_victim_total: dict[str, float] = {}
    cap_mismatches = 0
    stabilization_stops = 0
    divert_violations = 0
    call_hospital_count = 0
    call_hospital_missing = 0
    max_trip_number = 0

    for _, _, victim_id, a, eta_scene_min, loading_min, drive_min, physical_trip in timed:
        victim = victim_by_id[victim_id]
        hospital = eval_h_by_id[a.hospital_id]
        plan_hospital = plan_h_by_id.get(a.hospital_id)

        queue_min = _compute_queue_penalty(
            hospital,
            victim,
            total_at_h[hospital.id],
            head_at_h[hospital.id],
            config,
        )
        total_at_h[hospital.id] += 1
        if _is_head_injury(victim):
            head_at_h[hospital.id] += 1

        total_min = round(eta_scene_min + loading_min + drive_min + queue_min, 2)
        per_victim_total[victim_id] = total_min

        meets_full_caps = _hospital_meets_capabilities(hospital, victim.required_capabilities)
        is_two_tier_stab = (
            not meets_full_caps
            and victim.unstable
            and "trauma" in {c.strip().lower() for c in hospital.capabilities}
        )
        has_full_capable_in_eval = any(
            _hospital_meets_capabilities(h, victim.required_capabilities)
            for h in evaluated_hospitals
        )

        unknown_pen = (
            config.unknown_hospital_penalty_min if hospital.status == HospitalStatus.UNKNOWN else 0.0
        )
        divert_pen = (
            config.queue_penalty_min
            if (hospital.status == HospitalStatus.DIVERT and not victim.unstable)
            else 0.0
        )
        transfer_pen = (
            config.stabilize_transfer_penalty_min
            if (is_two_tier_stab and has_full_capable_in_eval)
            else 0.0
        )
        objective += config.priority_weight(victim.priority) * (
            total_min + unknown_pen + divert_pen + transfer_pen
        )

        if not meets_full_caps:
            cap_mismatches += 1
            if is_two_tier_stab:
                stabilization_stops += 1
        if not victim.unstable and hospital.status == HospitalStatus.DIVERT:
            has_non_divert_capable = any(
                h.status != HospitalStatus.DIVERT
                and _hospital_meets_capabilities(h, victim.required_capabilities)
                for h in evaluated_hospitals
            )
            if has_non_divert_capable:
                divert_violations += 1

        if a.call_hospital:
            call_hospital_count += 1
        elif plan_hospital is not None and plan_hospital.status == HospitalStatus.UNKNOWN:
            call_hospital_missing += 1

        max_trip_number = max(max_trip_number, physical_trip)

    assigned_count = len(accepted)
    unassigned_count = max(0, len(expected_victims) - assigned_count)
    totals = list(per_victim_total.values())

    reasons_joined = [a.reason for a in accepted]
    if any("greedy fallback" in r for r in reasons_joined):
        solver_status = "fallback"
    elif any("CP-SAT feasible" in r for r in reasons_joined):
        solver_status = "feasible"
    elif any("CP-SAT optimal" in r for r in reasons_joined):
        solver_status = "optimal"
    else:
        solver_status = "other"

    return EvaluatedPlan(
        objective=round(objective, 2),
        unweighted_avg_min=round(sum(totals) / len(totals), 2) if totals else 0.0,
        worst_victim_min=round(max(totals), 2) if totals else 0.0,
        total_victims_expected=len(expected_victims),
        assigned_count=assigned_count,
        unassigned_count=unassigned_count,
        capability_mismatch_count=cap_mismatches,
        stabilization_stop_count=stabilization_stops,
        unexpected_capability_mismatch_count=cap_mismatches - stabilization_stops,
        divert_violation_count=divert_violations,
        als_preferred_missed_count=als_missed,
        black_assigned_count=black_assigned,
        duplicate_victim_count=duplicate_victims,
        invalid_ref_count=invalid_refs,
        call_hospital_count=call_hospital_count,
        call_hospital_missing_count=call_hospital_missing,
        max_trip_number=max_trip_number,
        solver_status=solver_status,
        per_victim_total_min=per_victim_total,
    )


# ---------------------------------------------------------------------------
# Worse-case detection & aggregation
# ---------------------------------------------------------------------------


def _detect_worse_cases(
    per_scenario: Sequence[dict[str, SolverScenarioResult]],
    scenarios_by_id: dict[str, Scenario],
    candidate_name: str,
    baseline_names: Sequence[str],
) -> list[WorseCase]:
    worse_cases: list[WorseCase] = []
    for row in per_scenario:
        cand = row[candidate_name]
        scenario = scenarios_by_id[cand.scenario_id]
        for base_name in baseline_names:
            base = row[base_name]
            reasons: list[str] = []
            deltas: dict[str, float] = {}

            d_obj = round(cand.planned.objective - base.planned.objective, 2)
            if d_obj > _EPS:
                reasons.append("planned_objective_worse")
                deltas["planned_objective_delta"] = d_obj

            d_avg = round(cand.planned.unweighted_avg_min - base.planned.unweighted_avg_min, 2)
            if d_avg > _EPS:
                reasons.append("planned_unweighted_avg_worse")
                deltas["planned_unweighted_avg_delta_min"] = d_avg

            d_worst = round(cand.planned.worst_victim_min - base.planned.worst_victim_min, 2)
            if d_worst > _EPS:
                reasons.append("planned_worst_victim_worse")
                deltas["planned_worst_victim_delta_min"] = d_worst

            d_runtime = round(cand.runtime_ms - base.runtime_ms, 3)
            if d_runtime > _EPS:
                reasons.append("runtime_slower")
                deltas["runtime_delta_ms"] = d_runtime

            if scenario.has_stale_or_unknown:
                d_real_avg = round(
                    cand.realized.unweighted_avg_min - base.realized.unweighted_avg_min, 2
                )
                d_real_worst = round(
                    cand.realized.worst_victim_min - base.realized.worst_victim_min, 2
                )
                d_real_obj = round(cand.realized.objective - base.realized.objective, 2)
                d_real_cap = (
                    cand.realized.capability_mismatch_count
                    - base.realized.capability_mismatch_count
                )
                if d_real_avg > _EPS or d_real_worst > _EPS or d_real_obj > _EPS or d_real_cap > 0:
                    reasons.append("stale_realized_worse")
                    deltas["realized_unweighted_avg_delta_min"] = d_real_avg
                    deltas["realized_worst_victim_delta_min"] = d_real_worst
                    deltas["realized_objective_delta"] = d_real_obj
                    if d_real_cap != 0:
                        deltas["realized_capability_mismatch_delta"] = float(d_real_cap)

            if cand.planned.unassigned_count > base.planned.unassigned_count:
                reasons.append("more_unassigned")
                deltas["unassigned_delta"] = float(
                    cand.planned.unassigned_count - base.planned.unassigned_count
                )

            if reasons:
                worse_cases.append(
                    WorseCase(
                        scenario_id=cand.scenario_id,
                        candidate_solver=candidate_name,
                        baseline_solver=base_name,
                        has_stale_or_unknown=scenario.has_stale_or_unknown,
                        has_healthy_unknown=scenario.has_healthy_unknown,
                        reasons=tuple(reasons),
                        deltas=deltas,
                        stale_mutations=scenario.stale_mutations,
                    )
                )
    return worse_cases


def _summarize_worse_cases(cases: Sequence[WorseCase]) -> dict[str, Any]:
    counts_by_reason: dict[str, int] = {}
    counts_by_baseline: dict[str, int] = {}
    for wc in cases:
        counts_by_baseline[wc.baseline_solver] = counts_by_baseline.get(wc.baseline_solver, 0) + 1
        for reason in wc.reasons:
            counts_by_reason[reason] = counts_by_reason.get(reason, 0) + 1
    return {
        "total_flagged_pairs": len(cases),
        "unique_scenarios": len({wc.scenario_id for wc in cases}),
        "by_baseline": counts_by_baseline,
        "by_reason": counts_by_reason,
    }


def _aggregate_solver(solver_name: str, results: Sequence[SolverScenarioResult]) -> SolverAggregate:
    runtimes = [r.runtime_ms for r in results]
    return SolverAggregate(
        solver=solver_name,
        scenario_count=len(results),
        mean_planned_objective=_mean([r.planned.objective for r in results]),
        mean_realized_objective=_mean([r.realized.objective for r in results]),
        mean_planned_unweighted_avg_min=_mean([r.planned.unweighted_avg_min for r in results]),
        mean_realized_unweighted_avg_min=_mean([r.realized.unweighted_avg_min for r in results]),
        mean_planned_worst_victim_min=_mean([r.planned.worst_victim_min for r in results]),
        mean_realized_worst_victim_min=_mean([r.realized.worst_victim_min for r in results]),
        max_planned_worst_victim_min=round(max((r.planned.worst_victim_min for r in results), default=0.0), 2),
        max_realized_worst_victim_min=round(max((r.realized.worst_victim_min for r in results), default=0.0), 2),
        runtime_mean_ms=_mean(runtimes),
        runtime_p95_ms=_percentile(runtimes, 95.0),
        runtime_max_ms=round(max(runtimes, default=0.0), 3),
        total_unassigned=sum(r.planned.unassigned_count for r in results),
        total_planned_capability_mismatches=sum(r.planned.capability_mismatch_count for r in results),
        total_realized_capability_mismatches=sum(r.realized.capability_mismatch_count for r in results),
        total_planned_stabilization_stops=sum(r.planned.stabilization_stop_count for r in results),
        total_realized_stabilization_stops=sum(r.realized.stabilization_stop_count for r in results),
        total_planned_unexpected_mismatches=sum(
            r.planned.unexpected_capability_mismatch_count for r in results
        ),
        total_realized_unexpected_mismatches=sum(
            r.realized.unexpected_capability_mismatch_count for r in results
        ),
        total_divert_violations=sum(r.planned.divert_violation_count for r in results),
        total_als_preferred_missed=sum(r.planned.als_preferred_missed_count for r in results),
        total_black_assigned=sum(r.planned.black_assigned_count for r in results),
        total_duplicate_victims=sum(r.planned.duplicate_victim_count for r in results),
        total_invalid_refs=sum(r.planned.invalid_ref_count for r in results),
        total_call_hospital=sum(r.planned.call_hospital_count for r in results),
        total_call_hospital_missing=sum(r.planned.call_hospital_missing_count for r in results),
        max_trip_number=max((r.planned.max_trip_number for r in results), default=0),
        optimal_status_count=sum(1 for r in results if r.planned.solver_status == "optimal"),
        feasible_status_count=sum(1 for r in results if r.planned.solver_status == "feasible"),
        fallback_status_count=sum(1 for r in results if r.planned.solver_status == "fallback"),
        error_count=sum(1 for r in results if r.error is not None),
    )


# ---------------------------------------------------------------------------
# Benchmark runner & T04 lazy loader
# ---------------------------------------------------------------------------


def load_t04_optimizer() -> SolverFn | None:
    """Lazily import ``backend.app.core.optimizer.optimize`` without hard module dependency."""
    try:
        module = importlib.import_module("backend.app.core.optimizer")
    except ImportError as exc:
        print(
            f"[benchmark] T04 optimizer unavailable ({exc}); running naive_nearest vs greedy only.",
            file=sys.stderr,
        )
        return None
    optimize_fn = getattr(module, "optimize", None)
    if not callable(optimize_fn):
        print(
            "[benchmark] backend.app.core.optimizer.optimize is not implemented yet "
            "(T04 stub); running naive_nearest vs greedy only.",
            file=sys.stderr,
        )
        return None
    return optimize_fn


def run_benchmark(
    scenarios: Sequence[Scenario] | None = None,
    *,
    count: int = 100,
    seed: int = 42,
    config: BenchmarkConfig | None = None,
    optimal_solver: SolverFn | None = None,
    optimal_solver_name: str = "optimal",
) -> BenchmarkResult:
    """Run ``naive_nearest``, ``greedy``, and optional ``optimal_solver`` on seeded scenarios."""
    cfg = config or BenchmarkConfig()
    router = _build_router(cfg)
    active_scenarios = (
        list(scenarios) if scenarios is not None else generate_scenarios(count=count, seed=seed, config=cfg)
    )
    if not active_scenarios:
        raise ValueError("scenarios must be non-empty")

    solver_entries: list[tuple[str, SolverFn]] = [
        ("naive_nearest", naive_nearest),
        ("greedy", greedy),
    ]
    resolved_optimal_name: str | None = None
    notes: list[str] = []
    if optimal_solver is not None:
        if optimal_solver_name in ("naive_nearest", "greedy"):
            raise ValueError(
                f"optimal_solver_name must not collide with built-in baseline {optimal_solver_name!r}"
            )
        solver_entries.append((optimal_solver_name, optimal_solver))
        resolved_optimal_name = optimal_solver_name
    else:
        notes.append(
            "optimal_solver not provided; ran naive_nearest vs greedy only "
            "(plug in T04 via optimal_solver=... or --with-t04 once merged)."
        )

    per_scenario: list[dict[str, SolverScenarioResult]] = []
    scenarios_by_id = {s.id: s for s in active_scenarios}

    for scenario in active_scenarios:
        row: dict[str, SolverScenarioResult] = {}
        for name, solver_fn in solver_entries:
            inc_copy = scenario.incident.model_copy(deep=True)
            hosp_copy = [h.model_copy(deep=True) for h in scenario.planning_hospitals]
            amb_copy = [a.model_copy(deep=True) for a in scenario.ambulances]

            error_msg: str | None = None
            t0 = time.perf_counter()
            try:
                assignments = solver_fn(inc_copy, hosp_copy, amb_copy, [], cfg, set())
            except Exception as exc:  # pragma: no cover - defensive reporting for plugged solvers
                assignments = []
                error_msg = f"{type(exc).__name__}: {exc}"
            runtime_ms = round((time.perf_counter() - t0) * 1000.0, 3)

            planned = evaluate_assignments(
                scenario.incident,
                scenario.planning_hospitals,
                scenario.planning_hospitals,
                scenario.ambulances,
                assignments,
                cfg,
                router=router,
            )
            realized = evaluate_assignments(
                scenario.incident,
                scenario.planning_hospitals,
                scenario.ground_truth_hospitals,
                scenario.ambulances,
                assignments,
                cfg,
                router=router,
            )
            row[name] = SolverScenarioResult(
                solver=name,
                scenario_id=scenario.id,
                runtime_ms=runtime_ms,
                planned=planned,
                realized=realized,
                assignments=assignments,
                error=error_msg,
            )
        per_scenario.append(row)

    solver_names = tuple(name for name, _ in solver_entries)
    stale_rows = [row for row in per_scenario if scenarios_by_id[next(iter(row.values())).scenario_id].has_stale_or_unknown]

    all_aggregates = {
        name: _aggregate_solver(name, [row[name] for row in per_scenario]) for name in solver_names
    }
    stale_aggregates = {
        name: _aggregate_solver(name, [row[name] for row in stale_rows]) for name in solver_names
    }

    optimal_worse_cases: list[WorseCase] = []
    if resolved_optimal_name is not None:
        optimal_worse_cases = _detect_worse_cases(
            per_scenario,
            scenarios_by_id,
            resolved_optimal_name,
            ("naive_nearest", "greedy"),
        )
    greedy_vs_naive_worse = _detect_worse_cases(
        per_scenario,
        scenarios_by_id,
        "greedy",
        ("naive_nearest",),
    )

    return BenchmarkResult(
        seed=seed,
        scenario_count=len(active_scenarios),
        stale_or_unknown_count=sum(1 for s in active_scenarios if s.has_stale_or_unknown),
        stale_mismatch_count=sum(1 for s in active_scenarios if s.has_stale_mismatch),
        unknown_scenario_count=sum(1 for s in active_scenarios if s.has_unknown),
        healthy_unknown_count=sum(1 for s in active_scenarios if s.has_healthy_unknown),
        config=cfg,
        solvers=solver_names,
        optimal_solver_name=resolved_optimal_name,
        all_aggregates=all_aggregates,
        stale_aggregates=stale_aggregates,
        optimal_worse_cases=optimal_worse_cases,
        greedy_vs_naive_worse_cases=greedy_vs_naive_worse,
        per_scenario=per_scenario,
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# Report formatters & CLI
# ---------------------------------------------------------------------------


def _format_aggregate_table(aggregates: dict[str, SolverAggregate], solvers: Sequence[str]) -> list[str]:
    lines = [
        "| Solver | N | Planned Obj | Realized Obj | Plan Avg (min) | Real Avg (min) | Plan Worst Avg (min) | Real Worst Avg (min) | Max Worst (Real) | RT Mean/P95/Max (ms) | Unassigned | Plan/Real True Miss | Plan/Real 2-Tier Stab | Call Hosp | Divert Viol | ALS Miss | Max Trip | OPT/FEAS/FB |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---|---:|---:|---:|---:|---|",
    ]
    for name in solvers:
        a = aggregates[name]
        status_col = (
            f"{a.optimal_status_count}/{a.feasible_status_count}/{a.fallback_status_count}"
            if (a.optimal_status_count + a.feasible_status_count + a.fallback_status_count) > 0
            else "n/a"
        )
        lines.append(
            f"| `{name}` | {a.scenario_count} | {a.mean_planned_objective:.2f} | "
            f"{a.mean_realized_objective:.2f} | {a.mean_planned_unweighted_avg_min:.2f} | "
            f"{a.mean_realized_unweighted_avg_min:.2f} | {a.mean_planned_worst_victim_min:.2f} | "
            f"{a.mean_realized_worst_victim_min:.2f} | {a.max_realized_worst_victim_min:.2f} | "
            f"{a.runtime_mean_ms:.3f}/{a.runtime_p95_ms:.3f}/{a.runtime_max_ms:.3f} | "
            f"{a.total_unassigned} | {a.total_planned_unexpected_mismatches}/{a.total_realized_unexpected_mismatches} | "
            f"{a.total_planned_stabilization_stops}/{a.total_realized_stabilization_stops} | "
            f"{a.total_call_hospital} | {a.total_divert_violations} | {a.total_als_preferred_missed} | "
            f"{a.max_trip_number} | {status_col} |"
        )
    return lines


def _format_worse_cases_section(title: str, cases: Sequence[WorseCase], max_examples: int = 12) -> list[str]:
    summary = _summarize_worse_cases(cases)
    lines = [f"## {title}", ""]
    if not cases:
        lines.append("- None flagged.")
        lines.append("")
        return lines

    lines.append(
        f"- Flagged `(scenario, baseline)` pairs: **{summary['total_flagged_pairs']}** "
        f"across **{summary['unique_scenarios']}** unique scenarios."
    )
    reason_parts = ", ".join(f"`{k}`: {v}" for k, v in sorted(summary["by_reason"].items()))
    lines.append(f"- Breakdown by reason: {reason_parts}")
    lines.append("")
    # Prioritize non-runtime-only losses first so time/stale regressions are immediately visible.
    prioritized = sorted(
        cases,
        key=lambda wc: (
            0 if any(r != "runtime_slower" for r in wc.reasons) else 1,
            wc.scenario_id,
            wc.baseline_solver,
        ),
    )
    lines.append(f"Sample flagged cases (showing up to {max_examples}, time/stale regressions first):")
    lines.append("")
    lines.append("| Scenario | Candidate vs Baseline | Stale/UNK | Reasons | Deltas |")
    lines.append("|---|---|---|---|---|")
    for wc in prioritized[:max_examples]:
        flag = "healthy UNK" if wc.has_healthy_unknown else ("yes" if wc.has_stale_or_unknown else "no")
        delta_text = ", ".join(f"{k}={v:+g}" for k, v in sorted(wc.deltas.items()))
        lines.append(
            f"| `{wc.scenario_id}` | `{wc.candidate_solver}` vs `{wc.baseline_solver}` | "
            f"{flag} | {', '.join(wc.reasons)} | {delta_text} |"
        )
    if len(prioritized) > max_examples:
        lines.append(f"\n_({len(prioritized) - max_examples} more flagged pairs omitted; see JSON export.)_")
    lines.append("")
    return lines


def format_markdown_report(result: BenchmarkResult) -> str:
    """Format an honest Markdown benchmark report covering all T06 clarifications."""
    lines = [
        "# Golden Hour — T06 Benchmark Report (SIMULATED)",
        "",
        "> **SIMULATED DATA** — All hospitals, ambulances, capacities, and scenarios are synthetic.",
        "> Objective weights (RED=10, YELLOW=3, GREEN=1), queue penalty (20 min), UNKNOWN penalty (25 min),",
        "> and ALS extra-wait threshold (8 min) are configurable heuristics, **not medically validated**.",
        "",
        "With a proven optimal solve, CP-SAT cannot lose on its own weighted objective against the",
        "planning snapshot. Unweighted average time, worst single-victim time, solver runtime, and",
        "realized outcomes under stale or `UNKNOWN` hospital data **can** be worse and are reported",
        "explicitly below without cherry-picking.",
        "",
        f"- **Seed:** `{result.seed}` | **Scenarios:** `{result.scenario_count}` | "
        f"**Stale / UNKNOWN:** `{result.stale_or_unknown_count}` "
        f"(stale mismatches: `{result.stale_mismatch_count}`, planning `UNKNOWN`: `{result.unknown_scenario_count}`, "
        f"healthy `UNKNOWN` traps: `{result.healthy_unknown_count}`)",
        f"- **Config:** `queue_penalty_min={result.config.queue_penalty_min:g}`, "
        f"`loading_time_min={result.config.loading_time_min:g}`, "
        f"`unknown_hospital_penalty_min={result.config.unknown_hospital_penalty_min:g}`, "
        f"`als_max_extra_wait_min={result.config.als_max_extra_wait_min:g}`, "
        f"`stabilize_transfer_penalty_min={result.config.stabilize_transfer_penalty_min:g}`, "
        f"`weights=({result.config.weight_red}/{result.config.weight_yellow}/{result.config.weight_green})`",
        "- **Columns:** `True Miss` = non-two-tier capability mismatch; `2-Tier Stab` = intentional ADR-011 "
        "`UNSTABLE` stabilization ER stop (trauma-capable); `OPT/FEAS/FB` = proven `OPTIMAL` / hit time limit "
        "(`FEASIBLE`) / `greedy fallback`.",
        "- **Queue-order nuance:** CP-SAT allocates resus bays and head-injury CT slots in triage-priority "
        "order (`RED` > `YELLOW` > `GREEN`), while `evaluate_assignments` simulates queues in arrival order; "
        "scenarios where CP-SAT beats `greedy` internally can therefore still differ slightly under arrival-order evaluation.",
    ]
    for note in result.notes:
        lines.append(f"- **Note:** {note}")
    lines.extend(["", "## All Scenarios", ""])
    lines.extend(_format_aggregate_table(result.all_aggregates, result.solvers))
    lines.extend(["", "## Stale / `UNKNOWN` Hospital Subset (Planned vs Realized)", ""])
    if result.stale_or_unknown_count == 0:
        lines.append("- No stale or `UNKNOWN` scenarios in this sample.")
    else:
        lines.extend(_format_aggregate_table(result.stale_aggregates, result.solvers))
    lines.append("")

    if result.optimal_solver_name is not None:
        lines.extend(
            _format_worse_cases_section(
                f"Explicit Worse Cases (`{result.optimal_solver_name}` vs baselines)",
                result.optimal_worse_cases,
            )
        )
    else:
        lines.extend(
            [
                "## Explicit Worse Cases (`optimal` vs baselines)",
                "",
                "- `optimal_solver` was not supplied for this run. Re-run with `--with-t04` once T04 is merged.",
                "",
            ]
        )

    lines.extend(
        _format_worse_cases_section(
            "Baseline Comparison Worse Cases (`greedy` vs `naive_nearest`)",
            result.greedy_vs_naive_worse_cases,
        )
    )
    return "\n".join(lines).rstrip() + "\n"


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Golden Hour T06 seeded benchmark harness (naive vs greedy vs pluggable optimal)."
    )
    parser.add_argument("--scenarios", type=int, default=100, help="Number of seeded scenarios (default: 100).")
    parser.add_argument("--seed", type=int, default=42, help="Master RNG seed (default: 42).")
    parser.add_argument(
        "--with-t04",
        action="store_true",
        help="Lazily import backend.app.core.optimizer.optimize if available.",
    )
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to write JSON results.")
    parser.add_argument("--md-out", type=Path, default=None, help="Optional path to write Markdown report.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    optimal_solver: SolverFn | None = None
    optimal_name = "optimal"
    if args.with_t04:
        optimal_solver = load_t04_optimizer()
        if optimal_solver is not None:
            optimal_name = "cp_sat_optimal"

    result = run_benchmark(
        count=args.scenarios,
        seed=args.seed,
        optimal_solver=optimal_solver,
        optimal_solver_name=optimal_name,
    )
    markdown = format_markdown_report(result)

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result.to_dict(), indent=2) + "\n", encoding="utf-8")

    if args.md_out is not None:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(markdown, encoding="utf-8")

    if args.md_out is None:
        print(markdown, end="")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
