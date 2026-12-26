"""Unit and integration tests for T12 Telegram hospital bot and 45s watchdog."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from telegram import InlineKeyboardMarkup

from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.main import create_app
from backend.app.telegram.bot import (
    DEFAULT_TIMEOUT_SEC,
    MAX_CALLBACK_BYTES,
    HospitalPingWatchdog,
    build_response_keyboard,
    build_telegram_application,
    encode_callback_data,
    format_hospital_ping,
    load_hospital_chat_ids,
    make_http_respond_handler,
    parse_callback_data,
)
from contracts.schemas import HospitalRespondAction, HospitalStatus, Priority

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "contracts" / "examples"


def _make_store(tmp_path: Path) -> StateStore:
    db_path = tmp_path / "telegram_test.db"
    return StateStore(RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}"))


def _sample_intake() -> dict[str, Any]:
    return json.loads((EXAMPLES / "intake_report.json").read_text(encoding="utf-8"))


def test_format_hospital_ping_zero_pii_and_rejects_names_or_aadhaar() -> None:
    msg = format_hospital_ping(
        incident_id="MCI-104",
        hospital_id="SIM-H01",
        priority=Priority.RED,
        unstable=True,
        required_capabilities=["trauma", "ct", "neuro"],
        eta_min=8.0,
        victim_label="V1",
        victim_count=1,
    )
    assert "[SIMULATED]" in msg
    assert "MCI-104" in msg
    assert "SIM-H01" in msg
    assert "V1" in msg
    assert "RED" in msg
    assert "trauma, ct, neuro" in msg
    assert "45s" in msg

    with pytest.raises(ValueError, match="anonymous"):
        format_hospital_ping(
            incident_id="MCI-104",
            hospital_id="SIM-H01",
            priority=Priority.RED,
            unstable=False,
            required_capabilities=["trauma"],
            eta_min=5.0,
            victim_label="Ramesh Kumar",
        )

    with pytest.raises(ValueError, match="phone/Aadhaar"):
        format_hospital_ping(
            incident_id="MCI-104",
            hospital_id="SIM-H01",
            priority=Priority.RED,
            unstable=False,
            required_capabilities=["trauma"],
            eta_min=5.0,
            victim_label="9876543210",
        )


def test_inline_keyboard_and_callback_roundtrip() -> None:
    markup = build_response_keyboard("SIM-H01", "MCI-104")
    assert isinstance(markup, InlineKeyboardMarkup)
    buttons = [btn for row in markup.inline_keyboard for btn in row]
    assert len(buttons) == 4

    parsed_actions: set[HospitalRespondAction] = set()
    for btn in buttons:
        assert btn.callback_data is not None
        assert len(btn.callback_data.encode("utf-8")) <= MAX_CALLBACK_BYTES
        action, hospital_id, incident_id = parse_callback_data(btn.callback_data)
        parsed_actions.add(action)
        assert hospital_id == "SIM-H01"
        assert incident_id == "MCI-104"

    assert parsed_actions == {
        HospitalRespondAction.ACCEPT,
        HospitalRespondAction.NO_BAY,
        HospitalRespondAction.CT_DOWN,
        HospitalRespondAction.NO_NEURO,
    }


@pytest.mark.parametrize(
    "bad_callback",
    [
        "",
        "wrong:ACCEPT:SIM-H01:MCI-104",
        "gh:INVALID:SIM-H01:MCI-104",
        "gh:ACCEPT:SIM-H01",
        "gh:ACCEPT:" + ("H" * 60) + ":MCI-104",
    ],
)
def test_invalid_callback_data_rejected(bad_callback: str) -> None:
    with pytest.raises(ValueError):
        parse_callback_data(bad_callback)


def test_default_timeout_is_45_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HOSPITAL_TIMEOUT_SEC", raising=False)

    async def _noop_respond(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _noop_timeout(*_args: Any, **_kwargs: Any) -> None:
        return None

    watchdog = HospitalPingWatchdog(on_respond=_noop_respond, on_timeout=_noop_timeout)
    assert watchdog.timeout_sec == DEFAULT_TIMEOUT_SEC == 45.0


def test_button_tap_cancels_timer_and_changes_live_plan(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    timeout_calls: list[tuple[str, str, str]] = []
    sent_messages: list[str] = []

    intake = {
        "lat": 28.6814,
        "lng": 77.2226,
        "reported_at": "2026-12-26T17:12:00Z",
        "victim_count": 2,
        "observations": [
            {
                "label": "V1",
                "injury_tags": ["head_injury"],
                "can_walk": False,
                "unresponsive": True,
            },
            {
                "label": "V2",
                "injury_tags": ["burn"],
                "can_walk": False,
            },
        ],
        "hazards": [],
        "confidence": 0.9,
    }

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        respond_fn = make_http_respond_handler("http://testserver", transport=transport)

        async def _on_timeout(hospital_id: str, incident_id: str, note: str) -> None:
            timeout_calls.append((hospital_id, incident_id, note))

        async def _send_fn(_chat_id: str | int, text: str, markup: InlineKeyboardMarkup) -> None:
            assert isinstance(markup, InlineKeyboardMarkup)
            sent_messages.append(text)

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            created = (await client.post("/intake", json=intake)).json()
            inc_id = created["incident"]["id"]
            v1_id = created["incident"]["victims"][0]["id"]
            v2_id = created["incident"]["victims"][1]["id"]
            before = {a["victim_id"]: a["hospital_id"] for a in created["assignments"]}
            assert before[v1_id] == "SIM-H05"
            assert before[v2_id] == "SIM-H05"

            watchdog = HospitalPingWatchdog(
                on_respond=respond_fn,
                on_timeout=_on_timeout,
                timeout_sec=0.1,
            )
            await watchdog.send_hospital_ping(
                chat_id="10001",
                send_fn=_send_fn,
                incident_id=inc_id,
                hospital_id="SIM-H05",
                priority=Priority.RED,
                unstable=True,
                required_capabilities=["trauma", "ct", "neuro"],
                eta_min=2.0,
                victim_label="V1",
            )
            assert ("SIM-H05", inc_id) in watchdog.pending_keys()

            callback_data = encode_callback_data(HospitalRespondAction.CT_DOWN, "SIM-H05", inc_id)
            action, hospital_id, incident_id, result = await watchdog.handle_callback_data(
                callback_data
            )
            assert action == HospitalRespondAction.CT_DOWN
            assert hospital_id == "SIM-H05"
            assert incident_id == inc_id
            assert ("SIM-H05", inc_id) not in watchdog.pending_keys()

            after = {a["victim_id"]: a["hospital_id"] for a in result["assignments"]}
            assert after[v1_id] != "SIM-H05"
            assert after[v2_id] == "SIM-H05"

            # Wait past timeout window to verify cancelled timer never triggers UNKNOWN.
            await asyncio.sleep(0.18)
            assert timeout_calls == []
            assert len(sent_messages) == 1
            watchdog.cancel_all()

    try:
        asyncio.run(_run())
    finally:
        store.close()


def test_silence_watchdog_marks_unknown_sets_call_hospital_and_preserves_ct_down(
    tmp_path: Path,
) -> None:
    store = _make_store(tmp_path)
    app = create_app(state_store=store)
    services = app.state.services

    async def _run() -> None:
        with TestClient(app) as client:
            created = client.post("/intake", json=_sample_intake()).json()
            inc_id = created["incident"]["id"]
            # Record CT_DOWN first, then simulate silence timeout on SIM-H01.
            client.post(
                "/hospitals/SIM-H01/respond",
                json={"action": "CT_DOWN", "incident_id": inc_id},
            )

        # Force UNKNOWN on all other hospitals so assignment proves call_hospital=True.
        for h in store.list_hospitals():
            if h.id != "SIM-H01":
                store.mark_hospital_unknown(h.id, inc_id)

        async def _on_respond(
            hospital_id: str,
            incident_id: str,
            action: HospitalRespondAction,
            note: str | None = None,
        ) -> None:
            store.apply_hospital_action(hospital_id, action, incident_id, note=note)

        timeout_done = asyncio.Event()

        async def _on_timeout(hospital_id: str, incident_id: str, note: str) -> None:
            await services.mark_hospital_unknown_and_replan(hospital_id, incident_id, note=note)
            timeout_done.set()

        watchdog = HospitalPingWatchdog(
            on_respond=_on_respond,
            on_timeout=_on_timeout,
            timeout_sec=0.05,
        )
        watchdog.start_ping("SIM-H01", inc_id)
        await asyncio.wait_for(timeout_done.wait(), timeout=2.0)

        h = store.get_hospital("SIM-H01")
        assert h.status == HospitalStatus.UNKNOWN
        assert h.ct_available is False  # CT_DOWN preserved.

        assignments = store.get_assignments(inc_id)
        assert assignments
        assert all(a.call_hospital is True for a in assignments)

        events = store.list_events(inc_id)
        assert any(
            e.type == "HOSPITAL_UNKNOWN" and e.payload.get("message") == "call hospital"
            for e in events
        )

        # Later ACCEPT clears UNKNOWN while keeping CT_DOWN (ADR-006 Option b).
        await watchdog.handle_response("SIM-H01", inc_id, HospitalRespondAction.ACCEPT)
        h_after = store.get_hospital("SIM-H01")
        assert h_after.status == HospitalStatus.ACCEPT
        assert h_after.ct_available is False
        watchdog.cancel_all()

    try:
        asyncio.run(_run())
    finally:
        store.close()


def test_build_telegram_application_rejects_missing_or_placeholder_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    watchdog = HospitalPingWatchdog(on_respond=_noop, on_timeout=_noop, timeout_sec=45.0)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):
        build_telegram_application(watchdog)

    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):
        build_telegram_application(watchdog, token="your_telegram_bot_token_here")


def test_load_hospital_chat_ids_parses_env_json() -> None:
    mapping = load_hospital_chat_ids('{"SIM-H01": 12345, "SIM-H02": "67890"}')
    assert mapping == {"SIM-H01": "12345", "SIM-H02": "67890"}
    assert load_hospital_chat_ids("") == {}
