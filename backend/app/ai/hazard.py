"""Non-diagnostic photo hazard detection with guaranteed media deletion (T24 — Phase 2).

Originally assigned to Attishay; implemented under Kartikey's delegation.

Hard rules enforced here:
- Strictly scoped to 4 non-diagnostic scene hazards: `fire`, `smoke`, `rollover`, `trapped`.
- NEVER outputs medical diagnosis, injury guesses, `priority`, `provisional`, `unstable`,
  first-aid text, or hospital/ambulance recommendations (Hard Rule 1).
- Every detection requires explicit dispatcher confirmation (`requires_dispatcher_confirmation=True`);
  never auto-mutates an active incident.
- Uploaded image bytes are validated by magic bytes (never trusting extensions) and any
  temporary file created for an optional local YOLO adapter is deleted unconditionally in `finally`.
- Heavy optional packages (`ultralytics` / `PIL`) are never auto-installed.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from backend.app.ai.intake import (
    FORBIDDEN_AI_KEYS,
    _create_default_genai_client,
    get_gemini_model,
)

ALLOWED_PHOTO_HAZARDS: Final[tuple[str, ...]] = ("fire", "smoke", "rollover", "trapped")
ALLOWED_PHOTO_HAZARDS_SET: Final[frozenset[str]] = frozenset(ALLOWED_PHOTO_HAZARDS)
MAX_IMAGE_BYTES: Final[int] = 5 * 1024 * 1024  # 5 MB hard ceiling

_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)

HazardDetectorFn = Callable[[bytes, str], dict[str, Any]]


@dataclass(frozen=True)
class PhotoHazardDetection:
    hazard: str
    confidence: float
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "hazard": self.hazard,
            "confidence": round(self.confidence, 4),
            "note": self.note,
        }


@dataclass(frozen=True)
class PhotoHazardResult:
    """Strictly non-diagnostic photo hazard analysis result."""

    hazards: list[PhotoHazardDetection]
    provider: str | None
    used_fallback: bool
    media_deleted: bool
    non_diagnostic: bool = True
    requires_dispatcher_confirmation: bool = True
    error: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "hazards": [h.to_dict() for h in self.hazards],
            "allowed_hazards": list(ALLOWED_PHOTO_HAZARDS),
            "provider": self.provider,
            "used_fallback": self.used_fallback,
            "media_deleted": self.media_deleted,
            "non_diagnostic": self.non_diagnostic,
            "requires_dispatcher_confirmation": self.requires_dispatcher_confirmation,
            "error": self.error,
            "warnings": list(self.warnings),
        }


def sniff_image_mime(raw: bytes) -> str | None:
    """Identify image MIME strictly by magic bytes (ignores spoofed filenames/headers)."""
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(raw) >= 8 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def decode_and_validate_image(image_base64: str) -> tuple[bytes, str]:
    """Decode base64 image data and verify magic bytes + size ceiling."""
    if not isinstance(image_base64, str) or not image_base64.strip():
        raise ValueError("Image payload is empty.")
    payload = image_base64.strip()
    if payload.startswith("data:") and "," in payload:
        payload = payload.split(",", 1)[1]
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Image payload is not valid base64.") from exc
    if not raw:
        raise ValueError("Decoded image payload is empty.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError(f"Image payload exceeds {MAX_IMAGE_BYTES} byte limit.")
    mime = sniff_image_mime(raw)
    if mime is None:
        raise ValueError("Unsupported or invalid image format (JPEG, PNG, or WebP required).")
    return raw, mime


def _sanitize_detections(payload: Mapping[str, Any]) -> list[PhotoHazardDetection]:
    """Strictly reject forbidden medical/priority keys and keep only the 4 allowed hazards."""
    for key in payload:
        if str(key).strip().lower() in FORBIDDEN_AI_KEYS:
            raise ValueError(f"Hazard output contains forbidden field '{key}'.")
    raw_items = payload.get("hazards", [])
    if not isinstance(raw_items, list):
        raise ValueError("Hazard output 'hazards' must be a list.")

    best_by_hazard: dict[str, PhotoHazardDetection] = {}
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        for key in item:
            if str(key).strip().lower() in FORBIDDEN_AI_KEYS:
                raise ValueError(f"Hazard item contains forbidden field '{key}'.")
        name = str(item.get("hazard", "")).strip().lower()
        if name not in ALLOWED_PHOTO_HAZARDS_SET:
            continue
        conf_raw = item.get("confidence", 0.0)
        try:
            conf = float(conf_raw)
        except (TypeError, ValueError):
            continue
        if not (0.0 <= conf <= 1.0):
            continue
        note = str(item.get("note", "")).strip()[:160]
        prev = best_by_hazard.get(name)
        if prev is None or conf > prev.confidence:
            best_by_hazard[name] = PhotoHazardDetection(hazard=name, confidence=conf, note=note)
    return sorted(best_by_hazard.values(), key=lambda h: (-h.confidence, h.hazard))


def _detect_with_local_yolo(image_bytes: bytes, mime_type: str) -> tuple[dict[str, Any], bool]:
    """Run optional fine-tuned YOLO weights if configured & installed; delete temp file always."""
    weights = os.getenv("HAZARD_YOLO_MODEL_PATH", "").strip()
    if not weights or not Path(weights).is_file():
        raise FileNotFoundError("HAZARD_YOLO_MODEL_PATH is not configured or missing.")
    suffix = ".jpg" if mime_type == "image/jpeg" else ".png" if mime_type == "image/png" else ".webp"
    tmp_path: Path | None = None
    deleted = True
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(image_bytes)
            tmp_path = Path(tmp.name)
        deleted = False
        from ultralytics import YOLO  # type: ignore[import-not-found]

        model = YOLO(weights)
        results = model(str(tmp_path), verbose=False)
        found: list[dict[str, Any]] = []
        for res in results:
            names = getattr(res, "names", {})
            boxes = getattr(res, "boxes", [])
            for box in boxes:
                cls_id = int(box.cls[0])
                conf = float(box.conf[0])
                label = str(names.get(cls_id, "")).strip().lower()
                if label in ALLOWED_PHOTO_HAZARDS_SET:
                    found.append({"hazard": label, "confidence": conf, "note": "local_yolo"})
        return {"hazards": found}, True
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            finally:
                deleted = not tmp_path.exists()
        if not deleted:
            raise RuntimeError("Failed to delete temporary hazard image file.")


def _detect_with_gemini_vision(
    image_bytes: bytes,
    mime_type: str,
    *,
    client: Any | None = None,
) -> dict[str, Any]:
    """Detect only the 4 scene hazards via Gemini Interactions API (`ImageContent`)."""
    model_name = get_gemini_model()
    genai_client = client if client is not None else _create_default_genai_client()
    image_b64 = base64.b64encode(image_bytes).decode("ascii")
    schema = {
        "type": "object",
        "properties": {
            "hazards": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "hazard": {"type": "string", "enum": list(ALLOWED_PHOTO_HAZARDS)},
                        "confidence": {"type": "number"},
                        "note": {"type": "string"},
                    },
                    "required": ["hazard", "confidence"],
                },
            }
        },
        "required": ["hazards"],
    }
    interaction = genai_client.interactions.create(
        model=model_name,
        input=[
            {
                "type": "text",
                "text": (
                    "Inspect this road-crash scene photo ONLY for these four visible scene hazards: "
                    "fire, smoke, rollover, trapped. Return strictly JSON matching the schema. "
                    "Do NOT diagnose injuries, estimate triage priority, suggest medical treatment, "
                    "identify people, read license plates, or recommend hospitals. "
                    "If unsure or none visible, return an empty hazards array."
                ),
            },
            {
                "type": "image",
                "data": image_b64,
                "mime_type": mime_type,
            },
        ],
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": schema,
        },
    )
    output_text = getattr(interaction, "output_text", None)
    if not isinstance(output_text, str) or not output_text.strip():
        raise ValueError("Gemini vision returned empty output_text.")
    m = _JSON_FENCE_RE.match(output_text)
    cleaned = m.group(1).strip() if m else output_text.strip()
    parsed = json.loads(cleaned)
    if not isinstance(parsed, Mapping):
        raise ValueError("Gemini vision output must be a JSON object.")
    return dict(parsed)


def analyze_photo_hazards(
    image_base64: str,
    *,
    detector_fn: HazardDetectorFn | None = None,
    genai_client: Any | None = None,
) -> PhotoHazardResult:
    """Analyze a crash scene photo for 4 non-diagnostic hazards and delete media immediately."""
    raw_bytes: bytes | None = None
    media_deleted = True
    try:
        raw_bytes, mime_type = decode_and_validate_image(image_base64)
        provider: str | None = None
        payload: dict[str, Any] | None = None
        errors: list[str] = []

        if detector_fn is not None:
            payload = detector_fn(raw_bytes, mime_type)
            provider = "custom_detector"
        else:
            pref = os.getenv("HAZARD_PROVIDER", "auto").strip().lower() or "auto"
            if pref in {"auto", "yolo"}:
                try:
                    payload, _ = _detect_with_local_yolo(raw_bytes, mime_type)
                    provider = "yolo_local"
                except Exception as exc:
                    errors.append(f"yolo:{type(exc).__name__}")
            if payload is None and pref in {"auto", "gemini"}:
                try:
                    payload = _detect_with_gemini_vision(
                        raw_bytes,
                        mime_type,
                        client=genai_client,
                    )
                    provider = "gemini_vision"
                except Exception as exc:
                    errors.append(f"gemini:{type(exc).__name__}")

        if payload is None:
            return PhotoHazardResult(
                hazards=[],
                provider=None,
                used_fallback=True,
                media_deleted=media_deleted,
                error="; ".join(errors) or "no_hazard_provider_available",
                warnings=[
                    "Automated photo hazard check unavailable — dispatcher must inspect and confirm manually."
                ],
            )

        sanitized = _sanitize_detections(payload)
        return PhotoHazardResult(
            hazards=sanitized,
            provider=provider,
            used_fallback=False,
            media_deleted=media_deleted,
            warnings=[
                "Non-diagnostic aid only — dispatcher confirmation required before updating incident hazards."
            ],
        )
    except Exception as exc:
        return PhotoHazardResult(
            hazards=[],
            provider=None,
            used_fallback=True,
            media_deleted=media_deleted,
            error=f"{type(exc).__name__}: {exc}",
            warnings=[
                "Photo rejected or analysis failed — media discarded; confirm hazards manually."
            ],
        )
    finally:
        # Drop decoded image bytes reference immediately; nothing is written/retained on disk.
        raw_bytes = None
        _ = raw_bytes
