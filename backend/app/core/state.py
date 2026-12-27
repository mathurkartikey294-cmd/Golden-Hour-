"""SQLite state store, temporary hospital overrides, dedup, split, and road jams (T05, T07).

Owner: Pushpit.
Rules:
- Never modify seed registry files (`data/hospitals.json`, `data/ambulances.json`).
- Temporary hospital overrides follow ADR-006 Option (b):
  * `ACCEPT` clears ONLY `no_bay` and `unknown`.
  * `ct_down` and `no_neuro` persist until an explicit reset (`clear_hospital_override`).
- Silent hospitals are marked `UNKNOWN` (never `FULL`).
- `ARRIVED` assignments are never rerouted.
- Never add up victim counts from different callers; keep max and flag conflicts (Rule 9).
- Uses real `T03` (`backend.app.core.triage`) and `T04` (`backend.app.core.optimizer`).
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from backend.app.core.dedup import find_matching_incident, merge_report_into_incident
from backend.app.core.optimizer import optimize as default_optimize
from backend.app.core.optimizer import optimize_incident
from backend.app.core.triage import apply_triage_update, triage_observation, triage_victim
from contracts.schemas import (
    Ambulance,
    AmbulanceStatusRequest,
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
    SplitIncidentRequest,
    TriageSource,
    TriageUpdateRequest,
    Victim,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_HOSPITALS_PATH = REPO_ROOT / "data" / "hospitals.json"
DEFAULT_AMBULANCES_PATH = REPO_ROOT / "data" / "ambulances.json"
_GLOBAL_JAM_INCIDENT_KEY = "*"
# Kept aligned with `backend.app.core.routing` defaults (checked by test_routing.py).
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
    dedup_radius_m: float = 250.0
    dedup_window_sec: float = 120.0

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
            dedup_radius_m=_env_float("DEDUP_RADIUS_M", 250.0),
            dedup_window_sec=_env_float("DEDUP_WINDOW_SEC", 120.0),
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


def _next_unique_victim_id(incident_id: str, existing_ids: set[str], start_index: int) -> str:
    idx = start_index
    while True:
        candidate = f"{incident_id}-V{idx}"
        if candidate not in existing_ids:
            existing_ids.add(candidate)
            return candidate
        idx += 1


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

    def reset_demo_state(self, *, actor_id: str = "demo_reset") -> dict[str, int]:
        """Reset all runtime SQLite tables back to clean seed state (never edits seed JSON)."""
        now_iso = utc_now().isoformat()
        with self._lock:
            for table in (
                "assignments",
                "victims",
                "incidents",
                "hospital_overrides",
                "road_jams",
                "events",
                "override_audit_log",
                "ambulances",
            ):
                self._conn.execute(f"DELETE FROM {table}")
            for amb in self._seed_ambulances.values():
                self._conn.execute(
                    """
                    INSERT INTO ambulances (id, payload_json, updated_at)
                    VALUES (?, ?, ?)
                    """,
                    (amb.id, amb.model_dump_json(), now_iso),
                )
            self._conn.commit()
            self.record_override_audit(
                hospital_id="SYSTEM",
                action="DEMO_RESET",
                incident_id=None,
                actor_id=actor_id,
                note="reset_demo_state",
            )
            return {
                "hospitals": len(self._seed_hospitals),
                "ambulances": len(self._seed_ambulances),
            }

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
                CREATE TABLE IF NOT EXISTS road_jams (
                    incident_id TEXT NOT NULL,
                    hospital_id TEXT NOT NULL,
                    extra_min REAL NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (incident_id, hospital_id)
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

    # --- Event Log & Audit Log ---

    def record_event(self, event: LiveEvent) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (event_json, created_at) VALUES (?, ?)",
                (event.model_dump_json(), event.timestamp.isoformat()),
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

    # --- Road Jam Overrides (T07 Chaos) ---

    def set_road_jam(
        self,
        hospital_id: str,
        extra_min: float,
        *,
        incident_id: str | None = None,
    ) -> None:
        """Persist a simulated road-jam delay for a hospital (optionally scoped to an incident)."""
        if hospital_id not in self._seed_hospitals:
            raise KeyError(f"Hospital '{hospital_id}' not found.")
        if extra_min < 0:
            raise ValueError("road_jam_extra_min must be >= 0.")

        inc_key = incident_id if incident_id is not None else _GLOBAL_JAM_INCIDENT_KEY
        now_iso = utc_now().isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO road_jams (incident_id, hospital_id, extra_min, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(incident_id, hospital_id) DO UPDATE SET
                    extra_min=excluded.extra_min,
                    updated_at=excluded.updated_at
                """,
                (inc_key, hospital_id, float(extra_min), now_iso),
            )
            self._conn.commit()

    def clear_road_jam(
        self,
        hospital_id: str,
        *,
        incident_id: str | None = None,
    ) -> None:
        inc_key = incident_id if incident_id is not None else _GLOBAL_JAM_INCIDENT_KEY
        with self._lock:
            self._conn.execute(
                "DELETE FROM road_jams WHERE incident_id = ? AND hospital_id = ?",
                (inc_key, hospital_id),
            )
            self._conn.commit()

    def get_road_jam_overrides(self, incident_id: str) -> dict[str | tuple[str, str], float]:
        """Return `JamOverrideMap` matching `routing.py` precedence (incident pair > global)."""
        overrides: dict[str | tuple[str, str], float] = {}
        with self._lock:
            rows = self._conn.execute(
                "SELECT incident_id, hospital_id, extra_min FROM road_jams WHERE incident_id IN (?, ?)",
                (_GLOBAL_JAM_INCIDENT_KEY, incident_id),
            ).fetchall()
        for row in rows:
            if row["incident_id"] == _GLOBAL_JAM_INCIDENT_KEY:
                overrides[row["hospital_id"]] = float(row["extra_min"])
            else:
                overrides[(row["incident_id"], row["hospital_id"])] = float(row["extra_min"])
        return overrides

    def list_road_jams(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT incident_id, hospital_id, extra_min, updated_at FROM road_jams ORDER BY updated_at DESC"
            ).fetchall()
        return [
            {
                "incident_id": None if row["incident_id"] == _GLOBAL_JAM_INCIDENT_KEY else row["incident_id"],
                "hospital_id": row["hospital_id"],
                "extra_min": float(row["extra_min"]),
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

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
            if ov.neuro_mode and ("neuro" in caps or ov.neuro_mode == NeuroMode.UNAVAILABLE.value)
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

            free_bays_override = cur.free_resus_bays_override
            if action == HospitalRespondAction.ACCEPT:
                # ADR-006 Option (b): clear only NO_BAY and UNKNOWN; keep CT_DOWN/NO_NEURO.
                no_bay, no_bay_at = False, None
                unknown, unknown_at = False, None
                er_load = ERLoad.GREEN.value
                if free_bays_override == 0:
                    free_bays_override = None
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
                    free_resus_bays_override=free_bays_override,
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
            provided = req.model_fields_set
            # Partial heartbeats must not silently wipe active CT_DOWN / NO_NEURO / NO_BAY overrides.
            if "er_load" in provided:
                er_load = req.er_load.value
                no_bay = req.er_load == ERLoad.RED
                no_bay_at = now_iso if no_bay else None
            else:
                er_load = cur.er_load
                no_bay = cur.no_bay
                no_bay_at = cur.no_bay_at

            if "ct_available" in provided:
                ct_down = not req.ct_available
                ct_down_at = now_iso if ct_down else None
            else:
                ct_down = cur.ct_down
                ct_down_at = cur.ct_down_at

            if "neuro_mode" in provided:
                neuro_mode = req.neuro_mode.value
                no_neuro = req.neuro_mode == NeuroMode.UNAVAILABLE
                no_neuro_at = now_iso if no_neuro else None
            else:
                neuro_mode = cur.neuro_mode
                no_neuro = cur.no_neuro
                no_neuro_at = cur.no_neuro_at

            ov = self._save_override(
                HospitalOverride(
                    hospital_id=hospital_id,
                    no_bay=no_bay,
                    no_bay_at=no_bay_at,
                    ct_down=ct_down,
                    ct_down_at=ct_down_at,
                    no_neuro=no_neuro,
                    no_neuro_at=no_neuro_at,
                    unknown=False,
                    unknown_at=None,
                    last_incident_id=cur.last_incident_id,
                    last_note=req.note or "shift_heartbeat",
                    er_load=er_load,
                    neuro_mode=neuro_mode,
                    free_resus_bays_override=(
                        req.free_resus_bays
                        if "free_resus_bays" in provided and req.free_resus_bays is not None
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
                    "er_load": er_load,
                    "ct_available": not ct_down,
                    "neuro_mode": neuro_mode,
                    "free_resus_bays": req.free_resus_bays,
                    "fields_set": sorted(provided),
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
                    er_load=ERLoad.GREEN.value if "no_bay" in to_clear else cur.er_load,
                    neuro_mode=None if "no_neuro" in to_clear else cur.neuro_mode,
                    free_resus_bays_override=(
                        None if fields is None else cur.free_resus_bays_override
                    ),
                    shift_updated_at=cur.shift_updated_at,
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
            try:
                amb = self.get_ambulance(ambulance_id)
                updated_amb = amb.model_copy(
                    update={
                        "lat": req.lat if req.lat is not None else amb.lat,
                        "lng": req.lng if req.lng is not None else amb.lng,
                        "available_at": req.available_at if req.available_at is not None else amb.available_at,
                    }
                )
                now_iso = utc_now().isoformat()

                target_row: sqlite3.Row | None = None
                if req.victim_id is not None:
                    target_row = self._conn.execute(
                        "SELECT incident_id, payload_json FROM assignments WHERE victim_id = ?",
                        (req.victim_id,),
                    ).fetchone()
                    if target_row is None:
                        raise KeyError(f"Assignment for victim '{req.victim_id}' not found.")
                else:
                    rows = self._conn.execute(
                        "SELECT incident_id, payload_json FROM assignments ORDER BY updated_at DESC"
                    ).fetchall()
                    active_matches: list[tuple[int, sqlite3.Row]] = []
                    arrived_matches: list[tuple[int, sqlite3.Row]] = []
                    for row in rows:
                        a = Assignment.model_validate_json(row["payload_json"])
                        if a.ambulance_id == ambulance_id:
                            if a.status == AssignmentStatus.ARRIVED:
                                arrived_matches.append((a.trip_number, row))
                            else:
                                active_matches.append((a.trip_number, row))
                    if active_matches:
                        active_matches.sort(key=lambda pair: pair[0])
                        target_row = active_matches[0][1]
                    elif arrived_matches:
                        arrived_matches.sort(key=lambda pair: pair[0], reverse=True)
                        target_row = arrived_matches[0][1]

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
                    route_locked = (
                        bool(current_assignment.route_locked)
                        or req.status == AssignmentStatus.ARRIVED
                        or (
                            req.status == AssignmentStatus.EN_ROUTE_HOSPITAL
                            and eta_rem is not None
                            and eta_rem < self.config.route_lock_min
                        )
                    )
                    updated_assignment = current_assignment.model_copy(
                        update={
                            "status": req.status,
                            "eta_hospital_remaining_min": eta_rem,
                            "route_locked": route_locked,
                        }
                    )

                self._conn.execute(
                    "UPDATE ambulances SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (updated_amb.model_dump_json(), now_iso, ambulance_id),
                )
                if updated_assignment is not None:
                    self._conn.execute(
                        "UPDATE assignments SET payload_json = ?, updated_at = ? WHERE victim_id = ?",
                        (updated_assignment.model_dump_json(), now_iso, updated_assignment.victim_id),
                    )
                self._conn.commit()
                return updated_amb, updated_assignment
            except Exception:
                self._conn.rollback()
                raise

    # --- Incidents, Dedup, Split, Victims & Assignments ---

    def create_incident_from_intake(
        self,
        report: IntakeReport,
        *,
        incident_id: str | None = None,
    ) -> Incident:
        """Persist a new Incident and provisional Victims triaged by `T03`."""
        inc_id = incident_id or f"INC-{uuid.uuid4().hex[:8].upper()}"
        victims: list[Victim] = []
        used_ids: set[str] = set()

        for idx, obs in enumerate(report.observations, start=1):
            local_label = obs.label.strip() if obs.label.strip() else f"V{idx}"
            vid = f"{inc_id}-{local_label}"
            if vid in used_ids:
                vid = _next_unique_victim_id(inc_id, used_ids, idx)
            else:
                used_ids.add(vid)
            victims.append(triage_observation(vid, obs))

        # Ensure victim list matches reported victim_count with safe unknown-vital defaults.
        next_idx = len(victims) + 1
        while len(victims) < report.victim_count:
            vid = _next_unique_victim_id(inc_id, used_ids, next_idx)
            victims.append(
                triage_victim(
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
        return incident

    def ingest_intake(
        self,
        report: IntakeReport,
        *,
        incident_id: str | None = None,
    ) -> tuple[Incident, bool]:
        """Ingest an IntakeReport with carriageway-aware deduplication (Rule 9).

        Returns `(incident, merged)`:
        - `merged=False`: created a brand new incident.
        - `merged=True`: merged into closest matching active incident using `max`
          victim count (never summing) and flagging `count_conflict`.
        """
        with self._lock:
            if incident_id is None:
                active = [
                    inc
                    for inc in self.list_incidents()
                    if inc.status in {IncidentStatus.OPEN, IncidentStatus.ACTIVE}
                ]
                match = find_matching_incident(
                    active,
                    report,
                    radius_m=self.config.dedup_radius_m,
                    time_window_min=self.config.dedup_window_sec / 60.0,
                )
            else:
                match = None

            if match is None:
                return self.create_incident_from_intake(report, incident_id=incident_id), False

            merged = merge_report_into_incident(match, report)
            victims = list(merged.victims)
            used_ids = {v.id for v in victims}
            added_victims: list[Victim] = []

            # Add safe unknown-vital YELLOW placeholders when max count increases.
            existing_count = len(victims)
            next_idx = existing_count + 1
            while len(victims) < merged.victim_count:
                vid = _next_unique_victim_id(merged.id, used_ids, next_idx)
                new_victim = triage_victim(
                    victim_id=vid,
                    injury_tags=[],
                    triage_source=TriageSource.BYSTANDER,
                )
                victims.append(new_victim)
                added_victims.append(new_victim)
                next_idx += 1

            # Escalate blank BYSTANDER slots when a second witness adds observations for an
            # existing label (e.g. Caller 1 sent observations=[] -> all blank YELLOW).
            # Never overwrite PARAMEDIC records and never clone V1's red flag onto a brand-new slot.
            updated_bystander_victims: list[Victim] = []
            by_suffix = {
                victims[i].id.rsplit("-", 1)[-1].upper(): i for i in range(existing_count)
            }
            for obs in report.observations:
                suffix = obs.label.strip().upper()
                idx_pos = by_suffix.get(suffix)
                if idx_pos is None:
                    continue
                cur_v = victims[idx_pos]
                if (
                    cur_v.triage_source == TriageSource.PARAMEDIC
                    or cur_v.injury_tags
                    or cur_v.priority == Priority.RED
                ):
                    continue
                has_info = bool(obs.injury_tags) or any(
                    v is not None
                    for v in (
                        obs.can_walk,
                        obs.unresponsive,
                        obs.abnormal_breathing,
                        obs.heavy_bleeding,
                        obs.airway_compromised,
                        obs.uncontrolled_bleeding,
                    )
                )
                if has_info:
                    escalated = triage_observation(cur_v.id, obs)
                    victims[idx_pos] = escalated
                    updated_bystander_victims.append(escalated)

            updated_incident = merged.model_copy(update={"victims": victims})
            now_iso = utc_now().isoformat()
            try:
                self._conn.execute(
                    "UPDATE incidents SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (updated_incident.model_dump_json(), now_iso, updated_incident.id),
                )
                for v in added_victims:
                    self._conn.execute(
                        "INSERT INTO victims (id, incident_id, payload_json, updated_at) VALUES (?, ?, ?, ?)",
                        (v.id, updated_incident.id, v.model_dump_json(), now_iso),
                    )
                for v in updated_bystander_victims:
                    self._conn.execute(
                        "UPDATE victims SET payload_json = ?, updated_at = ? WHERE id = ?",
                        (v.model_dump_json(), now_iso, v.id),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return updated_incident, True

    def split_incident(
        self,
        incident_id: str,
        req: SplitIncidentRequest,
    ) -> tuple[Incident, Incident, list[str]]:
        """Dispatcher SPLIT (Rule 9): move selected victims into a new child incident."""
        with self._lock:
            parent = self.get_incident(incident_id)
            if parent.status == IncidentStatus.RESOLVED:
                raise ValueError(f"Cannot split resolved incident '{incident_id}'.")
            parent_victim_ids = {v.id for v in parent.victims}

            moved_ids: list[str] = []
            seen: set[str] = set()
            for vid in req.victim_ids:
                if vid not in seen:
                    seen.add(vid)
                    moved_ids.append(vid)

            missing = [vid for vid in moved_ids if vid not in parent_victim_ids]
            if missing:
                raise ValueError(
                    f"Victims not found in incident '{incident_id}': {', '.join(missing)}"
                )

            moved_set = set(moved_ids)
            moved_victims = [v for v in parent.victims if v.id in moved_set]
            remaining_victims = [v for v in parent.victims if v.id not in moved_set]
            if not remaining_victims:
                raise ValueError(
                    "Cannot split all victims out of an incident; at least 1 victim must remain."
                )

            child_id = f"INC-{uuid.uuid4().hex[:8].upper()}"
            now_iso = utc_now().isoformat()
            child = Incident(
                id=child_id,
                lat=req.lat if req.lat is not None else parent.lat,
                lng=req.lng if req.lng is not None else parent.lng,
                reported_at=parent.reported_at,
                victim_count=len(moved_victims),
                victims=moved_victims,
                hazards=list(parent.hazards),
                confidence=parent.confidence,
                status=IncidentStatus.ACTIVE,
                report_count=1,
                count_conflict=False,
                parent_incident_id=parent.id,
                direction=parent.direction,
            )
            updated_parent = parent.model_copy(
                update={
                    "victims": remaining_victims,
                    "victim_count": len(remaining_victims),
                    "count_conflict": False,
                }
            )

            try:
                self._conn.execute(
                    "UPDATE incidents SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (updated_parent.model_dump_json(), now_iso, updated_parent.id),
                )
                self._conn.execute(
                    "INSERT INTO incidents (id, payload_json, updated_at) VALUES (?, ?, ?)",
                    (child.id, child.model_dump_json(), now_iso),
                )
                for vid in moved_ids:
                    self._conn.execute(
                        "UPDATE victims SET incident_id = ?, updated_at = ? WHERE id = ?",
                        (child.id, now_iso, vid),
                    )
                    row = self._conn.execute(
                        "SELECT payload_json FROM assignments WHERE victim_id = ?",
                        (vid,),
                    ).fetchone()
                    if row is not None:
                        assignment = Assignment.model_validate_json(row["payload_json"])
                        if assignment.status in {
                            AssignmentStatus.ARRIVED,
                            AssignmentStatus.EN_ROUTE_HOSPITAL,
                            AssignmentStatus.AT_SCENE,
                            AssignmentStatus.EN_ROUTE_SCENE,
                        }:
                            # Preserve in-flight / locked / arrived assignments on the child incident.
                            self._conn.execute(
                                "UPDATE assignments SET incident_id = ?, updated_at = ? WHERE victim_id = ?",
                                (child.id, now_iso, vid),
                            )
                        else:
                            self._conn.execute(
                                "DELETE FROM assignments WHERE victim_id = ?",
                                (vid,),
                            )
                self._conn.commit()
                self.record_override_audit(
                    hospital_id="SYSTEM",
                    action="INCIDENT_SPLIT",
                    incident_id=parent.id,
                    actor_id="dispatcher",
                    note=f"child={child.id};moved={len(moved_ids)}",
                    payload={"child_incident_id": child.id, "moved_victim_ids": moved_ids},
                )
                return updated_parent, child, moved_ids
            except Exception:
                self._conn.rollback()
                raise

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

    def add_confirmed_hazards(
        self,
        incident_id: str,
        hazards: list[str],
        *,
        actor_id: str = "dispatcher",
    ) -> Incident:
        """Merge dispatcher-confirmed non-diagnostic hazards into an incident and audit."""
        with self._lock:
            inc = self.get_incident(incident_id)
            merged = list(inc.hazards)
            seen = {h.strip().lower() for h in merged if h.strip()}
            added: list[str] = []
            for raw in hazards:
                norm = raw.strip().lower()
                if norm and norm not in seen:
                    seen.add(norm)
                    merged.append(norm)
                    added.append(norm)
            updated = inc.model_copy(update={"hazards": merged})
            now_iso = utc_now().isoformat()
            self._conn.execute(
                "UPDATE incidents SET payload_json = ?, updated_at = ? WHERE id = ?",
                (updated.model_dump_json(), now_iso, incident_id),
            )
            self._conn.commit()
            self.record_override_audit(
                hospital_id="SYSTEM",
                action="HAZARDS_CONFIRMED",
                incident_id=incident_id,
                actor_id=actor_id,
                note=f"added={','.join(added) or 'none'}",
                payload={"confirmed_hazards": list(hazards), "added": added},
            )
            return updated

    def get_victim(self, victim_id: str) -> tuple[Victim, str]:
        """Return `(victim, incident_id)` or raise `KeyError`."""
        with self._lock:
            row = self._conn.execute(
                "SELECT incident_id, payload_json FROM victims WHERE id = ?",
                (victim_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Victim '{victim_id}' not found.")
        return Victim.model_validate_json(row["payload_json"]), row["incident_id"]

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

    def update_victim_triage(
        self,
        victim_id: str,
        req: TriageUpdateRequest,
    ) -> tuple[Victim, Incident]:
        """Update victim START vitals and recompute priority via `T03` (`apply_triage_update`)."""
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

            updated = apply_triage_update(existing, req)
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
            return updated, updated_incident

    def reoptimize_incident(
        self,
        incident_id: str,
        *,
        optimizer_fn: OptimizerFn | None = None,
        force_reevaluate_victims: set[str] | None = None,
    ) -> tuple[Incident, list[Assignment], list[str]]:
        """Run `T04` CP-SAT optimizer (with persisted road-jam overrides) and save assignments."""
        with self._lock:
            incident = self.get_incident(incident_id)
            hospitals = self.list_hospitals()
            ambulances = self.list_ambulances()
            previous = self.get_assignments(incident_id)
            prev_by_victim = {a.victim_id: a.hospital_id for a in previous}
            force = force_reevaluate_victims or set()

            # Account for active assignments across other OPEN/ACTIVE incidents so concurrent
            # opposite-carriageway crashes don't double-book ambulances or ignore occupied bays.
            other_bay_usage: dict[str, int] = {}
            other_amb_busy_until: dict[str, float] = {}
            for other in self.list_incidents():
                if other.id == incident_id or other.status not in {
                    IncidentStatus.OPEN,
                    IncidentStatus.ACTIVE,
                }:
                    continue
                for a in self.get_assignments(other.id):
                    if a.status != AssignmentStatus.ARRIVED:
                        other_bay_usage[a.hospital_id] = other_bay_usage.get(a.hospital_id, 0) + 1
                        busy_min = max(a.total_min, a.eta_scene_min + a.loading_min + a.drive_min)
                        prev_busy = other_amb_busy_until.get(a.ambulance_id, 0.0)
                        if busy_min > prev_busy:
                            other_amb_busy_until[a.ambulance_id] = busy_min

            if other_bay_usage:
                hospitals = [
                    h.model_copy(
                        update={"free_resus_bays": max(0, h.free_resus_bays - other_bay_usage.get(h.id, 0))}
                    )
                    if other_bay_usage.get(h.id, 0) > 0
                    else h
                    for h in hospitals
                ]
            if other_amb_busy_until:
                inc_ts = (
                    incident.reported_at.replace(tzinfo=timezone.utc)
                    if incident.reported_at.tzinfo is None
                    else incident.reported_at.astimezone(timezone.utc)
                )
                adjusted_ambs: list[Ambulance] = []
                for amb in ambulances:
                    busy_min = other_amb_busy_until.get(amb.id)
                    if busy_min:
                        busy_until = inc_ts + timedelta(minutes=busy_min)
                        amb_ts = (
                            amb.available_at.replace(tzinfo=timezone.utc)
                            if amb.available_at.tzinfo is None
                            else amb.available_at.astimezone(timezone.utc)
                        )
                        adjusted_ambs.append(
                            amb.model_copy(update={"available_at": max(amb_ts, busy_until)})
                        )
                    else:
                        adjusted_ambs.append(amb)
                ambulances = adjusted_ambs

            if optimizer_fn is None or optimizer_fn is default_optimize:
                jams = self.get_road_jam_overrides(incident_id)
                new_assignments = optimize_incident(
                    incident=incident,
                    hospitals=hospitals,
                    ambulances=ambulances,
                    existing_assignments=previous,
                    config=self.config,
                    force_reevaluate_victims=force,
                    road_jam_extra_min=jams or None,
                )
            else:
                new_assignments = optimizer_fn(
                    incident,
                    hospitals,
                    ambulances,
                    previous,
                    self.config,
                    force,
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
