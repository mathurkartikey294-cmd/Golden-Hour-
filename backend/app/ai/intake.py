"""Gemini text -> IntakeReport extractor with deterministic button fallback (T08).

Originally assigned to Attishay; implemented under Kartikey's delegation.

Hard rules enforced here:
- Read `GEMINI_MODEL` and `GEMINI_API_KEY` from environment variables (never hardcode).
- AI outputs strictly `IntakeReport` JSON (observations, injury_tags, hazards,
  victim_count, confidence). It NEVER outputs `priority`, `provisional`, medical
  advice, diagnosis, or hospital recommendations.
- Malformed, oversized, extra-field, or priority-bearing AI outputs are rejected
  strictly by Pydantic (`extra="forbid"`) and safely fall back to deterministic
  button / keyword extraction.
- Never log raw caller text or patient PII.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Final

from pydantic import ValidationError

from contracts.schemas import IntakeReport, VictimObservation

FORBIDDEN_AI_KEYS: Final[frozenset[str]] = frozenset(
    {
        "priority",
        "provisional",
        "unstable",
        "medical_advice",
        "first_aid",
        "hospital_id",
        "ambulance_id",
        "diagnosis",
    }
)

SUPPORTED_INJURY_TAGS: Final[tuple[str, ...]] = (
    "severe_bleeding",
    "unconscious_breathing",
    "not_breathing",
    "head_injury",
    "suspected_spine_injury",
    "limb_fracture",
    "burn",
    "minor_cut",
)

SUPPORTED_HAZARDS: Final[tuple[str, ...]] = (
    "vehicle_collision",
    "fire",
    "smoke",
    "fuel_leak",
    "trapped",
    "rollover",
    "traffic_congestion",
    "glass_debris",
)

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

_NUMBER_WORDS: Final[dict[str, int]] = {
    "ek": 1,
    "one": 1,
    "एक": 1,
    "do": 2,
    "two": 2,
    "दो": 2,
    "teen": 3,
    "three": 3,
    "तीन": 3,
    "char": 4,
    "chaar": 4,
    "four": 4,
    "चार": 4,
    "paanch": 5,
    "panch": 5,
    "five": 5,
    "पांच": 5,
    "पाँच": 5,
    "chhe": 6,
    "che": 6,
    "six": 6,
    "छह": 6,
    "छः": 6,
    "saat": 7,
    "sat": 7,
    "seven": 7,
    "सात": 7,
    "aath": 8,
    "eight": 8,
    "आठ": 8,
    "nau": 9,
    "nine": 9,
    "नौ": 9,
    "das": 10,
    "ten": 10,
    "दस": 10,
}

_COUNT_NOUN_PATTERN = (
    r"(?:log|logo|logon|bande|banda|people|person|persons|victims?|injured|ghayal|"
    r"aadmi|bacche|passengers?|riders?|sawari|लोग|लोगों|व्यक्ति|घायल|ज़ख़्मी|जख्मी|आदमी|बच्चे|यात्री|सवार)"
)
_COUNT_CONTEXT_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*(?:(?:-|ya|or|या)\s*(\d{1,2})\s*)?" + _COUNT_NOUN_PATTERN,
    re.IGNORECASE,
)
_REVISED_COUNT_RE = re.compile(
    r"(?:^|[\s,.;:!?()\-])(?:ab|now(?:\s+estimates?|\s+about|\s+around)?|अब)\s+(\d{1,2})(?=$|[\s,.;:!?()\-])",
    re.IGNORECASE,
)
_WORD_COUNT_RE = re.compile(
    r"(?:^|[\s,.;:!?()\-])("
    + "|".join(re.escape(k) for k in sorted(_NUMBER_WORDS.keys(), key=len, reverse=True))
    + r")\s+"
    + _COUNT_NOUN_PATTERN
    + r"(?=$|[\s,.;:!?()\-])",
    re.IGNORECASE,
)
_UNCONSCIOUS_COUNT_RE = re.compile(
    r"(?:^|[\s,.;:!?()\-])("
    + "|".join(re.escape(k) for k in sorted(_NUMBER_WORDS.keys(), key=len, reverse=True))
    + r"|\d{1,2})\s+(?:(?:log|people|persons|victims?|ghayal|लोग|व्यक्ति|घायल)\s+)?"
    r"(?:behosh|unconscious|बेहोश)(?=$|[\s,.;:!?()\-])",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:[,;।\.\n]+|\s+(?:and|but|aur|lekin|par|magar|और|पर|लेकिन|मगर)\s+)",
    re.IGNORECASE,
)
_LEADING_NEG_RE = re.compile(
    r"(?:^|\s)(?:no|not|without|nobody|none|never|no\s+one|na)(?:\s+|$)",
    re.IGNORECASE,
)
_TRAILING_NEG_RE = re.compile(
    r"(?:^|\s)(?:nahi|nahin|na|नहीं|नही)(?=$|\s|[!?.,])",
    re.IGNORECASE,
)
_GLASS_BREAK_RE = re.compile(
    r"(?:toot\w*\s+kaan\w*|broken\s+(?:windshield|glass)|shattered\s+(?:windshield|glass)|"
    r"टूटा?\s+का[ंँ]च|का[ंँ]च\s+(?:के\s+टुकड़े|टूटा?|बिखरा?|फैला?))",
    re.IGNORECASE,
)
_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)

# Tuple entries use token-safe regex patterns so Hindi matras and English words
# never trigger substring false positives (e.g. "sirf"/"सर्कल"/"head-on"/"Phase 2").
_BOUND_L = r"(?:^|[\s,.;:!?()\"'\-/])"
_BOUND_R = r"(?=$|[\s,.;:!?()\"'\-/])"

_INJURY_PATTERNS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (
        "head_injury",
        (
            _BOUND_L + r"head(?!-on)(?:\s+injur\w*)?" + _BOUND_R,
            _BOUND_L + r"(?:sar|sir|skull|matha|dimag)" + _BOUND_R,
            _BOUND_L + r"(?:सिर|सर|माथा|माथे)" + _BOUND_R,
        ),
    ),
    (
        "severe_bleeding",
        (
            r"heavy\s+bleed\w*",
            r"bleeding\s+heavily",
            r"blood\s+everywhere",
            r"gushing",
            r"uncontrolled\s+bleed\w*",
            r"(?:bahut|zyada|jyada|tez)\s+khoon",
            r"khoon\s+(?:beh|nikal|ruk\s+nahi)",
            r"(?:तेज|तेज़|बहुत|ज्यादा|ज़्यादा)\s+खून",
            r"खून\s+(?:बह|निकल|रुक\s+नहीं)",
            r"रक्तस्राव",
        ),
    ),
    (
        "suspected_spine_injury",
        (
            _BOUND_L + r"(?:spine|spinal|neck|gardan|peeth|reedh)" + _BOUND_R,
            r"back\s+injury",
            r"hil\s+nahi\s+pa",
            _BOUND_L + r"(?:गर्दन|पीठ|रीढ़)" + _BOUND_R,
            r"हिल\s+नहीं\s+पा",
        ),
    ),
    (
        "limb_fracture",
        (
            _BOUND_L + r"(?:fractures?|fractured|haddi|फ्रैक्चर|हड्डी)" + _BOUND_R,
            r"(?:broken|twisted)\s+(?:leg|arm|bone|limb|hand|foot)",
            r"(?:pair|haath|hath|tang|bone|haddi)\s+(?:toot\w*|tut\w*)",
            r"toot\w*\s+(?:gaya|gayi|gaye|pair|haath|haddi)",
            r"(?:पैर|हाथ|हड्डी)\s+(?:टूट|टूटा|टूटी|टूटे)",
            r"(?:हड्डी\s+)?टूटी?\s+(?:हुई|गई|गया)",
        ),
    ),
    (
        "burn",
        (
            _BOUND_L + r"(?:burns?|burned|burnt|acid|scald\w*)" + _BOUND_R,
            r"jal\s+(?:gaya|gayi|gaye|jala|jali)",
            r"(?:जल\s+गया|जल\s+गई|जले|झुलस\w*)",
        ),
    ),
    (
        "minor_cut",
        (
            r"minor\s+cuts?",
            r"chhot[aei]\s+cut",
            r"halki\s+chot",
            r"chhoti\s+chot",
            _BOUND_L + r"(?:scratch\w*|kharonch|bruises?|mamuli)" + _BOUND_R,
            r"(?:हल्की|छोटी|मामूली)\s+(?:चोट|खरोंच)",
            _BOUND_L + r"खरोंच" + _BOUND_R,
        ),
    ),
)

_DEV_WORD = r"[^\s,.;:!?()\"'\-/]*"

_HAZARD_PATTERNS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (
        "vehicle_collision",
        (
            _BOUND_L + r"(?:collision|collided|takra\w*|takkar|crash\w*|accident|hit)" + _BOUND_R,
            r"bh(?:i|ee)d\s+gay[aei]",
            _BOUND_L + r"(?:टक्कर|टकरा" + _DEV_WORD + r"|दुर्घटना|एक्सीडेंट)" + _BOUND_R,
        ),
    ),
    (
        "fire",
        (
            _BOUND_L + r"(?:fire|flames?|blast|explode\w*|aag|आग|विस्फोट)" + _BOUND_R,
            r"jal\s+(?:rahi|raha)",
            r"जल\s+(?:रही|रहा)",
        ),
    ),
    (
        "smoke",
        (_BOUND_L + r"(?:smoke|dhuan|dhuwa|dhua|धुआं|धुआँ|धुवां)" + _BOUND_R,),
    ),
    (
        "fuel_leak",
        (
            r"(?:fuel|petrol|diesel|cng|gas|oil)\s+leak\w*",
            r"(?:पेट्रोल|डीजल|गैस|तेल)\s+लीक",
        ),
    ),
    (
        "trapped",
        (
            _BOUND_L + r"(?:trapped|fasa|fasi|fase|phasa|phasi)" + _BOUND_R,
            r"phase\s+(?:hue|hain|hua|hui)",
            r"stuck\s+inside",
            r"dab\s+gaya",
            _BOUND_L + r"dabe" + _BOUND_R,
            r"(?:फंस" + _DEV_WORD + r"|फँस" + _DEV_WORD + r"|दब\s+गया|दबे)",
        ),
    ),
    (
        "rollover",
        (
            _BOUND_L + r"(?:rollover|overturned|palat\w*|palti|ulati|पलट" + _DEV_WORD + r"|उलट" + _DEV_WORD + r")" + _BOUND_R,
        ),
    ),
    (
        "traffic_congestion",
        (
            r"traffic\s+jam(?:med)?",
            r"rasta\s+band",
            _BOUND_L + r"(?:traffic|jam(?:med)?|blocked|ट्रैफिक|जाम)" + _BOUND_R,
            r"रास्ता\s+बंद",
        ),
    ),
    (
        "glass_debris",
        (
            r"glass\s+debris",
            r"broken\s+glass",
            r"shattered\s+glass",
            _BOUND_L + r"(?:glass|windshield|kaanch|kanch|sheesha|कांच|काँच|शीशा)" + _BOUND_R,
        ),
    ),
)


@dataclass(frozen=True)
class ButtonFallbackInput:
    """Structured YES/NO quick-button inputs used when Gemini is unavailable or rejected."""

    victim_count: int | None = None
    injury_tags: tuple[str, ...] = ()
    hazards: tuple[str, ...] = ()
    can_walk: bool | None = None
    unresponsive: bool | None = None
    abnormal_breathing: bool | None = None
    heavy_bleeding: bool | None = None
    airway_compromised: bool | None = None
    uncontrolled_bleeding: bool | None = None


@dataclass(frozen=True)
class IntakeExtractionResult:
    """Result wrapper around a strictly validated `IntakeReport`."""

    report: IntakeReport
    used_fallback: bool
    model_used: str | None
    follow_up_questions: list[str] = field(default_factory=list)
    error: str | None = None


def get_gemini_model(explicit_model: str | None = None) -> str:
    """Return configured Gemini model name from explicit arg or `GEMINI_MODEL` env var."""
    model = explicit_model if explicit_model is not None else os.getenv("GEMINI_MODEL", "")
    cleaned = model.strip()
    if not cleaned:
        raise ValueError("GEMINI_MODEL environment variable must be set (never hardcoded).")
    return cleaned


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _strip_optional_json_fence(raw_text: str) -> str:
    match = _JSON_FENCE_RE.match(raw_text)
    return match.group(1).strip() if match else raw_text.strip()


def _contains_forbidden_key(obj: Any) -> str | None:
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            key_lower = str(key).strip().lower()
            if key_lower in FORBIDDEN_AI_KEYS:
                return key_lower
            nested = _contains_forbidden_key(value)
            if nested is not None:
                return nested
    elif isinstance(obj, list):
        for item in obj:
            nested = _contains_forbidden_key(item)
            if nested is not None:
                return nested
    return None


def validate_intake_json(raw_json: str) -> IntakeReport:
    """Strictly parse and validate AI-generated JSON into `IntakeReport`.

    Rejects:
    - invalid JSON / non-object JSON
    - forbidden keys (`priority`, `provisional`, `medical_advice`, etc.) at any depth
    - extra unknown fields (`extra="forbid"`)
    - invalid bounds (coords, victim_count < 1, confidence outside [0, 1])
    """
    if not isinstance(raw_json, str) or not raw_json.strip():
        raise ValueError("AI output is empty.")

    cleaned = _strip_optional_json_fence(raw_json)
    def _reject_constant(token: str) -> Any:
        raise ValueError(f"Non-standard JSON constant not allowed: {token}")

    try:
        parsed = json.loads(cleaned, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise ValueError(f"AI output is not valid JSON: {exc.msg}") from exc

    if not isinstance(parsed, Mapping):
        raise ValueError("AI output JSON must be an object.")

    forbidden = _contains_forbidden_key(parsed)
    if forbidden is not None:
        raise ValueError(f"AI output contains forbidden field '{forbidden}'.")

    try:
        return IntakeReport.model_validate(parsed)
    except ValidationError as exc:
        raise ValueError(f"AI output failed IntakeReport validation: {exc}") from exc


def _extract_victim_count_heuristic(lower_text: str) -> int:
    counts: list[int] = []
    for match in _COUNT_CONTEXT_RE.finditer(lower_text):
        first = int(match.group(1))
        second = int(match.group(2)) if match.group(2) else first
        count = max(first, second)
        if 1 <= count <= 99:
            counts.append(count)
    for match in _WORD_COUNT_RE.finditer(lower_text):
        val = _NUMBER_WORDS.get(match.group(1).lower())
        if val is not None:
            counts.append(val)
    for match in _REVISED_COUNT_RE.finditer(lower_text):
        rev = int(match.group(1))
        if 1 <= rev <= 99:
            counts.append(rev)
    return max(counts) if counts else 1


def _split_clauses(lower_text: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT_RE.split(lower_text) if c.strip()]


def _is_negated_in_clause(clause: str, start: int, end: int) -> bool:
    before = clause[max(0, start - 28) : start]
    after = clause[end : min(len(clause), end + 24)]
    if _LEADING_NEG_RE.search(before):
        return True
    if _TRAILING_NEG_RE.search(after):
        return True
    # Hindi/Hinglish "koi ... nahi" / "कोई ... नहीं" in the same clause.
    if ("koi " in before or "कोई " in before) and _TRAILING_NEG_RE.search(clause[end:]):
        return True
    return False


def _match_patterns(lower_text: str, rules: Sequence[tuple[str, tuple[str, ...]]]) -> list[str]:
    clauses = _split_clauses(lower_text)
    matched: list[str] = []
    for tag, patterns in rules:
        found_positive = False
        for clause in clauses:
            for pat in patterns:
                for m in re.finditer(pat, clause, re.IGNORECASE):
                    if tag == "severe_bleeding" and (
                        "ruk nahi" in clause or "रुक नहीं" in clause
                    ):
                        found_positive = True
                        break
                    if tag == "suspected_spine_injury" and "hil nahi pa" in m.group(0).lower():
                        found_positive = True
                        break
                    if tag == "limb_fracture" and _GLASS_BREAK_RE.search(clause):
                        if not re.search(
                            r"(?:fractur|haddi|leg|arm|pair|haath|hath|पैर|हाथ|हड्डी|फ्रैक्चर)",
                            clause,
                            re.IGNORECASE,
                        ):
                            continue
                    if not _is_negated_in_clause(clause, m.start(), m.end()):
                        found_positive = True
                        break
                if found_positive:
                    break
            if found_positive:
                break
        if found_positive:
            matched.append(tag)
    return matched


def _extract_unconscious_count(lower_text: str, victim_count: int) -> int:
    counts: list[int] = []
    for clause in _split_clauses(lower_text):
        for m in _UNCONSCIOUS_COUNT_RE.finditer(clause):
            if _is_negated_in_clause(clause, m.start(), m.end()):
                continue
            token = m.group(1).lower()
            val = int(token) if token.isdigit() else _NUMBER_WORDS.get(token)
            if val is not None and val >= 1:
                counts.append(val)
    if not counts:
        return 1
    return min(victim_count, max(1, max(counts)), 5)


def _merge_unique(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        norm = item.strip().lower().replace(" ", "_").replace("-", "_")
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def build_button_fallback_report(
    text: str,
    *,
    lat: float,
    lng: float,
    reported_at: datetime | None = None,
    buttons: ButtonFallbackInput | None = None,
) -> IntakeReport:
    """Deterministically build a safe `IntakeReport` from text keywords + YES/NO buttons.

    Never computes `priority` or medical advice. Uses conservative low confidence (`0.4`
    for keyword fallback, `0.65` when structured YES/NO buttons are provided).
    """
    raw = text.strip()
    lower = raw.lower().translate(_DEVANAGARI_DIGITS)
    btn = buttons or ButtonFallbackInput()

    heuristic_count = _extract_victim_count_heuristic(lower) if raw else 1
    # Explicit user-selected victim_count overrides text; untouched (None) uses text count.
    victim_count = max(1, btn.victim_count) if btn.victim_count is not None else max(1, heuristic_count)

    keyword_injuries = _match_patterns(lower, _INJURY_PATTERNS) if raw else []
    keyword_hazards = _match_patterns(lower, _HAZARD_PATTERNS) if raw else []
    clauses = _split_clauses(lower) if raw else []

    unresponsive: bool | None = btn.unresponsive
    if unresponsive is None and raw:
        affirmed_unresp = False
        negated_unresp = False
        for clause in clauses:
            # Guard token boundaries so "behosh nahi" / "बेहोश नहीं" never matches "hosh nahi" / "होश नहीं".
            if re.search(
                r"(?:^|[\s,.;:!?()\-])(?:hosh\s+nahi|hosh\s+mein\s+nahi|jawab\s+nahi|not\s+responding|होश\s+नहीं|होश\s+में\s+नहीं|जवाब\s+नहीं)",
                clause,
                re.IGNORECASE,
            ):
                affirmed_unresp = True
            for m in re.finditer(r"(?:behosh|unconscious|बेहोश)", clause, re.IGNORECASE):
                if _is_negated_in_clause(clause, m.start(), m.end()):
                    negated_unresp = True
                else:
                    affirmed_unresp = True
            if any(k in clause for k in ("hosh mein hai", "conscious", "talking", "baat kar raha", "baat kar rahi", "होश में है", "बात कर रहा", "बात कर रही")):
                negated_unresp = True
        if affirmed_unresp:
            unresponsive = True
        elif negated_unresp:
            unresponsive = False

    abnormal_breathing: bool | None = btn.abnormal_breathing
    if abnormal_breathing is None and raw:
        if any(
            k in lower
            for k in (
                "saans nahi",
                "sans nahi",
                "not breathing",
                "breathing slow",
                "haaf raha",
                "haanf raha",
                "haanf",
                "struggling to breathe",
                "saans lene mein dikkat",
                "saans ki nali band",
                "tez saans",
                "सांस नहीं",
                "साँस नहीं",
                "सांस लेने में दिक्कत",
                "साँस लेने में दिक्कत",
                "सांस की नली बंद",
                "साँस की नली बंद",
                "तेज सांस",
                "तेज़ साँस",
                "हांफ",
            )
        ):
            abnormal_breathing = True
        elif any(
            k in lower
            for k in (
                "saans normal",
                "breathing normal",
                "saans le raha",
                "saans le rahi",
                "सांस normal",
                "साँस normal",
                "सांस सामान्य",
                "सांस ले रहा",
                "साँस ले रहा",
                "सांस ले रही",
            )
        ):
            abnormal_breathing = False

    heavy_bleeding: bool | None = btn.heavy_bleeding
    if heavy_bleeding is None and raw:
        if "severe_bleeding" in keyword_injuries:
            heavy_bleeding = True
        elif any(
            k in lower
            for k in ("khoon nahi", "no bleeding", "not bleeding", "खून नहीं")
        ):
            heavy_bleeding = False

    can_walk: bool | None = btn.can_walk
    if can_walk is None and raw:
        if any(
            k in lower
            for k in (
                "chal nahi",
                "uth nahi",
                "cannot walk",
                "can't walk",
                "not walking",
                "bina sahare",
                "चल नहीं",
                "उठ नहीं",
            )
        ):
            can_walk = False
        elif any(
            k in lower
            for k in (
                "chal sakta",
                "chal sakti",
                "chal sakte",
                "walking",
                "khade hain",
                "khada hai",
                "चल सकता",
                "चल सकती",
                "चल सकते",
                "खड़े हैं",
                "खड़ा है",
            )
        ):
            can_walk = True

    airway_compromised: bool | None = btn.airway_compromised
    if airway_compromised is None and raw:
        if any(
            k in lower
            for k in (
                "airway is compromised",
                "airway compromised",
                "airway blocked",
                "choking",
                "saans ki nali band",
                "gale mein khoon",
                "blood in the mouth",
                "सांस की नली बंद",
                "साँस की नली बंद",
                "मुंह में खून",
                "गले में खून",
            )
        ):
            airway_compromised = True

    uncontrolled_bleeding: bool | None = btn.uncontrolled_bleeding
    if uncontrolled_bleeding is None and raw:
        if any(
            k in lower
            for k in (
                "uncontrolled bleeding",
                "uncontrolled bleed",
                "will not stop gushing",
                "won't stop bleeding",
                "will not stop bleeding",
                "bleeding won't stop",
                "khoon ruk nahi",
                "खून रुक नहीं",
                "लगातार रक्तस्राव",
            )
        ):
            uncontrolled_bleeding = True
        elif any(
            k in lower
            for k in ("khoon nahi", "no bleeding", "not bleeding", "खून नहीं")
        ):
            uncontrolled_bleeding = False

    tags = list(btn.injury_tags) + keyword_injuries
    if abnormal_breathing is True and "not_breathing" not in tags and "unconscious_breathing" not in tags:
        if any(k in lower for k in ("saans nahi", "sans nahi", "not breathing", "सांस नहीं", "साँस नहीं")):
            tags.append("not_breathing")
    if unresponsive is True and abnormal_breathing is False and "unconscious_breathing" not in tags:
        tags.append("unconscious_breathing")
    merged_tags = _merge_unique(tags)
    merged_hazards = _merge_unique(list(btn.hazards) + keyword_hazards)

    has_button_answers = any(
        val is not None
        for val in (
            btn.can_walk,
            btn.unresponsive,
            btn.abnormal_breathing,
            btn.heavy_bleeding,
            btn.airway_compromised,
            btn.uncontrolled_bleeding,
        )
    ) or bool(btn.injury_tags)

    unresp_count = _extract_unconscious_count(lower, victim_count) if unresponsive is True else 1
    observations = [
        VictimObservation(
            label="V1",
            injury_tags=merged_tags,
            can_walk=can_walk,
            unresponsive=unresponsive,
            abnormal_breathing=abnormal_breathing,
            heavy_bleeding=heavy_bleeding,
            airway_compromised=airway_compromised,
            uncontrolled_bleeding=uncontrolled_bleeding,
        )
    ]
    for extra_idx in range(2, unresp_count + 1):
        observations.append(
            VictimObservation(
                label=f"V{extra_idx}",
                unresponsive=True,
            )
        )
    return IntakeReport(
        lat=lat,
        lng=lng,
        reported_at=reported_at or _utc_now(),
        victim_count=victim_count,
        observations=observations,
        hazards=merged_hazards,
        confidence=0.65 if has_button_answers else 0.4,
        raw_text=raw or None,
    )


def missing_critical_questions(report: IntakeReport) -> list[str]:
    """Return short Hinglish YES/NO confirmation prompts for missing critical observations."""
    if not report.observations:
        return [
            "Kya ghayal hosh mein hai? (YES / NO)",
            "Kya ghayal normal saans le raha hai? (YES / NO)",
            "Kya tez khoon beh raha hai? (YES / NO)",
            "Kya ghayal chal sakta hai? (YES / NO)",
        ]

    questions: list[str] = []
    if any(o.unresponsive is None for o in report.observations):
        questions.append("Kya ghayal hosh mein hai / jawab de raha hai? (YES / NO)")
    if any(o.abnormal_breathing is None for o in report.observations):
        questions.append("Kya ghayal normal saans le raha hai? (YES / NO)")
    if any(o.heavy_bleeding is None for o in report.observations):
        questions.append("Kya tez khoon beh raha hai? (YES / NO)")
    if any(o.can_walk is None for o in report.observations):
        questions.append("Kya ghayal apne aap chal sakta hai? (YES / NO)")
    return questions


def _build_extraction_prompt(text: str, *, lat: float, lng: float, reported_at: datetime) -> str:
    allowed_tags = ", ".join(SUPPORTED_INJURY_TAGS)
    allowed_hazards = ", ".join(SUPPORTED_HAZARDS)
    return (
        "You extract structured observations from road-crash reports in English, Hindi, or Hinglish.\n"
        "STRICT RULES:\n"
        "- Return ONLY valid JSON matching the provided IntakeReport schema.\n"
        "- Do NOT include priority, provisional, unstable, diagnosis, medical advice, first aid, "
        "or hospital/ambulance recommendations.\n"
        "- Never invent patient names, phone numbers, or Aadhaar numbers; use anonymous labels V1, V2, ...\n"
        "- Only create observation entries for victims whose condition is specifically described "
        "(e.g. for '5 injured, one unconscious', set victim_count=5 and put unresponsive=true on V1 only; "
        "never copy one victim's condition to all victims).\n"
        "- Set unknown observation booleans to null (never assume normal).\n"
        f"- Use lat={lat}, lng={lng}, reported_at={reported_at.isoformat()!r}.\n"
        f"- Prefer injury_tags from: [{allowed_tags}].\n"
        f"- Prefer hazards from: [{allowed_hazards}].\n"
        "- Set confidence between 0.0 and 1.0 honestly.\n"
        f"Report text:\n{text.strip()}"
    )


DEFAULT_GEMINI_TIMEOUT_SEC: Final[float] = 12.0


def get_gemini_timeout_sec(explicit_timeout_sec: float | None = None) -> float:
    """Return bounded HTTP timeout in seconds for Gemini requests (never infinite)."""
    if explicit_timeout_sec is not None:
        if math.isfinite(explicit_timeout_sec) and explicit_timeout_sec > 0:
            return float(explicit_timeout_sec)
        return DEFAULT_GEMINI_TIMEOUT_SEC
    raw = os.getenv("GEMINI_TIMEOUT_SEC", "").strip()
    if not raw:
        return DEFAULT_GEMINI_TIMEOUT_SEC
    try:
        parsed = float(raw)
    except ValueError:
        return DEFAULT_GEMINI_TIMEOUT_SEC
    if not math.isfinite(parsed) or parsed <= 0:
        return DEFAULT_GEMINI_TIMEOUT_SEC
    return parsed


def _create_default_genai_client(timeout_sec: float | None = None) -> Any:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise RuntimeError("GEMINI_API_KEY is not configured in environment.")
    from google import genai  # Lazy import so tests and fallback mode need no SDK/network.

    effective_timeout_sec = get_gemini_timeout_sec(timeout_sec)
    timeout_ms = max(100, int(round(effective_timeout_sec * 1000)))
    return genai.Client(
        api_key=api_key,
        http_options={
            "timeout": timeout_ms,
            # Fail fast into deterministic button fallback on 503/spikes during emergencies.
            "retry_options": {"attempts": 1},
        },
    )


def _call_gemini_structured(client: Any, *, model: str, prompt: str) -> str:
    """Call Gemini Interactions API (`google-genai` current SDK) with JSON schema constraint."""
    interaction = client.interactions.create(
        model=model,
        input=prompt,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": IntakeReport.model_json_schema(),
        },
    )
    output_text = getattr(interaction, "output_text", None)
    if not isinstance(output_text, str) or not output_text.strip():
        raise ValueError("Gemini returned empty output_text.")
    return output_text


def extract_intake_from_text(
    text: str,
    *,
    lat: float,
    lng: float,
    reported_at: datetime | None = None,
    buttons: ButtonFallbackInput | None = None,
    client: Any | None = None,
    model: str | None = None,
) -> IntakeExtractionResult:
    """Extract a validated `IntakeReport` using Gemini, falling back safely on any failure."""
    ts = reported_at or _utc_now()
    fallback_report = build_button_fallback_report(
        text,
        lat=lat,
        lng=lng,
        reported_at=ts,
        buttons=buttons,
    )

    if not text.strip():
        return IntakeExtractionResult(
            report=fallback_report,
            used_fallback=True,
            model_used=None,
            follow_up_questions=missing_critical_questions(fallback_report),
            error="empty_input",
        )

    try:
        model_name = get_gemini_model(model)
        genai_client = client if client is not None else _create_default_genai_client()
        prompt = _build_extraction_prompt(text, lat=lat, lng=lng, reported_at=ts)
        raw_output = _call_gemini_structured(genai_client, model=model_name, prompt=prompt)
        validated = validate_intake_json(raw_output)
        # Keep caller-supplied raw_text/location bounded safely to the reported coordinates.
        # If caller explicitly set victim_count via form control, it overrides AI text count.
        updates: dict[str, Any] = {
            "lat": lat,
            "lng": lng,
            "reported_at": ts,
            "raw_text": text.strip(),
        }
        if buttons is not None and buttons.victim_count is not None:
            updates["victim_count"] = max(1, buttons.victim_count)
        report = validated.model_copy(update=updates)
        return IntakeExtractionResult(
            report=report,
            used_fallback=False,
            model_used=model_name,
            follow_up_questions=missing_critical_questions(report),
            error=None,
        )
    except Exception as exc:  # Safety net: never crash emergency intake on AI failure.
        return IntakeExtractionResult(
            report=fallback_report,
            used_fallback=True,
            model_used=None,
            follow_up_questions=missing_critical_questions(fallback_report),
            error=f"{type(exc).__name__}: {exc}",
        )
