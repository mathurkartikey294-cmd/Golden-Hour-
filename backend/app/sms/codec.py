"""Compact <50-byte binary SMS fallback codec and simulated gateway (T19 — Phase 2).

Owner: Pushpit.
Rules:
- Payload MUST stay strictly under 50 bytes (`MAX_SMS_BYTES = 50`).
- ZERO patient identity (no names, phone numbers, Aadhaar, or raw free text).
- CRC-16 integrity check rejects truncated, corrupted, or unsupported packets.
"""

from __future__ import annotations

import base64
import struct
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from contracts.schemas import HospitalRespondAction, IntakeReport, VictimObservation

PROTOCOL_VERSION = 1
MSG_TYPE_INTAKE = 1
MSG_TYPE_HOSPITAL_RESPOND = 2
MAX_SMS_BYTES = 50
_COORD_SCALE = 100_000.0  # ~1.1m latitude precision

# Stable ordered tag tables (never reorder without bumping PROTOCOL_VERSION).
INJURY_TAGS: tuple[str, ...] = (
    "severe_bleeding",
    "unconscious_breathing",
    "not_breathing",
    "head_injury",
    "suspected_spine_injury",
    "limb_fracture",
    "burn",
    "minor_cut",
)
HAZARD_TAGS: tuple[str, ...] = (
    "vehicle_collision",
    "fire",
    "smoke",
    "fuel_leak",
    "trapped",
    "rollover",
    "traffic_congestion",
    "glass_debris",
)
DIRECTIONS: tuple[str | None, ...] = (
    None,
    "NORTHBOUND",
    "SOUTHBOUND",
    "EASTBOUND",
    "WESTBOUND",
    "SERVICE_LANE",
)
_ACTION_TO_CODE: dict[HospitalRespondAction, int] = {
    HospitalRespondAction.ACCEPT: 1,
    HospitalRespondAction.NO_BAY: 2,
    HospitalRespondAction.CT_DOWN: 3,
    HospitalRespondAction.NO_NEURO: 4,
}
_CODE_TO_ACTION: dict[int, HospitalRespondAction] = {v: k for k, v in _ACTION_TO_CODE.items()}

# version(1) + type(1) + count(1) + conf(1) + flags(2) + lat(4) + lng(4) + ts(4) + inj(2) + haz(1) + crc(2) = 23 bytes
_INTAKE_BODY_STRUCT = struct.Struct("<BBBBHiiIHB")
_CRC_STRUCT = struct.Struct("<H")
_INTAKE_TOTAL_SIZE = _INTAKE_BODY_STRUCT.size + _CRC_STRUCT.size  # 23 bytes


def crc16_ccitt(data: bytes) -> int:
    """Compute CRC-16/CCITT-FALSE checksum for SMS packet integrity."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def _encode_tristate(value: bool | None) -> int:
    if value is None:
        return 0
    return 2 if value else 1


def _decode_tristate(code: int) -> bool | None:
    if code == 0:
        return None
    if code == 1:
        return False
    if code == 2:
        return True
    raise ValueError(f"Invalid tri-state code: {code}")


def _normalize_token(raw: str) -> str:
    return raw.strip().lower().replace(" ", "_").replace("-", "_")


def _encode_bitmask(values: list[str], table: tuple[str, ...]) -> int:
    lookup = {tag: idx for idx, tag in enumerate(table)}
    mask = 0
    for raw in values:
        idx = lookup.get(_normalize_token(raw))
        if idx is not None:
            mask |= 1 << idx
    return mask


def _decode_bitmask(mask: int, table: tuple[str, ...]) -> list[str]:
    return [tag for idx, tag in enumerate(table) if mask & (1 << idx)]


def _direction_to_code(direction: str | None) -> int:
    if direction is None:
        return 0
    norm = direction.strip().upper().replace(" ", "_").replace("-", "_")
    for idx, known in enumerate(DIRECTIONS):
        if known == norm:
            return idx
    return 0


def _pack_flags(obs: VictimObservation | None, direction: str | None) -> int:
    fields = (
        obs.can_walk if obs else None,
        obs.unresponsive if obs else None,
        obs.abnormal_breathing if obs else None,
        obs.heavy_bleeding if obs else None,
        obs.airway_compromised if obs else None,
        obs.uncontrolled_bleeding if obs else None,
    )
    bits = 0
    for shift_idx, val in enumerate(fields):
        bits |= _encode_tristate(val) << (shift_idx * 2)
    dir_code = _direction_to_code(direction)
    bits |= (dir_code & 0x07) << 12
    return bits


def _unpack_flags(bits: int) -> tuple[dict[str, bool | None], str | None]:
    names = (
        "can_walk",
        "unresponsive",
        "abnormal_breathing",
        "heavy_bleeding",
        "airway_compromised",
        "uncontrolled_bleeding",
    )
    obs_fields = {
        name: _decode_tristate((bits >> (shift_idx * 2)) & 0x03)
        for shift_idx, name in enumerate(names)
    }
    dir_code = (bits >> 12) & 0x07
    if dir_code >= len(DIRECTIONS):
        raise ValueError(f"Invalid direction code: {dir_code}")
    return obs_fields, DIRECTIONS[dir_code]


def _verify_and_strip_crc(payload: bytes) -> bytes:
    if len(payload) < 4:
        raise ValueError("SMS payload too short.")
    if len(payload) >= MAX_SMS_BYTES:
        raise ValueError(
            f"SMS payload must be strictly under {MAX_SMS_BYTES} bytes, got {len(payload)}."
        )
    body = payload[:-2]
    (expected_crc,) = _CRC_STRUCT.unpack(payload[-2:])
    actual_crc = crc16_ccitt(body)
    if actual_crc != expected_crc:
        raise ValueError("SMS payload CRC mismatch (corrupted or tampered packet).")
    return body


def encode_intake_report(report: IntakeReport) -> bytes:
    """Encode an `IntakeReport` into a 23-byte zero-PII binary SMS payload."""
    if report.victim_count > 255:
        raise ValueError("Compact SMS codec supports victim_count <= 255.")
    ts = report.reported_at
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    ts_sec = int(ts.timestamp())
    if not (0 <= ts_sec <= 0xFFFFFFFF):
        raise ValueError(f"Timestamp out of uint32 range: {report.reported_at.isoformat()}")

    lat_e5 = round(report.lat * _COORD_SCALE)
    lng_e5 = round(report.lng * _COORD_SCALE)
    conf_pct = max(0, min(100, round(report.confidence * 100)))

    # Aggregate vitals conservatively across ALL observations so a walking V1 never hides V2's danger flags.
    obs_list = report.observations
    if obs_list:
        def _agg_danger(attr: str) -> bool | None:
            vals = [getattr(o, attr) for o in obs_list]
            if any(v is True for v in vals):
                return True
            if vals and all(v is False for v in vals):
                return False
            return None

        cw_vals = [o.can_walk for o in obs_list]
        if any(v is False for v in cw_vals):
            agg_can_walk: bool | None = False
        elif cw_vals and all(v is True for v in cw_vals):
            agg_can_walk = True
        else:
            agg_can_walk = None

        from contracts.schemas import VictimObservation as _VO

        primary_obs: _VO | None = _VO(
            label="V1",
            can_walk=agg_can_walk,
            unresponsive=_agg_danger("unresponsive"),
            abnormal_breathing=_agg_danger("abnormal_breathing"),
            heavy_bleeding=_agg_danger("heavy_bleeding"),
            airway_compromised=_agg_danger("airway_compromised"),
            uncontrolled_bleeding=_agg_danger("uncontrolled_bleeding"),
        )
    else:
        primary_obs = None
    all_tags = [tag for obs in obs_list for tag in obs.injury_tags]
    inj_mask = _encode_bitmask(all_tags, INJURY_TAGS)
    haz_mask = _encode_bitmask(report.hazards, HAZARD_TAGS)
    flags = _pack_flags(primary_obs, report.direction)

    body = _INTAKE_BODY_STRUCT.pack(
        PROTOCOL_VERSION,
        MSG_TYPE_INTAKE,
        report.victim_count,
        conf_pct,
        flags,
        lat_e5,
        lng_e5,
        ts_sec,
        inj_mask,
        haz_mask,
    )
    payload = body + _CRC_STRUCT.pack(crc16_ccitt(body))
    if len(payload) >= MAX_SMS_BYTES:
        raise ValueError(f"Encoded SMS payload exceeded {MAX_SMS_BYTES - 1} bytes.")
    return payload


def decode_intake_report(payload: bytes) -> IntakeReport:
    """Decode and validate a binary SMS intake payload back into `IntakeReport`."""
    body = _verify_and_strip_crc(payload)
    if len(body) != _INTAKE_BODY_STRUCT.size:
        raise ValueError(
            f"Unexpected intake SMS body length: {len(body)} (expected {_INTAKE_BODY_STRUCT.size})."
        )
    (
        version,
        msg_type,
        victim_count,
        conf_pct,
        flags,
        lat_e5,
        lng_e5,
        ts_sec,
        inj_mask,
        haz_mask,
    ) = _INTAKE_BODY_STRUCT.unpack(body)

    if version != PROTOCOL_VERSION:
        raise ValueError(f"Unsupported SMS protocol version: {version}")
    if msg_type != MSG_TYPE_INTAKE:
        raise ValueError(f"Expected intake message type {MSG_TYPE_INTAKE}, got {msg_type}")
    if victim_count < 1:
        raise ValueError("Decoded victim_count must be >= 1.")
    if conf_pct > 100:
        raise ValueError(f"Invalid confidence percentage: {conf_pct}")

    obs_fields, direction = _unpack_flags(flags)
    injury_tags = _decode_bitmask(inj_mask, INJURY_TAGS)
    hazards = _decode_bitmask(haz_mask, HAZARD_TAGS)
    obs = VictimObservation(label="V1", injury_tags=injury_tags, **obs_fields)

    return IntakeReport(
        lat=lat_e5 / _COORD_SCALE,
        lng=lng_e5 / _COORD_SCALE,
        reported_at=datetime.fromtimestamp(ts_sec, tz=timezone.utc),
        victim_count=victim_count,
        observations=[obs],
        hazards=hazards,
        confidence=conf_pct / 100.0,
        raw_text=None,  # Zero raw caller text/PII carried over SMS.
        direction=direction,
    )


def encode_intake_ascii(report: IntakeReport) -> str:
    """Encode `IntakeReport` as URL-safe Base64 ASCII (32 bytes, strictly <50 bytes)."""
    ascii_payload = base64.urlsafe_b64encode(encode_intake_report(report)).decode("ascii")
    if len(ascii_payload.encode("ascii")) >= MAX_SMS_BYTES:
        raise ValueError(f"ASCII SMS payload exceeded {MAX_SMS_BYTES - 1} bytes.")
    return ascii_payload


def decode_intake_ascii(text: str) -> IntakeReport:
    """Decode a strict URL-safe Base64 ASCII SMS payload (<50 bytes) into `IntakeReport`."""
    if not isinstance(text, str) or len(text.encode("ascii", errors="replace")) >= MAX_SMS_BYTES:
        raise ValueError(f"ASCII SMS payload must be strictly < {MAX_SMS_BYTES} bytes.")
    try:
        raw = base64.b64decode(text.encode("ascii"), altchars=b"-_", validate=True)
    except Exception as exc:
        raise ValueError("ASCII SMS payload is not valid URL-safe Base64.") from exc
    return decode_intake_report(raw)


def encode_hospital_response(
    hospital_id: str,
    incident_id: str,
    action: HospitalRespondAction,
) -> bytes:
    """Encode a compact zero-PII hospital response SMS (<50 bytes)."""
    h_bytes = hospital_id.encode("ascii")
    i_bytes = incident_id.encode("ascii")
    if not (1 <= len(h_bytes) <= 20) or not (1 <= len(i_bytes) <= 20):
        raise ValueError("hospital_id and incident_id must be 1..20 ASCII bytes.")
    header = struct.pack(
        "<BBBBB",
        PROTOCOL_VERSION,
        MSG_TYPE_HOSPITAL_RESPOND,
        _ACTION_TO_CODE[action],
        len(h_bytes),
        len(i_bytes),
    )
    body = header + h_bytes + i_bytes
    payload = body + _CRC_STRUCT.pack(crc16_ccitt(body))
    if len(payload) >= MAX_SMS_BYTES:
        raise ValueError(
            f"Hospital response SMS payload must be < {MAX_SMS_BYTES} bytes, got {len(payload)}."
        )
    return payload


def decode_hospital_response(payload: bytes) -> tuple[str, str, HospitalRespondAction]:
    """Decode a compact hospital response SMS into `(hospital_id, incident_id, action)`."""
    body = _verify_and_strip_crc(payload)
    if len(body) < 5:
        raise ValueError("Truncated hospital response SMS header.")
    version, msg_type, action_code, h_len, i_len = struct.unpack("<BBBBB", body[:5])
    if version != PROTOCOL_VERSION:
        raise ValueError(f"Unsupported SMS protocol version: {version}")
    if msg_type != MSG_TYPE_HOSPITAL_RESPOND:
        raise ValueError(f"Expected hospital response type {MSG_TYPE_HOSPITAL_RESPOND}, got {msg_type}")
    action = _CODE_TO_ACTION.get(action_code)
    if action is None:
        raise ValueError(f"Unknown hospital action code: {action_code}")
    if not (1 <= h_len <= 20) or not (1 <= i_len <= 20):
        raise ValueError("Hospital response SMS IDs must be 1..20 bytes.")
    if len(body) != 5 + h_len + i_len:
        raise ValueError("Hospital response SMS length mismatch.")
    hospital_id = body[5 : 5 + h_len].decode("ascii")
    incident_id = body[5 + h_len :].decode("ascii")
    return hospital_id, incident_id, action


@dataclass(frozen=True)
class SmsDeliveryRecord:
    sender: str
    recipient: str
    payload: bytes
    delivered: bool
    reason: str = "ok"


class SimulatedSmsGateway:
    """In-memory simulated SMS gateway enforcing `<50 byte` frames with fault hooks."""

    def __init__(self, *, max_bytes: int = MAX_SMS_BYTES) -> None:
        self.max_bytes = max_bytes
        self._queue: deque[SmsDeliveryRecord] = deque()
        self.history: list[SmsDeliveryRecord] = []
        self._drop_next = False
        self._corrupt_next = False

    def drop_next_message(self) -> None:
        self._drop_next = True

    def corrupt_next_message(self) -> None:
        self._corrupt_next = True

    def send_raw(self, *, sender: str, recipient: str, payload: bytes) -> SmsDeliveryRecord:
        if len(payload) < 4 or len(payload) >= self.max_bytes:
            raise ValueError(
                f"SMS rejected: payload {len(payload)} bytes must be strictly < {self.max_bytes} (min 4 bytes)."
            )
        if self._drop_next:
            self._drop_next = False
            rec = SmsDeliveryRecord(sender, recipient, payload, delivered=False, reason="simulated_drop")
            self.history.append(rec)
            return rec

        wire_bytes = payload
        if self._corrupt_next:
            self._corrupt_next = False
            flipped = bytearray(payload)
            flipped[len(flipped) // 2] ^= 0x01
            wire_bytes = bytes(flipped)

        rec = SmsDeliveryRecord(sender, recipient, wire_bytes, delivered=True, reason="queued")
        self._queue.append(rec)
        self.history.append(rec)
        return rec

    def send_intake(self, *, sender: str, recipient: str, report: IntakeReport) -> SmsDeliveryRecord:
        return self.send_raw(sender=sender, recipient=recipient, payload=encode_intake_report(report))

    def send_hospital_response(
        self,
        *,
        sender: str,
        recipient: str,
        hospital_id: str,
        incident_id: str,
        action: HospitalRespondAction,
    ) -> SmsDeliveryRecord:
        payload = encode_hospital_response(hospital_id, incident_id, action)
        return self.send_raw(sender=sender, recipient=recipient, payload=payload)

    def receive_next(self) -> dict[str, Any] | None:
        """Pop and decode the next queued SMS frame, or return `None` if queue is empty."""
        if not self._queue:
            return None
        rec = self._queue.popleft()
        body = _verify_and_strip_crc(rec.payload)
        if len(body) < 2:
            raise ValueError("Truncated SMS frame.")
        msg_type = body[1]
        if msg_type == MSG_TYPE_INTAKE:
            return {"kind": "intake", "sender": rec.sender, "data": decode_intake_report(rec.payload)}
        if msg_type == MSG_TYPE_HOSPITAL_RESPOND:
            h_id, inc_id, action = decode_hospital_response(rec.payload)
            return {
                "kind": "hospital_respond",
                "sender": rec.sender,
                "hospital_id": h_id,
                "incident_id": inc_id,
                "action": action,
            }
        raise ValueError(f"Unknown SMS msg_type: {msg_type}")
