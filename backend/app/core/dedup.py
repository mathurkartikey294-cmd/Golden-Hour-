"""Carriageway-aware duplicate-report clustering helper (ADR-011 / T07 core).

Hard rules enforced here:
- Never add up victim counts from different callers; keep max and flag conflicts (Rule 9).
- Do NOT merge reports with conflicting highway directions/carriageways (e.g.
  `NORTHBOUND` vs `SOUTHBOUND`, `EASTBOUND` vs `WESTBOUND`, or `SERVICE_LANE` vs
  mainline) — opposite-side highway crashes can be 20m apart yet +12 min via U-turn.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, timezone

from contracts.schemas import Incident, IntakeReport


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)

_EARTH_RADIUS_M = 6_371_000.0
DEFAULT_DEDUP_RADIUS_M = 250.0
DEFAULT_DEDUP_TIME_WINDOW_MIN = 20.0

_OPPOSITE_DIRECTIONS: dict[str, frozenset[str]] = {
    "NORTHBOUND": frozenset({"SOUTHBOUND"}),
    "SOUTHBOUND": frozenset({"NORTHBOUND"}),
    "EASTBOUND": frozenset({"WESTBOUND"}),
    "WESTBOUND": frozenset({"EASTBOUND"}),
}


def normalize_direction(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip().upper().replace(" ", "_").replace("-", "_")
    return cleaned or None


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in meters between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def directions_conflict(dir_a: str | None, dir_b: str | None) -> bool:
    """Return True iff two carriageway tags explicitly point to different sides."""
    a = normalize_direction(dir_a)
    b = normalize_direction(dir_b)
    if a is None or b is None or a == b:
        return False
    if b in _OPPOSITE_DIRECTIONS.get(a, frozenset()):
        return True
    if (a == "SERVICE_LANE") != (b == "SERVICE_LANE"):
        return True
    return False


def should_merge_report(
    incident: Incident,
    report: IntakeReport,
    *,
    radius_m: float = DEFAULT_DEDUP_RADIUS_M,
    time_window_min: float = DEFAULT_DEDUP_TIME_WINDOW_MIN,
) -> bool:
    """Return True iff `report` matches `incident` in space, time, and carriageway."""
    if directions_conflict(incident.direction, report.direction):
        return False
    dist_m = haversine_meters(incident.lat, incident.lng, report.lat, report.lng)
    if dist_m > radius_m:
        return False
    delta_min = abs((_as_utc(report.reported_at) - _as_utc(incident.reported_at)).total_seconds()) / 60.0
    return delta_min <= time_window_min


def merge_report_into_incident(incident: Incident, report: IntakeReport) -> Incident:
    """Merge duplicate report into `incident` using MAX victim count (never sum)."""
    merged_count = max(incident.victim_count, report.victim_count)
    count_conflict = incident.count_conflict or (incident.victim_count != report.victim_count)

    hazards = list(incident.hazards)
    seen_hazards = {h.strip().lower() for h in hazards}
    for haz in report.hazards:
        norm = haz.strip().lower()
        if norm and norm not in seen_hazards:
            seen_hazards.add(norm)
            hazards.append(haz)

    merged_dir = incident.direction or normalize_direction(report.direction)
    return incident.model_copy(
        update={
            "victim_count": merged_count,
            "report_count": incident.report_count + 1,
            "count_conflict": count_conflict,
            "hazards": hazards,
            "confidence": max(incident.confidence, report.confidence),
            "direction": merged_dir,
        }
    )


def find_matching_incident(
    incidents: Sequence[Incident],
    report: IntakeReport,
    *,
    radius_m: float = DEFAULT_DEDUP_RADIUS_M,
    time_window_min: float = DEFAULT_DEDUP_TIME_WINDOW_MIN,
) -> Incident | None:
    """Return closest matching active incident (or None if this is a separate crash)."""
    matches = [
        (haversine_meters(inc.lat, inc.lng, report.lat, report.lng), inc)
        for inc in incidents
        if should_merge_report(
            inc,
            report,
            radius_m=radius_m,
            time_window_min=time_window_min,
        )
    ]
    if not matches:
        return None
    matches.sort(key=lambda pair: pair[0])
    return matches[0][1]
