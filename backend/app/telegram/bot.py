"""Telegram hospital coordination bot and 45s silence watchdog (T12).

Owner: Pushpit.
Hard rules:
- ZERO patient identity in Telegram messages (no names, Aadhaar, phone numbers, raw caller text).
- Inline buttons: `ACCEPT`, `NO_BAY`, `CT_DOWN`, `NO_NEURO`.
- 45s silence marks the hospital `UNKNOWN` (never `FULL`), flags `"call hospital"`,
  applies penalty, and re-plans.
- Read `TELEGRAM_BOT_TOKEN`, `TELEGRAM_HOSPITAL_CHAT_IDS_JSON`, and `HOSPITAL_TIMEOUT_SEC`
  from environment variables; never hardcode secrets.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, ContextTypes

from contracts.schemas import HospitalRespondAction, Priority

CALLBACK_PREFIX = "gh"
MAX_CALLBACK_BYTES = 64
DEFAULT_TIMEOUT_SEC = 45.0
_PLACEHOLDER_TOKEN = "your_telegram_bot_token_here"

# Conservative allowlist for anonymous victim labels (e.g. V1, INC-1234ABCD-V1, MCI-104-V2).
_ANON_LABEL_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_AADHAAR_OR_PHONE_RE = re.compile(r"\b\d{10,12}\b")

_ACTION_LABELS: tuple[tuple[HospitalRespondAction, str], ...] = (
    (HospitalRespondAction.ACCEPT, "ACK PRE-ALERT"),
    (HospitalRespondAction.NO_BAY, "ER LOAD RED"),
    (HospitalRespondAction.CT_DOWN, "CT DOWN"),
    (HospitalRespondAction.NO_NEURO, "NO NEURO"),
)

RespondCallback = Callable[
    [str, str, HospitalRespondAction, str | None],
    Awaitable[Any],
]
TimeoutCallback = Callable[[str, str, str], Awaitable[Any]]
SendMessageFn = Callable[[str | int, str, InlineKeyboardMarkup], Awaitable[Any]]


def load_hospital_chat_ids(env_json: str | None = None) -> dict[str, str]:
    """Load hospital_id -> Telegram chat_id mapping from env JSON (test chats only)."""
    raw = env_json if env_json is not None else os.getenv("TELEGRAM_HOSPITAL_CHAT_IDS_JSON", "{}")
    if not raw.strip():
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("TELEGRAM_HOSPITAL_CHAT_IDS_JSON must be a JSON object.")
    return {str(k): str(v) for k, v in parsed.items()}


def get_timeout_seconds(default: float = DEFAULT_TIMEOUT_SEC) -> float:
    raw = os.getenv("HOSPITAL_TIMEOUT_SEC")
    if raw is None or not raw.strip():
        return default
    value = float(raw)
    if value <= 0:
        raise ValueError("HOSPITAL_TIMEOUT_SEC must be positive.")
    return value


def _assert_zero_pii(text: str) -> None:
    if _AADHAAR_OR_PHONE_RE.search(text):
        raise ValueError("Refusing to emit Telegram message containing potential phone/Aadhaar digits.")


def format_hospital_ping(
    *,
    incident_id: str,
    hospital_id: str,
    priority: Priority | str,
    unstable: bool,
    required_capabilities: Sequence[str],
    eta_min: float,
    victim_label: str = "anonymous",
    victim_count: int = 1,
    data_mode: str = "SIMULATED",
) -> str:
    """Format a zero-PII hospital readiness ping from allowlisted fields only.

    Deliberately excludes patient name, phone, Aadhaar, and free-text caller input.
    """
    if not _ANON_LABEL_RE.fullmatch(incident_id):
        raise ValueError(f"Invalid anonymous incident_id: {incident_id!r}")
    if not _ANON_LABEL_RE.fullmatch(hospital_id):
        raise ValueError(f"Invalid hospital_id: {hospital_id!r}")
    if not _ANON_LABEL_RE.fullmatch(victim_label):
        raise ValueError(
            "victim_label must be an anonymous local label (e.g. 'V1' or 'anonymous'), never a name."
        )
    if victim_count < 1:
        raise ValueError("victim_count must be >= 1.")

    prio_value = priority.value if isinstance(priority, Priority) else str(priority).upper()
    caps = ", ".join(required_capabilities) if required_capabilities else "general"
    unstable_flag = "YES (DIVERT advisory only)" if unstable else "NO"

    lines = [
        f"[{data_mode}] Golden Hour Incoming Trauma Pre-Alert",
        f"Incident: {incident_id}",
        f"Hospital: {hospital_id}",
        f"Victim Ref: {victim_label} (count: {victim_count}, zero PII)",
        f"Priority: {prio_value}",
        f"Unstable: {unstable_flag}",
        f"Required: {caps}",
        f"Est. Drive: {eta_min:.1f} min",
        "Emergency stabilization mandatory (no reject button; fault taps are audited).",
        "Optional ACK within 45s or status becomes UNKNOWN (call hospital).",
    ]
    message = "\n".join(lines)
    _assert_zero_pii(message)
    return message


def format_incoming_pre_alert(
    *,
    incident_id: str,
    hospital_id: str,
    priority: Priority | str,
    unstable: bool,
    required_capabilities: Sequence[str],
    eta_min: float,
    victim_label: str = "anonymous",
    victim_count: int = 1,
    data_mode: str = "SIMULATED",
) -> str:
    """Zero-PII un-rejectable pre-alert (ADR-011 demo adapter; production uses ER kiosk)."""
    return format_hospital_ping(
        incident_id=incident_id,
        hospital_id=hospital_id,
        priority=priority,
        unstable=unstable,
        required_capabilities=required_capabilities,
        eta_min=eta_min,
        victim_label=victim_label,
        victim_count=victim_count,
        data_mode=data_mode,
    )


def encode_callback_data(
    action: HospitalRespondAction,
    hospital_id: str,
    incident_id: str,
) -> str:
    """Encode inline button callback data within Telegram's 64-byte UTF-8 limit."""
    if not _ANON_LABEL_RE.fullmatch(hospital_id):
        raise ValueError(f"Invalid hospital_id for callback: {hospital_id!r}")
    if not _ANON_LABEL_RE.fullmatch(incident_id):
        raise ValueError(f"Invalid incident_id for callback: {incident_id!r}")

    payload = f"{CALLBACK_PREFIX}:{action.value}:{hospital_id}:{incident_id}"
    if len(payload.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValueError(f"Callback data exceeds Telegram 64-byte limit: {payload!r}")
    return payload


def parse_callback_data(raw_data: str) -> tuple[HospitalRespondAction, str, str]:
    """Parse and strictly validate Telegram inline button callback data."""
    if not raw_data or len(raw_data.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValueError("Invalid or oversized callback data.")
    parts = raw_data.split(":")
    if len(parts) != 4 or parts[0] != CALLBACK_PREFIX:
        raise ValueError(f"Unexpected callback format: {raw_data!r}")

    raw_action, hospital_id, incident_id = parts[1], parts[2], parts[3]
    try:
        action = HospitalRespondAction(raw_action)
    except ValueError as exc:
        raise ValueError(f"Unsupported hospital action: {raw_action!r}") from exc

    if not _ANON_LABEL_RE.fullmatch(hospital_id) or not _ANON_LABEL_RE.fullmatch(incident_id):
        raise ValueError("Invalid hospital_id or incident_id in callback payload.")
    return action, hospital_id, incident_id


def build_response_keyboard(hospital_id: str, incident_id: str) -> InlineKeyboardMarkup:
    """Build 2x2 inline keyboard with ACCEPT, NO_BAY, CT_DOWN, NO_NEURO buttons."""
    buttons = [
        InlineKeyboardButton(
            text=label,
            callback_data=encode_callback_data(action, hospital_id, incident_id),
        )
        for action, label in _ACTION_LABELS
    ]
    return InlineKeyboardMarkup([buttons[:2], buttons[2:]])


def make_http_respond_handler(
    api_base_url: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 10.0,
) -> RespondCallback:
    """Create a callback handler that posts taps to `POST /hospitals/{id}/respond`."""
    base = api_base_url.rstrip("/")

    async def _post_respond(
        hospital_id: str,
        incident_id: str,
        action: HospitalRespondAction,
        note: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"action": action.value, "incident_id": incident_id}
        if note is not None:
            payload["note"] = note
        async with httpx.AsyncClient(
            base_url=base,
            transport=transport,
            timeout=timeout,
        ) as client:
            response = await client.post(f"/hospitals/{hospital_id}/respond", json=payload)
            response.raise_for_status()
            return response.json()

    return _post_respond


class HospitalPingWatchdog:
    """Tracks pending hospital pings and marks silent hospitals UNKNOWN after timeout."""

    def __init__(
        self,
        *,
        on_respond: RespondCallback,
        on_timeout: TimeoutCallback,
        timeout_sec: float | None = None,
    ) -> None:
        self._on_respond = on_respond
        self._on_timeout = on_timeout
        self.timeout_sec = timeout_sec if timeout_sec is not None else get_timeout_seconds()
        if self.timeout_sec <= 0:
            raise ValueError("timeout_sec must be positive.")
        self._pending: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._generation: dict[tuple[str, str], int] = {}
        self._timed_out: set[tuple[str, str]] = set()

    def pending_keys(self) -> set[tuple[str, str]]:
        return set(self._pending.keys())

    def start_ping(self, hospital_id: str, incident_id: str) -> None:
        """Start (or reset) the silence countdown timer for `(hospital_id, incident_id)`."""
        key = (hospital_id, incident_id)
        existing = self._pending.pop(key, None)
        if existing is not None and not existing.done():
            existing.cancel()
        gen = self._generation.get(key, 0) + 1
        self._generation[key] = gen
        self._timed_out.discard(key)
        self._pending[key] = asyncio.create_task(self._watch(hospital_id, incident_id, gen))

    async def _watch(self, hospital_id: str, incident_id: str, generation: int) -> None:
        key = (hospital_id, incident_id)
        try:
            await asyncio.sleep(self.timeout_sec)
        except asyncio.CancelledError:
            return

        # Guard against race where a response/reset arrived while timeout was running.
        if self._generation.get(key) != generation:
            return
        self._pending.pop(key, None)
        if len(self._timed_out) > 1000:
            self._timed_out.clear()
        self._timed_out.add(key)
        note = f"No response within {self.timeout_sec:g}s — call hospital"
        try:
            await self._on_timeout(hospital_id, incident_id, note)
        except Exception:
            # Keep watchdog task from failing silently; callers rely on Rule 6 alerting.
            pass

    async def send_hospital_ping(
        self,
        *,
        chat_id: str | int,
        send_fn: SendMessageFn,
        incident_id: str,
        hospital_id: str,
        priority: Priority | str,
        unstable: bool,
        required_capabilities: Sequence[str],
        eta_min: float,
        victim_label: str = "anonymous",
        victim_count: int = 1,
        data_mode: str = "SIMULATED",
    ) -> str:
        """Send a zero-PII hospital ping with inline buttons and start the 45s watchdog."""
        text = format_hospital_ping(
            incident_id=incident_id,
            hospital_id=hospital_id,
            priority=priority,
            unstable=unstable,
            required_capabilities=required_capabilities,
            eta_min=eta_min,
            victim_label=victim_label,
            victim_count=victim_count,
            data_mode=data_mode,
        )
        keyboard = build_response_keyboard(hospital_id, incident_id)
        await send_fn(chat_id, text, keyboard)
        self.start_ping(hospital_id, incident_id)
        return text

    async def handle_response(
        self,
        hospital_id: str,
        incident_id: str,
        action: HospitalRespondAction,
        *,
        note: str | None = "telegram_button_tap",
    ) -> Any:
        """Cancel the silence watchdog and forward the hospital's response action."""
        key = (hospital_id, incident_id)
        self._generation[key] = self._generation.get(key, 0) + 1
        task = self._pending.pop(key, None)
        if task is not None and not task.done():
            task.cancel()
        self._timed_out.discard(key)
        return await self._on_respond(hospital_id, incident_id, action, note)

    async def handle_callback_data(
        self,
        raw_data: str,
        *,
        note: str | None = "telegram_button_tap",
    ) -> tuple[HospitalRespondAction, str, str, Any]:
        """Parse callback payload, stop timer, and apply action."""
        action, hospital_id, incident_id = parse_callback_data(raw_data)
        result = await self.handle_response(hospital_id, incident_id, action, note=note)
        return action, hospital_id, incident_id, result

    def cancel_all(self) -> None:
        """Cancel all active watchdog timers (for clean shutdown)."""
        for task in self._pending.values():
            if not task.done():
                task.cancel()
        self._pending.clear()


def build_telegram_application(
    watchdog: HospitalPingWatchdog,
    *,
    token: str | None = None,
    authorized_chat_ids: dict[str, str] | None = None,
) -> Application:
    """Build a `python-telegram-bot` v22 Application wired to `HospitalPingWatchdog`.

    Note (ADR-011): Demo adapter only. Production uses the shift-synced `/hospital`
    web kiosk with audio alarm and HIS/WhatsApp API integration.
    """
    bot_token = token if token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not bot_token.strip() or bot_token.strip() == _PLACEHOLDER_TOKEN:
        raise ValueError(
            "TELEGRAM_BOT_TOKEN must be set to a real bot token in .env (test chats only)."
        )
    allowed_map = (
        {str(k): str(v) for k, v in authorized_chat_ids.items()}
        if authorized_chat_ids is not None
        else load_hospital_chat_ids()
    )

    async def _on_callback(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.data is None:
            return
        await query.answer()
        try:
            action, hospital_id, incident_id = parse_callback_data(query.data)
            expected_chat = allowed_map.get(hospital_id)
            actual_chat = (
                str(query.message.chat_id)
                if query.message is not None and getattr(query.message, "chat_id", None) is not None
                else None
            )
            if expected_chat is None or actual_chat != expected_chat:
                await query.edit_message_text(
                    text="[SIMULATED] Unauthorized chat ignored."
                )
                return
            await watchdog.handle_response(
                hospital_id,
                incident_id,
                action,
                note="telegram_button_tap",
            )
            await query.edit_message_text(
                text=f"[SIMULATED] Recorded {action.value} for {hospital_id} ({incident_id}, audited)."
            )
        except ValueError:
            await query.edit_message_text(text="[SIMULATED] Invalid action payload ignored.")

    async def _on_shutdown(_app: Application) -> None:
        watchdog.cancel_all()

    application = Application.builder().token(bot_token.strip()).post_shutdown(_on_shutdown).build()
    application.add_handler(CallbackQueryHandler(_on_callback))
    return application
