"""Unit tests for verified first-aid JSON protocol router (T10)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.app.ai.first_aid import (
    DEFAULT_FIRST_AID_PATH,
    PLACEHOLDER_TEXT,
    get_first_aid_card,
    get_first_aid_cards,
    list_supported_tags,
    load_first_aid_catalog,
    normalize_tag,
)


def test_supported_tags_match_seed_json() -> None:
    raw = json.loads(DEFAULT_FIRST_AID_PATH.read_text(encoding="utf-8"))
    expected = sorted(raw["protocols"].keys())
    assert list_supported_tags() == expected
    assert len(expected) == 8


@pytest.mark.parametrize(
    "raw_tag,expected",
    [
        ("head_injury", "head_injury"),
        ("Head Injury", "head_injury"),
        ("  SEVERE-BLEEDING  ", "severe_bleeding"),
        ("limb/fracture", "limb_fracture"),
        ("", ""),
        ("   ", ""),
        (None, ""),
    ],
)
def test_normalize_tag(raw_tag: str | None, expected: str) -> None:
    assert normalize_tag(raw_tag) == expected


def test_all_known_tags_return_verbatim_placeholder_entries() -> None:
    raw = json.loads(DEFAULT_FIRST_AID_PATH.read_text(encoding="utf-8"))
    for tag, expected_entry in raw["protocols"].items():
        card = get_first_aid_card(tag)
        assert card.matched is True
        assert card.tag == tag
        assert card.title == expected_entry["title"] == PLACEHOLDER_TEXT
        assert card.steps == expected_entry["steps"] == [PLACEHOLDER_TEXT]
        assert card.do_not == expected_entry["do_not"] == [PLACEHOLDER_TEXT]
        assert card.source_name is None
        assert card.source_url is None
        assert card.is_placeholder is True


def test_case_and_separator_normalization_matches_protocol() -> None:
    card = get_first_aid_card("  Head-Injury ")
    assert card.matched is True
    assert card.tag == "head_injury"
    assert card.requested_tag == "  Head-Injury "


@pytest.mark.parametrize("unknown_tag", ["unknown_injury", "", "   ", None])
def test_unknown_or_missing_tag_returns_safe_fallback(unknown_tag: str | None) -> None:
    raw = json.loads(DEFAULT_FIRST_AID_PATH.read_text(encoding="utf-8"))
    card = get_first_aid_card(unknown_tag)
    assert card.matched is False
    assert card.tag == "fallback"
    assert card.title == raw["fallback"]["title"]
    assert card.steps == raw["fallback"]["steps"]
    assert card.do_not == raw["fallback"]["do_not"]
    assert card.is_placeholder is True


def test_get_first_aid_cards_deduplicates_and_preserves_order() -> None:
    cards = get_first_aid_cards(
        ["head_injury", "Head Injury", "mystery_a", "mystery_b", "burn"]
    )
    assert [c.tag for c in cards] == ["head_injury", "fallback", "burn"]
    assert [c.matched for c in cards] == [True, False, True]


def test_get_first_aid_cards_empty_list_returns_fallback() -> None:
    cards = get_first_aid_cards([])
    assert len(cards) == 1
    assert cards[0].tag == "fallback"
    assert cards[0].matched is False


def test_mutating_returned_card_does_not_corrupt_cache() -> None:
    first = get_first_aid_card("burn")
    first.steps.append("MUTATED")
    first.do_not.append("MUTATED")
    second = get_first_aid_card("burn")
    assert "MUTATED" not in second.steps
    assert "MUTATED" not in second.do_not


def test_seed_first_aid_json_remains_placeholder_only() -> None:
    raw = json.loads(DEFAULT_FIRST_AID_PATH.read_text(encoding="utf-8"))
    for name, entry in [("fallback", raw["fallback"]), *raw["protocols"].items()]:
        assert entry["title"] == PLACEHOLDER_TEXT, f"{name} title modified"
        assert entry["steps"] == [PLACEHOLDER_TEXT], f"{name} steps modified"
        assert entry["do_not"] == [PLACEHOLDER_TEXT], f"{name} do_not modified"
        assert entry["source_url"] is None, f"{name} source_url modified"


def test_custom_verified_catalog_marks_non_placeholder(tmp_path: Path) -> None:
    sample = {
        "fallback": {
            "title": "TEST_ONLY_FALLBACK",
            "steps": ["TEST_ONLY_STEP"],
            "do_not": ["TEST_ONLY_AVOID"],
            "source_name": "TEST_SOURCE",
            "source_url": "https://example.org/test-only",
        },
        "protocols": {
            "minor_cut": {
                "title": "TEST_ONLY_CUT",
                "steps": ["TEST_ONLY_STEP"],
                "do_not": ["TEST_ONLY_AVOID"],
                "source_name": "TEST_SOURCE",
                "source_url": "https://example.org/test-only-cut",
            }
        },
    }
    catalog_path = tmp_path / "first_aid.json"
    catalog_path.write_text(json.dumps(sample), encoding="utf-8")

    card = get_first_aid_card("minor_cut", path=catalog_path)
    assert card.matched is True
    assert card.is_placeholder is False
    assert card.source_url == "https://example.org/test-only-cut"

    fallback = get_first_aid_card("other", path=catalog_path)
    assert fallback.matched is False
    assert fallback.tag == "fallback"
    assert fallback.is_placeholder is False


def test_malformed_catalog_raises_value_error(tmp_path: Path) -> None:
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps({"protocols": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="fallback"):
        load_first_aid_catalog(bad_path)

    bad_path.write_text(
        json.dumps({"fallback": {"title": "only_title", "steps": ["s"], "do_not": ["d"]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="protocols"):
        load_first_aid_catalog(bad_path)

    bad_path.write_text(
        json.dumps({"fallback": {"title": "only_title"}, "protocols": {}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="steps"):
        load_first_aid_catalog(bad_path)
