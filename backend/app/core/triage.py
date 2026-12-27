"""Deterministic adult START triage, UNSTABLE flag, and capability mapping.

Owner: Kartikey (T03).

Hard rules enforced here:
- Only this module computes `Victim.priority` and `Victim.provisional` (Rule 1, Rule 3).
- Bystander input is always `provisional=True`; paramedic START overrides with
  `provisional=False` (Rule 3).
- `BLACK` requires `triage_source == TriageSource.PARAMEDIC` AND
  `breathing_after_airway is False` AND `can_walk is not True` (ADR-007).
- Missing START inputs (`None`) never count as normal (default to at least `YELLOW`).
- `Victim.unstable` is strictly `airway_compromised is True or uncontrolled_bleeding is True`
  (Rule 5, `docs/CONTRACTS.md`, aligned with `state.py`).
- Bystander `heavy_bleeding=True` escalates `priority` to `RED` (provisional) and sets
  effective `uncontrolled_bleeding=True` for safe follow-up merges, without directly
  setting `Victim.unstable=True`.
- Contradictory `can_walk=True` with `breathing_after_airway is False` or any red flag
  resolves conservatively to `RED` (never falsely `GREEN` or `BLACK`).
- `resp_rate == 0` is treated as a red flag (`RED`) unless `PARAMEDIC` confirms
  `breathing_after_airway is False` (`BLACK`).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from contracts.schemas import (
    Priority,
    TriageSource,
    TriageUpdateRequest,
    Victim,
    VictimObservation,
)

# Configurable heuristic threshold for adult START high respiratory rate (Rule 4, Rule 10).
START_MAX_NORMAL_RESP_RATE: Final[int] = 30

# Injury tag -> required hospital capabilities (aligned with `backend/app/core/state.py`).
INJURY_CAPABILITY_MAP: Final[dict[str, tuple[str, ...]]] = {
    "head_injury": ("trauma", "ct", "neuro"),
    "severe_bleeding": ("trauma",),
    "unconscious_breathing": ("trauma", "ct"),
    "not_breathing": ("trauma", "icu"),
    "suspected_spine_injury": ("trauma", "ct", "ortho"),
    "limb_fracture": ("trauma", "ortho"),
    "burn": ("trauma", "burns"),
    "minor_cut": (),
}

_UNKNOWN_TAG_FALLBACK: Final[tuple[str, ...]] = ("trauma",)


def _normalize_tag(raw_tag: str) -> str:
    return raw_tag.strip().lower().replace(" ", "_").replace("-", "_")


def required_capabilities_for_tags(injury_tags: Sequence[str]) -> list[str]:
    """Map injury tags to deduplicated required hospital capabilities in order.

    Matches `state.py` conventions: lowercase, replace spaces and hyphens with `_`.
    Empty/whitespace-only tags are ignored; unknown non-empty tags conservatively
    default to `("trauma",)`.
    """
    capabilities: list[str] = []
    seen: set[str] = set()
    for raw_tag in injury_tags:
        tag = _normalize_tag(raw_tag)
        if not tag:
            continue
        mapped = INJURY_CAPABILITY_MAP.get(tag, _UNKNOWN_TAG_FALLBACK)
        for cap in mapped:
            if cap not in seen:
                seen.add(cap)
                capabilities.append(cap)
    return capabilities


def is_unstable(
    airway_compromised: bool | None = None,
    uncontrolled_bleeding: bool | None = None,
    heavy_bleeding: bool | None = None,
) -> bool:
    """Return True iff airway is compromised or bleeding is uncontrolled (Rule 5).

    `heavy_bleeding` is accepted for observation parity but does NOT set `unstable`
    directly: bystander `heavy_bleeding=True` escalates `priority` to `RED`
    (`provisional=True`), keeping `Victim.unstable` aligned with Rule 5,
    `docs/CONTRACTS.md`, and `state.py`.
    """
    del heavy_bleeding
    return airway_compromised is True or uncontrolled_bleeding is True


def triage_victim(
    *,
    victim_id: str,
    injury_tags: Sequence[str] = (),
    triage_source: TriageSource = TriageSource.BYSTANDER,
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
    """Compute deterministic adult START priority, provisional, unstable, and capabilities.

    Keyword arguments match `backend/app/core/state.py:_stub_triage_victim` for direct swap-in.

    Precedence order:
    1. `breathing_after_airway is False`:
       - `PARAMEDIC` and `can_walk is not True` -> `BLACK` (`provisional=False`, ADR-007).
       - `BYSTANDER` or contradictory `can_walk is True` -> `RED`.
    2. Any red flag -> `RED`:
       - `unstable` (`airway_compromised is True` or `uncontrolled_bleeding is True`)
       - `resp_rate > 30` or `resp_rate == 0`
       - `radial_pulse_present is False` or `cap_refill_gt_2s is True`
       - `obeys_commands is False` or `unresponsive is True`
       - `abnormal_breathing is True` or `heavy_bleeding is True`
    3. `can_walk is True` (with no contradicting red flags) -> `GREEN`.
    4. Otherwise (non-walking normal vitals or missing/unknown START inputs) -> `YELLOW`.
    """
    effective_source = (
        TriageSource.BYSTANDER if triage_source is None else TriageSource(triage_source)
    )
    provisional = effective_source != TriageSource.PARAMEDIC

    unstable = is_unstable(
        airway_compromised=airway_compromised,
        uncontrolled_bleeding=uncontrolled_bleeding,
        heavy_bleeding=heavy_bleeding,
    )
    # Match `state.py`: retain bystander red flags in Victim fields so a partial
    # paramedic update that omits them cannot silently clear the warning.
    effective_obeys = False if unresponsive is True else obeys_commands
    effective_bleeding = True if heavy_bleeding is True else uncontrolled_bleeding

    has_red_flag = (
        unstable
        or (resp_rate is not None and (resp_rate > START_MAX_NORMAL_RESP_RATE or resp_rate == 0))
        or radial_pulse_present is False
        or cap_refill_gt_2s is True
        or effective_obeys is False
        or abnormal_breathing is True
        or heavy_bleeding is True
    )

    if breathing_after_airway is False:
        if effective_source == TriageSource.PARAMEDIC and can_walk is not True:
            priority = Priority.BLACK
        else:
            priority = Priority.RED
    elif has_red_flag:
        priority = Priority.RED
    elif can_walk is True:
        priority = Priority.GREEN
    else:
        priority = Priority.YELLOW

    tags_list = list(injury_tags)
    return Victim(
        id=victim_id,
        priority=priority,
        provisional=provisional,
        unstable=unstable,
        injury_tags=tags_list,
        required_capabilities=required_capabilities_for_tags(tags_list),
        can_walk=can_walk,
        breathing_after_airway=breathing_after_airway,
        resp_rate=resp_rate,
        radial_pulse_present=radial_pulse_present,
        cap_refill_gt_2s=cap_refill_gt_2s,
        obeys_commands=effective_obeys,
        airway_compromised=airway_compromised,
        uncontrolled_bleeding=effective_bleeding,
        triage_source=effective_source,
    )


def triage_observation(victim_id: str, obs: VictimObservation) -> Victim:
    """Triage a bystander `VictimObservation` (always `BYSTANDER`, `provisional=True`)."""
    return triage_victim(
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


def apply_triage_update(existing: Victim, req: TriageUpdateRequest) -> Victim:
    """Merge non-None fields from `req` into `existing` and recompute triage.

    Hard Rule 3 safeguard: once a victim has finalized `PARAMEDIC` triage, a
    `BYSTANDER` update must never overwrite it back to provisional status.

    ADR-007 safeguard: when upgrading a `BYSTANDER` record to `PARAMEDIC` without
    an explicit `req.breathing_after_airway`, do NOT promote a bystander's
    `breathing_after_airway=False` to `BLACK`. Likewise, if a paramedic later
    supplies positive life signs (`resp_rate > 0` or `obeys_commands is True`)
    without restating `breathing_after_airway=False`, clear the stale `False`
    so a living patient never stays stuck as `BLACK`.
    """
    if (
        existing.triage_source == TriageSource.PARAMEDIC
        and req.triage_source == TriageSource.BYSTANDER
    ):
        return existing

    tags = list(req.injury_tags) if req.injury_tags is not None else list(existing.injury_tags)
    resp_rate = req.resp_rate if req.resp_rate is not None else existing.resp_rate

    abnormal_breathing: bool | None = None
    if req.breathing_after_airway is not None:
        breathing_after_airway = req.breathing_after_airway
    elif (
        existing.breathing_after_airway is False
        and req.triage_source == TriageSource.PARAMEDIC
        and (
            existing.triage_source == TriageSource.BYSTANDER
            or (req.resp_rate is not None and req.resp_rate > 0)
            or req.obeys_commands is True
        )
    ):
        breathing_after_airway = None
        if resp_rate is None and req.obeys_commands is not True:
            abnormal_breathing = True
    else:
        breathing_after_airway = existing.breathing_after_airway

    return triage_victim(
        victim_id=existing.id,
        injury_tags=tags,
        triage_source=req.triage_source,
        can_walk=req.can_walk if req.can_walk is not None else existing.can_walk,
        breathing_after_airway=breathing_after_airway,
        resp_rate=resp_rate,
        radial_pulse_present=(
            req.radial_pulse_present
            if req.radial_pulse_present is not None
            else existing.radial_pulse_present
        ),
        cap_refill_gt_2s=(
            req.cap_refill_gt_2s if req.cap_refill_gt_2s is not None else existing.cap_refill_gt_2s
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
        abnormal_breathing=abnormal_breathing,
    )
