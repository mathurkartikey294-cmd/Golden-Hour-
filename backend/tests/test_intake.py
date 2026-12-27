"""Unit tests for Gemini text -> IntakeReport extractor & button fallback (T08).

Includes 20 Hinglish crash report samples and verifies bad/forbidden AI outputs
are strictly rejected and fall back safely without crashing.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from backend.app.ai.intake import (
    DEFAULT_GEMINI_TIMEOUT_SEC,
    ButtonFallbackInput,
    _create_default_genai_client,
    build_button_fallback_report,
    extract_intake_from_text,
    get_gemini_model,
    get_gemini_timeout_sec,
    missing_critical_questions,
    validate_intake_json,
)
from contracts.schemas import IntakeReport

NOW = datetime(2026, 12, 26, 17, 12, 0, tzinfo=timezone.utc)
LAT = 28.7495
LNG = 77.1525

# 20 realistic Hinglish road-crash samples -> expected observations checked in fallback mode.
HINGLISH_SAMPLES: list[dict[str, Any]] = [
    {
        "text": "Mukarba flyover ke paas car aur tempo takra gaye hain, 5 log ghayal hain, ek behosh hai aur sar se bahut khoon beh raha hai.",
        "min_count": 5,
        "expect_tags": {"head_injury", "severe_bleeding"},
        "expect_hazards": {"vehicle_collision"},
        "expect_unresponsive": True,
        "expect_heavy_bleeding": True,
    },
    {
        "text": "Rohini Sector 16 pe bike skid ho gayi, ek banda gir gaya hai, chal nahi pa raha, pair toot gaya lagta hai.",
        "min_count": 1,
        "expect_tags": {"limb_fracture"},
        "expect_can_walk": False,
    },
    {
        "text": "NH-44 pe bus palat gayi hai, 12 log ghayal hain aur log andar phase hue hain!",
        "min_count": 12,
        "expect_hazards": {"rollover", "trapped"},
    },
    {
        "text": "Pitampura metro ke niche auto accident, 2 people injured, gaadi se dhuan aur aag nikal rahi hai.",
        "min_count": 2,
        "expect_hazards": {"vehicle_collision", "smoke", "fire"},
    },
    {
        "text": "Bhai petrol leak ho raha hai car se, 3 bande injured hain, jaldi ambulance aur fire bhejo.",
        "min_count": 3,
        "expect_hazards": {"fuel_leak"},
    },
    {
        "text": "Ek aadmi behosh pada hai road pe, saans nahi le raha, jaldi help bhejo.",
        "min_count": 1,
        "expect_tags": {"not_breathing"},
        "expect_unresponsive": True,
        "expect_abnormal_breathing": True,
    },
    {
        "text": "Truck ne scooter ko takkar mari, 2 log hain, ek ki gardan aur peeth mein tez chot hai, hil nahi pa raha.",
        "min_count": 2,
        "expect_tags": {"suspected_spine_injury"},
        "expect_hazards": {"vehicle_collision"},
    },
    {
        "text": "Mamuli accident hua hai, ek ladka hai, halki chot aur kharonch aayi hai, chal sakta hai.",
        "min_count": 1,
        "expect_tags": {"minor_cut"},
        "expect_can_walk": True,
    },
    {
        "text": "4 log ghayal hain, ek ka haath jal gaya hai aur engine mein aag lag gayi.",
        "min_count": 4,
        "expect_tags": {"burn"},
        "expect_hazards": {"fire"},
    },
    {
        "text": "Outer Ring Road pe heavy traffic jam hai, 2 car takra gayi, 3 victims hain.",
        "min_count": 3,
        "expect_hazards": {"vehicle_collision", "traffic_congestion"},
    },
    {
        "text": "Bhai yahan ek banda hosh mein hai aur baat kar raha hai, saans normal hai, bas pair mein fracture hai.",
        "min_count": 1,
        "expect_tags": {"limb_fracture"},
        "expect_unresponsive": False,
        "expect_abnormal_breathing": False,
    },
    {
        "text": "Do bande bike pe the, sir pe chot lagi hai, jyada khoon nikal raha hai.",
        "min_count": 2,
        "expect_tags": {"head_injury", "severe_bleeding"},
        "expect_heavy_bleeding": True,
    },
    {
        "text": "Model Town signal pe 5-6 log ghayal hain, tempo aur bus mein takkar.",
        "min_count": 6,
        "expect_hazards": {"vehicle_collision"},
    },
    {
        "text": "Saans lene mein dikkat ho rahi hai ek passenger ko, car ke andar fasa hua hai.",
        "min_count": 1,
        "expect_abnormal_breathing": True,
        "expect_hazards": {"trapped"},
    },
    {
        "text": "Chaar log injured hain, koi khoon nahi aa raha, sab khade hain.",
        "min_count": 4,
        "expect_heavy_bleeding": False,
        "expect_can_walk": True,
    },
    {
        "text": "Kuch pata nahi kitne log hain, bahut bheed hai, ek car ulati padi hai aur gas leak ki smell hai.",
        "min_count": 1,
        "expect_hazards": {"rollover", "fuel_leak"},
    },
    {
        "text": "Teen log ghayal, ek hosh mein nahi hai aur sir mein chot hai.",
        "min_count": 3,
        "expect_tags": {"head_injury"},
        "expect_unresponsive": True,
    },
    {
        "text": "Bawana road pe crash hua, 7 victims, ek bacche ke haath toot gaye.",
        "min_count": 7,
        "expect_tags": {"limb_fracture"},
        "expect_hazards": {"vehicle_collision"},
    },
    {
        "text": "Shalimar Bagh ke paas minor cut hai, ek hi banda hai, bilkul conscious hai.",
        "min_count": 1,
        "expect_tags": {"minor_cut"},
        "expect_unresponsive": False,
    },
    {
        "text": "Yahan road accident ho gaya hai, please jaldi ambulance bhej do.",
        "min_count": 1,
        "expect_hazards": {"vehicle_collision"},
    },
]


class _FakeInteractions:
    def __init__(self, output_text: str | None = None, exc: Exception | None = None) -> None:
        self._output_text = output_text
        self._exc = exc
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self._exc is not None:
            raise self._exc
        return SimpleNamespace(output_text=self._output_text)


class _FakeClient:
    def __init__(self, output_text: str | None = None, exc: Exception | None = None) -> None:
        self.interactions = _FakeInteractions(output_text=output_text, exc=exc)


def _valid_ai_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "lat": LAT,
        "lng": LNG,
        "reported_at": NOW.isoformat(),
        "victim_count": 3,
        "observations": [
            {
                "label": "V1",
                "injury_tags": ["head_injury", "severe_bleeding"],
                "can_walk": False,
                "unresponsive": True,
                "abnormal_breathing": None,
                "heavy_bleeding": True,
                "airway_compromised": None,
                "uncontrolled_bleeding": None,
            }
        ],
        "hazards": ["vehicle_collision"],
        "confidence": 0.87,
        "raw_text": "ignored and replaced",
    }
    payload.update(overrides)
    return payload


def test_twenty_hinglish_samples_produce_valid_intake_reports_without_priority() -> None:
    assert len(HINGLISH_SAMPLES) == 20
    for idx, sample in enumerate(HINGLISH_SAMPLES):
        report = build_button_fallback_report(
            sample["text"],
            lat=LAT,
            lng=LNG,
            reported_at=NOW,
        )
        assert isinstance(report, IntakeReport), f"sample {idx} failed"
        dumped = report.model_dump()
        assert "priority" not in dumped
        assert "provisional" not in dumped
        assert report.victim_count >= sample["min_count"], f"sample {idx} count"
        obs = report.observations[0]
        if "expect_tags" in sample:
            assert sample["expect_tags"].issubset(set(obs.injury_tags)), f"sample {idx} tags"
        if "expect_hazards" in sample:
            assert sample["expect_hazards"].issubset(set(report.hazards)), f"sample {idx} hazards"
        if "expect_unresponsive" in sample:
            assert obs.unresponsive is sample["expect_unresponsive"], f"sample {idx} unresponsive"
        if "expect_abnormal_breathing" in sample:
            assert obs.abnormal_breathing is sample["expect_abnormal_breathing"], f"sample {idx} breath"
        if "expect_heavy_bleeding" in sample:
            assert obs.heavy_bleeding is sample["expect_heavy_bleeding"], f"sample {idx} bleed"
        if "expect_can_walk" in sample:
            assert obs.can_walk is sample["expect_can_walk"], f"sample {idx} walk"


def test_valid_gemini_response_uses_env_model_and_returns_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-env-model")
    fake_client = _FakeClient(output_text=json.dumps(_valid_ai_payload()))

    res = extract_intake_from_text(
        "Teen log ghayal, ek behosh hai.",
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
        client=fake_client,
    )
    assert res.used_fallback is False
    assert res.model_used == "gemini-test-env-model"
    assert res.error is None
    assert res.report.victim_count == 3
    assert fake_client.interactions.calls[0]["model"] == "gemini-test-env-model"
    assert fake_client.interactions.calls[0]["response_format"]["mime_type"] == "application/json"
    # Breathing is None -> asks YES/NO confirmation follow-up
    assert any("saans" in q.lower() for q in res.follow_up_questions)


def test_json_code_fence_from_gemini_is_parsed_strictly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-env-model")
    fenced = "```json\n" + json.dumps(_valid_ai_payload()) + "\n```"
    fake_client = _FakeClient(output_text=fenced)

    res = extract_intake_from_text("Crash report", lat=LAT, lng=LNG, reported_at=NOW, client=fake_client)
    assert res.used_fallback is False
    assert res.report.confidence == 0.87


@pytest.mark.parametrize(
    "bad_output",
    [
        "",
        "not json at all",
        "[]",
        json.dumps(_valid_ai_payload(priority="RED")),
        json.dumps(_valid_ai_payload(medical_advice="Give water")),
        json.dumps(_valid_ai_payload(unexpected_extra=123)),
        json.dumps(_valid_ai_payload(confidence=1.5)),
        json.dumps(_valid_ai_payload(confidence=float("nan"))),
        json.dumps(_valid_ai_payload(victim_count=0)),
        json.dumps(
            _valid_ai_payload(
                observations=[{"label": "V1", "injury_tags": ["head_injury"], "priority": "RED"}]
            )
        ),
    ],
)
def test_bad_or_forbidden_ai_outputs_are_rejected_and_fall_back_safely(
    monkeypatch: pytest.MonkeyPatch,
    bad_output: str,
) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-env-model")
    with pytest.raises(ValueError):
        validate_intake_json(bad_output)

    fake_client = _FakeClient(output_text=bad_output)
    res = extract_intake_from_text(
        "2 log ghayal, ek behosh hai.",
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
        client=fake_client,
    )
    assert res.used_fallback is True
    assert res.error is not None
    assert res.report.confidence <= 0.65
    assert res.report.victim_count >= 2
    assert "priority" not in res.report.model_dump()


def test_missing_model_env_or_api_error_uses_button_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    with pytest.raises(ValueError, match="GEMINI_MODEL"):
        get_gemini_model()

    buttons = ButtonFallbackInput(
        victim_count=4,
        injury_tags=("limb_fracture",),
        hazards=("traffic_congestion",),
        can_walk=False,
        unresponsive=False,
        abnormal_breathing=False,
        heavy_bleeding=False,
    )
    res_no_model = extract_intake_from_text(
        "Accident hua hai",
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
        buttons=buttons,
    )
    assert res_no_model.used_fallback is True
    assert res_no_model.report.victim_count == 4
    assert res_no_model.report.confidence == 0.65
    assert res_no_model.follow_up_questions == []

    monkeypatch.setenv("GEMINI_MODEL", "gemini-env-model")
    timeout_client = _FakeClient(exc=TimeoutError("simulated timeout"))
    res_timeout = extract_intake_from_text(
        "Car crash",
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
        buttons=buttons,
        client=timeout_client,
    )
    assert res_timeout.used_fallback is True
    assert "TimeoutError" in (res_timeout.error or "")


def test_empty_input_returns_fallback_and_followup_questions() -> None:
    res = extract_intake_from_text("   ", lat=LAT, lng=LNG, reported_at=NOW)
    assert res.used_fallback is True
    assert res.error == "empty_input"
    assert len(missing_critical_questions(res.report)) == 4


def test_default_genai_client_enforces_timeout_and_single_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_TIMEOUT_SEC", raising=False)
    assert get_gemini_timeout_sec() == DEFAULT_GEMINI_TIMEOUT_SEC

    monkeypatch.setenv("GEMINI_TIMEOUT_SEC", "not-a-number")
    assert get_gemini_timeout_sec() == DEFAULT_GEMINI_TIMEOUT_SEC

    monkeypatch.setenv("GEMINI_TIMEOUT_SEC", "-5")
    assert get_gemini_timeout_sec() == DEFAULT_GEMINI_TIMEOUT_SEC

    monkeypatch.setenv("GEMINI_TIMEOUT_SEC", "9.5")
    assert get_gemini_timeout_sec() == 9.5

    captured: dict[str, Any] = {}

    class _StubClient:
        def __init__(self, *, api_key: str, http_options: dict[str, Any]) -> None:
            captured["api_key"] = api_key
            captured["http_options"] = http_options

    import google.genai as real_genai

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-value")
    monkeypatch.setattr(real_genai, "Client", _StubClient)
    _create_default_genai_client()
    assert captured["api_key"] == "test-key-value"
    assert captured["http_options"] == {
        "timeout": 9500,
        "retry_options": {"attempts": 1},
    }


@pytest.mark.parametrize(
    ("text", "expected_count", "expected_unresponsive", "expected_hazards", "expected_tags"),
    [
        (
            "Mukarba flyover ke paas takkar, 5 log ghayal, ek behosh",
            5,
            True,
            {"vehicle_collision"},
            set(),
        ),
        (
            "मुकरबा फ्लाईओवर के पास टक्कर, 5 लोग घायल, एक बेहोश",
            5,
            True,
            {"vehicle_collision"},
            set(),
        ),
        (
            "मुकरबा फ्लाईओवर के पास टक्कर, ५ लोग घायल, एक बेहोश",
            5,
            True,
            {"vehicle_collision"},
            set(),
        ),
        (
            "Collision near Mukarba flyover, 5 people injured, one unconscious",
            5,
            True,
            {"vehicle_collision"},
            set(),
        ),
        (
            "तीन लोग घायल, एक के सिर में चोट और बहुत खून बह रहा है",
            3,
            None,
            set(),
            {"head_injury", "severe_bleeding"},
        ),
    ],
)
def test_hindi_english_hinglish_without_key_extract_count_and_single_victim_state(
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    expected_count: int,
    expected_unresponsive: bool | None,
    expected_hazards: set[str],
    expected_tags: set[str],
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    res = extract_intake_from_text(text, lat=LAT, lng=LNG, reported_at=NOW)
    assert res.used_fallback is True
    assert res.report.victim_count == expected_count
    # Only one observation carries the described victim's state — never copied across all victims.
    assert len(res.report.observations) == 1
    assert res.report.observations[0].unresponsive is expected_unresponsive
    assert expected_hazards.issubset(set(res.report.hazards))
    assert expected_tags.issubset(set(res.report.observations[0].injury_tags))
    assert "priority" not in res.report.model_dump()


@pytest.mark.parametrize(
    ("text", "language_label"),
    [
        ("Mukarba flyover ke paas takkar, 5 log ghayal, ek behosh", "hinglish"),
        ("मुकरबा फ्लाईओवर के पास टक्कर, 5 लोग घायल, एक बेहोश", "hindi"),
        ("Collision near Mukarba flyover, 5 people injured, one unconscious", "english"),
    ],
)
def test_hindi_english_hinglish_with_key_uses_ai_and_honors_explicit_victim_override(
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    language_label: str,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-present")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-env-model")
    ai_payload = _valid_ai_payload(
        victim_count=5,
        observations=[
            {
                "label": "V1",
                "injury_tags": [],
                "can_walk": None,
                "unresponsive": True,
                "abnormal_breathing": None,
                "heavy_bleeding": None,
                "airway_compromised": None,
                "uncontrolled_bleeding": None,
            }
        ],
        hazards=["vehicle_collision"],
    )
    fake_client = _FakeClient(output_text=json.dumps(ai_payload))

    # Untouched victim_count (None) keeps AI count (5) and single unresponsive victim.
    res_auto = extract_intake_from_text(
        text,
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
        client=fake_client,
    )
    assert res_auto.used_fallback is False, language_label
    assert res_auto.report.victim_count == 5, language_label
    assert len(res_auto.report.observations) == 1
    assert res_auto.report.observations[0].unresponsive is True

    # Explicit user override (2) wins over AI text count (5).
    res_override = extract_intake_from_text(
        text,
        lat=LAT,
        lng=LNG,
        reported_at=NOW,
        buttons=ButtonFallbackInput(victim_count=2),
        client=fake_client,
    )
    assert res_override.used_fallback is False, language_label
    assert res_override.report.victim_count == 2, language_label


def test_intake_text_api_untouched_vs_override_and_single_unresponsive_victim(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    from backend.app.core.state import RuntimeConfig, StateStore
    from backend.app.main import create_app

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    db_path = tmp_path / "intake_text_count.db"
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}"))
    app = create_app(state_store=store)
    try:
        with TestClient(app) as client:
            # Untouched victim_count (omitted / null) -> text count 5, only V1 RED/unresponsive.
            r1 = client.post(
                "/intake/text",
                json={
                    "text": "Mukarba flyover ke paas takkar, 5 log ghayal, ek behosh",
                    "lat": LAT,
                    "lng": LNG,
                    "victim_count": None,
                },
            )
            assert r1.status_code == 201
            inc1 = r1.json()["incident"]
            assert inc1["victim_count"] == 5
            assert len(inc1["victims"]) == 5
            assert inc1["victims"][0]["priority"] == "RED"
            assert inc1["victims"][0]["obeys_commands"] is False
            for other in inc1["victims"][1:]:
                assert other["priority"] == "YELLOW"
                assert other["obeys_commands"] is None

            # Explicit user override (victim_count=2) overrides text count (5).
            r2 = client.post(
                "/intake/text",
                json={
                    "text": "Collision near Rohini, 5 people injured, one unconscious",
                    "lat": 28.72,
                    "lng": 77.11,
                    "victim_count": 2,
                },
            )
            assert r2.status_code == 201
            inc2 = r2.json()["incident"]
            assert inc2["victim_count"] == 2
            assert len(inc2["victims"]) == 2
            assert inc2["victims"][0]["priority"] == "RED"
            assert inc2["victims"][1]["priority"] == "YELLOW"
    finally:
        store.close()
