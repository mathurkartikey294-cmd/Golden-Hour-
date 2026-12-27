"""Unit tests for T19 compact <50-byte SMS codec and simulated gateway."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.app.sms.codec import (
    MAX_SMS_BYTES,
    SimulatedSmsGateway,
    decode_hospital_response,
    decode_intake_ascii,
    decode_intake_report,
    encode_hospital_response,
    encode_intake_ascii,
    encode_intake_report,
)
from contracts.schemas import HospitalRespondAction, IntakeReport, VictimObservation


def _sample_report() -> IntakeReport:
    return IntakeReport(
        lat=28.74951,
        lng=77.15254,
        reported_at=datetime(2026, 12, 27, 6, 0, 0, tzinfo=timezone.utc),
        victim_count=6,
        observations=[
            VictimObservation(
                label="V1",
                injury_tags=["head_injury", "severe_bleeding"],
                can_walk=False,
                unresponsive=True,
                abnormal_breathing=None,
                heavy_bleeding=True,
                airway_compromised=True,
                uncontrolled_bleeding=True,
            )
        ],
        hazards=["vehicle_collision", "smoke"],
        confidence=0.86,
        raw_text="Private caller note Ramesh 9876543210 must NEVER enter SMS",
        direction="NORTHBOUND",
    )


def test_intake_binary_and_ascii_roundtrip_under_50_bytes_and_zero_pii() -> None:
    report = _sample_report()
    raw = encode_intake_report(report)
    ascii_msg = encode_intake_ascii(report)

    assert len(raw) == 23
    assert len(raw) < MAX_SMS_BYTES
    assert len(ascii_msg.encode("ascii")) < MAX_SMS_BYTES

    decoded = decode_intake_report(raw)
    assert decoded.lat == pytest.approx(report.lat, abs=1e-5)
    assert decoded.lng == pytest.approx(report.lng, abs=1e-5)
    assert decoded.reported_at == report.reported_at
    assert decoded.victim_count == 6
    assert decoded.confidence == pytest.approx(0.86, abs=0.01)
    assert decoded.direction == "NORTHBOUND"
    assert decoded.raw_text is None
    assert set(decoded.hazards) == {"vehicle_collision", "smoke"}

    obs = decoded.observations[0]
    assert set(obs.injury_tags) == {"head_injury", "severe_bleeding"}
    assert obs.can_walk is False
    assert obs.unresponsive is True
    assert obs.abnormal_breathing is None
    assert obs.heavy_bleeding is True
    assert obs.airway_compromised is True
    assert obs.uncontrolled_bleeding is True

    # ASCII base64 round-trip matches identically.
    assert decode_intake_ascii(ascii_msg) == decoded


def test_hospital_response_roundtrip_under_50_bytes() -> None:
    for action in HospitalRespondAction:
        payload = encode_hospital_response("SIM-H01", "INC-A1B2C3D4", action)
        assert len(payload) < MAX_SMS_BYTES
        h_id, inc_id, decoded_action = decode_hospital_response(payload)
        assert (h_id, inc_id, decoded_action) == ("SIM-H01", "INC-A1B2C3D4", action)


def test_corrupted_truncated_and_oversized_payloads_rejected() -> None:
    raw = bytearray(encode_intake_report(_sample_report()))
    raw[5] ^= 0xFF
    with pytest.raises(ValueError, match="CRC"):
        decode_intake_report(bytes(raw))

    with pytest.raises(ValueError, match="short"):
        decode_intake_report(b"\x01\x01")

    with pytest.raises(ValueError, match="strictly under 50"):
        decode_intake_report(b"x" * 50)


def test_simulated_sms_gateway_send_receive_drop_and_corrupt() -> None:
    gw = SimulatedSmsGateway()
    report = _sample_report()

    rec1 = gw.send_intake(sender="CALLER-SIM", recipient="DISPATCH-SIM", report=report)
    assert rec1.delivered is True
    assert len(rec1.payload) < MAX_SMS_BYTES

    rec2 = gw.send_hospital_response(
        sender="SIM-H01",
        recipient="DISPATCH-SIM",
        hospital_id="SIM-H01",
        incident_id="MCI-104",
        action=HospitalRespondAction.CT_DOWN,
    )
    assert rec2.delivered is True

    msg1 = gw.receive_next()
    assert msg1 is not None and msg1["kind"] == "intake"
    assert msg1["data"].victim_count == 6

    msg2 = gw.receive_next()
    assert msg2 is not None and msg2["kind"] == "hospital_respond"
    assert msg2["action"] == HospitalRespondAction.CT_DOWN
    assert gw.receive_next() is None

    # Drop simulation
    gw.drop_next_message()
    dropped = gw.send_intake(sender="C", recipient="D", report=report)
    assert dropped.delivered is False
    assert gw.receive_next() is None

    # Corruption simulation caught by CRC
    gw.corrupt_next_message()
    gw.send_intake(sender="C", recipient="D", report=report)
    with pytest.raises(ValueError, match="CRC"):
        gw.receive_next()

    # Oversized frame rejected
    with pytest.raises(ValueError, match="strictly < 50"):
        gw.send_raw(sender="C", recipient="D", payload=b"0" * 50)
