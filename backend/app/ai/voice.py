"""Hinglish/Hindi/English voice intake with strict fallback (T22 — Phase 2).

Originally assigned to Attishay; implemented under Kartikey's delegation.

Hard rules enforced here:
- Zero patient PII or audio persisted on disk; temporary files (if used by an
  optional local Whisper adapter) are deleted unconditionally in `finally`.
- AI transcribes/extracts observations only — NEVER outputs `priority`, medical
  advice, diagnosis, or hospital choices (Hard Rule 1).
- Never crashes emergency intake on noisy, empty, oversized, or unreadable audio;
  falls back cleanly to `extract_intake_from_text` with text/button fallback.
- Never hardcodes Gemini model names; reads `GEMINI_MODEL` / `GEMINI_API_KEY` from env.
- Heavy optional packages (`whisper` / `faster_whisper`) are never auto-installed.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from backend.app.ai.intake import (
    ButtonFallbackInput,
    IntakeExtractionResult,
    _create_default_genai_client,
    get_gemini_model,
    extract_intake_from_text,
)

MAX_AUDIO_BYTES: Final[int] = 10 * 1024 * 1024  # 10 MB hard ceiling

SUPPORTED_AUDIO_MIME_TYPES: Final[frozenset[str]] = frozenset(
    {
        "audio/wav",
        "audio/x-wav",
        "audio/mp3",
        "audio/mpeg",
        "audio/ogg",
        "audio/webm",
        "audio/m4a",
        "audio/mp4",
        "audio/aac",
        "audio/flac",
        "audio/opus",
    }
)

_NORMALIZED_AUDIO_MIME: Final[dict[str, str]] = {
    "audio/x-wav": "audio/wav",
    "audio/mp4": "audio/m4a",
}

_EXT_BY_MIME: Final[dict[str, str]] = {
    "audio/wav": ".wav",
    "audio/mp3": ".mp3",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "audio/webm": ".webm",
    "audio/m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/opus": ".opus",
}

_PII_DIGITS_RE = re.compile(r"(?<!\d)(?:\d{4}[\s-]\d{4}[\s-]\d{4}|\d{10,12})(?!\d)")


def _redact_pii_digits(text: str) -> str:
    """Scrub accidental 10-digit phone or 12-digit Aadhaar numbers from returned transcripts."""
    return _PII_DIGITS_RE.sub("[REDACTED]", text)

TranscribeFn = Callable[[bytes, str], str]


@dataclass(frozen=True)
class VoiceIntakeResult:
    """Result wrapper around a validated `IntakeExtractionResult` from audio input."""

    extraction: IntakeExtractionResult
    transcript: str
    transcription_provider: str | None
    used_voice_fallback: bool
    media_deleted: bool
    voice_error: str | None = None
    warnings: list[str] = field(default_factory=list)


def _normalize_mime(raw_mime: str) -> str:
    cleaned = raw_mime.split(";", 1)[0].strip().lower()
    if cleaned not in SUPPORTED_AUDIO_MIME_TYPES:
        raise ValueError(f"Unsupported audio MIME type: {cleaned or 'empty'}.")
    return _NORMALIZED_AUDIO_MIME.get(cleaned, cleaned)


def decode_audio_payload(audio_base64: str, mime_type: str) -> tuple[bytes, str]:
    """Validate and decode base64 audio bytes (supports optional data-URL prefix)."""
    if not isinstance(audio_base64, str) or not audio_base64.strip():
        raise ValueError("Audio payload is empty.")
    payload = audio_base64.strip()
    inferred_mime = mime_type
    if payload.startswith("data:") and "," in payload:
        header, payload = payload.split(",", 1)
        if not inferred_mime and ";" in header:
            inferred_mime = header[5:].split(";", 1)[0]
    norm_mime = _normalize_mime(inferred_mime)
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Audio payload is not valid base64.") from exc
    if not raw:
        raise ValueError("Decoded audio payload is empty.")
    if len(raw) > MAX_AUDIO_BYTES:
        raise ValueError(f"Audio payload exceeds {MAX_AUDIO_BYTES} byte limit.")
    return raw, norm_mime


def _transcribe_with_local_whisper(audio_bytes: bytes, mime_type: str) -> tuple[str, bool]:
    """Attempt offline Whisper transcription if pre-installed; delete temp file always."""
    model_size = os.getenv("WHISPER_MODEL", "small").strip() or "small"
    suffix = _EXT_BY_MIME.get(mime_type, ".wav")
    tmp_path: Path | None = None
    deleted = True
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = Path(tmp.name)
        deleted = False
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]

            model = WhisperModel(model_size, device="cpu", compute_type="int8")
            segments, _ = model.transcribe(str(tmp_path), beam_size=1)
            return " ".join(seg.text.strip() for seg in segments).strip(), False
        except ImportError:
            pass

        import whisper  # type: ignore[import-not-found]

        model = whisper.load_model(model_size)
        result = model.transcribe(str(tmp_path))
        return str(result.get("text", "")).strip(), False
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            finally:
                deleted = not tmp_path.exists()
        if not deleted:
            raise RuntimeError("Failed to delete temporary audio file.")


def _transcribe_with_gemini(audio_bytes: bytes, mime_type: str, *, client: Any | None = None) -> str:
    """Transcribe Hinglish/Hindi/English audio via Gemini Interactions API (`AudioContent`)."""
    model_name = get_gemini_model()
    genai_client = client if client is not None else _create_default_genai_client()
    audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
    interaction = genai_client.interactions.create(
        model=model_name,
        input=[
            {
                "type": "text",
                "text": (
                    "Transcribe this road-crash emergency voice note faithfully in its original "
                    "language (Hindi, Hinglish, or English). Do NOT add advice, triage priority, "
                    "diagnosis, or hospital names. If speech is inaudible/only noise, return an empty string."
                ),
            },
            {
                "type": "audio",
                "data": audio_b64,
                "mime_type": mime_type,
            },
        ],
    )
    output_text = getattr(interaction, "output_text", None)
    if not isinstance(output_text, str):
        raise ValueError("Gemini audio transcription returned non-text output.")
    return output_text.strip()


def process_voice_intake(
    *,
    audio_base64: str | None = None,
    mime_type: str = "",
    fallback_text: str = "",
    lat: float,
    lng: float,
    reported_at: datetime | None = None,
    buttons: ButtonFallbackInput | None = None,
    transcribe_fn: TranscribeFn | None = None,
    genai_client: Any | None = None,
) -> VoiceIntakeResult:
    """Transcribe audio if available and extract `IntakeReport`, always falling back safely."""
    provider: str | None = None
    transcript = ""
    voice_error: str | None = None
    warnings: list[str] = []
    media_deleted = True

    if audio_base64 and audio_base64.strip():
        try:
            audio_bytes, norm_mime = decode_audio_payload(audio_base64, mime_type)
            if transcribe_fn is not None:
                transcript = transcribe_fn(audio_bytes, norm_mime).strip()
                provider = "custom_transcriber"
            else:
                pref = os.getenv("VOICE_PROVIDER", "auto").strip().lower() or "auto"
                errors: list[str] = []
                if pref in {"auto", "whisper"}:
                    try:
                        transcript, _ = _transcribe_with_local_whisper(audio_bytes, norm_mime)
                        provider = "whisper_local"
                    except Exception as exc:
                        if "Failed to delete temporary audio file" in str(exc):
                            media_deleted = False
                        errors.append(f"whisper:{type(exc).__name__}")
                if not provider and pref in {"auto", "gemini"}:
                    try:
                        transcript = _transcribe_with_gemini(
                            audio_bytes,
                            norm_mime,
                            client=genai_client,
                        )
                        provider = "gemini_audio"
                    except Exception as exc:
                        errors.append(f"gemini:{type(exc).__name__}")
                if not provider:
                    voice_error = "; ".join(errors) or "no_voice_provider_available"
                    warnings.append("Voice transcription unavailable — using text/button fallback.")
            # Guarantee audio bytes reference is dropped immediately after transcription.
            del audio_bytes
        except Exception as exc:
            voice_error = f"{type(exc).__name__}: {exc}"
            warnings.append("Audio rejected or unreadable — using text/button fallback.")
    else:
        voice_error = "no_audio_provided"

    # Combine transcript with any caller-typed fallback text so noisy clips never lose info.
    combined_text = transcript.strip()
    if fallback_text.strip():
        if not combined_text:
            combined_text = fallback_text.strip()
        elif fallback_text.strip().lower() not in combined_text.lower():
            combined_text = f"{combined_text} {fallback_text.strip()}"

    transcript = _redact_pii_digits(transcript)
    used_voice_fallback = provider is None or not transcript.strip()
    if provider is not None and not transcript.strip():
        warnings.append("No clear speech detected (noise/silence) — please confirm via text/buttons.")

    extraction = extract_intake_from_text(
        combined_text,
        lat=lat,
        lng=lng,
        reported_at=reported_at,
        buttons=buttons,
        client=genai_client,
    )
    return VoiceIntakeResult(
        extraction=extraction,
        transcript=transcript,
        transcription_provider=provider,
        used_voice_fallback=used_voice_fallback,
        media_deleted=media_deleted,
        voice_error=voice_error,
        warnings=warnings,
    )
