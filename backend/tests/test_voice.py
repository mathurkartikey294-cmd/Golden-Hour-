"""Tests for T22 Hinglish/Hindi/English voice intake & fallback safety."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.ai import voice
from backend.app.ai.intake import ButtonFallbackInput
from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.main import create_app

NOW = datetime(2026, 12, 27, 11, 0, 0, tzinfo=timezone.utc)
LAT = 28.7495
LNG = 77.1525


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def test_decode_audio_payload_valid_and_rejects_bad_inputs() -> None:
    raw, mime = voice.decode_audio_payload(_b64(b"RIFF\x00\x00\x00\x00WAVE"), "audio/x-wav; codecs=1")
    assert raw.startswith(b"RIFF")
    assert mime == "audio/wav"

    # Data URL prefix supported cleanly.
    raw2, mime2 = voice.decode_audio_payload(
        "data:audio/webm;base64," + _b64(b"webm-bytes"),
        "",
    )
    assert raw2 == b"webm-bytes"
    assert mime2 == "audio/webm"

    with pytest.raises(ValueError, match="empty"):
        voice.decode_audio_payload("   ", "audio/wav")

    with pytest.raises(ValueError, match="Unsupported audio MIME"):
        voice.decode_audio_payload(_b64(b"abc"), "application/pdf")

    with pytest.raises(ValueError, match="base64"):
        voice.decode_audio_payload("!!!not-base64!!!", "audio/wav")

    with pytest.raises(ValueError, match="limit"):
        voice.decode_audio_payload(_b64(b"a" * (voice.MAX_AUDIO_BYTES + 1)), "audio/wav")


def test_voice_intake_transcribes_and_routes_without_priority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    res = voice.process_voice_intake(
        audio_base64=_b64(b"fake-noisy-wav"),
        mime_type="audio/wav",
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
        transcribe_fn=lambda _b, _m: "Mukarba flyover pe takkar, 4 log ghayal, ek behosh",
    )
    assert res.transcription_provider == "custom_transcriber"
    assert res.used_voice_fallback is False
    assert res.media_deleted is True
    assert res.extraction.report.victim_count == 4
    assert len(res.extraction.report.observations) == 1
    assert res.extraction.report.observations[0].unresponsive is True
    assert "priority" not in res.extraction.report.model_dump()


def test_noisy_or_empty_audio_falls_back_cleanly_to_text_and_buttons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    # Background noise returns empty transcript -> merges typed fallback text + buttons safely.
    res_noise = voice.process_voice_intake(
        audio_base64=_b64(b"background-traffic-noise"),
        mime_type="audio/wav",
        fallback_text="2 log ghayal, tez khoon beh raha hai",
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
        buttons=ButtonFallbackInput(heavy_bleeding=True),
        transcribe_fn=lambda _b, _m: "   ",
    )
    assert res_noise.used_voice_fallback is True
    assert res_noise.media_deleted is True
    assert any("No clear speech" in w for w in res_noise.warnings)
    assert res_noise.extraction.report.victim_count == 2
    assert res_noise.extraction.report.observations[0].heavy_bleeding is True

    # Corrupt/invalid audio never crashes emergency intake.
    res_bad = voice.process_voice_intake(
        audio_base64="not-valid-b64$$$",
        mime_type="audio/ogg",
        fallback_text="Accident hua hai, 3 log ghayal",
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
    )
    assert res_bad.used_voice_fallback is True
    assert res_bad.media_deleted is True
    assert res_bad.voice_error is not None
    assert res_bad.extraction.report.victim_count == 3

    # Accidental spoken phone/Aadhaar digits are scrubbed from returned transcript (Rule 11).
    res_pii = voice.process_voice_intake(
        audio_base64=_b64(b"fake-audio-with-pii"),
        mime_type="audio/wav",
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
        transcribe_fn=lambda _b, _m: "2 log ghayal, mera number 9876543210 aur 1234 5678 9012 hai",
    )
    assert "9876543210" not in res_pii.transcript
    assert "1234 5678 9012" not in res_pii.transcript
    assert "[REDACTED]" in res_pii.transcript


def test_gemini_audio_adapter_uses_interactions_audio_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-audio-model")
    captured: list[dict[str, Any]] = []

    class _FakeInteractions:
        def create(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return type("Resp", (), {"output_text": "3 log ghayal, aag lagi hai"})()

    class _FakeClient:
        interactions = _FakeInteractions()

    text = voice._transcribe_with_gemini(b"audio-bytes", "audio/wav", client=_FakeClient())
    assert text == "3 log ghayal, aag lagi hai"
    assert captured[0]["model"] == "gemini-test-audio-model"
    assert captured[0]["input"][1]["type"] == "audio"
    assert captured[0]["input"][1]["mime_type"] == "audio/wav"


def test_voice_intake_api_endpoint_fallback_and_zero_media_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setenv("VOICE_PROVIDER", "whisper")  # Not installed -> graceful fallback.

    db_path = tmp_path / "voice_api.db"
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}"))
    app = create_app(state_store=store)
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/intake/voice",
                json={
                    "audio_base64": _b64(b"RIFF1234WAVE"),
                    "mime_type": "audio/wav",
                    "fallback_text": "NH-44 pe takkar, 3 log ghayal, ek behosh",
                    "lat": LAT,
                    "lng": LNG,
                    "direction": "NORTHBOUND",
                },
            )
            assert resp.status_code == 201
            data = resp.json()
            assert data["used_voice_fallback"] is True
            assert data["media_deleted"] is True
            assert data["incident"]["victim_count"] == 3
            assert len(data["assignments"]) == 3
            assert "priority" not in data
            # Only V1 gets RED; V2..V3 remain unknown YELLOW.
            assert [v["priority"] for v in data["incident"]["victims"]] == [
                "RED",
                "YELLOW",
                "YELLOW",
            ]
    finally:
        store.close()
