"""Unit tests for deterministic adult START triage, unstable flag, and capability mapping (T03)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.core.triage import (
    INJURY_CAPABILITY_MAP,
    apply_triage_update,
    is_unstable,
    required_capabilities_for_tags,
    triage_observation,
    triage_victim,
)
from contracts.schemas import (
    Priority,
    TriageSource,
    TriageUpdateRequest,
    VictimObservation,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MCI_104_PATH = REPO_ROOT / "data" / "scenarios" / "mci_104.json"


# --- Paramedic START branches & boundaries ---


def test_paramedic_can_walk_is_green_and_final() -> None:
    victim = triage_victim(
        victim_id="V-GREEN",
        injury_tags=["minor_cut"],
        triage_source=TriageSource.PARAMEDIC,
        can_walk=True,
    )
    assert victim.priority == Priority.GREEN
    assert victim.provisional is False
    assert victim.unstable is False
    assert victim.required_capabilities == []


def test_paramedic_not_breathing_after_airway_is_black() -> None:
    victim = triage_victim(
        victim_id="V-BLACK",
        injury_tags=["not_breathing"],
        triage_source=TriageSource.PARAMEDIC,
        can_walk=False,
        breathing_after_airway=False,
        resp_rate=0,
    )
    assert victim.priority == Priority.BLACK
    assert victim.provisional is False
    assert victim.required_capabilities == ["trauma", "icu"]


def test_paramedic_resp_rate_boundaries() -> None:
    normal = dict(
        victim_id="V-RR",
        injury_tags=["limb_fracture"],
        triage_source=TriageSource.PARAMEDIC,
        can_walk=False,
        breathing_after_airway=True,
        radial_pulse_present=True,
        cap_refill_gt_2s=False,
        obeys_commands=True,
    )

    rr_30 = triage_victim(resp_rate=30, **normal)
    assert rr_30.priority == Priority.YELLOW
    assert rr_30.provisional is False

    rr_31 = triage_victim(resp_rate=31, **normal)
    assert rr_31.priority == Priority.RED
    assert rr_31.provisional is False

    # RR=0 without breathing_after_airway=False must be RED (never YELLOW, never BLACK).
    rr_0_unconfirmed = triage_victim(
        victim_id="V-RR0",
        injury_tags=["not_breathing"],
        triage_source=TriageSource.PARAMEDIC,
        can_walk=False,
        breathing_after_airway=None,
        resp_rate=0,
    )
    assert rr_0_unconfirmed.priority == Priority.RED
    assert rr_0_unconfirmed.provisional is False

    rr_0_confirmed_apnea = triage_victim(
        victim_id="V-RR0-APNEA",
        injury_tags=["not_breathing"],
        triage_source=TriageSource.PARAMEDIC,
        can_walk=False,
        breathing_after_airway=False,
        resp_rate=0,
    )
    assert rr_0_confirmed_apnea.priority == Priority.BLACK


@pytest.mark.parametrize(
    "override",
    [
        {"radial_pulse_present": False},
        {"cap_refill_gt_2s": True},
        {"obeys_commands": False},
        {"airway_compromised": True},
        {"uncontrolled_bleeding": True},
    ],
)
def test_paramedic_red_triggers(override: dict[str, bool]) -> None:
    kwargs: dict[str, object] = {
        "victim_id": "V-RED",
        "injury_tags": ["limb_fracture"],
        "triage_source": TriageSource.PARAMEDIC,
        "can_walk": False,
        "breathing_after_airway": True,
        "resp_rate": 20,
        "radial_pulse_present": True,
        "cap_refill_gt_2s": False,
        "obeys_commands": True,
    }
    kwargs.update(override)
    victim = triage_victim(**kwargs)  # type: ignore[arg-type]
    assert victim.priority == Priority.RED
    assert victim.provisional is False


def test_paramedic_all_normal_non_walking_is_yellow() -> None:
    victim = triage_victim(
        victim_id="V-YELLOW",
        injury_tags=["burn"],
        triage_source=TriageSource.PARAMEDIC,
        can_walk=False,
        breathing_after_airway=True,
        resp_rate=18,
        radial_pulse_present=True,
        cap_refill_gt_2s=False,
        obeys_commands=True,
        airway_compromised=False,
        uncontrolled_bleeding=False,
    )
    assert victim.priority == Priority.YELLOW
    assert victim.provisional is False
    assert victim.unstable is False


def test_paramedic_missing_vitals_never_count_as_normal_or_green() -> None:
    victim = triage_victim(
        victim_id="V-MISS-P",
        injury_tags=[],
        triage_source=TriageSource.PARAMEDIC,
    )
    assert victim.priority == Priority.YELLOW
    assert victim.provisional is False


# --- Bystander missing-vital safety defaults & ADR-007 ---


def test_bystander_all_none_defaults_to_yellow_provisional() -> None:
    victim = triage_victim(victim_id="V-UNK", injury_tags=[], triage_source=TriageSource.BYSTANDER)
    assert victim.priority == Priority.YELLOW
    assert victim.provisional is True
    assert victim.unstable is False
    assert victim.triage_source == TriageSource.BYSTANDER


@pytest.mark.parametrize(
    "obs_kwargs",
    [
        {"unresponsive": True},
        {"abnormal_breathing": True},
        {"heavy_bleeding": True},
        {"airway_compromised": True},
        {"uncontrolled_bleeding": True},
    ],
)
def test_bystander_observation_red_flags(obs_kwargs: dict[str, bool]) -> None:
    obs = VictimObservation(label="V1", injury_tags=["head_injury"], **obs_kwargs)
    victim = triage_observation("INC-1-V1", obs)
    assert victim.priority == Priority.RED
    assert victim.provisional is True
    assert victim.required_capabilities == ["trauma", "ct", "neuro"]


def test_bystander_breathing_after_airway_false_is_red_never_black() -> None:
    victim = triage_victim(
        victim_id="V-BYST-APNEA",
        injury_tags=["not_breathing"],
        triage_source=TriageSource.BYSTANDER,
        can_walk=False,
        breathing_after_airway=False,
    )
    assert victim.priority == Priority.RED
    assert victim.priority != Priority.BLACK
    assert victim.provisional is True


def test_bystander_heavy_bleeding_sets_red_and_keeps_unstable_strict() -> None:
    obs = VictimObservation(label="V1", injury_tags=["severe_bleeding"], heavy_bleeding=True)
    victim = triage_observation("INC-1-V1", obs)
    assert victim.priority == Priority.RED
    assert victim.provisional is True
    assert victim.unstable is False
    assert victim.uncontrolled_bleeding is True


# --- Contradictory flags ---


@pytest.mark.parametrize(
    "extra",
    [
        {"airway_compromised": True},
        {"uncontrolled_bleeding": True},
        {"resp_rate": 35},
        {"resp_rate": 0},
        {"radial_pulse_present": False},
        {"cap_refill_gt_2s": True},
        {"obeys_commands": False},
        {"unresponsive": True},
        {"abnormal_breathing": True},
        {"heavy_bleeding": True},
        {"breathing_after_airway": False},
    ],
)
@pytest.mark.parametrize("source", [TriageSource.BYSTANDER, TriageSource.PARAMEDIC])
def test_contradictory_can_walk_with_red_flag_is_red_not_green_or_black(
    source: TriageSource,
    extra: dict[str, object],
) -> None:
    victim = triage_victim(
        victim_id="V-CONTRA",
        injury_tags=["minor_cut"],
        triage_source=source,
        can_walk=True,
        **extra,  # type: ignore[arg-type]
    )
    assert victim.priority == Priority.RED
    assert victim.provisional is (source == TriageSource.BYSTANDER)


# --- Paramedic override via apply_triage_update ---


def test_apply_triage_update_upgrades_yellow_to_red_and_black() -> None:
    initial = triage_observation("V1", VictimObservation(label="V1", injury_tags=["limb_fracture"]))
    assert initial.priority == Priority.YELLOW
    assert initial.provisional is True

    upgraded_red = apply_triage_update(
        initial,
        TriageUpdateRequest(
            triage_source=TriageSource.PARAMEDIC,
            can_walk=False,
            resp_rate=34,
        ),
    )
    assert upgraded_red.priority == Priority.RED
    assert upgraded_red.provisional is False
    assert upgraded_red.injury_tags == ["limb_fracture"]
    assert upgraded_red.required_capabilities == ["trauma", "ortho"]

    upgraded_black = apply_triage_update(
        initial,
        TriageUpdateRequest(
            triage_source=TriageSource.PARAMEDIC,
            can_walk=False,
            breathing_after_airway=False,
            resp_rate=0,
        ),
    )
    assert upgraded_black.priority == Priority.BLACK
    assert upgraded_black.provisional is False


def test_apply_triage_update_downgrades_red_to_yellow_and_green() -> None:
    bystander_red = triage_observation(
        "V2",
        VictimObservation(
            label="V2",
            injury_tags=["head_injury"],
            can_walk=False,
            unresponsive=True,
            heavy_bleeding=True,
        ),
    )
    assert bystander_red.priority == Priority.RED
    assert bystander_red.provisional is True

    downgraded_yellow = apply_triage_update(
        bystander_red,
        TriageUpdateRequest(
            triage_source=TriageSource.PARAMEDIC,
            can_walk=False,
            breathing_after_airway=True,
            resp_rate=18,
            radial_pulse_present=True,
            cap_refill_gt_2s=False,
            obeys_commands=True,
            airway_compromised=False,
            uncontrolled_bleeding=False,
        ),
    )
    assert downgraded_yellow.priority == Priority.YELLOW
    assert downgraded_yellow.provisional is False
    assert downgraded_yellow.unstable is False

    downgraded_green = apply_triage_update(
        bystander_red,
        TriageUpdateRequest(
            triage_source=TriageSource.PARAMEDIC,
            can_walk=True,
            breathing_after_airway=True,
            resp_rate=16,
            radial_pulse_present=True,
            cap_refill_gt_2s=False,
            obeys_commands=True,
            airway_compromised=False,
            uncontrolled_bleeding=False,
            injury_tags=["minor_cut"],
        ),
    )
    assert downgraded_green.priority == Priority.GREEN
    assert downgraded_green.provisional is False
    assert downgraded_green.required_capabilities == []


def test_apply_triage_update_does_not_promote_bystander_apnea_to_black() -> None:
    bystander = triage_victim(
        victim_id="V-APNEA",
        injury_tags=["not_breathing"],
        triage_source=TriageSource.BYSTANDER,
        can_walk=False,
        breathing_after_airway=False,
    )
    assert bystander.priority == Priority.RED

    partial_paramedic = apply_triage_update(
        bystander,
        TriageUpdateRequest(
            triage_source=TriageSource.PARAMEDIC,
            injury_tags=["head_injury"],
        ),
    )
    assert partial_paramedic.priority == Priority.RED
    assert partial_paramedic.provisional is False
    assert partial_paramedic.breathing_after_airway is None

    breathing_paramedic = apply_triage_update(
        bystander,
        TriageUpdateRequest(
            triage_source=TriageSource.PARAMEDIC,
            resp_rate=18,
            radial_pulse_present=True,
            cap_refill_gt_2s=False,
            obeys_commands=True,
        ),
    )
    assert breathing_paramedic.priority == Priority.YELLOW
    assert breathing_paramedic.provisional is False

    confirmed_black = apply_triage_update(
        bystander,
        TriageUpdateRequest(
            triage_source=TriageSource.PARAMEDIC,
            breathing_after_airway=False,
        ),
    )
    assert confirmed_black.priority == Priority.BLACK
    assert confirmed_black.provisional is False


# --- is_unstable helper ---


@pytest.mark.parametrize(
    "airway,bleeding,heavy,expected",
    [
        (True, False, None, True),
        (False, True, None, True),
        (True, True, None, True),
        (True, None, False, True),
        (None, True, False, True),
        (False, False, False, False),
        (None, None, None, False),
        (False, False, True, False),
        (None, None, True, False),
    ],
)
def test_is_unstable_combinations(
    airway: bool | None,
    bleeding: bool | None,
    heavy: bool | None,
    expected: bool,
) -> None:
    assert is_unstable(airway, bleeding, heavy) is expected


# --- Capability mapping ---


@pytest.mark.parametrize("tag,expected", list(INJURY_CAPABILITY_MAP.items()))
def test_required_capabilities_all_known_tags(tag: str, expected: tuple[str, ...]) -> None:
    assert required_capabilities_for_tags([tag]) == list(expected)


def test_required_capabilities_normalization_dedup_unknown_empty() -> None:
    assert required_capabilities_for_tags([]) == []
    assert required_capabilities_for_tags(["", "   "]) == []
    assert required_capabilities_for_tags(["unknown_injury"]) == ["trauma"]
    assert required_capabilities_for_tags(
        ["Head-Injury", "  limb fracture ", "HEAD INJURY", "mystery_tag", "burn"]
    ) == ["trauma", "ct", "neuro", "ortho", "burns"]


# --- MCI-104 scenario smoke check (read-only) ---


def test_mci_104_victims_triage_cleanly() -> None:
    scenario = json.loads(MCI_104_PATH.read_text(encoding="utf-8"))
    results = {
        raw["id"]: triage_victim(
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
    }

    assert set(results.keys()) == {"V1", "V2", "V3", "V4", "V5"}
    assert all(v.provisional is True for v in results.values())

    assert results["V1"].priority == Priority.RED
    assert results["V1"].unstable is True
    assert results["V1"].required_capabilities == ["trauma", "ct", "neuro"]

    assert results["V2"].priority == Priority.RED
    assert results["V2"].unstable is False
    assert results["V2"].required_capabilities == ["trauma", "ct", "neuro"]

    assert results["V3"].priority == Priority.YELLOW
    assert results["V3"].unstable is False
    assert results["V3"].required_capabilities == ["trauma", "ortho"]

    assert results["V4"].priority == Priority.YELLOW
    assert results["V4"].unstable is False
    assert results["V4"].required_capabilities == ["trauma", "burns"]

    assert results["V5"].priority == Priority.GREEN
    assert results["V5"].unstable is False
    assert results["V5"].required_capabilities == []


# --- Schema validation bounds ---


@pytest.mark.parametrize("bad_rr", [-1, 121])
def test_invalid_resp_rate_raises_validation_error(bad_rr: int) -> None:
    with pytest.raises(ValidationError):
        triage_victim(
            victim_id="V-BAD-RR",
            injury_tags=[],
            triage_source=TriageSource.PARAMEDIC,
            resp_rate=bad_rr,
        )
