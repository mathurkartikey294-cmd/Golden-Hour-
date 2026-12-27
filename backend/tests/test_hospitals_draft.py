"""Validation tests for the T15 real Delhi hospitals public-source draft.

This suite checks provenance, coordinate bounds, fail-safe UNKNOWN/null live
fields, capability consistency, canonical HTTPS URL resolution, and that the
fictional T02 seed registry (`data/hospitals.json`) remains untouched.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
DRAFT_PATH = ROOT / "data" / "hospitals_public_draft.json"
README_PATH = ROOT / "data" / "README_sources.md"
SEED_HOSPITALS_PATH = ROOT / "data" / "hospitals.json"

# Delhi NCT bounding box (WGS-84) specified for T15.
DELHI_LAT_RANGE = (28.40, 28.90)
DELHI_LNG_RANGE = (76.80, 77.38)

EXPECTED_CAPABILITIES = frozenset({"trauma", "ct", "neuro", "ortho", "burns", "icu"})
ALLOWED_SECTORS = frozenset({"government", "trust", "private"})
FORBIDDEN_BED_KEYS = frozenset(
    {
        "beds",
        "bed_count",
        "total_beds",
        "icu_beds",
        "free_beds",
        "available_beds",
        "resus_beds",
        "capacity",
    }
)
GROUNDING_REDIRECT_PREFIX = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"
ID_PATTERN = re.compile(r"^DEL-H\d{2}$")
ISO_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _load_draft() -> dict[str, Any]:
    raw = json.loads(DRAFT_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    assert set(raw.keys()) == {"metadata", "hospitals"}
    assert isinstance(raw["metadata"], dict)
    assert isinstance(raw["hospitals"], list)
    return raw


def _is_strict_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _norm_domain(url: str) -> str:
    host = urlparse(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


def _is_https_url(value: Any) -> bool:
    if not isinstance(value, str) or not value.startswith("https://"):
        return False
    parsed = urlparse(value)
    return bool(parsed.scheme == "https" and parsed.netloc and "." in parsed.netloc)


def test_draft_structure_count_and_uniqueness() -> None:
    draft = _load_draft()
    hospitals = draft["hospitals"]
    metadata = draft["metadata"]

    assert 30 <= len(hospitals) <= 40
    assert metadata["total_hospitals"] == len(hospitals)

    ids = [h["id"] for h in hospitals]
    names = [h["name"].strip().lower() for h in hospitals]
    assert len(set(ids)) == len(hospitals)
    assert len(set(names)) == len(hospitals)
    for hid in ids:
        assert ID_PATTERN.match(hid), f"Unexpected hospital id format: {hid!r}"


def test_draft_coordinates_within_delhi_bounds_and_sourced() -> None:
    hospitals = _load_draft()["hospitals"]

    for h in hospitals:
        lat, lng = h["lat"], h["lng"]
        assert (lat is None) == (lng is None), (
            f"{h['id']}: lat and lng must both be set or both be null"
        )
        if lat is None:
            assert h["coords_source_url"] is None
            assert h["coords_source_domain"] is None
            continue

        assert _is_strict_number(lat) and _is_strict_number(lng), (
            f"{h['id']}: lat/lng must be numeric, not bool"
        )
        assert math.isfinite(lat) and math.isfinite(lng)
        assert DELHI_LAT_RANGE[0] <= lat <= DELHI_LAT_RANGE[1], (
            f"{h['id']}: lat {lat} out of Delhi NCT range {DELHI_LAT_RANGE}"
        )
        assert DELHI_LNG_RANGE[0] <= lng <= DELHI_LNG_RANGE[1], (
            f"{h['id']}: lng {lng} out of Delhi NCT range {DELHI_LNG_RANGE}"
        )
        assert _is_https_url(h["coords_source_url"]), (
            f"{h['id']}: invalid coords_source_url {h['coords_source_url']!r}"
        )
        assert h["coords_source_domain"] == _norm_domain(h["coords_source_url"]), (
            f"{h['id']}: coords_source_domain mismatch"
        )


def test_draft_provenance_urls_dates_and_no_unresolved_redirects() -> None:
    draft_text = DRAFT_PATH.read_text(encoding="utf-8")
    readme_text = README_PATH.read_text(encoding="utf-8")
    assert GROUNDING_REDIRECT_PREFIX not in draft_text
    assert GROUNDING_REDIRECT_PREFIX not in readme_text

    draft = _load_draft()
    for h in draft["hospitals"]:
        assert _is_https_url(h["source_url"]), (
            f"{h['id']}: invalid source_url {h['source_url']!r}"
        )
        assert h["source_domain"] == _norm_domain(h["source_url"]), (
            f"{h['id']}: source_domain mismatch"
        )
        source_date = h["source_date"]
        assert isinstance(source_date, str) and ISO_DATE_PATTERN.match(source_date), (
            f"{h['id']}: source_date must be YYYY-MM-DD, got {source_date!r}"
        )
        date.fromisoformat(source_date)
        assert h["sector"] in ALLOWED_SECTORS


def test_draft_fail_safe_live_fields_and_no_fabricated_beds() -> None:
    draft = _load_draft()
    assert draft["metadata"]["simulated"] is True
    assert draft["metadata"]["live_capacity_simulated"] is True

    for h in draft["hospitals"]:
        assert h["simulated"] is True
        assert h["live_capacity_simulated"] is True
        assert h["status"] == "UNKNOWN"
        assert h["free_resus_bays"] is None
        assert h["ct_available"] is None
        assert h["designated"] is None

        present_bed_keys = FORBIDDEN_BED_KEYS.intersection(h.keys())
        assert not present_bed_keys, (
            f"{h['id']}: must not include bed count fields {sorted(present_bed_keys)}"
        )


def test_draft_capabilities_consistency() -> None:
    hospitals = _load_draft()["hospitals"]

    for h in hospitals:
        caps = h["capabilities"]
        unknown = h["capabilities_unknown"]
        assert isinstance(caps, list) and isinstance(unknown, list)
        assert all(isinstance(c, str) for c in caps)
        assert all(isinstance(c, str) for c in unknown)
        assert len(set(caps)) == len(caps), f"{h['id']}: duplicate capabilities"
        assert len(set(unknown)) == len(unknown), (
            f"{h['id']}: duplicate capabilities_unknown"
        )

        caps_set = set(caps)
        unknown_set = set(unknown)
        assert caps_set.issubset(EXPECTED_CAPABILITIES)
        assert unknown_set.issubset(EXPECTED_CAPABILITIES)
        assert not caps_set.intersection(unknown_set), (
            f"{h['id']}: overlap between capabilities and capabilities_unknown"
        )
        assert caps_set.union(unknown_set) == EXPECTED_CAPABILITIES, (
            f"{h['id']}: every tracked capability must be classified"
        )

        if "ct" in caps_set:
            assert h["has_ct_static"] is True
        else:
            assert h["has_ct_static"] is None


def test_draft_metadata_counts_match_entries() -> None:
    draft = _load_draft()
    metadata = draft["metadata"]
    hospitals = draft["hospitals"]

    assert date.fromisoformat(metadata["retrieved_date"])
    assert date.fromisoformat(metadata["reverified_date"])

    sector_counts = Counter(h["sector"] for h in hospitals)
    assert metadata["sector_counts"] == {
        "government": sector_counts["government"],
        "trust": sector_counts["trust"],
        "private": sector_counts["private"],
    }

    verified_coords = sum(
        1 for h in hospitals if h["lat"] is not None and h["lng"] is not None
    )
    assert metadata["coords_verified_count"] == verified_coords
    assert metadata["coords_null_count"] == len(hospitals) - verified_coords

    all_six = sum(1 for h in hospitals if len(h["capabilities"]) == 6)
    partial = sum(1 for h in hospitals if 0 < len(h["capabilities"]) < 6)
    none_cap = sum(1 for h in hospitals if len(h["capabilities"]) == 0)
    assert metadata["capabilities_all_six_verified_count"] == all_six
    assert metadata["capabilities_partial_verified_count"] == partial
    assert metadata["capabilities_null_count"] == none_cap

    url_summary = metadata["url_resolution_summary"]
    assert url_summary["total_hospital_url_fields"] == len(hospitals) * 2
    assert url_summary["resolved_canonical_https"] == len(hospitals) * 2
    assert url_summary["unresolved_redirects"] == 0
    assert (
        url_summary["original_302_direct_resolved"]
        + url_summary["replaced_or_upgraded_canonical"]
        == len(hospitals) * 2
    )
    assert sum(url_summary["source_url_breakdown"].values()) == len(hospitals)
    assert sum(url_summary["coords_source_url_breakdown"].values()) == len(hospitals)


def test_fictional_seed_hospitals_untouched() -> None:
    raw = json.loads(SEED_HOSPITALS_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, list)
    assert len(raw) == 8
    assert [h["id"] for h in raw] == [f"SIM-H0{i}" for i in range(1, 9)]
    assert all(h["simulated"] is True for h in raw)
    assert all("(Fictional)" in h["name"] for h in raw)
