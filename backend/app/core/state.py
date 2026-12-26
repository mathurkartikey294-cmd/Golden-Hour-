"""SQLite state store and temporary hospital overrides (T05).

Owner: Pushpit.
Rules:
- Never modify seed registry files (`data/hospitals.json`, `data/ambulances.json`).
- Temporary hospital overrides follow ADR-006 Option (b):
  * `ACCEPT` clears ONLY `no_bay` and `unknown`.
  * `ct_down` and `no_neuro` persist until an explicit reset (`clear_hospital_override`).
- Silent hospitals are marked `UNKNOWN` (never `FULL`).
- `ARRIVED` assignments are never rerouted.
- Uses clearly labelled temporary triage/optimizer stubs until Kartikey merges T03/T04.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from contracts.schemas import (
    Ambulance,
    AmbulanceStatusRequest,
    AmbulanceType,
    Assignment,
    AssignmentStatus,
    ERLoad,
    Hospital,
    HospitalHeartbeatRequest,
    HospitalRespondAction,
    HospitalStatus,
    Incident,
    IncidentStatus,
    IntakeReport,
    LiveEvent,
    NeuroMode,
    Priority,
    TriageSource,
    TriageUpdateRequest,
    Victim,
    VictimObservation,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_HOSPITALS_PATH = REPO_ROOT / "data" / "hospitals.json"
DEFAULT_AMBULANCES_PATH = REPO_ROOT / "data" / "ambulances.json"

_INJURY_CAPABILITY_MAP: dict[str, tuple[str, ...]] = {
    "head_injury": ("trauma", "ct", "neuro"),
    "severe_bleeding": ("trauma",),
    "unconscious_breathing": ("trauma", "ct"),
    "not_breathing": ("trauma", "icu"),
    "suspected_spine_injury": ("trauma", "ct", "ortho"),
    "limb_fracture": ("trauma", "ortho"),
    "burn": ("trauma", "burns"),
    "minor_cut": (),
}

_PRIORITY_RANK: dict[Priority, int] = {
    Priority.RED: 0,
    Priority.YELLOW: 1,
    Priority.GREEN: 2,
    Priority.BLACK: 3,
}

_AVG_CITY_SPEED_KMH = 30.0
_EARTH_RADIUS_KM = 6371.0


def utc_now() -> datetime:
    """Return timezone-aware current UTC timestamp."""
    return datetime.now(timezone.utc)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return float(raw)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw)


@dataclass(frozen=True)
class RuntimeConfig:
    """Configurable heuristic parameters read from environment (not medically validated)."""

    database_url: str = "sqlite:///./golden_hour.db"
    data_mode: str = "SIMULATED"
    queue_penalty_min: float = 20.0
    loading_time_min: float = 3.0
    reroute_min_saving_min: float = 5.0
    hospital_timeout_sec: int = 45
    unknown_hospital_penalty_min: float = 25.0
    als_max_extra_wait_min: float = 8.0
    route_lock_min: float = 5.0
    stabilize_transfer_penalty_min: float = 4.0

    @classmethod
    def from_env(cls) -> RuntimeConfig:
        return cls(
            database_url=os.getenv("DATABASE_URL", "sqlite:///./golden_hour.db"),
            data_mode=os.getenv("DATA_MODE", "SIMULATED"),
            queue_penalty_min=_env_float("QUEUE_PENALTY_MIN", 20.0),
            loading_time_min=_env_float("LOADING_TIME_MIN", 3.0),
            reroute_min_saving_min=_env_float("REROUTE_MIN_SAVING_MIN", 5.0),
            hospital_timeout_sec=_env_int("HOSPITAL_TIMEOUT_SEC", 45),
            unknown_hospital_penalty_min=_env_float("UNKNOWN_HOSPITAL_PENALTY_MIN", 25.0),
            als_max_extra_wait_min=_env_float("ALS_MAX_EXTRA_WAIT_MIN", 8.0),
            route_lock_min=_env_float("ROUTE_LOCK_MIN", 5.0),
            stabilize_transfer_penalty_min=_env_float("STABILIZE_TRANSFER_PENALTY_MIN", 4.0),
        )


@dataclass(frozen=True)
class HospitalOverride:
    """Temporary timestamped override flags for a single hospital."""

    hospital_id: str
    no_bay: bool = False
    no_bay_at: str | None = None
    ct_down: bool = False
    ct_down_at: str | None = None
    no_neuro: bool = False
    no_neuro_at: str | None = None
    unknown: bool = False
    unknown_at: str | None = None
    last_incident_id: str | None = None
    last_note: str | None = None
    updated_at: str | None = None
    er_load: str | None = None
    neuro_mode: str | None = None
    free_resus_bays_override: int | None = None
    shift_updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "hospital_id": self.hospital_id,
            "no_bay": self.no_bay,
            "no_bay_at": self.no_bay_at,
            "ct_down": self.ct_down,
            "ct_down_at": self.ct_down_at,
            "no_neuro": self.no_neuro,
            "no_neuro_at": self.no_neuro_at,
            "unknown": self.unknown,
            "unknown_at": self.unknown_at,
            "last_incident_id": self.last_incident_id,
            "last_note": self.last_note,
            "updated_at": self.updated_at,
            "er_load": self.er_load,
            "neuro_mode": self.neuro_mode,
            "free_resus_bays_override": self.free_resus_bays_override,
            "shift_updated_at": self.shift_updated_at,
        }


OptimizerFn = Callable[
    [Incident, list[Hospital], list[Ambulance], list[Assignment], RuntimeConfig, set[str]],
    list[Assignment],
]


def _parse_sqlite_path(database_url: str) -> str:
    if database_url == "sqlite:///:memory:":
        return ":memory:"
    if database_url.startswith("sqlite:///"):
        return database_url[len("sqlite:///") :]
    if database_url.startswith("sqlite://"):
        return database_url[len("sqlite://") :]
    raise ValueError(f"Unsupported DATABASE_URL (expected sqlite://): {database_url}")


def _required_capabilities_for_tags(injury_tags: Sequence[str]) -> list[str]:
    caps: list[str] = []
    seen: set[str] = set()
    for raw_tag in injury_tags:
        tag = raw_tag.strip().lower().replace(" ", "_").replace("-", "_")
        mapped = _INJURY_CAPABILITY_MAP.get(tag, ("trauma",))
        for cap in mapped:
            if cap not in seen:
                seen.add(cap)
                caps.append(cap)
    return caps


def _stub_triage_victim(
    *,
    victim_id: str,
    injury_tags: list[str],
    triage_source: TriageSource,
    can_walk: bool | None = None,
    breathing_after_airway: bool | None = None,
    resp_rate: int | None = None,
    radial_pulse_present: bool | None = None,
    cap_refill_gt_2s: bool | None = None,
    obeys_commands: bool | None = None,
    airway_compromised: bool | None = None,
    uncontrolled_bleeding: bool | None = None,
    unresponsive: bool | None = None,
    abnormal_breathing: bool | None = None,
    heavy_bleeding: bool | None = None,
) -> Victim:
    """TEMPORARY STUB until Kartikey merges T03 (`backend/app/core/triage.py`).

    Follows safety rules conservatively:
    - Missing START inputs never count as normal (bystander unknown -> at least YELLOW).
    - Only PARAMEDIC with `breathing_after_airway is False` returns BLACK.
    - Bystander always sets `provisional=True`; paramedic sets `provisional=False`.
    """
    unstable = bool(airway_compromised is True or uncontrolled_bleeding is True)
    effective_obeys = False if unresponsive is True else obeys_commands
    effective_bleeding = True if heavy_bleeding is True else uncontrolled_bleeding

    if triage_source == TriageSource.PARAMEDIC:
        provisional = False
        if can_walk is True and not unstable:
            priority = Priority.GREEN
        elif breathing_after_airway is False:
            priority = Priority.BLACK
        elif (
            unstable
            or (resp_rate is not None and resp_rate > 30)
            or radial_pulse_present is False
            or cap_refill_gt_2s is True
            or effective_obeys is False
            or abnormal_breathing is True
            or heavy_bleeding is True
        ):
            priority = Priority.RED
        else:
            priority = Priority.YELLOW
    else:
        provisional = True
        if (
            unstable
            or unresponsive is True
            or abnormal_breathing is True
            or effective_bleeding is True
            or effective_obeys is False
            or (resp_rate is not None and resp_rate > 30)
            or radial_pulse_present is False
            or cap_refill_gt_2s is True
        ):
            priority = Priority.RED
        elif can_walk is True:
            priority = Priority.GREEN
        else:
            priority = Priority.YELLOW

    return Victim(
        id=victim_id,
        priority=priority,
        provisional=provisional,
        unstable=unstable,
        injury_tags=list(injury_tags),
        required_capabilities=_required_capabilities_for_tags(injury_tags),
        can_walk=can_walk,
        breathing_after_airway=breathing_after_airway,
        resp_rate=resp_rate,
        radial_pulse_present=radial_pulse_present,
        cap_refill_gt_2s=cap_refill_gt_2s,
        obeys_commands=effective_obeys,
        airway_compromised=airway_compromised,
        uncontrolled_bleeding=effective_bleeding,
        triage_source=triage_source,
    )


def _victim_from_observation(victim_id: str, obs: VictimObservation) -> Victim:
    return _stub_triage_victim(
        victim_id=victim_id,
        injury_tags=obs.injury_tags,
        triage_source=TriageSource.BYSTANDER,
        can_walk=obs.can_walk,
        airway_compromised=obs.airway_compromised,
        uncontrolled_bleeding=obs.uncontrolled_bleeding,
        unresponsive=obs.unresponsive,
        abnormal_breathing=obs.abnormal_breathing,
        heavy_bleeding=obs.heavy_bleeding,
    )


def _haversine_minutes(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    distance_km = 2.0 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))
    return round(max(1.0, (distance_km / _AVG_CITY_SPEED_KMH) * 60.0), 2)


def _hospital_meets_capabilities(hospital: Hospital, required_caps: Sequence[str]) -> bool:
    cap_set = set(hospital.capabilities)
    for cap in required_caps:
        if cap == "ct" and not hospital.ct_available:
            return False
        if cap not in cap_set:
            return False
    return True


def _is_head_injury(victim: Victim) -> bool:
    return "head_injury" in {t.strip().lower() for t in victim.injury_tags}


def _compute_queue_penalty(
    hospital: Hospital,
    victim: Victim,
    assigned_total: int,
    assigned_head: int,
    config: RuntimeConfig,
) -> float:
    """Queue penalty heuristic (ADR-003): 20 min per overflow bay and extra head-injury victim."""
    projected_total = assigned_total + 1
    bay_overflow = max(0, projected_total - hospital.free_resus_bays)
    queue_min = bay_overflow * config.queue_penalty_min
    if _is_head_injury(victim) and assigned_head >= 1:
        queue_min += assigned_head * config.queue_penalty_min
    return queue_min


def _choose_ambulance(
    incident: Incident,
    ambulances: list[Ambulance],
    amb_available_min: dict[str, float],
    amb_trips: dict[str, int],
    victim: Victim,
    config: RuntimeConfig,
) -> tuple[Ambulance, float, int]:
    """Select ambulance honoring ALS/BLS 8-minute rule and multi-trip availability."""
    candidates: list[tuple[Ambulance, float, int]] = []
    for amb in ambulances:
        wait_min = amb_available_min.get(amb.id, 0.0)
        drive_to_scene = _haversine_minutes(amb.lat, amb.lng, incident.lat, incident.lng)
        eta_scene = round(wait_min + drive_to_scene, 2)
        trip_number = amb_trips.get(amb.id, 0) + 1
        candidates.append((amb, eta_scene, trip_number))

    prefer_als = victim.priority == Priority.RED or victim.unstable
    if prefer_als:
        als_candidates = [c for c in candidates if c[0].type == AmbulanceType.ALS]
        if als_candidates:
            best_overall = min(candidates, key=lambda c: c[1])
            best_als = min(als_candidates, key=lambda c: c[1])
            if best_als[1] - best_overall[1] <= config.als_max_extra_wait_min:
                return best_als

    return min(candidates, key=lambda c: (c[1], 0 if c[0].type == AmbulanceType.ALS else 1, c[0].id))


def stub_optimize(
    incident: Incident,
    hospitals: list[Hospital],
    ambulances: list[Ambulance],
    existing_assignments: list[Assignment],
    config: RuntimeConfig,
    force_reevaluate_victims: set[str],
) -> list[Assignment]:
    """TEMPORARY STUB optimizer until Kartikey merges T04 (`backend/app/core/optimizer.py`).

    Respects capability filtering (including CT_DOWN / NO_NEURO scoping), Rule 5 (UNSTABLE
    overrides DIVERT), Rule 6 (UNKNOWN penalty + `call_hospital`), Rule 7 (multi-trip),
    Rule 8 (>5 min hysteresis; `ARRIVED` never rerouted), ALS/BLS 8-min rule, and PM-RAHAT
    tie-breaking only.
    """
    if not hospitals or not ambulances:
        return [a for a in existing_assignments if a.status == AssignmentStatus.ARRIVED]

    hospital_by_id = {h.id: h for h in hospitals}
    ambulance_by_id = {a.id: a for a in ambulances}
    existing_by_victim = {a.victim_id: a for a in existing_assignments}

    results_by_victim: dict[str, Assignment] = {}
    assigned_total: dict[str, int] = {h.id: 0 for h in hospitals}
    assigned_head: dict[str, int] = {h.id: 0 for h in hospitals}
    amb_available_min: dict[str, float] = {a.id: 0.0 for a in ambulances}
    amb_trips: dict[str, int] = {a.id: 0 for a in ambulances}

    victim_by_id = {v.id: v for v in incident.victims}

    # 1. Lock ARRIVED assignments first (never rerouted).
    for existing in existing_assignments:
        if existing.status == AssignmentStatus.ARRIVED:
            results_by_victim[existing.victim_id] = existing.model_copy(deep=True)
            if existing.hospital_id in assigned_total:
                assigned_total[existing.hospital_id] += 1
                v = victim_by_id.get(existing.victim_id)
                if v and _is_head_injury(v):
                    assigned_head[existing.hospital_id] += 1
            amb_trips[existing.ambulance_id] = max(
                amb_trips.get(existing.ambulance_id, 0), existing.trip_number
            )

    # 2. Assign remaining victims in severity order (RED + unstable first; skip BLACK transport).
    pending_victims = sorted(
        [
            v
            for v in incident.victims
            if v.id not in results_by_victim and v.priority != Priority.BLACK
        ],
        key=lambda v: (_PRIORITY_RANK[v.priority], 0 if v.unstable else 1, v.id),
    )

    for victim in pending_victims:
        existing = existing_by_victim.get(victim.id)
        amb, eta_scene, trip_number = _choose_ambulance(
            incident, ambulances, amb_available_min, amb_trips, victim, config
        )

        # Keep existing ambulance if already en route or assigned and still present.
        if (
            existing is not None
            and existing.status != AssignmentStatus.ASSIGNED
            and existing.ambulance_id in ambulance_by_id
        ):
            amb = ambulance_by_id[existing.ambulance_id]
            eta_scene = existing.eta_scene_min
            trip_number = existing.trip_number

        capable = [h for h in hospitals if _hospital_meets_capabilities(h, victim.required_capabilities)]
        if not capable:
            # Rule 5 safety net: never silently leave an unstable victim with zero destination.
            if victim.unstable:
                capable = list(hospitals)
            else:
                continue

        # Rule 5: DIVERT is advisory for UNSTABLE; prefer non-DIVERT when available for stable.
        if not victim.unstable:
            non_divert = [h for h in capable if h.status != HospitalStatus.DIVERT]
            pool = non_divert if non_divert else capable
        else:
            pool = capable

        def score_hospital(hospital: Hospital) -> tuple[float, float, int, str, float, float]:
            drive_min = _haversine_minutes(incident.lat, incident.lng, hospital.lat, hospital.lng)
            queue_min = _compute_queue_penalty(
                hospital,
                victim,
                assigned_total[hospital.id],
                assigned_head[hospital.id],
                config,
            )
            unknown_pen = (
                config.unknown_hospital_penalty_min
                if hospital.status == HospitalStatus.UNKNOWN
                else 0.0
            )
            divert_pen = (
                config.queue_penalty_min
                if hospital.status == HospitalStatus.DIVERT and not victim.unstable
                else 0.0
            )
            total_min = round(eta_scene + config.loading_time_min + drive_min + queue_min, 2)
            effective_score = round(total_min + unknown_pen + divert_pen, 2)
            # PM-RAHAT designated flag breaks ties ONLY after capability and effective score.
            return (
                effective_score,
                total_min,
                0 if hospital.designated else 1,
                hospital.id,
                drive_min,
                queue_min,
            )

        ranked = sorted(((h, score_hospital(h)) for h in pool), key=lambda pair: pair[1])
        best_hospital, best_score = ranked[0]
        chosen_hospital = best_hospital
        chosen_score = best_score
        hysteresis_kept = False

        # Rule 8: Keep existing hospital unless capability lost, deteriorated, or >5 min saved.
        if existing is not None and victim.id not in force_reevaluate_victims:
            prev_hospital = hospital_by_id.get(existing.hospital_id)
            if (
                prev_hospital is not None
                and prev_hospital in pool
                and _hospital_meets_capabilities(prev_hospital, victim.required_capabilities)
            ):
                prev_score = score_hospital(prev_hospital)
                saving = prev_score[0] - best_score[0]
                if saving <= config.reroute_min_saving_min:
                    chosen_hospital = prev_hospital
                    chosen_score = prev_score
                    hysteresis_kept = True

        _, total_min, _, _, drive_min, queue_min = chosen_score
        call_hospital = chosen_hospital.status == HospitalStatus.UNKNOWN
        reasons = [
            "STUB optimizer (until T04)",
            f"caps={victim.required_capabilities or ['any']}",
        ]
        if chosen_hospital.designated:
            reasons.append("PM-RAHAT tie-breaker")
        if victim.unstable and chosen_hospital.status == HospitalStatus.DIVERT:
            reasons.append("UNSTABLE overrides DIVERT (advisory)")
        if call_hospital:
            reasons.append("UNKNOWN hospital — call hospital")
        if trip_number > 1:
            reasons.append(f"trip #{trip_number}")
        if hysteresis_kept:
            reasons.append(f"kept (saving <= {config.reroute_min_saving_min:g} min)")

        status = (
            existing.status
            if existing is not None and existing.status != AssignmentStatus.ARRIVED
            else AssignmentStatus.ASSIGNED
        )
        results_by_victim[victim.id] = Assignment(
            victim_id=victim.id,
            ambulance_id=amb.id,
            hospital_id=chosen_hospital.id,
            eta_scene_min=eta_scene,
            drive_min=drive_min,
            queue_min=queue_min,
            total_min=total_min,
            reason="; ".join(reasons),
            trip_number=trip_number,
            status=status,
            call_hospital=call_hospital,
            loading_min=config.loading_time_min,
        )
        assigned_total[chosen_hospital.id] += 1
        if _is_head_injury(victim):
            assigned_head[chosen_hospital.id] += 1
        amb_trips[amb.id] = max(amb_trips.get(amb.id, 0), trip_number)
        amb_available_min[amb.id] = max(
            amb_available_min.get(amb.id, 0.0),
            round(eta_scene + config.loading_time_min + drive_min * 2.0, 2),
        )

    ordered = [results_by_victim[v.id] for v in incident.victims if v.id in results_by_victim]
    return ordered


class StateStore:
    """Thread-safe SQLite-backed state store with temporary hospital overrides."""

    def __init__(
        self,
        config: RuntimeConfig | None = None,
        *,
        hospitals_path: Path | str | None = None,
        ambulances_path: Path | str | None = None,
    ) -> None:
        self.config = config or RuntimeConfig.from_env()
        self._hospitals_path = Path(hospitals_path) if hospitals_path else DEFAULT_HOSPITALS_PATH
        self._ambulances_path = Path(ambulances_path) if ambulances_path else DEFAULT_AMBULANCES_PATH
        self._lock = threading.RLock()

        db_target = _parse_sqlite_path(self.config.database_url)
        if db_target != ":memory:":
            Path(db_target).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if db_target != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL;")

        # Load read-only seed hospitals and ambulances in memory (never written back to disk).
        self._seed_hospitals = self._load_seed_hospitals()
        self._seed_ambulances = self._load_seed_ambulances()

        self._init_schema()
        self._seed_ambulances_table()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _load_seed_hospitals(self) -> dict[str, Hospital]:
        raw = json.loads(self._hospitals_path.read_text(encoding="utf-8"))
        return {item["id"]: Hospital.model_validate(item) for item in raw}

    def _load_seed_ambulances(self) -> dict[str, Ambulance]:
        raw = json.loads(self._ambulances_path.read_text(encoding="utf-8"))
        return {item["id"]: Ambulance.model_validate(item) for item in raw}

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS victims (
                    id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hospital_overrides (
                    hospital_id TEXT PRIMARY KEY,
                    no_bay INTEGER NOT NULL DEFAULT 0,
                    no_bay_at TEXT,
                    ct_down INTEGER NOT NULL DEFAULT 0,
                    ct_down_at TEXT,
                    no_neuro INTEGER NOT NULL DEFAULT 0,
                    no_neuro_at TEXT,
                    unknown INTEGER NOT NULL DEFAULT 0,
                    unknown_at TEXT,
                    last_incident_id TEXT,
                    last_note TEXT,
                    updated_at TEXT NOT NULL,
                    er_load TEXT,
                    neuro_mode TEXT,
                    free_resus_bays_override INTEGER,
                    shift_updated_at TEXT
                );
                CREATE TABLE IF NOT EXISTS override_audit_log (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    hospital_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    incident_id TEXT,
                    actor_id TEXT,
                    note TEXT,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ambulances (
                    id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS assignments (
                    victim_id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            self._conn.commit()
            # Backwards-compatible column migration for pre-ADR-011 SQLite DB files.
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(hospital_overrides)").fetchall()
            }
            for col_name, col_type in (
                ("er_load", "TEXT"),
                ("neuro_mode", "TEXT"),
                ("free_resus_bays_override", "INTEGER"),
                ("shift_updated_at", "TEXT"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(
                        f"ALTER TABLE hospital_overrides ADD COLUMN {col_name} {col_type}"
                    )
            self._conn.commit()

    def _seed_ambulances_table(self) -> None:
        now_iso = utc_now().isoformat()
        with self._lock:
            for amb in self._seed_ambulances.values():
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO ambulances (id, payload_json, updated_at)
                    VALUES (?, ?, ?)
                    """,
                    (amb.id, amb.model_dump_json(), now_iso),
                )
            self._conn.commit()
            # Backwards-compatible column migration for pre-ADR-011 SQLite DB files.
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(hospital_overrides)").fetchall()
            }
            for col_name, col_type in (
                ("er_load", "TEXT"),
                ("neuro_mode", "TEXT"),
                ("free_resus_bays_override", "INTEGER"),
                ("shift_updated_at", "TEXT"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(
                        f"ALTER TABLE hospital_overrides ADD COLUMN {col_name} {col_type}"
                    )
            self._conn.commit()

    # --- Event Log ---

    def record_event(self, event: LiveEvent) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (event_json, created_at) VALUES (?, ?)",
                (event.model_dump_json(), event.timestamp.isoformat()),
            )
            self._conn.commit()
            # Backwards-compatible column migration for pre-ADR-011 SQLite DB files.
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(hospital_overrides)").fetchall()
            }
            for col_name, col_type in (
                ("er_load", "TEXT"),
                ("neuro_mode", "TEXT"),
                ("free_resus_bays_override", "INTEGER"),
                ("shift_updated_at", "TEXT"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(
                        f"ALTER TABLE hospital_overrides ADD COLUMN {col_name} {col_type}"
                    )
            self._conn.commit()

    def list_events(self, incident_id: str | None = None) -> list[LiveEvent]:
        with self._lock:
            rows = self._conn.execute("SELECT event_json FROM events ORDER BY seq ASC").fetchall()
        events = [LiveEvent.model_validate_json(row["event_json"]) for row in rows]
        if incident_id is not None:
            return [e for e in events if e.incident_id == incident_id]
        return events

    def record_override_audit(
        self,
        *,
        hospital_id: str,
        action: str,
        incident_id: str | None = None,
        actor_id: str | None = None,
        note: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        """Append an immutable entry to `override_audit_log` (anti-dumping accountability)."""
        now_iso = utc_now().isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO override_audit_log (
                    hospital_id, action, incident_id, actor_id, note, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    hospital_id,
                    action,
                    incident_id,
                    actor_id,
                    note,
                    json.dumps(payload or {}),
                    now_iso,
                ),
            )
            self._conn.commit()

    def list_override_audit(self, hospital_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if hospital_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM override_audit_log WHERE hospital_id = ? ORDER BY seq DESC",
                    (hospital_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM override_audit_log ORDER BY seq DESC"
                ).fetchall()
        return [
            {
                "seq": row["seq"],
                "hospital_id": row["hospital_id"],
                "action": row["action"],
                "incident_id": row["incident_id"],
                "actor_id": row["actor_id"],
                "note": row["note"],
                "payload": json.loads(row["payload_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def get_override_summary(self) -> dict[str, dict[str, int]]:
        """Return per-hospital counts of logged surge/fault/heartbeat actions."""
        summary: dict[str, dict[str, int]] = {}
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT hospital_id, action, COUNT(*) AS cnt
                FROM override_audit_log
                GROUP BY hospital_id, action
                """
            ).fetchall()
        for row in rows:
            hid = row["hospital_id"]
            summary.setdefault(hid, {})[row["action"]] = int(row["cnt"])
        return summary

    # --- Hospitals & Temporary Overrides (ADR-006 Option b) ---

    def _row_to_override(self, row: sqlite3.Row) -> HospitalOverride:
        keys = set(row.keys())
        return HospitalOverride(
            hospital_id=row["hospital_id"],
            no_bay=bool(row["no_bay"]),
            no_bay_at=row["no_bay_at"],
            ct_down=bool(row["ct_down"]),
            ct_down_at=row["ct_down_at"],
            no_neuro=bool(row["no_neuro"]),
            no_neuro_at=row["no_neuro_at"],
            unknown=bool(row["unknown"]),
            unknown_at=row["unknown_at"],
            last_incident_id=row["last_incident_id"],
            last_note=row["last_note"],
            updated_at=row["updated_at"],
            er_load=row["er_load"] if "er_load" in keys else None,
            neuro_mode=row["neuro_mode"] if "neuro_mode" in keys else None,
            free_resus_bays_override=(
                row["free_resus_bays_override"] if "free_resus_bays_override" in keys else None
            ),
            shift_updated_at=row["shift_updated_at"] if "shift_updated_at" in keys else None,
        )

    def get_hospital_override(self, hospital_id: str) -> HospitalOverride:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM hospital_overrides WHERE hospital_id = ?",
                (hospital_id,),
            ).fetchone()
        if row is None:
            return HospitalOverride(hospital_id=hospital_id)
        return self._row_to_override(row)

    def _save_override(self, ov: HospitalOverride) -> HospitalOverride:
        now_iso = utc_now().isoformat()
        saved = HospitalOverride(
            hospital_id=ov.hospital_id,
            no_bay=ov.no_bay,
            no_bay_at=ov.no_bay_at,
            ct_down=ov.ct_down,
            ct_down_at=ov.ct_down_at,
            no_neuro=ov.no_neuro,
            no_neuro_at=ov.no_neuro_at,
            unknown=ov.unknown,
            unknown_at=ov.unknown_at,
            last_incident_id=ov.last_incident_id,
            last_note=ov.last_note,
            updated_at=now_iso,
            er_load=ov.er_load,
            neuro_mode=ov.neuro_mode,
            free_resus_bays_override=ov.free_resus_bays_override,
            shift_updated_at=ov.shift_updated_at,
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO hospital_overrides (
                    hospital_id, no_bay, no_bay_at, ct_down, ct_down_at,
                    no_neuro, no_neuro_at, unknown, unknown_at,
                    last_incident_id, last_note, updated_at,
                    er_load, neuro_mode, free_resus_bays_override, shift_updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(hospital_id) DO UPDATE SET
                    no_bay=excluded.no_bay,
                    no_bay_at=excluded.no_bay_at,
                    ct_down=excluded.ct_down,
                    ct_down_at=excluded.ct_down_at,
                    no_neuro=excluded.no_neuro,
                    no_neuro_at=excluded.no_neuro_at,
                    unknown=excluded.unknown,
                    unknown_at=excluded.unknown_at,
                    last_incident_id=excluded.last_incident_id,
                    last_note=excluded.last_note,
                    updated_at=excluded.updated_at,
                    er_load=excluded.er_load,
                    neuro_mode=excluded.neuro_mode,
                    free_resus_bays_override=excluded.free_resus_bays_override,
                    shift_updated_at=excluded.shift_updated_at
                """,
                (
                    saved.hospital_id,
                    int(saved.no_bay),
                    saved.no_bay_at,
                    int(saved.ct_down),
                    saved.ct_down_at,
                    int(saved.no_neuro),
                    saved.no_neuro_at,
                    int(saved.unknown),
                    saved.unknown_at,
                    saved.last_incident_id,
                    saved.last_note,
                    saved.updated_at,
                    saved.er_load,
                    saved.neuro_mode,
                    saved.free_resus_bays_override,
                    saved.shift_updated_at,
                ),
            )
            self._conn.commit()
            # Backwards-compatible column migration for pre-ADR-011 SQLite DB files.
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(hospital_overrides)").fetchall()
            }
            for col_name, col_type in (
                ("er_load", "TEXT"),
                ("neuro_mode", "TEXT"),
                ("free_resus_bays_override", "INTEGER"),
                ("shift_updated_at", "TEXT"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(
                        f"ALTER TABLE hospital_overrides ADD COLUMN {col_name} {col_type}"
                    )
            self._conn.commit()
        return saved

    def _apply_override(self, seed: Hospital, ov: HospitalOverride) -> Hospital:
        caps = list(seed.capabilities)
        free_bays = seed.free_resus_bays
        ct_available = seed.ct_available
        status = seed.status
        updated_at = seed.updated_at

        if ov.free_resus_bays_override is not None:
            free_bays = ov.free_resus_bays_override
        if ov.no_bay:
            free_bays = 0
            status = HospitalStatus.DIVERT
        if ov.unknown:
            status = HospitalStatus.UNKNOWN
        if ov.ct_down:
            ct_available = False
        if ov.no_neuro:
            caps = [c for c in caps if c != "neuro"]
        if ov.updated_at:
            updated_at = datetime.fromisoformat(ov.updated_at)

        er_load = ERLoad(ov.er_load) if ov.er_load else (
            ERLoad.RED if ov.no_bay else ERLoad.GREEN
        )
        neuro_mode = (
            NeuroMode(ov.neuro_mode)
            if ov.neuro_mode
            else (NeuroMode.IN_HOUSE if "neuro" in caps else NeuroMode.UNAVAILABLE)
        )
        shift_updated_at = (
            datetime.fromisoformat(ov.shift_updated_at) if ov.shift_updated_at else None
        )

        return Hospital(
            id=seed.id,
            name=seed.name,
            lat=seed.lat,
            lng=seed.lng,
            capabilities=caps,
            free_resus_bays=free_bays,
            ct_available=ct_available,
            designated=seed.designated,
            status=status,
            updated_at=updated_at,
            simulated=seed.simulated,
            source_url=seed.source_url,
            source_date=seed.source_date,
            er_load=er_load,
            neuro_mode=neuro_mode,
            shift_updated_at=shift_updated_at,
        )

    def list_hospitals(self) -> list[Hospital]:
        result: list[Hospital] = []
        with self._lock:
            for hospital_id in sorted(self._seed_hospitals.keys()):
                ov = self.get_hospital_override(hospital_id)
                result.append(self._apply_override(self._seed_hospitals[hospital_id], ov))
        return result

    def get_hospital(self, hospital_id: str) -> Hospital:
        seed = self._seed_hospitals.get(hospital_id)
        if seed is None:
            raise KeyError(f"Hospital '{hospital_id}' not found.")
        return self._apply_override(seed, self.get_hospital_override(hospital_id))

    def apply_hospital_action(
        self,
        hospital_id: str,
        action: HospitalRespondAction,
        incident_id: str,
        note: str | None = None,
        actor_id: str | None = None,
    ) -> tuple[Hospital, HospitalOverride]:
        """Apply temporary override per ADR-006 Option (b). Never mutates seed JSON.

        - `ACCEPT`: clears ONLY `no_bay` and `unknown`; preserves `ct_down` and `no_neuro`.
        - `NO_BAY`: sets `no_bay=True` (`free_resus_bays=0`, `status=DIVERT`, `er_load=RED`).
        - `CT_DOWN`: sets `ct_down=True` (`ct_available=False`).
        - `NO_NEURO`: sets `no_neuro=True` (removes `neuro` from effective capabilities).
        """
        seed = self._seed_hospitals.get(hospital_id)
        if seed is None:
            raise KeyError(f"Hospital '{hospital_id}' not found.")

        now_iso = utc_now().isoformat()
        with self._lock:
            cur = self.get_hospital_override(hospital_id)
            no_bay, no_bay_at = cur.no_bay, cur.no_bay_at
            ct_down, ct_down_at = cur.ct_down, cur.ct_down_at
            no_neuro, no_neuro_at = cur.no_neuro, cur.no_neuro_at
            unknown, unknown_at = cur.unknown, cur.unknown_at
            er_load = cur.er_load
            neuro_mode = cur.neuro_mode

            if action == HospitalRespondAction.ACCEPT:
                # ADR-006 Option (b): clear only NO_BAY and UNKNOWN; keep CT_DOWN/NO_NEURO.
                no_bay, no_bay_at = False, None
                unknown, unknown_at = False, None
                er_load = ERLoad.GREEN.value
            elif action == HospitalRespondAction.NO_BAY:
                no_bay, no_bay_at = True, now_iso
                unknown, unknown_at = False, None
                er_load = ERLoad.RED.value
            elif action == HospitalRespondAction.CT_DOWN:
                ct_down, ct_down_at = True, now_iso
                unknown, unknown_at = False, None
            elif action == HospitalRespondAction.NO_NEURO:
                no_neuro, no_neuro_at = True, now_iso
                unknown, unknown_at = False, None
                neuro_mode = NeuroMode.UNAVAILABLE.value

            ov = self._save_override(
                HospitalOverride(
                    hospital_id=hospital_id,
                    no_bay=no_bay,
                    no_bay_at=no_bay_at,
                    ct_down=ct_down,
                    ct_down_at=ct_down_at,
                    no_neuro=no_neuro,
                    no_neuro_at=no_neuro_at,
                    unknown=unknown,
                    unknown_at=unknown_at,
                    last_incident_id=incident_id,
                    last_note=note,
                    er_load=er_load,
                    neuro_mode=neuro_mode,
                    free_resus_bays_override=cur.free_resus_bays_override,
                    shift_updated_at=cur.shift_updated_at,
                )
            )
            self.record_override_audit(
                hospital_id=hospital_id,
                action=action.value,
                incident_id=incident_id,
                actor_id=actor_id,
                note=note,
                payload={"override": ov.to_dict()},
            )
            return self._apply_override(seed, ov), ov

    def apply_shift_heartbeat(
        self,
        hospital_id: str,
        req: HospitalHeartbeatRequest,
    ) -> tuple[Hospital, HospitalOverride]:
        """Record a 6-8 hr Shift Readiness Heartbeat (ADR-011) and append audit log."""
        seed = self._seed_hospitals.get(hospital_id)
        if seed is None:
            raise KeyError(f"Hospital '{hospital_id}' not found.")

        now_iso = utc_now().isoformat()
        with self._lock:
            cur = self.get_hospital_override(hospital_id)
            no_bay = req.er_load == ERLoad.RED
            ct_down = not req.ct_available
            no_neuro = req.neuro_mode == NeuroMode.UNAVAILABLE
            ov = self._save_override(
                HospitalOverride(
                    hospital_id=hospital_id,
                    no_bay=no_bay,
                    no_bay_at=now_iso if no_bay else None,
                    ct_down=ct_down,
                    ct_down_at=now_iso if ct_down else None,
                    no_neuro=no_neuro,
                    no_neuro_at=now_iso if no_neuro else None,
                    unknown=False,
                    unknown_at=None,
                    last_incident_id=cur.last_incident_id,
                    last_note=req.note or "shift_heartbeat",
                    er_load=req.er_load.value,
                    neuro_mode=req.neuro_mode.value,
                    free_resus_bays_override=(
                        req.free_resus_bays
                        if req.free_resus_bays is not None
                        else cur.free_resus_bays_override
                    ),
                    shift_updated_at=now_iso,
                )
            )
            self.record_override_audit(
                hospital_id=hospital_id,
                action="SHIFT_HEARTBEAT",
                incident_id=None,
                actor_id=req.actor_id,
                note=req.note or "shift_heartbeat",
                payload={
                    "er_load": req.er_load.value,
                    "ct_available": req.ct_available,
                    "neuro_mode": req.neuro_mode.value,
                    "free_resus_bays": req.free_resus_bays,
                },
            )
            return self._apply_override(seed, ov), ov

    def mark_hospital_unknown(
        self,
        hospital_id: str,
        incident_id: str,
        note: str = "No response within 45s — call hospital",
    ) -> tuple[Hospital, HospitalOverride]:
        """Mark silent hospital UNKNOWN (never FULL), preserving known CT_DOWN/NO_NEURO."""
        seed = self._seed_hospitals.get(hospital_id)
        if seed is None:
            raise KeyError(f"Hospital '{hospital_id}' not found.")

        now_iso = utc_now().isoformat()
        with self._lock:
            cur = self.get_hospital_override(hospital_id)
            ov = self._save_override(
                HospitalOverride(
                    hospital_id=hospital_id,
                    no_bay=cur.no_bay,
                    no_bay_at=cur.no_bay_at,
                    ct_down=cur.ct_down,
                    ct_down_at=cur.ct_down_at,
                    no_neuro=cur.no_neuro,
                    no_neuro_at=cur.no_neuro_at,
                    unknown=True,
                    unknown_at=now_iso,
                    last_incident_id=incident_id,
                    last_note=note,
                    er_load=cur.er_load,
                    neuro_mode=cur.neuro_mode,
                    free_resus_bays_override=cur.free_resus_bays_override,
                    shift_updated_at=cur.shift_updated_at,
                )
            )
            self.record_override_audit(
                hospital_id=hospital_id,
                action="UNKNOWN",
                incident_id=incident_id,
                actor_id="watchdog",
                note=note,
                payload={"unknown": True},
            )
            return self._apply_override(seed, ov), ov

    def clear_hospital_override(
        self,
        hospital_id: str,
        *,
        fields: set[str] | None = None,
    ) -> tuple[Hospital, HospitalOverride]:
        """Explicitly clear specific override flags (or all when `fields is None`)."""
        seed = self._seed_hospitals.get(hospital_id)
        if seed is None:
            raise KeyError(f"Hospital '{hospital_id}' not found.")

        to_clear = fields if fields is not None else {"no_bay", "ct_down", "no_neuro", "unknown"}
        with self._lock:
            cur = self.get_hospital_override(hospital_id)
            ov = self._save_override(
                HospitalOverride(
                    hospital_id=hospital_id,
                    no_bay=False if "no_bay" in to_clear else cur.no_bay,
                    no_bay_at=None if "no_bay" in to_clear else cur.no_bay_at,
                    ct_down=False if "ct_down" in to_clear else cur.ct_down,
                    ct_down_at=None if "ct_down" in to_clear else cur.ct_down_at,
                    no_neuro=False if "no_neuro" in to_clear else cur.no_neuro,
                    no_neuro_at=None if "no_neuro" in to_clear else cur.no_neuro_at,
                    unknown=False if "unknown" in to_clear else cur.unknown,
                    unknown_at=None if "unknown" in to_clear else cur.unknown_at,
                    last_incident_id=cur.last_incident_id,
                    last_note="explicit_reset",
                )
            )
            return self._apply_override(seed, ov), ov

    # --- Ambulances ---

    def list_ambulances(self) -> list[Ambulance]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM ambulances ORDER BY id ASC"
            ).fetchall()
        return [Ambulance.model_validate_json(row["payload_json"]) for row in rows]

    def get_ambulance(self, ambulance_id: str) -> Ambulance:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM ambulances WHERE id = ?",
                (ambulance_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Ambulance '{ambulance_id}' not found.")
        return Ambulance.model_validate_json(row["payload_json"])

    def update_ambulance_status(
        self,
        ambulance_id: str,
        req: AmbulanceStatusRequest,
    ) -> tuple[Ambulance, Assignment | None]:
        """Update ambulance position/availability and linked assignment status."""
        with self._lock:
            amb = self.get_ambulance(ambulance_id)
            updated_amb = amb.model_copy(
                update={
                    "lat": req.lat if req.lat is not None else amb.lat,
                    "lng": req.lng if req.lng is not None else amb.lng,
                    "available_at": req.available_at if req.available_at is not None else amb.available_at,
                }
            )
            now_iso = utc_now().isoformat()
            self._conn.execute(
                "UPDATE ambulances SET payload_json = ?, updated_at = ? WHERE id = ?",
                (updated_amb.model_dump_json(), now_iso, ambulance_id),
            )

            target_row: sqlite3.Row | None = None
            if req.victim_id is not None:
                target_row = self._conn.execute(
                    "SELECT incident_id, payload_json FROM assignments WHERE victim_id = ?",
                    (req.victim_id,),
                ).fetchone()
            else:
                rows = self._conn.execute(
                    "SELECT incident_id, payload_json FROM assignments ORDER BY updated_at DESC"
                ).fetchall()
                for row in rows:
                    a = Assignment.model_validate_json(row["payload_json"])
                    if a.ambulance_id == ambulance_id:
                        target_row = row
                        break

            updated_assignment: Assignment | None = None
            if target_row is not None:
                current_assignment = Assignment.model_validate_json(target_row["payload_json"])
                if current_assignment.ambulance_id != ambulance_id:
                    raise ValueError(
                        f"Victim '{current_assignment.victim_id}' is assigned to "
                        f"'{current_assignment.ambulance_id}', not '{ambulance_id}'."
                    )
                if (
                    current_assignment.status == AssignmentStatus.ARRIVED
                    and req.status != AssignmentStatus.ARRIVED
                ):
                    raise RuntimeError(
                        f"Assignment for victim '{current_assignment.victim_id}' is ARRIVED and cannot revert."
                    )
                eta_rem = (
                    req.eta_hospital_remaining_min
                    if req.eta_hospital_remaining_min is not None
                    else current_assignment.eta_hospital_remaining_min
                )
                route_locked = req.status == AssignmentStatus.ARRIVED or (
                    req.status == AssignmentStatus.EN_ROUTE_HOSPITAL
                    and eta_rem is not None
                    and eta_rem < self.config.route_lock_min
                )
                updated_assignment = current_assignment.model_copy(
                    update={
                        "status": req.status,
                        "eta_hospital_remaining_min": eta_rem,
                        "route_locked": route_locked,
                    }
                )
                self._conn.execute(
                    "UPDATE assignments SET payload_json = ?, updated_at = ? WHERE victim_id = ?",
                    (updated_assignment.model_dump_json(), now_iso, updated_assignment.victim_id),
                )
            self._conn.commit()
            # Backwards-compatible column migration for pre-ADR-011 SQLite DB files.
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(hospital_overrides)").fetchall()
            }
            for col_name, col_type in (
                ("er_load", "TEXT"),
                ("neuro_mode", "TEXT"),
                ("free_resus_bays_override", "INTEGER"),
                ("shift_updated_at", "TEXT"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(
                        f"ALTER TABLE hospital_overrides ADD COLUMN {col_name} {col_type}"
                    )
            self._conn.commit()
            return updated_amb, updated_assignment

    # --- Incidents, Victims & Assignments ---

    def create_incident_from_intake(
        self,
        report: IntakeReport,
        *,
        incident_id: str | None = None,
    ) -> Incident:
        """Persist a new Incident and provisional Victims from an IntakeReport."""
        inc_id = incident_id or f"INC-{uuid.uuid4().hex[:8].upper()}"
        victims: list[Victim] = []

        for idx, obs in enumerate(report.observations, start=1):
            local_label = obs.label.strip() if obs.label.strip() else f"V{idx}"
            vid = f"{inc_id}-{local_label}"
            victims.append(_victim_from_observation(vid, obs))

        # Ensure victim list matches reported victim_count with safe unknown-vital defaults.
        next_idx = len(victims) + 1
        while len(victims) < report.victim_count:
            vid = f"{inc_id}-V{next_idx}"
            victims.append(
                _stub_triage_victim(
                    victim_id=vid,
                    injury_tags=[],
                    triage_source=TriageSource.BYSTANDER,
                )
            )
            next_idx += 1

        incident = Incident(
            id=inc_id,
            lat=report.lat,
            lng=report.lng,
            reported_at=report.reported_at,
            victim_count=max(report.victim_count, len(victims)),
            victims=victims,
            hazards=list(report.hazards),
            confidence=report.confidence,
            status=IncidentStatus.ACTIVE,
            report_count=1,
            count_conflict=False,
            parent_incident_id=None,
            direction=report.direction,
        )
        now_iso = utc_now().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO incidents (id, payload_json, updated_at) VALUES (?, ?, ?)",
                (incident.id, incident.model_dump_json(), now_iso),
            )
            for victim in incident.victims:
                self._conn.execute(
                    "INSERT INTO victims (id, incident_id, payload_json, updated_at) VALUES (?, ?, ?, ?)",
                    (victim.id, incident.id, victim.model_dump_json(), now_iso),
                )
            self._conn.commit()
            # Backwards-compatible column migration for pre-ADR-011 SQLite DB files.
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(hospital_overrides)").fetchall()
            }
            for col_name, col_type in (
                ("er_load", "TEXT"),
                ("neuro_mode", "TEXT"),
                ("free_resus_bays_override", "INTEGER"),
                ("shift_updated_at", "TEXT"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(
                        f"ALTER TABLE hospital_overrides ADD COLUMN {col_name} {col_type}"
                    )
            self._conn.commit()
        return incident

    def list_incidents(self) -> list[Incident]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM incidents ORDER BY updated_at DESC"
            ).fetchall()
        return [Incident.model_validate_json(row["payload_json"]) for row in rows]

    def get_incident(self, incident_id: str) -> Incident:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM incidents WHERE id = ?",
                (incident_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Incident '{incident_id}' not found.")
        return Incident.model_validate_json(row["payload_json"])

    def get_assignments(self, incident_id: str) -> list[Assignment]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM assignments WHERE incident_id = ? ORDER BY victim_id ASC",
                (incident_id,),
            ).fetchall()
        return [Assignment.model_validate_json(row["payload_json"]) for row in rows]

    def replace_assignments(self, incident_id: str, assignments: list[Assignment]) -> None:
        now_iso = utc_now().isoformat()
        with self._lock:
            self._conn.execute("DELETE FROM assignments WHERE incident_id = ?", (incident_id,))
            for a in assignments:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO assignments (victim_id, incident_id, payload_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (a.victim_id, incident_id, a.model_dump_json(), now_iso),
                )
            self._conn.commit()
            # Backwards-compatible column migration for pre-ADR-011 SQLite DB files.
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(hospital_overrides)").fetchall()
            }
            for col_name, col_type in (
                ("er_load", "TEXT"),
                ("neuro_mode", "TEXT"),
                ("free_resus_bays_override", "INTEGER"),
                ("shift_updated_at", "TEXT"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(
                        f"ALTER TABLE hospital_overrides ADD COLUMN {col_name} {col_type}"
                    )
            self._conn.commit()

    def update_victim_triage(
        self,
        victim_id: str,
        req: TriageUpdateRequest,
    ) -> tuple[Victim, Incident]:
        """Update victim START vitals and recompute priority via triage stub (PARAMEDIC overrides)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT incident_id, payload_json FROM victims WHERE id = ?",
                (victim_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Victim '{victim_id}' not found.")
            incident_id = row["incident_id"]
            existing = Victim.model_validate_json(row["payload_json"])
            incident = self.get_incident(incident_id)

            tags = req.injury_tags if req.injury_tags is not None else existing.injury_tags
            updated = _stub_triage_victim(
                victim_id=existing.id,
                injury_tags=tags,
                triage_source=req.triage_source,
                can_walk=req.can_walk if req.can_walk is not None else existing.can_walk,
                breathing_after_airway=(
                    req.breathing_after_airway
                    if req.breathing_after_airway is not None
                    else existing.breathing_after_airway
                ),
                resp_rate=req.resp_rate if req.resp_rate is not None else existing.resp_rate,
                radial_pulse_present=(
                    req.radial_pulse_present
                    if req.radial_pulse_present is not None
                    else existing.radial_pulse_present
                ),
                cap_refill_gt_2s=(
                    req.cap_refill_gt_2s
                    if req.cap_refill_gt_2s is not None
                    else existing.cap_refill_gt_2s
                ),
                obeys_commands=(
                    req.obeys_commands if req.obeys_commands is not None else existing.obeys_commands
                ),
                airway_compromised=(
                    req.airway_compromised
                    if req.airway_compromised is not None
                    else existing.airway_compromised
                ),
                uncontrolled_bleeding=(
                    req.uncontrolled_bleeding
                    if req.uncontrolled_bleeding is not None
                    else existing.uncontrolled_bleeding
                ),
            )
            updated_victims = [updated if v.id == victim_id else v for v in incident.victims]
            updated_incident = incident.model_copy(update={"victims": updated_victims})
            now_iso = utc_now().isoformat()

            self._conn.execute(
                "UPDATE victims SET payload_json = ?, updated_at = ? WHERE id = ?",
                (updated.model_dump_json(), now_iso, victim_id),
            )
            self._conn.execute(
                "UPDATE incidents SET payload_json = ?, updated_at = ? WHERE id = ?",
                (updated_incident.model_dump_json(), now_iso, incident_id),
            )
            self._conn.commit()
            # Backwards-compatible column migration for pre-ADR-011 SQLite DB files.
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(hospital_overrides)").fetchall()
            }
            for col_name, col_type in (
                ("er_load", "TEXT"),
                ("neuro_mode", "TEXT"),
                ("free_resus_bays_override", "INTEGER"),
                ("shift_updated_at", "TEXT"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(
                        f"ALTER TABLE hospital_overrides ADD COLUMN {col_name} {col_type}"
                    )
            self._conn.commit()
            return updated, updated_incident

    def reoptimize_incident(
        self,
        incident_id: str,
        *,
        optimizer_fn: OptimizerFn | None = None,
        force_reevaluate_victims: set[str] | None = None,
    ) -> tuple[Incident, list[Assignment], list[str]]:
        """Run optimizer (stub until T04) and return `(incident, new_assignments, rerouted_victims)`."""
        fn = optimizer_fn or stub_optimize
        with self._lock:
            incident = self.get_incident(incident_id)
            hospitals = self.list_hospitals()
            ambulances = self.list_ambulances()
            previous = self.get_assignments(incident_id)
            prev_by_victim = {a.victim_id: a.hospital_id for a in previous}

            new_assignments = fn(
                incident,
                hospitals,
                ambulances,
                previous,
                self.config,
                force_reevaluate_victims or set(),
            )
            rerouted = [
                a.victim_id
                for a in new_assignments
                if a.victim_id in prev_by_victim and prev_by_victim[a.victim_id] != a.hospital_id
            ]
            self.replace_assignments(incident_id, new_assignments)
            return incident, new_assignments, rerouted


def seed_file_fresh_timestamp() -> datetime:
    """Helper returning UTC timestamp shifted safely for mock scenarios."""
    return utc_now() + timedelta(seconds=0)
