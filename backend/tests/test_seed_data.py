"""Reusable seed-data loaders and strict validation tests (T02).

Future tasks (e.g. T04 optimizer tests, T06 benchmark) can import:
- `load_seed_hospitals(path=None)`
- `load_seed_ambulances(path=None)`
- `load_mci_scenario(path=None)`
"""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from contracts.schemas import Ambulance, AmbulanceType, Hospital, TriageSource

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
HOSPITALS_PATH = DATA_DIR / "hospitals.json"
AMBULANCES_PATH = DATA_DIR / "ambulances.json"
FIRST_AID_PATH = DATA_DIR / "first_aid.json"
MCI_104_PATH = DATA_DIR / "scenarios" / "mci_104.json"

# Approximate NCT Delhi bounding box (WGS-84).
DELHI_LAT_RANGE = (28.40, 28.90)
DELHI_LNG_RANGE = (76.80, 77.40)

ALLOWED_CAPABILITIES = frozenset(
    {"trauma", "ct", "neuro", "ortho", "burns", "icu", "basic"}
)
ALLOWED_INJURY_TAGS = frozenset(
    {
        "severe_bleeding",
        "unconscious_breathing",
        "not_breathing",
        "head_injury",
        "suspected_spine_injury",
        "limb_fracture",
        "burn",
        "minor_cut",
    }
)
FORBIDDEN_SCENARIO_VICTIM_FIELDS = frozenset({"priority", "provisional"})
ALLOWED_SCENARIO_VICTIM_FIELDS = frozenset(
    {
        "id",
        "injury_tags",
        "triage_source",
        "can_walk",
        "breathing_after_airway",
        "resp_rate",
        "radial_pulse_present",
        "cap_refill_gt_2s",
        "obeys_commands",
        "airway_compromised",
        "uncontrolled_bleeding",
        "unresponsive",
        "abnormal_breathing",
        "heavy_bleeding",
    }
)
OPTIONAL_BOOL_VICTIM_FIELDS = frozenset(
    {
        "can_walk",
        "breathing_after_airway",
        "radial_pulse_present",
        "cap_refill_gt_2s",
        "obeys_commands",
        "airway_compromised",
        "uncontrolled_bleeding",
        "unresponsive",
        "abnormal_breathing",
        "heavy_bleeding",
    }
)

EXPECTED_HOSPITAL_IDS = tuple(f"SIM-H0{i}" for i in range(1, 9))
EXPECTED_AMBULANCE_IDS = tuple(f"SIM-A0{i}" for i in range(1, 5))


def _is_in_delhi(lat: float, lng: float) -> bool:
    return (
        math.isfinite(lat)
        and math.isfinite(lng)
        and DELHI_LAT_RANGE[0] <= lat <= DELHI_LAT_RANGE[1]
        and DELHI_LNG_RANGE[0] <= lng <= DELHI_LNG_RANGE[1]
    )


def _is_tz_aware(dt: datetime) -> bool:
    return dt.tzinfo is not None and dt.utcoffset() is not None


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strict_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _parse_iso_tz_aware(value: Any, *, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty ISO-8601 datetime string")
    iso_text = value.replace("Z", "+00:00") if value.endswith("Z") else value
    dt = datetime.fromisoformat(iso_text)
    if not _is_tz_aware(dt):
        raise ValueError(f"{field} must be timezone-aware, got {value!r}")
    return dt


def _load_json_list(path: Path, *, label: str) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{label} must be a non-empty JSON list")
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"{label}[{idx}] must be a JSON object")
    return raw


def _load_json_object(path: Path, *, label: str) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be a JSON object")
    return raw


def load_seed_hospitals(path: Path | str | None = None) -> list[Hospital]:
    """Load and strictly validate simulated hospital seed records."""
    target = Path(path) if path is not None else HOSPITALS_PATH
    raw_items = _load_json_list(target, label="hospitals")

    hospitals: list[Hospital] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items):
        # Enforce explicit simulated=true on raw input because Hospital.simulated defaults to True.
        if item.get("simulated") is not True:
            raise ValueError(
                f"hospitals[{idx}] must explicitly set simulated=true"
            )
        hospital = Hospital.model_validate(item)
        if not hospital.id.strip():
            raise ValueError(f"hospitals[{idx}].id must be non-empty")
        if hospital.id in seen_ids:
            raise ValueError(f"Duplicate hospital id: {hospital.id!r}")
        seen_ids.add(hospital.id)

        if not _is_in_delhi(hospital.lat, hospital.lng):
            raise ValueError(
                f"Hospital {hospital.id} coordinates out of Delhi bounds: "
                f"({hospital.lat}, {hospital.lng})"
            )
        if not _is_tz_aware(hospital.updated_at):
            raise ValueError(
                f"Hospital {hospital.id}.updated_at must be timezone-aware"
            )
        if not hospital.capabilities:
            raise ValueError(
                f"Hospital {hospital.id}.capabilities must be non-empty"
            )
        for cap in hospital.capabilities:
            if cap not in ALLOWED_CAPABILITIES:
                raise ValueError(
                    f"Hospital {hospital.id} has invalid capability: {cap!r}"
                )
        if len(set(hospital.capabilities)) != len(hospital.capabilities):
            raise ValueError(
                f"Hospital {hospital.id} has duplicate capabilities"
            )
        if hospital.ct_available and "ct" not in hospital.capabilities:
            raise ValueError(
                f"Hospital {hospital.id} sets ct_available=true without 'ct' capability"
            )
        hospitals.append(hospital)
    return hospitals


def load_seed_ambulances(path: Path | str | None = None) -> list[Ambulance]:
    """Load and strictly validate simulated ambulance seed records."""
    target = Path(path) if path is not None else AMBULANCES_PATH
    raw_items = _load_json_list(target, label="ambulances")

    ambulances: list[Ambulance] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items):
        # Enforce explicit simulated=true on raw input because Ambulance.simulated defaults to True.
        if item.get("simulated") is not True:
            raise ValueError(
                f"ambulances[{idx}] must explicitly set simulated=true"
            )
        ambulance = Ambulance.model_validate(item)
        if not ambulance.id.strip():
            raise ValueError(f"ambulances[{idx}].id must be non-empty")
        if ambulance.id in seen_ids:
            raise ValueError(f"Duplicate ambulance id: {ambulance.id!r}")
        seen_ids.add(ambulance.id)

        if not _is_in_delhi(ambulance.lat, ambulance.lng):
            raise ValueError(
                f"Ambulance {ambulance.id} coordinates out of Delhi bounds: "
                f"({ambulance.lat}, {ambulance.lng})"
            )
        if not _is_tz_aware(ambulance.available_at):
            raise ValueError(
                f"Ambulance {ambulance.id}.available_at must be timezone-aware"
            )
        ambulances.append(ambulance)
    return ambulances


def load_mci_scenario(path: Path | str | None = None) -> dict[str, Any]:
    """Load and strictly validate a multi-victim scenario JSON file."""
    target = Path(path) if path is not None else MCI_104_PATH
    scenario = _load_json_object(target, label="scenario")

    required_keys = (
        "id",
        "title",
        "simulated",
        "lat",
        "lng",
        "reported_at",
        "victim_count",
        "caller_reports",
        "victims",
    )
    missing = [key for key in required_keys if key not in scenario]
    if missing:
        raise ValueError(f"Scenario missing required keys: {missing}")

    if not isinstance(scenario["id"], str) or not scenario["id"].strip():
        raise ValueError("scenario.id must be a non-empty string")
    if not isinstance(scenario["title"], str) or not scenario["title"].strip():
        raise ValueError("scenario.title must be a non-empty string")
    if scenario.get("simulated") is not True:
        raise ValueError("scenario.simulated must explicitly be true")

    lat, lng = scenario["lat"], scenario["lng"]
    if not _is_strict_number(lat) or not _is_strict_number(lng):
        raise ValueError("scenario lat/lng must be numeric")
    if not _is_in_delhi(float(lat), float(lng)):
        raise ValueError(
            f"Scenario {scenario['id']} coordinates out of Delhi bounds: ({lat}, {lng})"
        )

    _parse_iso_tz_aware(scenario["reported_at"], field="scenario.reported_at")

    if not _is_strict_int(scenario["victim_count"]) or scenario["victim_count"] < 1:
        raise ValueError("scenario.victim_count must be a positive integer")

    reports = scenario["caller_reports"]
    if not isinstance(reports, list) or not reports:
        raise ValueError("scenario.caller_reports must be a non-empty list")
    for idx, report in enumerate(reports):
        if not isinstance(report, dict):
            raise ValueError(f"caller_reports[{idx}] must be an object")
        caller = report.get("caller")
        if not isinstance(caller, str) or not caller.strip():
            raise ValueError(f"caller_reports[{idx}].caller must be non-empty")
        count = report.get("victim_count")
        if not _is_strict_int(count) or count < 1:
            raise ValueError(
                f"caller_reports[{idx}].victim_count must be a positive integer"
            )

    victims = scenario["victims"]
    if not isinstance(victims, list) or not victims:
        raise ValueError("scenario.victims must be a non-empty list")
    valid_sources = {s.value for s in TriageSource}
    seen_victim_ids: set[str] = set()
    for idx, victim in enumerate(victims):
        if not isinstance(victim, dict):
            raise ValueError(f"victims[{idx}] must be an object")
        forbidden = sorted(FORBIDDEN_SCENARIO_VICTIM_FIELDS.intersection(victim))
        if forbidden:
            raise ValueError(
                f"victims[{idx}] must not contain triage output fields {forbidden} "
                "(only backend/app/core/triage.py computes priority/provisional)"
            )
        unknown = sorted(set(victim) - ALLOWED_SCENARIO_VICTIM_FIELDS)
        if unknown:
            raise ValueError(f"victims[{idx}] has unexpected fields: {unknown}")

        vid = victim.get("id")
        if not isinstance(vid, str) or not vid.strip():
            raise ValueError(f"victims[{idx}].id must be a non-empty string")
        if vid in seen_victim_ids:
            raise ValueError(f"Duplicate victim id: {vid!r}")
        seen_victim_ids.add(vid)

        tags = victim.get("injury_tags")
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ValueError(f"victims[{idx}].injury_tags must be a list of strings")
        for tag in tags:
            if tag not in ALLOWED_INJURY_TAGS:
                raise ValueError(
                    f"Victim {vid} has invalid injury_tag: {tag!r}"
                )

        source = victim.get("triage_source")
        if source not in valid_sources:
            raise ValueError(
                f"Victim {vid}.triage_source must be one of {sorted(valid_sources)}"
            )

        if "resp_rate" in victim and victim["resp_rate"] is not None:
            rr = victim["resp_rate"]
            if not _is_strict_int(rr) or not (0 <= rr <= 120):
                raise ValueError(
                    f"Victim {vid}.resp_rate must be an integer in 0..120"
                )
        for field in OPTIONAL_BOOL_VICTIM_FIELDS:
            if field in victim and victim[field] is not None:
                if not isinstance(victim[field], bool):
                    raise ValueError(f"Victim {vid}.{field} must be a boolean")

    return scenario


# --- Canonical seed data tests ---


def test_seed_hospitals_strict_validation() -> None:
    hospitals = load_seed_hospitals()

    assert len(hospitals) == 8
    assert tuple(h.id for h in hospitals) == EXPECTED_HOSPITAL_IDS
    assert len({h.id for h in hospitals}) == 8

    for h in hospitals:
        assert h.simulated is True
        assert "(Fictional)" in h.name or "Simulated" in h.name
        assert h.free_resus_bays >= 0
        assert h.source_url is None
        assert h.source_date is None

    designated_flags = {h.designated for h in hospitals}
    assert designated_flags == {True, False}

    ct_flags = {h.ct_available for h in hospitals}
    assert ct_flags == {True, False}

    assert any(h.free_resus_bays == 0 for h in hospitals)

    all_capabilities = {cap for h in hospitals for cap in h.capabilities}
    assert {"neuro", "burns", "ortho", "icu"}.issubset(all_capabilities)


def test_seed_ambulances_strict_validation() -> None:
    ambulances = load_seed_ambulances()

    assert len(ambulances) == 4
    assert tuple(a.id for a in ambulances) == EXPECTED_AMBULANCE_IDS
    assert len({a.id for a in ambulances}) == 4

    type_counts = Counter(a.type for a in ambulances)
    assert type_counts[AmbulanceType.ALS] == 2
    assert type_counts[AmbulanceType.BLS] == 2
    assert all(a.simulated is True for a in ambulances)


def test_mci_104_scenario_strict_validation() -> None:
    scenario = load_mci_scenario()

    assert scenario["id"] == "MCI-104"
    assert scenario["simulated"] is True
    assert "(Fictional)" in scenario["title"] or "Simulated" in scenario["title"]

    reports = scenario["caller_reports"]
    counts = [r["victim_count"] for r in reports]
    assert len(counts) == 3
    assert len(set(counts)) > 1  # Conflicting caller counts flagged
    assert max(counts) == 6
    assert sum(counts) == 15
    assert max(counts) != sum(counts)  # Rule 9: keep max, never sum

    victims = scenario["victims"]
    assert len(victims) == 5
    # NOTE: Seed scenario records 5 profiled victims (`victim_count: 5` matches
    # `len(victims)`), while caller C3 reports 6 (conflict retained in caller_reports).
    assert scenario["victim_count"] == len(victims) == 5
    assert max(counts) > scenario["victim_count"]

    assert [v["id"] for v in victims] == ["V1", "V2", "V3", "V4", "V5"]
    for v in victims:
        assert v["triage_source"] == TriageSource.BYSTANDER.value
        assert "priority" not in v
        assert "provisional" not in v


def test_mci_104_injury_tags_match_first_aid_protocols() -> None:
    scenario = load_mci_scenario()
    first_aid = _load_json_object(FIRST_AID_PATH, label="first_aid")
    protocol_tags = set(first_aid["protocols"].keys())

    for victim in scenario["victims"]:
        assert set(victim["injury_tags"]).issubset(protocol_tags)


# --- Negative loader validation tests (tmp_path) ---


def _write_json(path: Path, data: Any) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _sample_hospital() -> dict[str, Any]:
    return json.loads(HOSPITALS_PATH.read_text(encoding="utf-8"))[0]


def _sample_ambulance() -> dict[str, Any]:
    return json.loads(AMBULANCES_PATH.read_text(encoding="utf-8"))[0]


def _sample_scenario() -> dict[str, Any]:
    return json.loads(MCI_104_PATH.read_text(encoding="utf-8"))


def test_hospital_loader_rejects_extra_field(tmp_path: Path) -> None:
    item = _sample_hospital()
    item["unknown_field"] = "unexpected"
    with pytest.raises(ValidationError):
        load_seed_hospitals(_write_json(tmp_path / "h.json", [item]))


def test_hospital_loader_rejects_negative_bays(tmp_path: Path) -> None:
    item = _sample_hospital()
    item["free_resus_bays"] = -1
    with pytest.raises(ValidationError):
        load_seed_hospitals(_write_json(tmp_path / "h.json", [item]))


def test_hospital_loader_rejects_non_simulated_and_missing_flag(
    tmp_path: Path,
) -> None:
    false_item = _sample_hospital()
    false_item["simulated"] = False
    with pytest.raises(ValueError, match="simulated=true"):
        load_seed_hospitals(_write_json(tmp_path / "h_false.json", [false_item]))

    missing_item = _sample_hospital()
    del missing_item["simulated"]
    with pytest.raises(ValueError, match="simulated=true"):
        load_seed_hospitals(_write_json(tmp_path / "h_missing.json", [missing_item]))


def test_hospital_loader_rejects_duplicate_ids(tmp_path: Path) -> None:
    first = _sample_hospital()
    second = _sample_hospital()
    with pytest.raises(ValueError, match="Duplicate hospital id"):
        load_seed_hospitals(_write_json(tmp_path / "h.json", [first, second]))


def test_hospital_loader_rejects_out_of_delhi_bounds(tmp_path: Path) -> None:
    item = _sample_hospital()
    item["lat"] = 19.0760
    item["lng"] = 72.8777
    with pytest.raises(ValueError, match="Delhi bounds"):
        load_seed_hospitals(_write_json(tmp_path / "h.json", [item]))


def test_hospital_loader_rejects_naive_timestamp(tmp_path: Path) -> None:
    item = _sample_hospital()
    item["updated_at"] = "2026-12-26T17:10:00"
    with pytest.raises(ValueError, match="timezone-aware"):
        load_seed_hospitals(_write_json(tmp_path / "h.json", [item]))


def test_hospital_loader_rejects_invalid_capability_and_ct_mismatch(
    tmp_path: Path,
) -> None:
    bad_cap = _sample_hospital()
    bad_cap["capabilities"] = ["trauma", "warp_drive"]
    with pytest.raises(ValueError, match="invalid capability"):
        load_seed_hospitals(_write_json(tmp_path / "h_cap.json", [bad_cap]))

    ct_mismatch = _sample_hospital()
    ct_mismatch["capabilities"] = ["trauma", "ortho"]
    ct_mismatch["ct_available"] = True
    with pytest.raises(ValueError, match="ct_available=true"):
        load_seed_hospitals(_write_json(tmp_path / "h_ct.json", [ct_mismatch]))


def test_ambulance_loader_rejects_duplicate_ids(tmp_path: Path) -> None:
    first = _sample_ambulance()
    second = _sample_ambulance()
    with pytest.raises(ValueError, match="Duplicate ambulance id"):
        load_seed_ambulances(_write_json(tmp_path / "a.json", [first, second]))


def test_ambulance_loader_rejects_non_simulated_and_missing_flag(
    tmp_path: Path,
) -> None:
    false_item = _sample_ambulance()
    false_item["simulated"] = False
    with pytest.raises(ValueError, match="simulated=true"):
        load_seed_ambulances(_write_json(tmp_path / "a_false.json", [false_item]))

    missing_item = _sample_ambulance()
    del missing_item["simulated"]
    with pytest.raises(ValueError, match="simulated=true"):
        load_seed_ambulances(_write_json(tmp_path / "a_missing.json", [missing_item]))


def test_ambulance_loader_rejects_bad_type_naive_time_and_bounds(
    tmp_path: Path,
) -> None:
    bad_type = _sample_ambulance()
    bad_type["type"] = "HELI"
    with pytest.raises(ValidationError):
        load_seed_ambulances(_write_json(tmp_path / "a_type.json", [bad_type]))

    naive_time = _sample_ambulance()
    naive_time["available_at"] = "2026-12-26T17:12:00"
    with pytest.raises(ValueError, match="timezone-aware"):
        load_seed_ambulances(_write_json(tmp_path / "a_time.json", [naive_time]))

    bad_coords = _sample_ambulance()
    bad_coords["lat"] = 12.9716
    bad_coords["lng"] = 77.5946
    with pytest.raises(ValueError, match="Delhi bounds"):
        load_seed_ambulances(_write_json(tmp_path / "a_coords.json", [bad_coords]))


def test_scenario_loader_rejects_victim_priority_or_provisional(
    tmp_path: Path,
) -> None:
    with_priority = _sample_scenario()
    with_priority["victims"][0]["priority"] = "RED"
    with pytest.raises(ValueError, match="priority"):
        load_mci_scenario(_write_json(tmp_path / "s_prio.json", with_priority))

    with_provisional = _sample_scenario()
    with_provisional["victims"][0]["provisional"] = True
    with pytest.raises(ValueError, match="provisional"):
        load_mci_scenario(_write_json(tmp_path / "s_prov.json", with_provisional))


def test_scenario_loader_rejects_non_simulated_and_missing_flag(
    tmp_path: Path,
) -> None:
    non_sim = _sample_scenario()
    non_sim["simulated"] = False
    with pytest.raises(ValueError, match="simulated"):
        load_mci_scenario(_write_json(tmp_path / "s_false.json", non_sim))

    missing_sim = _sample_scenario()
    del missing_sim["simulated"]
    with pytest.raises(ValueError, match="simulated"):
        load_mci_scenario(_write_json(tmp_path / "s_missing.json", missing_sim))


def test_scenario_loader_rejects_duplicate_victim_ids(tmp_path: Path) -> None:
    scenario = _sample_scenario()
    scenario["victims"][1]["id"] = scenario["victims"][0]["id"]
    with pytest.raises(ValueError, match="Duplicate victim id"):
        load_mci_scenario(_write_json(tmp_path / "s_dup.json", scenario))


def test_scenario_loader_rejects_bad_tags_reports_and_naive_time(
    tmp_path: Path,
) -> None:
    bad_tag = _sample_scenario()
    bad_tag["victims"][0]["injury_tags"] = ["invalid_tag"]
    with pytest.raises(ValueError, match="invalid injury_tag"):
        load_mci_scenario(_write_json(tmp_path / "s_tag.json", bad_tag))

    empty_reports = _sample_scenario()
    empty_reports["caller_reports"] = []
    with pytest.raises(ValueError, match="caller_reports"):
        load_mci_scenario(_write_json(tmp_path / "s_empty.json", empty_reports))

    bad_count = _sample_scenario()
    bad_count["caller_reports"][0]["victim_count"] = 0
    with pytest.raises(ValueError, match="positive integer"):
        load_mci_scenario(_write_json(tmp_path / "s_cnt.json", bad_count))

    naive_time = _sample_scenario()
    naive_time["reported_at"] = "2026-12-26T17:12:00"
    with pytest.raises(ValueError, match="timezone-aware"):
        load_mci_scenario(_write_json(tmp_path / "s_time.json", naive_time))
