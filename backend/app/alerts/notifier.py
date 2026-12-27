"""Blood bank and fire/police rule-based alerts + event replay builder (T20 — Phase 2).

Owner: Pushpit.
Hard rules:
- Test chats only (`TELEGRAM_BLOOD_BANK_CHAT_ID`, `TELEGRAM_MULTI_AGENCY_CHAT_ID` from env).
- Zero patient identity in alert payloads (no names, phone numbers, Aadhaar, raw text).
- Alerts fire strictly on deterministic rules; never spam every agency unconditionally.
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from contracts.schemas import Incident, LiveEvent, Priority

_BLOOD_INJURY_TAGS = frozenset({"severe_bleeding"})
_FIRE_HAZARDS = frozenset({"fire", "smoke", "fuel_leak", "trapped"})
_POLICE_HAZARDS = frozenset({"vehicle_collision", "rollover", "traffic_congestion", "fuel_leak"})
_AADHAAR_OR_PHONE_RE = re.compile(r"\d{10,12}")

AlertSendFn = Callable[[str, str], Awaitable[Any]]


def _norm_set(values: Sequence[str]) -> set[str]:
    return {v.strip().lower().replace(" ", "_").replace("-", "_") for v in values if v.strip()}


def _assert_zero_pii(text: str) -> None:
    compact = re.sub(r"[\s\-]+", "", text)
    if _AADHAAR_OR_PHONE_RE.search(compact):
        raise ValueError("Refusing to emit alert containing potential phone/Aadhaar digits.")


@dataclass(frozen=True)
class AgencyAlert:
    agency: str  # "BLOOD_BANK" | "FIRE" | "POLICE"
    incident_id: str
    rule_triggered: str
    target_chat_id: str | None
    message: str
    dispatched: bool
    mode: str  # "sent_test_chat" | "dry_run_no_chat_id"

    def to_dict(self) -> dict[str, Any]:
        return {
            "agency": self.agency,
            "incident_id": self.incident_id,
            "rule_triggered": self.rule_triggered,
            "configured": bool(self.target_chat_id),
            "message": self.message,
            "dispatched": self.dispatched,
            "mode": self.mode,
        }


def should_alert_blood_bank(incident: Incident) -> str | None:
    """Return rule reason iff blood bank alert should fire, else `None`."""
    for v in incident.victims:
        tags = _norm_set(v.injury_tags)
        if v.uncontrolled_bleeding is True:
            return "uncontrolled_bleeding_victim"
        if tags & _BLOOD_INJURY_TAGS:
            return "severe_bleeding_tag"
        if v.priority == Priority.RED and v.unstable is True:
            return "unstable_red_victim"
    return None


def should_alert_fire(incident: Incident) -> str | None:
    """Return rule reason iff fire/rescue alert should fire, else `None`."""
    matched = sorted(_norm_set(incident.hazards) & _FIRE_HAZARDS)
    if matched:
        return f"hazards:{','.join(matched)}"
    return None


def should_alert_police(incident: Incident) -> str | None:
    """Return rule reason iff police/traffic alert should fire, else `None`."""
    reasons: list[str] = []
    if incident.victim_count >= 2:
        reasons.append(f"multi_victim({incident.victim_count})")
    matched = sorted(_norm_set(incident.hazards) & _POLICE_HAZARDS)
    if matched:
        reasons.append(f"hazards:{','.join(matched)}")
    return ";".join(reasons) if reasons else None


def _format_alert_message(
    *,
    agency: str,
    incident: Incident,
    rule_triggered: str,
    data_mode: str = "SIMULATED",
) -> str:
    msg = (
        f"[{data_mode}] {agency} ALERT | Incident={incident.id} "
        f"| Victims={incident.victim_count} (zero PII) "
        f"| Loc=({incident.lat:.5f},{incident.lng:.5f}) "
        f"| Rule={rule_triggered}"
    )
    _assert_zero_pii(msg)
    return msg


class MultiAgencyNotifier:
    """Rule-based zero-PII notifier restricted to configured test chat IDs."""

    def __init__(
        self,
        *,
        blood_bank_chat_id: str | None = None,
        multi_agency_chat_id: str | None = None,
        send_fn: AlertSendFn | None = None,
        data_mode: str = "SIMULATED",
    ) -> None:
        self.blood_bank_chat_id = (
            blood_bank_chat_id
            if blood_bank_chat_id is not None
            else (os.getenv("TELEGRAM_BLOOD_BANK_CHAT_ID", "").strip() or None)
        )
        self.multi_agency_chat_id = (
            multi_agency_chat_id
            if multi_agency_chat_id is not None
            else (os.getenv("TELEGRAM_MULTI_AGENCY_CHAT_ID", "").strip() or None)
        )
        self._send_fn = send_fn
        self.data_mode = data_mode

    def evaluate(self, incident: Incident) -> list[tuple[str, str, str | None, str]]:
        """Evaluate rules and return `(agency, rule_triggered, chat_id, message)` tuples."""
        checks = (
            ("BLOOD_BANK", should_alert_blood_bank(incident), self.blood_bank_chat_id),
            ("FIRE", should_alert_fire(incident), self.multi_agency_chat_id),
            ("POLICE", should_alert_police(incident), self.multi_agency_chat_id),
        )
        triggered: list[tuple[str, str, str | None, str]] = []
        for agency, rule, chat_id in checks:
            if rule is None:
                continue
            msg = _format_alert_message(
                agency=agency,
                incident=incident,
                rule_triggered=rule,
                data_mode=self.data_mode,
            )
            triggered.append((agency, rule, chat_id, msg))
        return triggered

    async def notify(self, incident: Incident) -> list[AgencyAlert]:
        """Evaluate alert rules and send only to configured test chat IDs (else dry-run)."""
        alerts: list[AgencyAlert] = []
        for agency, rule, chat_id, msg in self.evaluate(incident):
            if chat_id and self._send_fn is not None:
                try:
                    await self._send_fn(chat_id, msg)
                    alerts.append(
                        AgencyAlert(
                            agency=agency,
                            incident_id=incident.id,
                            rule_triggered=rule,
                            target_chat_id=chat_id,
                            message=msg,
                            dispatched=True,
                            mode="sent_test_chat",
                        )
                    )
                except Exception:
                    # Isolate per-agency failure so Blood Bank outage never blocks Fire/Police.
                    alerts.append(
                        AgencyAlert(
                            agency=agency,
                            incident_id=incident.id,
                            rule_triggered=rule,
                            target_chat_id=chat_id,
                            message=msg,
                            dispatched=False,
                            mode="send_failed",
                        )
                    )
            else:
                alerts.append(
                    AgencyAlert(
                        agency=agency,
                        incident_id=incident.id,
                        rule_triggered=rule,
                        target_chat_id=chat_id,
                        message=msg,
                        dispatched=False,
                        mode="dry_run_no_chat_id",
                    )
                )
        return alerts


def _summarize_event(event: LiveEvent) -> str:
    p = event.payload
    if event.type == "INCIDENT_CREATED":
        return f"Incident created ({p.get('victim_count', '?')} victim(s), provisional)"
    if event.type == "INCIDENT_MERGED":
        return (
            f"Duplicate merged (max={p.get('victim_count', '?')}, "
            f"reports={p.get('report_count', '?')}, conflict={p.get('count_conflict', False)})"
        )
    if event.type == "INCIDENT_SPLIT":
        return f"Split {len(p.get('moved_victim_ids', []))} victim(s) into {p.get('child_incident_id')}"
    if event.type == "HOSPITAL_UPDATED":
        return f"Hospital {p.get('hospital_id')} -> {p.get('action')}"
    if event.type == "HOSPITAL_UNKNOWN":
        return f"Hospital {p.get('hospital_id')} UNKNOWN — call hospital"
    if event.type == "TRIAGE_UPDATED":
        return f"Victim {p.get('victim_id')} -> {p.get('priority')} (unstable={p.get('unstable')})"
    if event.type == "AMBULANCE_UPDATED":
        return f"Ambulance {p.get('ambulance_id')} -> {p.get('status')}"
    if event.type == "CHAOS_INJECTED":
        return f"Chaos injected: {p.get('event_type')}"
    if event.type == "PLAN_UPDATED":
        rerouted = p.get("rerouted_victims", [])
        return f"Plan updated ({p.get('reason')}, rerouted={len(rerouted)})"
    if event.type == "AGENCY_ALERTS_EVALUATED":
        return f"Agency alerts evaluated ({len(p.get('alerts', []))} triggered)"
    if event.type == "HAZARDS_CONFIRMED":
        return f"Dispatcher confirmed hazards: {', '.join(p.get('hazards', []))}"
    return event.type


def build_incident_replay(events: Sequence[LiveEvent], incident_id: str) -> dict[str, Any]:
    """Reconstruct a chronological replay timeline and final summary state from event log."""
    inc_events = [e for e in events if e.incident_id == incident_id]
    t0 = inc_events[0].timestamp if inc_events else None

    steps: list[dict[str, Any]] = []
    victim_count: int | None = None
    report_count = 0
    count_conflict = False
    hospital_statuses: dict[str, str] = {}
    victim_priorities: dict[str, str] = {}
    chaos_events: list[str] = []
    last_plan_reason: str | None = None

    for idx, event in enumerate(inc_events, start=1):
        offset_sec = round((event.timestamp - t0).total_seconds(), 3) if t0 else 0.0
        p = event.payload

        if event.type == "INCIDENT_CREATED":
            victim_count = p.get("victim_count", victim_count)
            report_count = 1
        elif event.type == "INCIDENT_MERGED":
            victim_count = p.get("victim_count", victim_count)
            report_count = p.get("report_count", report_count + 1)
            count_conflict = bool(p.get("count_conflict", count_conflict))
        elif event.type in {"HOSPITAL_UPDATED", "HOSPITAL_UNKNOWN"}:
            hid = p.get("hospital_id")
            hstatus = p.get("status")
            if isinstance(hid, str) and isinstance(hstatus, str):
                hospital_statuses[hid] = hstatus
        elif event.type == "TRIAGE_UPDATED":
            vid = p.get("victim_id")
            prio = p.get("priority")
            if isinstance(vid, str) and isinstance(prio, str):
                victim_priorities[vid] = prio
        elif event.type == "CHAOS_INJECTED":
            et = p.get("event_type")
            if isinstance(et, str):
                chaos_events.append(et)
        elif event.type == "PLAN_UPDATED":
            reason = p.get("reason")
            if isinstance(reason, str):
                last_plan_reason = reason

        steps.append(
            {
                "step": idx,
                "offset_sec": offset_sec,
                "type": event.type,
                "timestamp": event.timestamp.isoformat(),
                "summary": _summarize_event(event),
                "payload": p,
            }
        )

    return {
        "incident_id": incident_id,
        "event_count": len(steps),
        "steps": steps,
        "replayed_state": {
            "victim_count": victim_count,
            "report_count": report_count,
            "count_conflict": count_conflict,
            "hospital_statuses": hospital_statuses,
            "victim_priorities": victim_priorities,
            "chaos_events": chaos_events,
            "last_plan_reason": last_plan_reason,
        },
        "events": [e.model_dump(mode="json") for e in inc_events],
    }
