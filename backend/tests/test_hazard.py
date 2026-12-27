"""Tests for T24 non-diagnostic photo hazard detection & dispatcher confirmation."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.ai import hazard
from backend.app.api.auth import AuthManager, Role
from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.main import create_app

JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
WEBP_BYTES = b"RIFF\x1a\x00\x00\x00WEBP" + b"\x00" * 32


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def test_magic_byte_sniffing_and_validation() -> None:
    assert hazard.sniff_image_mime(JPEG_BYTES) == "image/jpeg"
    assert hazard.sniff_image_mime(PNG_BYTES) == "image/png"
    assert hazard.sniff_image_mime(WEBP_BYTES) == "image/webp"
    assert hazard.sniff_image_mime(b"not an image") is None

    raw, mime = hazard.decode_and_validate_image("data:image/jpeg;base64," + _b64(JPEG_BYTES))
    assert raw == JPEG_BYTES
    assert mime == "image/jpeg"

    # Spoofed extension/data-URL header with non-image bytes must fail.
    with pytest.raises(ValueError, match="Unsupported or invalid image format"):
        hazard.decode_and_validate_image("data:image/jpeg;base64," + _b64(b"#!/bin/sh echo hi"))

    with pytest.raises(ValueError, match="limit"):
        hazard.decode_and_validate_image(_b64(JPEG_BYTES + b"0" * hazard.MAX_IMAGE_BYTES))


def test_hazard_analysis_filters_to_4_hazards_and_rejects_forbidden_keys() -> None:
    ok = hazard.analyze_photo_hazards(
        _b64(PNG_BYTES),
        detector_fn=lambda _b, _m: {
            "hazards": [
                {"hazard": "fire", "confidence": 0.91, "note": "visible flame"},
                {"hazard": "smoke", "confidence": 0.84},
                {"hazard": "head_injury", "confidence": 0.99},  # Must be stripped!
                {"hazard": "rollover", "confidence": 1.5},  # Out of bounds -> dropped!
            ]
        },
    )
    assert ok.used_fallback is False
    assert ok.non_diagnostic is True
    assert ok.requires_dispatcher_confirmation is True
    assert ok.media_deleted is True
    assert [h.hazard for h in ok.hazards] == ["fire", "smoke"]

    bad = hazard.analyze_photo_hazards(
        _b64(JPEG_BYTES),
        detector_fn=lambda _b, _m: {
            "priority": "RED",
            "hazards": [{"hazard": "fire", "confidence": 0.9}],
        },
    )
    assert bad.used_fallback is True
    assert bad.hazards == []
    assert bad.media_deleted is True
    assert "forbidden" in (bad.error or "").lower()


def test_gemini_vision_adapter_uses_image_content_and_parses_strict_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-vision-model")
    captured: list[dict[str, Any]] = []

    class _FakeInteractions:
        def create(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return type(
                "Resp",
                (),
                {
                    "output_text": json.dumps(
                        {"hazards": [{"hazard": "rollover", "confidence": 0.88}]}
                    )
                },
            )()

    class _FakeClient:
        interactions = _FakeInteractions()

    res = hazard.analyze_photo_hazards(_b64(WEBP_BYTES), genai_client=_FakeClient())
    assert res.provider == "gemini_vision"
    assert res.used_fallback is False
    assert res.media_deleted is True
    assert [h.hazard for h in res.hazards] == ["rollover"]
    assert captured[0]["input"][1]["type"] == "image"
    assert captured[0]["input"][1]["mime_type"] == "image/webp"


def test_api_analyze_never_mutates_and_confirm_requires_dispatcher_rbac(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setenv("HAZARD_PROVIDER", "yolo")  # No weights configured -> fallback.

    auth = AuthManager(
        enabled=True,
        secret_key="unit-test-secret-key-for-t24-only",
        users={},
    )
    disp_token = auth.issue_token(
        type("P", (), {"actor_id": "disp1", "role": Role.DISPATCHER, "hospital_id": None, "ambulance_id": None, "authenticated": True})()
    )
    crew_token = auth.issue_token(
        type("P", (), {"actor_id": "crew1", "role": Role.CREW, "hospital_id": None, "ambulance_id": "SIM-A01", "authenticated": True})()
    )

    db_path = tmp_path / "hazard_api.db"
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}"))
    app = create_app(state_store=store, auth_manager=auth)
    try:
        with TestClient(app) as client:
            created = client.post(
                "/intake/text",
                json={"text": "Car collision, 2 log ghayal", "lat": 28.74, "lng": 77.15},
            )
            assert created.status_code == 201
            inc_id = created.json()["incident"]["id"]
            assert created.json()["incident"]["hazards"] == ["vehicle_collision"]

            # Analyze photo -> returns fallback cleanly, NEVER modifies incident.
            an = client.post("/hazards/analyze", json={"image_base64": _b64(JPEG_BYTES)})
            assert an.status_code == 200
            an_body = an.json()
            assert an_body["non_diagnostic"] is True
            assert an_body["requires_dispatcher_confirmation"] is True
            assert an_body["media_deleted"] is True
            assert store.get_incident(inc_id).hazards == ["vehicle_collision"]

            # CREW cannot confirm hazards (RBAC).
            denied = client.post(
                f"/incidents/{inc_id}/hazards/confirm",
                headers={"Authorization": f"Bearer {crew_token}"},
                json={"hazards": ["fire"]},
            )
            assert denied.status_code == 403

            # Disallowed non-scene hazard rejected with 400.
            bad_hz = client.post(
                f"/incidents/{inc_id}/hazards/confirm",
                headers={"Authorization": f"Bearer {disp_token}"},
                json={"hazards": ["head_injury"]},
            )
            assert bad_hz.status_code == 400

            # DISPATCHER confirms allowed hazards -> merged + audited + replay event logged.
            ok_hz = client.post(
                f"/incidents/{inc_id}/hazards/confirm",
                headers={"Authorization": f"Bearer {disp_token}"},
                json={"hazards": ["fire", "smoke"]},
            )
            assert ok_hz.status_code == 200
            assert set(ok_hz.json()["incident"]["hazards"]) == {
                "vehicle_collision",
                "fire",
                "smoke",
            }
            audit_rows = store.list_override_audit()
            assert any(r["action"] == "HAZARDS_CONFIRMED" for r in audit_rows)
    finally:
        store.close()
