"""OR-Tools CP-SAT hospital and ambulance optimizer (T04).

Owner: Kartikey.

Hard rules & contract clarifications implemented here:
- Never re-triages `Victim.priority` (only `backend/app/core/triage.py` computes triage).
- Skips transport assignment for `BLACK` victims.
- Locks `ARRIVED` assignments completely (never rerouted; still occupy bay & head-injury
  slots and count toward ambulance `trip_number`).
- Locks ambulance (`ambulance_id`, `eta_scene_min`, `trip_number`, `status`) for in-flight
  existing assignments (`EN_ROUTE_SCENE`, `AT_SCENE`, `EN_ROUTE_HOSPITAL`) when that
  ambulance still exists.
- Scopes `CT_DOWN` (`ct_available=False`) strictly to victims requiring `"ct"` and
  `NO_NEURO` (missing `"neuro"`) strictly to victims requiring `"neuro"`.
- `UNSTABLE` victims override advisory `DIVERT` (zero penalty, never blocked) and fall
  back to trauma-capable (or any) hospital if no fully capable hospital exists.
- `UNKNOWN` hospitals remain eligible (NOT `FULL`), receive
  `config.unknown_hospital_penalty_min` in the solver objective ONLY (excluded from
  `Assignment.total_min`), and set `Assignment.call_hospital = True`.
- Full travel time = ambulance to scene + loading + drive to hospital + queue, with
  `Ambulance.available_at` initial wait and exact multi-trip round-trip chaining.
- Queue penalty (ADR-003): `config.queue_penalty_min` per patient above
  `free_resus_bays`, plus `config.queue_penalty_min` per extra `"head_injury"` victim at
  the same hospital even if resus bays are free. Slot-based modeling puts higher-weight
  victims (`RED` > `YELLOW` > `GREEN`) into zero-queue slots first.
- `ALS`/`BLS` 8-min rule: `RED` or `unstable` prefers `ALS` when an `ALS` ambulance can
  reach within `config.als_max_extra_wait_min` extra minutes; falls back to `BLS`
  otherwise so a `RED` victim is never left waiting only for `ALS`.
- `PM-RAHAT` `designated` flag is a pure tie-breaker, strictly smaller than `0.01 min`.
- `> config.reroute_min_saving_min` (`5.0` min) hysteresis keeps an existing hospital
  unless rerouting saves strictly more than the threshold, a required capability/status
  is lost, or the victim is in `force_reevaluate_victims`.
- Deterministic CP-SAT (`num_search_workers = 1`, fixed seed) with deterministic greedy
  fallback if the solver ever returns `INFEASIBLE` or `UNKNOWN`.
"""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Final

from ortools.sat.python import cp_model

from backend.app.core.routing import JamOverrideMap, RoutingProvider, build_router
from contracts.schemas import (
    Ambulance,
    AmbulanceType,
    Assignment,
    AssignmentStatus,
    Hospital,
    HospitalStatus,
    Incident,
    Priority,
    Victim,
)

if TYPE_CHECKING:
    from backend.app.core.state import RuntimeConfig

# 1 minute = 1000 integer ticks (0.001 min precision; avoids rounding ties on 0.01 min).
_TIME_SCALE: Final[int] = 1000
_SOLVER_SEED: Final[int] = 42
_DEFAULT_WEIGHT_RED: Final[int] = 10
_DEFAULT_WEIGHT_YELLOW: Final[int] = 3
_DEFAULT_WEIGHT_GREEN: Final[int] = 1
_DESIGNATED_TIE_BONUS: Final[int] = 10
_ALS_TIE_BONUS: Final[int] = 1
_EPS: Final[float] = 1e-9

_PRIORITY_RANK: Final[dict[Priority, int]] = {
    Priority.RED: 0,
    Priority.YELLOW: 1,
    Priority.GREEN: 2,
    Priority.BLACK: 3,
}

__all__ = [
    "optimize",
    "optimize_incident",
]


@dataclass(frozen=True)
class _Weights:
    red: int
    yellow: int
    green: int

    def for_priority(self, priority: Priority) -> int:
        if priority == Priority.RED:
            return self.red
        if priority == Priority.YELLOW:
            return self.yellow
        if priority == Priority.GREEN:
            return self.green
        return 0


@dataclass(frozen=True)
class _InFlightLock:
    victim: Victim
    existing: Assignment
    ambulance_id: str
    eta_scene_min: float
    trip_number: int
    status: AssignmentStatus


@dataclass
class _ProblemData:
    incident: Incident
    hospitals: list[Hospital]
    hospital_by_id: dict[str, Hospital]
    ambulances: list[Ambulance]
    ambulance_by_id: dict[str, Ambulance]
    als_ambulances: list[Ambulance]
    bls_ambulances: list[Ambulance]
    config: RuntimeConfig
    weights: _Weights
    loading_min: float
    queue_penalty_min: float
    unknown_penalty_min: float
    reroute_threshold_min: float
    als_max_extra_min: float
    arrived_by_victim: dict[str, Assignment]
    arrived_total: dict[str, int]
    arrived_head: dict[str, int]
    amb_base_trip: dict[str, int]
    initial_wait_min: dict[str, float]
    amb_to_scene_min: dict[str, float]
    scene_to_hosp_min: dict[str, float]
    hosp_to_scene_min: dict[str, float]
    drop_and_return_min: dict[str, float]
    pending_victims: list[Victim]
    free_victims: list[Victim]
    locked_by_victim: dict[str, _InFlightLock]
    last_locked_by_amb: dict[str, _InFlightLock]
    existing_by_victim: dict[str, Assignment]
    pool_by_victim: dict[str, list[Hospital]]
    fallback_used_victims: set[str]
    stabilization_tier_victims: set[str]
    transfer_penalty_by_vh: dict[tuple[str, str], float]
    mid_transit_locked_victims: set[str]
    route_lock_min: float
    eligible_keep_hospital: dict[str, str]
    force_reevaluate_victims: set[str]


def _env_positive_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = int(raw.strip())
    if value <= 0:
        raise ValueError(f"{name} must be > 0, got {value}")
    return value


def _resolve_weights(
    weight_red: int | None,
    weight_yellow: int | None,
    weight_green: int | None,
) -> _Weights:
    red = _env_positive_int("WEIGHT_RED", _DEFAULT_WEIGHT_RED) if weight_red is None else weight_red
    yellow = (
        _env_positive_int("WEIGHT_YELLOW", _DEFAULT_WEIGHT_YELLOW)
        if weight_yellow is None
        else weight_yellow
    )
    green = (
        _env_positive_int("WEIGHT_GREEN", _DEFAULT_WEIGHT_GREEN)
        if weight_green is None
        else weight_green
    )
    for label, val in (("weight_red", red), ("weight_yellow", yellow), ("weight_green", green)):
        if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
            raise ValueError(f"{label} must be a positive integer, got {val!r}")
    return _Weights(red=red, yellow=yellow, green=green)


def _validate_non_negative(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite non-negative number, got {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{label} must be finite and >= 0, got {value!r}")
    return numeric


def _to_ticks(minutes: float) -> int:
    return round(minutes * _TIME_SCALE)


def _normalize_token(raw: str) -> str:
    return raw.strip().lower().replace(" ", "_").replace("-", "_")


def _is_head_injury(victim: Victim) -> bool:
    return "head_injury" in {_normalize_token(tag) for tag in victim.injury_tags}


def _prefer_als(victim: Victim) -> bool:
    return victim.priority == Priority.RED or victim.unstable


def _hospital_meets_capabilities(hospital: Hospital, required_caps: Sequence[str]) -> bool:
    cap_set = {c.strip().lower() for c in hospital.capabilities}
    for raw_cap in required_caps:
        cap = raw_cap.strip().lower()
        if cap == "ct" and not hospital.ct_available:
            return False
        if cap not in cap_set:
            return False
    return True


def _eligible_hospitals(
    victim: Victim,
    hospitals: Sequence[Hospital],
) -> tuple[list[Hospital], bool, bool]:
    """Return `(eligible_pool, used_unstable_fallback, allow_two_tier_stabilize)` for a victim.

    ADR-011 Two-Tier Routing:
    - `UNSTABLE` victims may route to any `trauma`-capable stabilization ER (even if
      `ct`/`neuro` are absent or down) rather than bypassing a close ER for a distant
      definitive-care center. Full-capability hospitals remain preferred when close
      (via `stabilize_transfer_penalty_min`).
    - `DIVERT` is strictly advisory for `UNSTABLE` victims and never blocks stabilization.
    """
    capable = [h for h in hospitals if _hospital_meets_capabilities(h, victim.required_capabilities)]
    if victim.unstable:
        trauma_hospitals = [
            h for h in hospitals if "trauma" in {c.strip().lower() for c in h.capabilities}
        ]
        if capable:
            # Merge trauma-only stabilization ERs into the pool so a far definitive-care
            # center cannot force an unstable victim past a much closer trauma ER.
            capable_ids = {h.id for h in capable}
            pool = list(capable)
            for th in trauma_hospitals:
                if th.id not in capable_ids:
                    pool.append(th)
            return pool, False, len(pool) > len(capable)
        return (trauma_hospitals if trauma_hospitals else list(hospitals)), True, False

    if not capable:
        return [], False, False

    non_divert = [h for h in capable if h.status != HospitalStatus.DIVERT]
    return (non_divert if non_divert else capable), False, False


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _initial_wait_min(amb: Ambulance, incident: Incident) -> float:
    delta_min = (_as_utc(amb.available_at) - _as_utc(incident.reported_at)).total_seconds() / 60.0
    return round(max(0.0, delta_min), 2)


def _route_minutes(
    router: RoutingProvider,
    origin: tuple[float, float],
    destination: tuple[float, float],
    *,
    origin_id: str,
    dest_id: str,
    road_jam_extra_min: JamOverrideMap | None,
) -> float:
    raw = router.travel_time_min(
        origin,
        destination,
        origin_id=origin_id,
        dest_id=dest_id,
        route_key=f"{origin_id}->{dest_id}",
        road_jam_extra_min=road_jam_extra_min,
    )
    minutes = _validate_non_negative(raw, f"travel_time_min({origin_id}->{dest_id})")
    return round(minutes, 2)


def _status_penalty_min(victim: Victim, hospital: Hospital, data: _ProblemData) -> float:
    penalty = 0.0
    if hospital.status == HospitalStatus.UNKNOWN:
        penalty += data.unknown_penalty_min
    if hospital.status == HospitalStatus.DIVERT and not victim.unstable:
        penalty += data.queue_penalty_min
    return penalty


def _compute_queue_min(
    hospital: Hospital,
    victim: Victim,
    assigned_total: int,
    assigned_head: int,
    queue_penalty_min: float,
) -> float:
    """Queue penalty heuristic (ADR-003): bays overflow + head-injury CT/neuro queue."""
    projected_total = assigned_total + 1
    bay_overflow = max(0, projected_total - hospital.free_resus_bays)
    queue_min = bay_overflow * queue_penalty_min
    if _is_head_injury(victim) and assigned_head >= 1:
        queue_min += assigned_head * queue_penalty_min
    return round(queue_min, 2)


def _max_free_trips(n_free: int, n_ambulances: int) -> int:
    if n_free <= 0 or n_ambulances <= 0:
        return 0
    if n_ambulances == 1 or n_free * n_ambulances <= 400:
        return n_free
    return min(n_free, max(4, math.ceil(n_free / n_ambulances) + 4))


def _dedup_existing(existing_assignments: Sequence[Assignment]) -> dict[str, Assignment]:
    result: dict[str, Assignment] = {}
    for assignment in existing_assignments:
        prev = result.get(assignment.victim_id)
        if prev is None:
            result[assignment.victim_id] = assignment
        elif prev.status != AssignmentStatus.ARRIVED and assignment.status == AssignmentStatus.ARRIVED:
            result[assignment.victim_id] = assignment
    return result


def _prepare_problem(
    incident: Incident,
    hospitals: Sequence[Hospital],
    ambulances: Sequence[Ambulance],
    existing_assignments: Sequence[Assignment],
    config: RuntimeConfig,
    force_reevaluate_victims: set[str],
    router: RoutingProvider,
    road_jam_extra_min: JamOverrideMap | None,
    weights: _Weights,
) -> _ProblemData:
    sorted_hospitals = sorted(hospitals, key=lambda h: h.id)
    sorted_ambulances = sorted(ambulances, key=lambda a: a.id)
    hospital_by_id = {h.id: h for h in sorted_hospitals}
    ambulance_by_id = {a.id: a for a in sorted_ambulances}

    loading_min = round(_validate_non_negative(config.loading_time_min, "loading_time_min"), 2)
    queue_penalty_min = round(
        _validate_non_negative(config.queue_penalty_min, "queue_penalty_min"), 2
    )
    unknown_penalty_min = round(
        _validate_non_negative(config.unknown_hospital_penalty_min, "unknown_hospital_penalty_min"),
        2,
    )
    reroute_threshold_min = _validate_non_negative(
        config.reroute_min_saving_min, "reroute_min_saving_min"
    )
    als_max_extra_min = _validate_non_negative(
        config.als_max_extra_wait_min, "als_max_extra_wait_min"
    )
    route_lock_min = _validate_non_negative(
        getattr(config, "route_lock_min", 5.0), "route_lock_min"
    )
    stabilize_transfer_penalty_min = _validate_non_negative(
        getattr(config, "stabilize_transfer_penalty_min", 4.0),
        "stabilize_transfer_penalty_min",
    )

    existing_by_victim = _dedup_existing(existing_assignments)
    victim_by_id: dict[str, Victim] = {}
    unique_victims: list[Victim] = []
    for victim in incident.victims:
        if victim.id not in victim_by_id:
            victim_by_id[victim.id] = victim
            unique_victims.append(victim)

    arrived_by_victim: dict[str, Assignment] = {}
    arrived_total: dict[str, int] = {h.id: 0 for h in sorted_hospitals}
    arrived_head: dict[str, int] = {h.id: 0 for h in sorted_hospitals}
    amb_base_trip: dict[str, int] = {a.id: 0 for a in sorted_ambulances}

    # 1. Lock ARRIVED assignments first (never rerouted; still occupy capacity & trip count).
    for vid, existing in sorted(existing_by_victim.items()):
        if existing.status == AssignmentStatus.ARRIVED:
            arrived_by_victim[vid] = existing.model_copy(deep=True)
            if existing.hospital_id in arrived_total:
                arrived_total[existing.hospital_id] += 1
                victim = victim_by_id.get(vid)
                if victim is not None and _is_head_injury(victim):
                    arrived_head[existing.hospital_id] += 1
            if existing.ambulance_id in amb_base_trip:
                amb_base_trip[existing.ambulance_id] = max(
                    amb_base_trip[existing.ambulance_id], existing.trip_number
                )

    # 2. Identify eligible pending victims (skip BLACK; skip stable victims with no capable hospital).
    pending_victims: list[Victim] = []
    pool_by_victim: dict[str, list[Hospital]] = {}
    fallback_used_victims: set[str] = set()
    stabilization_tier_victims: set[str] = set()
    transfer_penalty_by_vh: dict[tuple[str, str], float] = {}
    mid_transit_locked_victims: set[str] = set()
    for victim in sorted(
        unique_victims,
        key=lambda v: (_PRIORITY_RANK[v.priority], 0 if v.unstable else 1, v.id),
    ):
        if victim.id in arrived_by_victim or victim.priority == Priority.BLACK:
            continue
        existing = existing_by_victim.get(victim.id)
        # ADR-011: <5 min mid-transit route lock (never auto-reroute near the hospital gate).
        if (
            existing is not None
            and existing.status == AssignmentStatus.EN_ROUTE_HOSPITAL
            and existing.eta_hospital_remaining_min is not None
            and existing.eta_hospital_remaining_min < route_lock_min
            and existing.hospital_id in hospital_by_id
        ):
            locked_h = hospital_by_id[existing.hospital_id]
            pending_victims.append(victim)
            pool_by_victim[victim.id] = [locked_h]
            mid_transit_locked_victims.add(victim.id)
            continue

        pool, used_fallback, allow_two_tier = _eligible_hospitals(victim, sorted_hospitals)
        if not pool:
            continue
        pending_victims.append(victim)
        pool_by_victim[victim.id] = pool
        if used_fallback:
            fallback_used_victims.add(victim.id)
        elif allow_two_tier:
            stabilization_tier_victims.add(victim.id)
            for hosp in pool:
                if not _hospital_meets_capabilities(hosp, victim.required_capabilities):
                    transfer_penalty_by_vh[(victim.id, hosp.id)] = stabilize_transfer_penalty_min

    # 3. Lock ambulance/ETA/trip/status for in-flight existing assignments if ambulance still exists.
    locked_by_victim: dict[str, _InFlightLock] = {}
    free_victims: list[Victim] = []
    last_locked_by_amb: dict[str, _InFlightLock] = {}
    for victim in pending_victims:
        existing = existing_by_victim.get(victim.id)
        if (
            existing is not None
            and existing.status != AssignmentStatus.ASSIGNED
            and existing.status != AssignmentStatus.ARRIVED
            and existing.ambulance_id in ambulance_by_id
        ):
            lock = _InFlightLock(
                victim=victim,
                existing=existing,
                ambulance_id=existing.ambulance_id,
                eta_scene_min=round(_validate_non_negative(existing.eta_scene_min, "eta_scene_min"), 2),
                trip_number=existing.trip_number,
                status=existing.status,
            )
            locked_by_victim[victim.id] = lock
            amb_base_trip[lock.ambulance_id] = max(amb_base_trip[lock.ambulance_id], lock.trip_number)
            prev_last = last_locked_by_amb.get(lock.ambulance_id)
            if prev_last is None or (lock.trip_number, lock.eta_scene_min, victim.id) > (
                prev_last.trip_number,
                prev_last.eta_scene_min,
                prev_last.victim.id,
            ):
                last_locked_by_amb[lock.ambulance_id] = lock
        else:
            free_victims.append(victim)

    # 4. Precompute routing durations once via RoutingProvider.
    scene_coord = (incident.lat, incident.lng)
    initial_wait_min = {a.id: _initial_wait_min(a, incident) for a in sorted_ambulances}
    amb_to_scene_min = {
        a.id: _route_minutes(
            router,
            (a.lat, a.lng),
            scene_coord,
            origin_id=a.id,
            dest_id=incident.id,
            road_jam_extra_min=road_jam_extra_min,
        )
        for a in sorted_ambulances
    }
    scene_to_hosp_min: dict[str, float] = {}
    hosp_to_scene_min: dict[str, float] = {}
    drop_and_return_min: dict[str, float] = {}
    for hospital in sorted_hospitals:
        hosp_coord = (hospital.lat, hospital.lng)
        fwd = _route_minutes(
            router,
            scene_coord,
            hosp_coord,
            origin_id=incident.id,
            dest_id=hospital.id,
            road_jam_extra_min=road_jam_extra_min,
        )
        ret = _route_minutes(
            router,
            hosp_coord,
            scene_coord,
            origin_id=hospital.id,
            dest_id=incident.id,
            road_jam_extra_min=road_jam_extra_min,
        )
        scene_to_hosp_min[hospital.id] = fwd
        hosp_to_scene_min[hospital.id] = ret
        drop_and_return_min[hospital.id] = round(loading_min + fwd + ret, 2)

    # 5. Identify victims eligible for >5 min reroute hysteresis.
    eligible_keep_hospital: dict[str, str] = {}
    for victim in pending_victims:
        if victim.id in force_reevaluate_victims:
            continue
        existing = existing_by_victim.get(victim.id)
        if existing is None or existing.status == AssignmentStatus.ARRIVED:
            continue
        prev_h = hospital_by_id.get(existing.hospital_id)
        if prev_h is None:
            continue
        if (
            victim.id not in mid_transit_locked_victims
            and any(h.id == prev_h.id for h in pool_by_victim[victim.id])
            and _hospital_meets_capabilities(prev_h, victim.required_capabilities)
        ):
            eligible_keep_hospital[victim.id] = prev_h.id

    return _ProblemData(
        incident=incident,
        hospitals=sorted_hospitals,
        hospital_by_id=hospital_by_id,
        ambulances=sorted_ambulances,
        ambulance_by_id=ambulance_by_id,
        als_ambulances=[a for a in sorted_ambulances if a.type == AmbulanceType.ALS],
        bls_ambulances=[a for a in sorted_ambulances if a.type == AmbulanceType.BLS],
        config=config,
        weights=weights,
        loading_min=loading_min,
        queue_penalty_min=queue_penalty_min,
        unknown_penalty_min=unknown_penalty_min,
        reroute_threshold_min=reroute_threshold_min,
        als_max_extra_min=als_max_extra_min,
        arrived_by_victim=arrived_by_victim,
        arrived_total=arrived_total,
        arrived_head=arrived_head,
        amb_base_trip=amb_base_trip,
        initial_wait_min=initial_wait_min,
        amb_to_scene_min=amb_to_scene_min,
        scene_to_hosp_min=scene_to_hosp_min,
        hosp_to_scene_min=hosp_to_scene_min,
        drop_and_return_min=drop_and_return_min,
        pending_victims=pending_victims,
        free_victims=free_victims,
        locked_by_victim=locked_by_victim,
        last_locked_by_amb=last_locked_by_amb,
        existing_by_victim=existing_by_victim,
        pool_by_victim=pool_by_victim,
        fallback_used_victims=fallback_used_victims,
        stabilization_tier_victims=stabilization_tier_victims,
        transfer_penalty_by_vh=transfer_penalty_by_vh,
        mid_transit_locked_victims=mid_transit_locked_victims,
        route_lock_min=route_lock_min,
        eligible_keep_hospital=eligible_keep_hospital,
        force_reevaluate_victims=set(force_reevaluate_victims),
    )


def _format_reasons(
    *,
    solver_label: str,
    victim: Victim,
    hospital: Hospital,
    ambulance: Ambulance,
    trip_number: int,
    data: _ProblemData,
    all_assignments: Sequence[tuple[Victim, Hospital, float, float, float]],
    als_fallback_used: bool,
) -> str:
    reasons = [
        solver_label,
        f"caps={victim.required_capabilities or ['any']}",
    ]
    if victim.id in data.fallback_used_victims:
        reasons.append("UNSTABLE fallback hospital")
    elif (
        victim.id in data.stabilization_tier_victims
        and not _hospital_meets_capabilities(hospital, victim.required_capabilities)
    ):
        reasons.append("two-tier: nearest stabilization ER (secondary transfer for definitive care)")
    if victim.id in data.mid_transit_locked_victims:
        if not _hospital_meets_capabilities(hospital, victim.required_capabilities):
            reasons.append(
                f"ROUTE LOCKED (<{data.route_lock_min:g}m to gate) — stabilize & secondary transfer"
            )
        else:
            reasons.append(f"ROUTE LOCKED (<{data.route_lock_min:g}m to gate)")
    if hospital.designated:
        reasons.append("PM-RAHAT tie-breaker")
    if victim.unstable and hospital.status == HospitalStatus.DIVERT:
        reasons.append("UNSTABLE overrides DIVERT (advisory)")
    if hospital.status == HospitalStatus.UNKNOWN:
        reasons.append("UNKNOWN hospital — call hospital")
    if trip_number > 1:
        reasons.append(f"trip #{trip_number}")
    if _prefer_als(victim):
        if ambulance.type == AmbulanceType.ALS:
            reasons.append("ALS preferred")
        elif als_fallback_used:
            reasons.append(
                f"BLS fallback (no ALS within {data.als_max_extra_min:g} min)"
            )

    existing = data.existing_by_victim.get(victim.id)
    if existing is not None and existing.status != AssignmentStatus.ARRIVED:
        prev_hid = existing.hospital_id
        if victim.id in data.force_reevaluate_victims and prev_hid != hospital.id:
            reasons.append("rerouted (forced re-evaluation)")
        elif victim.id not in data.eligible_keep_hospital and prev_hid != hospital.id:
            reasons.append("rerouted (capability/status lost)")
        elif victim.id in data.eligible_keep_hospital:
            other_total: dict[str, int] = dict(data.arrived_total)
            other_head: dict[str, int] = dict(data.arrived_head)
            my_eta = 0.0
            my_drive = 0.0
            my_queue = 0.0
            for ov, oh, o_eta, o_drive, o_queue in all_assignments:
                if ov.id == victim.id:
                    my_eta, my_drive, my_queue = o_eta, o_drive, o_queue
                else:
                    other_total[oh.id] = other_total.get(oh.id, 0) + 1
                    if _is_head_injury(ov):
                        other_head[oh.id] = other_head.get(oh.id, 0) + 1

            def marginal_eff(h: Hospital) -> float:
                q_min = _compute_queue_min(
                    h,
                    victim,
                    other_total.get(h.id, 0),
                    other_head.get(h.id, 0),
                    data.queue_penalty_min,
                )
                return (
                    my_eta
                    + data.loading_min
                    + data.scene_to_hosp_min[h.id]
                    + q_min
                    + _status_penalty_min(victim, h, data)
                )

            chosen_eff = (
                my_eta
                + data.loading_min
                + my_drive
                + my_queue
                + _status_penalty_min(victim, hospital, data)
            )
            prev_h = data.hospital_by_id[prev_hid]
            prev_eff = marginal_eff(prev_h)
            if prev_hid == hospital.id:
                best_alt = min(
                    (marginal_eff(h) for h in data.pool_by_victim[victim.id] if h.id != prev_hid),
                    default=None,
                )
                if best_alt is not None and prev_eff - best_alt > _EPS:
                    saving = prev_eff - best_alt
                    reasons.append(
                        f"kept (saving {saving:.2f} min <= {data.reroute_threshold_min:g} min)"
                    )
                else:
                    reasons.append(
                        f"kept (saving <= {data.reroute_threshold_min:g} min)"
                    )
            else:
                saved = prev_eff - chosen_eff
                reasons.append(f"rerouted (saved {saved:.2f} min)")

    return "; ".join(reasons)


def _assemble_assignments(
    data: _ProblemData,
    chosen: dict[str, tuple[Ambulance, Hospital, float, float, float, int, AssignmentStatus]],
    solver_label: str,
) -> list[Assignment]:
    summary_rows = [
        (victim, chosen[victim.id][1], chosen[victim.id][2], chosen[victim.id][3], chosen[victim.id][4])
        for victim in data.pending_victims
        if victim.id in chosen
    ]
    results_by_victim: dict[str, Assignment] = {
        vid: assignment.model_copy(deep=True)
        for vid, assignment in data.arrived_by_victim.items()
    }
    for victim in data.pending_victims:
        if victim.id not in chosen:
            continue
        amb, hosp, eta_scene, drive_min, queue_min, trip_number, status = chosen[victim.id]
        total_min = round(eta_scene + data.loading_min + drive_min + queue_min, 2)
        call_hospital = hosp.status == HospitalStatus.UNKNOWN
        als_fallback_used = _prefer_als(victim) and amb.type != AmbulanceType.ALS
        reason = _format_reasons(
            solver_label=solver_label,
            victim=victim,
            hospital=hosp,
            ambulance=amb,
            trip_number=trip_number,
            data=data,
            all_assignments=summary_rows,
            als_fallback_used=als_fallback_used,
        )
        existing = data.existing_by_victim.get(victim.id)
        remaining_eta = (
            existing.eta_hospital_remaining_min
            if existing is not None
            and existing.status == AssignmentStatus.EN_ROUTE_HOSPITAL
            and existing.hospital_id == hosp.id
            else None
        )
        results_by_victim[victim.id] = Assignment(
            victim_id=victim.id,
            ambulance_id=amb.id,
            hospital_id=hosp.id,
            eta_scene_min=round(eta_scene, 2),
            drive_min=round(drive_min, 2),
            queue_min=round(queue_min, 2),
            total_min=total_min,
            reason=reason,
            trip_number=trip_number,
            status=status,
            call_hospital=call_hospital,
            loading_min=data.loading_min,
            eta_hospital_remaining_min=remaining_eta,
            route_locked=victim.id in data.mid_transit_locked_victims,
        )

    ordered: list[Assignment] = []
    seen: set[str] = set()
    for victim in data.incident.victims:
        if victim.id in results_by_victim and victim.id not in seen:
            ordered.append(results_by_victim[victim.id])
            seen.add(victim.id)
    for vid in sorted(results_by_victim):
        if vid not in seen:
            ordered.append(results_by_victim[vid])
    return ordered


_ChosenMap = dict[str, tuple[Ambulance, Hospital, float, float, float, int, AssignmentStatus]]


def _solution_objective_ticks(
    data: _ProblemData,
    chosen: _ChosenMap,
    *,
    max_trips: int,
) -> tuple[int, bool, bool]:
    """Compute exact CP-SAT objective ticks for a candidate solution.

    Returns ``(objective_ticks, within_max_trips, satisfies_pass1_als_rule)``.
    Bay and head-injury slots are allocated per hospital in priority-weight order
    to match the CP-SAT slot model (``RED`` > ``YELLOW`` > ``GREEN``).
    """
    queue_pen_t = _to_ticks(data.queue_penalty_min)
    loading_t = _to_ticks(data.loading_min)
    als_extra_t = _to_ticks(data.als_max_extra_min)
    switch_pen_t = _to_ticks(data.reroute_threshold_min) + 5
    primary_mult = max(1000, 20 * max(1, len(data.pending_victims)) + 100)
    drive_t = {hid: _to_ticks(mins) for hid, mins in data.scene_to_hosp_min.items()}
    drop_ret_t = {hid: _to_ticks(mins) for hid, mins in data.drop_and_return_min.items()}
    init_wait_t = {aid: _to_ticks(mins) for aid, mins in data.initial_wait_min.items()}
    amb_scene_t = {aid: _to_ticks(mins) for aid, mins in data.amb_to_scene_min.items()}

    # Compute exact integer-tick ETAs for free trips from the chosen assignments.
    free_by_amb: dict[str, list[tuple[int, Victim, Hospital]]] = {a.id: [] for a in data.ambulances}
    within_max_trips = True
    for victim in data.free_victims:
        entry = chosen.get(victim.id)
        if entry is None:
            return (0, False, False)
        amb, hosp, _, _, _, trip_number, _ = entry
        k = trip_number - data.amb_base_trip[amb.id]
        if k < 1 or k > max_trips:
            within_max_trips = False
        free_by_amb[amb.id].append((k, victim, hosp))

    exact_eta_t: dict[str, int] = {}
    free_trip1_als_eta: dict[str, int] = {}
    free_trip1_als_used_by_prefer: set[str] = set()
    for victim in data.pending_victims:
        lock = data.locked_by_victim.get(victim.id)
        if lock is not None:
            exact_eta_t[victim.id] = _to_ticks(lock.eta_scene_min)

    for amb in data.ambulances:
        last_lock = data.last_locked_by_amb.get(amb.id)
        if last_lock is None:
            cur_eta_t = init_wait_t[amb.id] + amb_scene_t[amb.id]
            if amb.type == AmbulanceType.ALS:
                free_trip1_als_eta[amb.id] = cur_eta_t
        else:
            lock_hosp = chosen[last_lock.victim.id][1]
            cur_eta_t = max(
                init_wait_t[amb.id],
                _to_ticks(last_lock.eta_scene_min) + drop_ret_t[lock_hosp.id],
            )
        rows = sorted(free_by_amb[amb.id], key=lambda item: item[0])
        for expected_k, (k, victim, hosp) in enumerate(rows, start=1):
            if k != expected_k:
                within_max_trips = False
            exact_eta_t[victim.id] = cur_eta_t
            if k == 1 and amb.id in free_trip1_als_eta and _prefer_als(victim):
                free_trip1_als_used_by_prefer.add(amb.id)
            cur_eta_t += drop_ret_t[hosp.id]

    # Check Pass-1 ALS rule (constant free trip-1 ALS units).
    satisfies_als = True
    if data.als_ambulances and data.bls_ambulances and free_trip1_als_eta:
        for victim in data.free_victims:
            if not _prefer_als(victim):
                continue
            amb = chosen[victim.id][0]
            if amb.type != AmbulanceType.BLS:
                continue
            v_eta_t = exact_eta_t[victim.id]
            for als_id, als_eta_t in free_trip1_als_eta.items():
                if als_id not in free_trip1_als_used_by_prefer and v_eta_t + als_extra_t >= als_eta_t:
                    satisfies_als = False
                    break
            if not satisfies_als:
                break

    # Allocate bay and head-injury slots per hospital in priority-weight order.
    by_hosp: dict[str, list[Victim]] = {h.id: [] for h in data.hospitals}
    for victim in data.pending_victims:
        by_hosp[chosen[victim.id][1].id].append(victim)

    queue_t_by_victim: dict[str, int] = {v.id: 0 for v in data.pending_victims}
    for hosp in data.hospitals:
        vh = sorted(
            by_hosp[hosp.id],
            key=lambda v: (-data.weights.for_priority(v.priority), 0 if v.unstable else 1, v.id),
        )
        if not vh:
            continue
        arrived_tot = data.arrived_total[hosp.id]
        free_cap = max(0, hosp.free_resus_bays - arrived_tot)
        base_overflow = max(0, arrived_tot - hosp.free_resus_bays)
        for idx, victim in enumerate(vh):
            if idx >= free_cap:
                slot = idx - free_cap + 1
                queue_t_by_victim[victim.id] += (base_overflow + slot) * queue_pen_t
        vh_head = [v for v in vh if _is_head_injury(v)]
        arrived_h = data.arrived_head[hosp.id]
        for j, victim in enumerate(vh_head):
            queue_t_by_victim[victim.id] += (arrived_h + j) * queue_pen_t

    total_obj = 0
    for victim in data.pending_victims:
        amb, hosp = chosen[victim.id][0], chosen[victim.id][1]
        w = data.weights.for_priority(victim.priority)
        keep_hid = data.eligible_keep_hospital.get(victim.id)
        status_pen_t = _to_ticks(
            _status_penalty_min(victim, hosp, data)
            + data.transfer_penalty_by_vh.get((victim.id, hosp.id), 0.0)
        )
        switch_t = switch_pen_t if (keep_hid is not None and hosp.id != keep_hid) else 0
        eff_t = (
            exact_eta_t[victim.id]
            + loading_t
            + drive_t[hosp.id]
            + queue_t_by_victim[victim.id]
            + status_pen_t
            + switch_t
        )
        total_obj += primary_mult * w * eff_t
        if hosp.designated:
            total_obj -= _DESIGNATED_TIE_BONUS
        if _prefer_als(victim) and victim.id not in data.locked_by_victim and amb.type == AmbulanceType.ALS:
            total_obj -= _ALS_TIE_BONUS * (2 if victim.unstable else 1)

    return total_obj, within_max_trips, satisfies_als


def _solve_cp_sat_once(
    data: _ProblemData,
    *,
    time_limit_sec: float,
    forced_als_victims: set[str],
    hint_chosen: _ChosenMap | None = None,
) -> tuple[
    str,
    _ChosenMap,
    dict[tuple[str, int], tuple[int, bool, bool]],
] | None:
    """Build and solve one deterministic CP-SAT pass.

    Returns `(status_label, chosen_map, als_trip_info)` or `None` on INFEASIBLE/UNKNOWN.
    `als_trip_info[(amb_id, k)] = (eta_ticks, reachable, free_or_non_prefer_als)`.
    """
    model = cp_model.CpModel()
    n_pending = len(data.pending_victims)
    n_free = len(data.free_victims)
    max_trips = _max_free_trips(n_free, len(data.ambulances))
    queue_pen_t = _to_ticks(data.queue_penalty_min)
    loading_t = _to_ticks(data.loading_min)
    als_extra_t = _to_ticks(data.als_max_extra_min)
    switch_pen_t = _to_ticks(data.reroute_threshold_min) + 5
    primary_mult = max(1000, 20 * max(1, n_pending) + 100)

    drop_ret_t = {hid: _to_ticks(mins) for hid, mins in data.drop_and_return_min.items()}
    drive_t = {hid: _to_ticks(mins) for hid, mins in data.scene_to_hosp_min.items()}
    init_wait_t = {aid: _to_ticks(mins) for aid, mins in data.initial_wait_min.items()}
    amb_scene_t = {aid: _to_ticks(mins) for aid, mins in data.amb_to_scene_min.items()}

    # Safe upper bound on any single victim's ETA at scene (ticks).
    max_drop_ret_t = max(drop_ret_t.values(), default=0)
    max_init_t = max(init_wait_t.values(), default=0)
    max_amb_scene_t = max(amb_scene_t.values(), default=0)
    max_locked_eta_t = max(
        (_to_ticks(lock.eta_scene_min) for lock in data.locked_by_victim.values()),
        default=0,
    )
    eta_ub_t = max_init_t + max_amb_scene_t + max_locked_eta_t + (max_trips + 1) * max_drop_ret_t + 1000

    # --- Decision variables: victim -> hospital ---
    hosp_var: dict[tuple[str, str], cp_model.IntVar] = {}
    victims_for_hosp: dict[str, list[Victim]] = {h.id: [] for h in data.hospitals}
    for victim in data.pending_victims:
        v_vars: list[cp_model.IntVar] = []
        for hosp in data.pool_by_victim[victim.id]:
            var = model.NewBoolVar(f"h_{victim.id}_{hosp.id}")
            hosp_var[(victim.id, hosp.id)] = var
            victims_for_hosp[hosp.id].append(victim)
            v_vars.append(var)
        model.AddExactlyOne(v_vars)

    # --- Queue slots: resus bays + head-injury CT/neuro bottleneck (ADR-003) ---
    bay_slot_vars: dict[tuple[str, str, int], cp_model.IntVar] = {}
    bay_slot_pen_t: dict[tuple[str, int], int] = {}
    head_slot_vars: dict[tuple[str, str, int], cp_model.IntVar] = {}
    head_slot_pen_t: dict[tuple[str, int], int] = {}
    victim_queue_exprs: dict[str, list[cp_model.LinearExpr]] = {
        v.id: [] for v in data.pending_victims
    }

    for hosp in data.hospitals:
        vh = victims_for_hosp[hosp.id]
        if not vh:
            continue
        n_vh = len(vh)
        arrived_tot = data.arrived_total[hosp.id]
        free_cap = max(0, hosp.free_resus_bays - arrived_tot)
        base_overflow = max(0, arrived_tot - hosp.free_resus_bays)
        n_overflow = max(0, n_vh - free_cap)

        # Slot index 0 is the shared zero-penalty free pool (if free_cap > 0);
        # slots 1..n_overflow are individual unit-capacity overflow bays.
        slot_indices: list[int] = []
        if free_cap > 0:
            slot_indices.append(0)
            bay_slot_pen_t[(hosp.id, 0)] = 0
        for s in range(1, n_overflow + 1):
            slot_indices.append(s)
            bay_slot_pen_t[(hosp.id, s)] = (base_overflow + s) * queue_pen_t

        for victim in vh:
            svars: list[cp_model.IntVar] = []
            for s in slot_indices:
                bvar = model.NewBoolVar(f"bay_{victim.id}_{hosp.id}_{s}")
                bay_slot_vars[(victim.id, hosp.id, s)] = bvar
                svars.append(bvar)
                pen = bay_slot_pen_t[(hosp.id, s)]
                if pen > 0:
                    victim_queue_exprs[victim.id].append(pen * bvar)
            model.Add(sum(svars) == hosp_var[(victim.id, hosp.id)])

        if free_cap > 0:
            free_sum = sum(bay_slot_vars[(v.id, hosp.id, 0)] for v in vh)
            model.Add(free_sum <= free_cap)
            if n_overflow >= 1:
                ov1_sum = sum(bay_slot_vars[(v.id, hosp.id, 1)] for v in vh)
                model.Add(free_cap * ov1_sum <= free_sum)
        for s in range(1, n_overflow + 1):
            cur_sum = sum(bay_slot_vars[(v.id, hosp.id, s)] for v in vh)
            model.Add(cur_sum <= 1)
            if s >= 2:
                prev_sum = sum(bay_slot_vars[(v.id, hosp.id, s - 1)] for v in vh)
                model.Add(cur_sum <= prev_sum)

        # Head-injury CT/neuro queue (ADR-003): 20 min per extra head-injury victim.
        vh_head = [v for v in vh if _is_head_injury(v)]
        arrived_h = data.arrived_head[hosp.id]
        if vh_head:
            for j in range(len(vh_head)):
                head_slot_pen_t[(hosp.id, j)] = (arrived_h + j) * queue_pen_t
            for victim in vh_head:
                hsvars: list[cp_model.IntVar] = []
                for j in range(len(vh_head)):
                    hvar = model.NewBoolVar(f"hd_{victim.id}_{hosp.id}_{j}")
                    head_slot_vars[(victim.id, hosp.id, j)] = hvar
                    hsvars.append(hvar)
                    pen = head_slot_pen_t[(hosp.id, j)]
                    if pen > 0:
                        victim_queue_exprs[victim.id].append(pen * hvar)
                model.Add(sum(hsvars) == hosp_var[(victim.id, hosp.id)])
            for j in range(len(vh_head)):
                cur_h = sum(head_slot_vars[(v.id, hosp.id, j)] for v in vh_head)
                model.Add(cur_h <= 1)
                if j >= 1:
                    prev_h = sum(head_slot_vars[(v.id, hosp.id, j - 1)] for v in vh_head)
                    model.Add(cur_h <= prev_h)

    # --- Multi-trip ambulance assignment & ETA chaining ---
    trip_assign: dict[tuple[str, str, int], cp_model.IntVar] = {}
    trip_used: dict[tuple[str, int], cp_model.IntVar] = {}
    trip_return: dict[tuple[str, int], cp_model.IntVar] = {}
    eta_scene_var: dict[tuple[str, int], cp_model.IntVar] = {}
    victim_eta_var: dict[str, cp_model.IntVar] = {}
    victim_on_bls: dict[str, cp_model.IntVar] = {}
    constant_first_eta: dict[str, int] = {}
    als_free_or_nonred: dict[str, cp_model.IntVar] = {}

    for victim in data.pending_victims:
        lock = data.locked_by_victim.get(victim.id)
        if lock is not None:
            v_eta = model.NewIntVar(
                _to_ticks(lock.eta_scene_min),
                _to_ticks(lock.eta_scene_min),
                f"eta_{victim.id}",
            )
            victim_eta_var[victim.id] = v_eta
        else:
            victim_eta_var[victim.id] = model.NewIntVar(0, eta_ub_t, f"eta_{victim.id}")

    if n_free > 0 and max_trips > 0:
        for amb in data.ambulances:
            for k in range(1, max_trips + 1):
                u_var = model.NewBoolVar(f"tused_{amb.id}_{k}")
                trip_used[(amb.id, k)] = u_var
                ret_var = model.NewIntVar(0, max_drop_ret_t, f"tret_{amb.id}_{k}")
                trip_return[(amb.id, k)] = ret_var
                eta_var = model.NewIntVar(0, eta_ub_t, f"teta_{amb.id}_{k}")
                eta_scene_var[(amb.id, k)] = eta_var

                # Free trip 1 starting ETA.
                if k == 1:
                    last_lock = data.last_locked_by_amb.get(amb.id)
                    if last_lock is None:
                        c_eta = init_wait_t[amb.id] + amb_scene_t[amb.id]
                        model.Add(eta_var == c_eta)
                        constant_first_eta[amb.id] = c_eta
                    else:
                        lock_ret_expr = _to_ticks(last_lock.eta_scene_min) + sum(
                            drop_ret_t[h.id] * hosp_var[(last_lock.victim.id, h.id)]
                            for h in data.pool_by_victim[last_lock.victim.id]
                        )
                        lock_ret_var = model.NewIntVar(0, eta_ub_t, f"lret_{amb.id}")
                        model.Add(lock_ret_var == lock_ret_expr)
                        model.AddMaxEquality(eta_var, [init_wait_t[amb.id], lock_ret_var])
                else:
                    model.Add(u_var <= trip_used[(amb.id, k - 1)])
                    model.Add(eta_var == eta_scene_var[(amb.id, k - 1)] + trip_return[(amb.id, k - 1)])

                model.Add(ret_var == 0).OnlyEnforceIf(u_var.Not())

        for victim in data.free_victims:
            assign_vars: list[cp_model.IntVar] = []
            bls_vars: list[cp_model.IntVar] = []
            for amb in data.ambulances:
                for k in range(1, max_trips + 1):
                    tvar = model.NewBoolVar(f"ta_{victim.id}_{amb.id}_{k}")
                    trip_assign[(victim.id, amb.id, k)] = tvar
                    assign_vars.append(tvar)
                    if amb.type == AmbulanceType.BLS:
                        bls_vars.append(tvar)

                    # Link victim ETA to chosen trip ETA, and trip return duration to chosen hospital.
                    model.Add(
                        victim_eta_var[victim.id] == eta_scene_var[(amb.id, k)]
                    ).OnlyEnforceIf(tvar)
                    model.Add(
                        trip_return[(amb.id, k)]
                        == sum(
                            drop_ret_t[h.id] * hosp_var[(victim.id, h.id)]
                            for h in data.pool_by_victim[victim.id]
                        )
                    ).OnlyEnforceIf(tvar)
            model.AddExactlyOne(assign_vars)

            if _prefer_als(victim) and data.als_ambulances:
                if victim.id in forced_als_victims:
                    model.Add(sum(bls_vars) == 0)
                if bls_vars:
                    on_bls = model.NewBoolVar(f"onbls_{victim.id}")
                    model.Add(on_bls == sum(bls_vars))
                    victim_on_bls[victim.id] = on_bls

        for amb in data.ambulances:
            for k in range(1, max_trips + 1):
                model.Add(
                    sum(trip_assign[(v.id, amb.id, k)] for v in data.free_victims)
                    == trip_used[(amb.id, k)]
                )

        # ALS/BLS 8-min rule (Pass 1 exact constant check for free trip-1 ALS units).
        # Using constant trip-1 ALS ETAs prevents the solver from diverting an earlier victim
        # to a farther hospital merely to push trip-2 ETA past the 8-min threshold; multi-trip
        # or in-flight ALS opportunities within 8 min are handled in a subsequent clean pass.
        if data.als_ambulances and data.bls_ambulances:
            free_trip1_als = [
                amb for amb in data.als_ambulances if amb.id in constant_first_eta
            ]
            if free_trip1_als:
                prefer_als_free = [v for v in data.free_victims if _prefer_als(v)]
                for amb in free_trip1_als:
                    bvar = model.NewBoolVar(f"alsavail_{amb.id}_1")
                    # True iff no RED/unstable free victim is assigned to (amb, 1).
                    red_count = sum(trip_assign[(u.id, amb.id, 1)] for u in prefer_als_free)
                    model.Add(red_count == 0).OnlyEnforceIf(bvar)
                    model.Add(red_count >= 1).OnlyEnforceIf(bvar.Not())
                    als_free_or_nonred[amb.id] = bvar

                for victim in prefer_als_free:
                    on_bls = victim_on_bls.get(victim.id)
                    if on_bls is None:
                        continue
                    for amb in free_trip1_als:
                        als_eta_t = constant_first_eta[amb.id]
                        model.Add(
                            victim_eta_var[victim.id] + als_extra_t < als_eta_t
                        ).OnlyEnforceIf([on_bls, als_free_or_nonred[amb.id]])

    # --- Objective: weighted effective time (primary) > PM-RAHAT > ALS exact-tie ---
    obj_terms: list[cp_model.LinearExpr] = []
    for victim in data.pending_victims:
        w = data.weights.for_priority(victim.priority)
        keep_hid = data.eligible_keep_hospital.get(victim.id)

        v_drive_expr = sum(
            drive_t[h.id] * hosp_var[(victim.id, h.id)]
            for h in data.pool_by_victim[victim.id]
        )
        v_status_pen_expr = sum(
            _to_ticks(
                _status_penalty_min(victim, h, data)
                + data.transfer_penalty_by_vh.get((victim.id, h.id), 0.0)
            )
            * hosp_var[(victim.id, h.id)]
            for h in data.pool_by_victim[victim.id]
        )
        v_switch_expr = 0
        if keep_hid is not None:
            v_switch_expr = sum(
                switch_pen_t * hosp_var[(victim.id, h.id)]
                for h in data.pool_by_victim[victim.id]
                if h.id != keep_hid
            )
        v_queue_expr = sum(victim_queue_exprs[victim.id]) if victim_queue_exprs[victim.id] else 0
        v_eff_t = victim_eta_var[victim.id] + loading_t + v_drive_expr + v_queue_expr + v_status_pen_expr + v_switch_expr
        obj_terms.append(primary_mult * w * v_eff_t)

        # PM-RAHAT designated flag: tie-breaker only (strictly < 0.01 min of primary cost).
        for hosp in data.pool_by_victim[victim.id]:
            if hosp.designated:
                obj_terms.append(-_DESIGNATED_TIE_BONUS * hosp_var[(victim.id, hosp.id)])

        # Exact-tie ALS preference for RED/unstable free victims; UNSTABLE breaks ties over stable RED.
        if _prefer_als(victim) and victim.id not in data.locked_by_victim and max_trips > 0:
            als_bonus = _ALS_TIE_BONUS * (2 if victim.unstable else 1)
            for amb in data.als_ambulances:
                for k in range(1, max_trips + 1):
                    obj_terms.append(-als_bonus * trip_assign[(victim.id, amb.id, k)])

    model.Minimize(sum(obj_terms))

    # Warm-start CP-SAT with a deterministic hint (greedy in Pass 1) using exact
    # integer-tick ETAs and priority-ordered queue slots so hitting the time limit
    # never forces CP-SAT to return a worse answer than the greedy baseline.
    if hint_chosen is not None and all(v.id in hint_chosen for v in data.pending_victims):
        for victim in data.pending_victims:
            chosen_hid = hint_chosen[victim.id][1].id
            for hosp in data.pool_by_victim[victim.id]:
                model.AddHint(hosp_var[(victim.id, hosp.id)], 1 if hosp.id == chosen_hid else 0)

        for hosp in data.hospitals:
            vh = sorted(
                victims_for_hosp[hosp.id],
                key=lambda v: (-data.weights.for_priority(v.priority), 0 if v.unstable else 1, v.id),
            )
            if not vh:
                continue
            assigned_here = [v for v in vh if hint_chosen[v.id][1].id == hosp.id]
            free_cap = max(0, hosp.free_resus_bays - data.arrived_total[hosp.id])
            n_overflow = max(0, len(vh) - free_cap)
            slot_indices = ([0] if free_cap > 0 else []) + list(range(1, n_overflow + 1))
            victim_bay_slot: dict[str, int] = {}
            for idx, v in enumerate(assigned_here):
                victim_bay_slot[v.id] = 0 if idx < free_cap else (idx - free_cap + 1)
            for v in vh:
                chosen_slot = victim_bay_slot.get(v.id)
                for s in slot_indices:
                    model.AddHint(bay_slot_vars[(v.id, hosp.id, s)], 1 if s == chosen_slot else 0)

            vh_head = [v for v in vh if _is_head_injury(v)]
            if vh_head:
                assigned_head_here = [v for v in vh_head if hint_chosen[v.id][1].id == hosp.id]
                victim_head_slot = {v.id: j for j, v in enumerate(assigned_head_here)}
                for v in vh_head:
                    chosen_j = victim_head_slot.get(v.id)
                    for j in range(len(vh_head)):
                        model.AddHint(head_slot_vars[(v.id, hosp.id, j)], 1 if j == chosen_j else 0)

        if n_free > 0 and max_trips > 0:
            free_by_amb: dict[str, list[tuple[int, Victim, Hospital]]] = {
                a.id: [] for a in data.ambulances
            }
            for victim in data.free_victims:
                if victim.id in forced_als_victims:
                    amb_hint = hint_chosen[victim.id][0]
                    if amb_hint.type != AmbulanceType.ALS:
                        continue
                amb, hosp, _, _, _, trip_number, _ = hint_chosen[victim.id]
                k = trip_number - data.amb_base_trip[amb.id]
                free_by_amb[amb.id].append((k, victim, hosp))

            hint_trip_used: dict[tuple[str, int], int] = {}
            hint_trip_ret: dict[tuple[str, int], int] = {}
            hint_trip_eta: dict[tuple[str, int], int] = {}
            hint_victim_assign: dict[str, tuple[str, int]] = {}

            for amb in data.ambulances:
                last_lock = data.last_locked_by_amb.get(amb.id)
                if last_lock is None:
                    cur_eta_t = init_wait_t[amb.id] + amb_scene_t[amb.id]
                else:
                    lock_hosp = hint_chosen[last_lock.victim.id][1]
                    cur_eta_t = max(
                        init_wait_t[amb.id],
                        _to_ticks(last_lock.eta_scene_min) + drop_ret_t[lock_hosp.id],
                    )
                rows = sorted(free_by_amb[amb.id], key=lambda item: item[0])
                for k in range(1, max_trips + 1):
                    hint_trip_eta[(amb.id, k)] = cur_eta_t
                    if k <= len(rows):
                        _, victim, hosp = rows[k - 1]
                        r_t = drop_ret_t[hosp.id]
                        hint_trip_used[(amb.id, k)] = 1
                        hint_trip_ret[(amb.id, k)] = r_t
                        hint_victim_assign[victim.id] = (amb.id, k)
                        cur_eta_t += r_t
                    else:
                        hint_trip_used[(amb.id, k)] = 0
                        hint_trip_ret[(amb.id, k)] = 0
                    model.AddHint(trip_used[(amb.id, k)], hint_trip_used[(amb.id, k)])
                    model.AddHint(trip_return[(amb.id, k)], hint_trip_ret[(amb.id, k)])
                    model.AddHint(eta_scene_var[(amb.id, k)], hint_trip_eta[(amb.id, k)])

            for victim in data.free_victims:
                chosen_pair = hint_victim_assign.get(victim.id)
                if chosen_pair is None:
                    continue
                for amb in data.ambulances:
                    for k in range(1, max_trips + 1):
                        model.AddHint(
                            trip_assign[(victim.id, amb.id, k)],
                            1 if chosen_pair == (amb.id, k) else 0,
                        )
                model.AddHint(victim_eta_var[victim.id], hint_trip_eta[chosen_pair])
                on_bls_var = victim_on_bls.get(victim.id)
                if on_bls_var is not None:
                    model.AddHint(
                        on_bls_var,
                        1 if data.ambulance_by_id[chosen_pair[0]].type == AmbulanceType.BLS else 0,
                    )
            if data.als_ambulances and data.bls_ambulances:
                prefer_als_ids = {v.id for v in data.free_victims if _prefer_als(v)}
                for amb in data.als_ambulances:
                    if amb.id in constant_first_eta:
                        als_bvar = als_free_or_nonred.get(amb.id)
                        if als_bvar is not None:
                            used_by_prefer = any(
                                hint_victim_assign.get(vid) == (amb.id, 1) for vid in prefer_als_ids
                            )
                            model.AddHint(als_bvar, 0 if used_by_prefer else 1)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit_sec)
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = _SOLVER_SEED
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None

    status_label = "CP-SAT optimal" if status == cp_model.OPTIMAL else "CP-SAT feasible"
    chosen: dict[str, tuple[Ambulance, Hospital, float, float, float, int, AssignmentStatus]] = {}
    # Process locked assignments before free victims so drop-off/return time is reserved first.
    ordered_pending = [v for v in data.pending_victims if v.id in data.locked_by_victim] + [
        v for v in data.pending_victims if v.id not in data.locked_by_victim
    ]
    for victim in ordered_pending:
        chosen_h = next(
            h for h in data.pool_by_victim[victim.id] if solver.Value(hosp_var[(victim.id, h.id)]) == 1
        )
        queue_t = 0
        for s in [k for (hid, k) in bay_slot_pen_t if hid == chosen_h.id]:
            bvar = bay_slot_vars.get((victim.id, chosen_h.id, s))
            if bvar is not None and solver.Value(bvar) == 1:
                queue_t += bay_slot_pen_t[(chosen_h.id, s)]
        if _is_head_injury(victim):
            for j in [k for (hid, k) in head_slot_pen_t if hid == chosen_h.id]:
                hvar = head_slot_vars.get((victim.id, chosen_h.id, j))
                if hvar is not None and solver.Value(hvar) == 1:
                    queue_t += head_slot_pen_t[(chosen_h.id, j)]
        queue_min = round(queue_t / _TIME_SCALE, 2)
        drive_min = data.scene_to_hosp_min[chosen_h.id]

        lock = data.locked_by_victim.get(victim.id)
        if lock is not None:
            amb = data.ambulance_by_id[lock.ambulance_id]
            chosen[victim.id] = (
                amb,
                chosen_h,
                lock.eta_scene_min,
                drive_min,
                queue_min,
                lock.trip_number,
                lock.status,
            )
        else:
            found_amb: Ambulance | None = None
            found_k = 1
            for amb in data.ambulances:
                for k in range(1, max_trips + 1):
                    if solver.Value(trip_assign[(victim.id, amb.id, k)]) == 1:
                        found_amb = amb
                        found_k = k
                        break
                if found_amb is not None:
                    break
            assert found_amb is not None
            eta_scene = round(solver.Value(eta_scene_var[(found_amb.id, found_k)]) / _TIME_SCALE, 2)
            trip_number = data.amb_base_trip[found_amb.id] + found_k
            chosen[victim.id] = (
                found_amb,
                chosen_h,
                eta_scene,
                drive_min,
                queue_min,
                trip_number,
                AssignmentStatus.ASSIGNED,
            )

    als_trip_info: dict[tuple[str, int], tuple[int, bool, bool]] = {}
    if n_free > 0 and max_trips > 0:
        prefer_als_free_ids = {v.id for v in data.free_victims if _prefer_als(v)}
        for amb in data.als_ambulances:
            for k in range(1, max_trips + 1):
                eta_t = solver.Value(eta_scene_var[(amb.id, k)])
                reachable = k == 1 or solver.Value(trip_used[(amb.id, k - 1)]) == 1
                carried_by_prefer_als = any(
                    solver.Value(trip_assign[(vid, amb.id, k)]) == 1 for vid in prefer_als_free_ids
                )
                als_trip_info[(amb.id, k)] = (eta_t, reachable, not carried_by_prefer_als)

    return status_label, chosen, als_trip_info


def _greedy_fallback(
    data: _ProblemData,
) -> dict[str, tuple[Ambulance, Hospital, float, float, float, int, AssignmentStatus]]:
    """Deterministic greedy fallback used only if CP-SAT fails to find a solution."""
    assigned_total = dict(data.arrived_total)
    assigned_head = dict(data.arrived_head)
    amb_trips = dict(data.amb_base_trip)
    amb_ready_min: dict[str, float] = {}
    amb_at_scene: dict[str, bool] = {}
    for amb in data.ambulances:
        last_lock = data.last_locked_by_amb.get(amb.id)
        if last_lock is not None:
            # Conservative fallback before locked victim hospital is chosen: initial wait / locked eta.
            amb_ready_min[amb.id] = max(data.initial_wait_min[amb.id], last_lock.eta_scene_min)
            amb_at_scene[amb.id] = True
        else:
            amb_ready_min[amb.id] = data.initial_wait_min[amb.id]
            amb_at_scene[amb.id] = False

    chosen: dict[str, tuple[Ambulance, Hospital, float, float, float, int, AssignmentStatus]] = {}
    # Process locked assignments before free victims so drop-off/return time is reserved first.
    ordered_pending = [v for v in data.pending_victims if v.id in data.locked_by_victim] + [
        v for v in data.pending_victims if v.id not in data.locked_by_victim
    ]
    for victim in ordered_pending:
        lock = data.locked_by_victim.get(victim.id)
        if lock is not None:
            amb = data.ambulance_by_id[lock.ambulance_id]
            eta_scene = lock.eta_scene_min
            trip_number = lock.trip_number
            status = lock.status
        else:
            candidates: list[tuple[Ambulance, float, int]] = []
            for a in data.ambulances:
                if amb_at_scene[a.id]:
                    eta_cand = amb_ready_min[a.id]
                else:
                    eta_cand = round(amb_ready_min[a.id] + data.amb_to_scene_min[a.id], 2)
                candidates.append((a, eta_cand, amb_trips[a.id] + 1))

            if _prefer_als(victim) and data.als_ambulances:
                best_overall = min(candidates, key=lambda c: (c[1], c[0].id))
                best_als = min(
                    (c for c in candidates if c[0].type == AmbulanceType.ALS),
                    key=lambda c: (c[1], c[0].id),
                )
                if best_als[1] - best_overall[1] <= data.als_max_extra_min + _EPS:
                    amb, eta_scene, trip_number = best_als
                else:
                    amb, eta_scene, trip_number = best_overall
            else:
                amb, eta_scene, trip_number = min(
                    candidates,
                    key=lambda c: (c[1], 0 if c[0].type == AmbulanceType.ALS else 1, c[0].id),
                )
            status = AssignmentStatus.ASSIGNED

        def score_h(hosp: Hospital) -> tuple[float, int, str, float, float]:
            drive_min = data.scene_to_hosp_min[hosp.id]
            queue_min = _compute_queue_min(
                hosp, victim, assigned_total[hosp.id], assigned_head[hosp.id], data.queue_penalty_min
            )
            eff = round(
                eta_scene
                + data.loading_min
                + drive_min
                + queue_min
                + _status_penalty_min(victim, hosp, data)
                + data.transfer_penalty_by_vh.get((victim.id, hosp.id), 0.0),
                2,
            )
            return (eff, 0 if hosp.designated else 1, hosp.id, drive_min, queue_min)

        pool = data.pool_by_victim[victim.id]
        ranked = sorted(((h, score_h(h)) for h in pool), key=lambda pair: pair[1])
        chosen_h, chosen_score = ranked[0]
        keep_hid = data.eligible_keep_hospital.get(victim.id)
        if keep_hid is not None:
            prev_h = data.hospital_by_id[keep_hid]
            prev_score = score_h(prev_h)
            if prev_score[0] - chosen_score[0] <= data.reroute_threshold_min + _EPS:
                chosen_h, chosen_score = prev_h, prev_score

        _, _, _, drive_min, queue_min = chosen_score
        chosen[victim.id] = (amb, chosen_h, eta_scene, drive_min, queue_min, trip_number, status)
        assigned_total[chosen_h.id] += 1
        if _is_head_injury(victim):
            assigned_head[chosen_h.id] += 1
        amb_trips[amb.id] = max(amb_trips[amb.id], trip_number)
        if lock is None or data.last_locked_by_amb.get(amb.id) is lock:
            amb_ready_min[amb.id] = max(
                amb_ready_min[amb.id],
                round(eta_scene + data.drop_and_return_min[chosen_h.id], 2),
            )
            amb_at_scene[amb.id] = True

    return chosen


def optimize_incident(
    incident: Incident,
    hospitals: list[Hospital],
    ambulances: list[Ambulance],
    existing_assignments: list[Assignment] | None = None,
    config: RuntimeConfig | None = None,
    force_reevaluate_victims: set[str] | None = None,
    *,
    routing_provider: RoutingProvider | None = None,
    road_jam_extra_min: JamOverrideMap | None = None,
    weight_red: int | None = None,
    weight_yellow: int | None = None,
    weight_green: int | None = None,
    time_limit_sec: float = 5.0,
) -> list[Assignment]:
    """Solve multi-victim ambulance & hospital assignment using OR-Tools CP-SAT."""
    if isinstance(time_limit_sec, bool) or not math.isfinite(time_limit_sec) or time_limit_sec <= 0:
        raise ValueError(f"time_limit_sec must be a positive finite number, got {time_limit_sec!r}")

    if config is None:
        from backend.app.core.state import RuntimeConfig as _RuntimeConfig

        resolved_config = _RuntimeConfig.from_env()
    else:
        resolved_config = config

    existing = list(existing_assignments) if existing_assignments else []
    if not hospitals or not ambulances:
        return [
            a.model_copy(deep=True)
            for a in existing
            if a.status == AssignmentStatus.ARRIVED
        ]

    weights = _resolve_weights(weight_red, weight_yellow, weight_green)
    router = routing_provider if routing_provider is not None else build_router()
    data = _prepare_problem(
        incident=incident,
        hospitals=hospitals,
        ambulances=ambulances,
        existing_assignments=existing,
        config=resolved_config,
        force_reevaluate_victims=force_reevaluate_victims or set(),
        router=router,
        road_jam_extra_min=road_jam_extra_min,
        weights=weights,
    )
    if not data.pending_victims:
        return _assemble_assignments(data, {}, "CP-SAT optimal")

    greedy_chosen = _greedy_fallback(data)
    max_trips = _max_free_trips(len(data.free_victims), len(data.ambulances))
    best_result = _solve_cp_sat_once(
        data,
        time_limit_sec=time_limit_sec,
        forced_als_victims=set(),
        hint_chosen=greedy_chosen,
    )
    if best_result is None:
        return _assemble_assignments(data, greedy_chosen, "greedy fallback")

    status_label, chosen, als_trip_info = best_result

    # Defense-in-depth: if Pass 1 hit the time limit (FEASIBLE, not proven OPTIMAL),
    # never return a solution strictly worse than the valid greedy baseline.
    if status_label == "CP-SAT feasible":
        greedy_obj, greedy_trips_ok, greedy_als_ok = _solution_objective_ticks(
            data, greedy_chosen, max_trips=max_trips
        )
        cp_obj, cp_trips_ok, _ = _solution_objective_ticks(
            data, chosen, max_trips=max_trips
        )
        if greedy_trips_ok and greedy_als_ok and cp_trips_ok and greedy_obj < cp_obj:
            return _assemble_assignments(
                data, greedy_chosen, "greedy fallback (beat timed-out CP-SAT)"
            )

    # Follow-up pass for multi-trip or in-flight ALS trips within `als_max_extra_wait_min`
    # without allowing Pass 1 to distort an earlier trip's hospital to hide an ALS unit.
    if data.als_ambulances and data.bls_ambulances:
        forced_als: set[str] = set()
        als_extra_t = _to_ticks(data.als_max_extra_min)
        for _ in range(len(data.free_victims)):
            promoted_id: str | None = None
            prev_eta_map: dict[str, float] = {
                vid: entry[2] for vid, entry in chosen.items()
            }
            for victim in data.free_victims:
                if victim.id in forced_als or not _prefer_als(victim):
                    continue
                entry = chosen.get(victim.id)
                if entry is None or entry[0].type != AmbulanceType.BLS:
                    continue
                v_eta_t = _to_ticks(entry[2])
                has_close_als = any(
                    reachable and free_or_nonred and als_eta_t <= v_eta_t + als_extra_t
                    for als_eta_t, reachable, free_or_nonred in als_trip_info.values()
                )
                if has_close_als:
                    promoted_id = victim.id
                    break
            if promoted_id is None:
                break

            trial_forced = forced_als | {promoted_id}
            prev_obj, _, _ = _solution_objective_ticks(
                data, chosen, max_trips=max_trips
            )
            trial_result = _solve_cp_sat_once(
                data,
                time_limit_sec=time_limit_sec,
                forced_als_victims=trial_forced,
                hint_chosen=chosen,
            )
            if trial_result is None:
                break
            t_label, t_chosen, t_als_info = trial_result
            if t_chosen[promoted_id][2] > prev_eta_map[promoted_id] + data.als_max_extra_min + _EPS:
                break
            if t_label == "CP-SAT feasible":
                promoted_victim = next(v for v in data.free_victims if v.id == promoted_id)
                primary_mult = max(1000, 20 * max(1, len(data.pending_victims)) + 100)
                max_allowed_delta = (
                    primary_mult
                    * data.weights.for_priority(promoted_victim.priority)
                    * als_extra_t
                )
                trial_obj, _, _ = _solution_objective_ticks(
                    data, t_chosen, max_trips=max_trips
                )
                if trial_obj > prev_obj + max_allowed_delta:
                    break
            forced_als = trial_forced
            status_label, chosen, als_trip_info = t_label, t_chosen, t_als_info

    return _assemble_assignments(data, chosen, status_label)


def optimize(
    incident: Incident,
    hospitals: list[Hospital],
    ambulances: list[Ambulance],
    existing_assignments: list[Assignment],
    config: RuntimeConfig,
    force_reevaluate_victims: set[str],
) -> list[Assignment]:
    """Optimize incident assignments matching `backend.app.core.state.OptimizerFn`."""
    return optimize_incident(
        incident=incident,
        hospitals=hospitals,
        ambulances=ambulances,
        existing_assignments=existing_assignments,
        config=config,
        force_reevaluate_victims=force_reevaluate_victims,
    )
