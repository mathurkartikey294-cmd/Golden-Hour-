"""T21: Deterministic Hinglish / Hindi / English intake evaluation harness.

Runs `backend.app.ai.intake.extract_intake_from_text` in 100% deterministic
fallback mode (zero `.env` access, zero live Gemini calls, zero network usage)
across `sim/intake_eval_dataset.json` (120 synthetic zero-PII road-crash reports)
and writes an honest, full-failure-disclosure markdown report to
`sim/intake_eval_report.md`.

Usage (from repo root):
    .\\.venv\\Scripts\\python.exe -m sim.run_intake_eval
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from backend.app.ai.intake import (
    FORBIDDEN_AI_KEYS,
    SUPPORTED_HAZARDS,
    SUPPORTED_INJURY_TAGS,
    extract_intake_from_text,
)
from contracts.schemas import IntakeReport

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASET_PATH = REPO_ROOT / "sim" / "intake_eval_dataset.json"
REPORT_PATH = REPO_ROOT / "sim" / "intake_eval_report.md"

EVAL_TIMESTAMP = datetime(2026, 12, 27, 9, 35, 0, tzinfo=timezone.utc)

BOOL_FLAGS: tuple[str, ...] = (
    "unresponsive",
    "abnormal_breathing",
    "heavy_bleeding",
    "airway_compromised",
    "uncontrolled_bleeding",
)

EXTRA_FORBIDDEN_KEYS: frozenset[str] = FORBIDDEN_AI_KEYS | frozenset(
    {"advice", "triage", "triage_level", "hospital", "recommendation"}
)

PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("phone_10_digit", re.compile(r"(?<!\d)\d{10}(?!\d)")),
    ("aadhaar_12_digit", re.compile(r"(?<!\d)\d{12}(?!\d)")),
    ("aadhaar_grouped", re.compile(r"(?<!\d)\d{4}[\s-]\d{4}[\s-]\d{4}(?!\d)")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("aadhaar_keyword", re.compile(r"(?i)\b(?:aadhaar|aadhar)\b|आधार")),
    (
        "vehicle_plate",
        re.compile(r"\b[A-Z]{2}[\s-]?\d{1,2}[\s-]?[A-Z]{1,3}[\s-]?\d{4}\b"),
    ),
)

LANGUAGES: tuple[str, ...] = ("hinglish", "hindi", "english")


class _BlockedGeminiClient:
    """Sentinel client that guarantees zero live API calls can ever occur."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"Live Gemini access blocked during T21 eval (attr={name}).")


@contextmanager
def _no_gemini_env() -> Iterator[None]:
    """Temporarily clear Gemini environment variables without touching any `.env` file."""
    keys = ("GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_TIMEOUT_SEC")
    saved = {k: os.environ.pop(k) for k in keys if k in os.environ}
    try:
        yield
    finally:
        for k, v in saved.items():
            os.environ[k] = v


def _find_forbidden_keys(obj: Any, path: str = "$") -> list[str]:
    hits: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            k_low = str(k).strip().lower()
            child = f"{path}.{k}"
            if k_low in EXTRA_FORBIDDEN_KEYS:
                hits.append(child)
            hits.extend(_find_forbidden_keys(v, child))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_find_forbidden_keys(item, f"{path}[{idx}]"))
    return hits


def _scan_dataset_pii(samples: list[dict[str, Any]]) -> list[dict[str, str]]:
    warnings: list[dict[str, str]] = []
    for sample in samples:
        sid = sample["id"]
        for field_name in ("text", "notes"):
            value = str(sample.get(field_name, ""))
            for rule_name, pattern in PII_PATTERNS:
                for match in pattern.finditer(value):
                    warnings.append(
                        {
                            "sample_id": sid,
                            "field": field_name,
                            "rule": rule_name,
                            "match": match.group(0),
                        }
                    )
    return warnings


def _validate_dataset_schema(dataset: dict[str, Any]) -> list[dict[str, Any]]:
    samples = dataset.get("samples", [])
    if not isinstance(samples, list) or len(samples) < 100:
        raise ValueError(f"Expected >=100 samples, got {len(samples) if isinstance(samples, list) else type(samples)}")

    seen_ids: set[str] = set()
    allowed_tags = set(SUPPORTED_INJURY_TAGS)
    allowed_hazards = set(SUPPORTED_HAZARDS)

    for s in samples:
        sid = s["id"]
        if sid in seen_ids:
            raise ValueError(f"Duplicate sample id: {sid}")
        seen_ids.add(sid)
        if s["language"] not in LANGUAGES:
            raise ValueError(f"{sid}: unsupported language {s['language']!r}")
        exp = s["expected"]
        if not isinstance(exp["victim_count"], int) or exp["victim_count"] < 1:
            raise ValueError(f"{sid}: invalid expected victim_count {exp['victim_count']!r}")
        bad_tags = set(exp["injury_tags"]) - allowed_tags
        if bad_tags:
            raise ValueError(f"{sid}: unsupported injury_tags {sorted(bad_tags)}")
        bad_hazards = set(exp["hazards"]) - allowed_hazards
        if bad_hazards:
            raise ValueError(f"{sid}: unsupported hazards {sorted(bad_hazards)}")
        if not (28.4 <= float(s["lat"]) <= 28.9 and 76.8 <= float(s["lng"]) <= 77.4):
            raise ValueError(f"{sid}: coordinates outside Delhi NCT ({s['lat']}, {s['lng']})")
    return samples


def _agg_any_flag(report: IntakeReport, flag: str) -> bool | None:
    obs = report.observations
    if not obs:
        return None
    vals = [getattr(o, flag) for o in obs]
    if any(v is True for v in vals):
        return True
    if all(v is False for v in vals):
        return False
    return None


def _agg_can_walk_all(report: IntakeReport) -> bool | None:
    obs = report.observations
    if not obs:
        return None
    vals = [o.can_walk for o in obs]
    if all(v is True for v in vals):
        return True
    if any(v is False for v in vals):
        return False
    return None


def _count_red_flag_victims(report: IntakeReport) -> int:
    return sum(
        1
        for o in report.observations
        if any(getattr(o, f) is True for f in BOOL_FLAGS)
    )


def _normalize_set(items: list[str]) -> set[str]:
    return {str(x).strip().lower().replace(" ", "_").replace("-", "_") for x in items if str(x).strip()}


def _prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    return prec, rec, f1


def _pct(num: int, den: int) -> str:
    if den == 0:
        return "N/A"
    return f"{(100.0 * num / den):.1f}% ({num}/{den})"


def _pct_float(val: float, support: int | None = None) -> str:
    if support == 0:
        return "N/A"
    return f"{100.0 * val:.1f}%"


def _fmt_val(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (set, list, tuple)):
        return "[" + ", ".join(sorted(str(x) for x in val)) + "]"
    return str(val)


def evaluate_samples(samples: list[dict[str, Any]]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    forbidden_hits: list[dict[str, Any]] = []
    non_fallback_ids: list[str] = []

    blocked_client = _BlockedGeminiClient()
    with _no_gemini_env():
        for sample in samples:
            ext = extract_intake_from_text(
                sample["text"],
                lat=float(sample["lat"]),
                lng=float(sample["lng"]),
                reported_at=EVAL_TIMESTAMP,
                client=blocked_client,
                model="",
            )
            if not ext.used_fallback:
                non_fallback_ids.append(sample["id"])

            report = ext.report
            dumped = report.model_dump()
            hits = _find_forbidden_keys(dumped)
            if hasattr(report, "priority") or hasattr(report, "provisional"):
                hits.append("model_attr_priority_or_provisional")
            if hits:
                forbidden_hits.append({"sample_id": sample["id"], "hits": hits})

            exp = sample["expected"]
            pred_tags = set()
            for obs in report.observations:
                pred_tags |= _normalize_set(obs.injury_tags)
            exp_tags = _normalize_set(exp["injury_tags"])

            pred_hazards = _normalize_set(report.hazards)
            exp_hazards = _normalize_set(exp["hazards"])

            pred_flags = {f: _agg_any_flag(report, f) for f in BOOL_FLAGS}
            pred_can_walk = _agg_can_walk_all(report)
            pred_red_count = _count_red_flag_victims(report)
            exp_red_count = (exp.get("single_victim_scoping") or {}).get("count_red_flag_victims")

            diffs: list[str] = []
            if report.victim_count != exp["victim_count"]:
                diffs.append(f"victim_count: exp {exp['victim_count']}, got {report.victim_count}")
            if pred_tags != exp_tags:
                fp_t = sorted(pred_tags - exp_tags)
                fn_t = sorted(exp_tags - pred_tags)
                parts = []
                if fp_t:
                    parts.append(f"FP={fp_t}")
                if fn_t:
                    parts.append(f"FN={fn_t}")
                diffs.append(f"injury_tags ({'; '.join(parts)})")
            if pred_hazards != exp_hazards:
                fp_h = sorted(pred_hazards - exp_hazards)
                fn_h = sorted(exp_hazards - pred_hazards)
                parts = []
                if fp_h:
                    parts.append(f"FP={fp_h}")
                if fn_h:
                    parts.append(f"FN={fn_h}")
                diffs.append(f"hazards ({'; '.join(parts)})")
            for f in BOOL_FLAGS:
                ev = exp[f"any_{f}"]
                pv = pred_flags[f]
                if pv is not ev:
                    diffs.append(f"any_{f}: exp {_fmt_val(ev)}, got {_fmt_val(pv)}")
            if pred_can_walk is not exp["can_walk_all"]:
                diffs.append(f"can_walk_all: exp {_fmt_val(exp['can_walk_all'])}, got {_fmt_val(pred_can_walk)}")
            scoping_ok: bool | None = None
            scoping_not_copied: bool | None = None
            if exp_red_count is not None:
                scoping_ok = pred_red_count == exp_red_count
                if exp_red_count < exp["victim_count"]:
                    scoping_not_copied = pred_red_count < report.victim_count
                if not scoping_ok:
                    diffs.append(f"scoping_red_victims: exp {exp_red_count}, got {pred_red_count}")

            results.append(
                {
                    "id": sample["id"],
                    "language": sample["language"],
                    "category": sample["category"],
                    "text": sample["text"],
                    "notes": sample.get("notes", ""),
                    "used_fallback": ext.used_fallback,
                    "confidence": report.confidence,
                    "exp_count": exp["victim_count"],
                    "pred_count": report.victim_count,
                    "count_ok": report.victim_count == exp["victim_count"],
                    "exp_tags": exp_tags,
                    "pred_tags": pred_tags,
                    "tags_exact": pred_tags == exp_tags,
                    "exp_hazards": exp_hazards,
                    "pred_hazards": pred_hazards,
                    "hazards_exact": pred_hazards == exp_hazards,
                    "exp_flags": {f: exp[f"any_{f}"] for f in BOOL_FLAGS},
                    "pred_flags": pred_flags,
                    "exp_can_walk": exp["can_walk_all"],
                    "pred_can_walk": pred_can_walk,
                    "exp_red_count": exp_red_count,
                    "pred_red_count": pred_red_count,
                    "scoping_ok": scoping_ok,
                    "scoping_not_copied": scoping_not_copied,
                    "all_fields_ok": len(diffs) == 0,
                    "diffs": diffs,
                }
            )

    return {
        "results": results,
        "forbidden_hits": forbidden_hits,
        "non_fallback_ids": non_fallback_ids,
    }


def _compute_subset_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    count_ok = sum(1 for r in rows if r["count_ok"])
    tags_exact = sum(1 for r in rows if r["tags_exact"])
    haz_exact = sum(1 for r in rows if r["hazards_exact"])
    all_ok = sum(1 for r in rows if r["all_fields_ok"])

    tag_tp = tag_fp = tag_fn = 0
    haz_tp = haz_fp = haz_fn = 0
    for r in rows:
        tag_tp += len(r["exp_tags"] & r["pred_tags"])
        tag_fp += len(r["pred_tags"] - r["exp_tags"])
        tag_fn += len(r["exp_tags"] - r["pred_tags"])
        haz_tp += len(r["exp_hazards"] & r["pred_hazards"])
        haz_fp += len(r["pred_hazards"] - r["exp_hazards"])
        haz_fn += len(r["exp_hazards"] - r["pred_hazards"])

    tag_p, tag_r, tag_f1 = _prf(tag_tp, tag_fp, tag_fn)
    haz_p, haz_r, haz_f1 = _prf(haz_tp, haz_fp, haz_fn)

    flag_stats: dict[str, dict[str, int]] = {}
    for f in BOOL_FLAGS:
        exact = sum(1 for r in rows if r["pred_flags"][f] is r["exp_flags"][f])
        stated = [r for r in rows if r["exp_flags"][f] is not None]
        stated_ok = sum(1 for r in stated if r["pred_flags"][f] is r["exp_flags"][f])
        fp_true = sum(
            1 for r in rows if r["exp_flags"][f] in (False, None) and r["pred_flags"][f] is True
        )
        fn_true = sum(
            1 for r in rows if r["exp_flags"][f] is True and r["pred_flags"][f] is not True
        )
        flag_stats[f] = {
            "exact": exact,
            "total": n,
            "stated_ok": stated_ok,
            "stated_total": len(stated),
            "fp_true": fp_true,
            "fn_true": fn_true,
        }

    cw_exact = sum(1 for r in rows if r["pred_can_walk"] is r["exp_can_walk"])
    cw_stated = [r for r in rows if r["exp_can_walk"] is not None]
    cw_stated_ok = sum(1 for r in cw_stated if r["pred_can_walk"] is r["exp_can_walk"])

    scoping_rows = [r for r in rows if r["exp_red_count"] is not None]
    scoping_ok = sum(1 for r in scoping_rows if r["scoping_ok"])
    scoping_nc_rows = [r for r in scoping_rows if r["scoping_not_copied"] is not None]
    scoping_nc_ok = sum(1 for r in scoping_nc_rows if r["scoping_not_copied"])

    return {
        "n": n,
        "all_ok": all_ok,
        "count_ok": count_ok,
        "tags_exact": tags_exact,
        "tag_tp": tag_tp,
        "tag_fp": tag_fp,
        "tag_fn": tag_fn,
        "tag_p": tag_p,
        "tag_r": tag_r,
        "tag_f1": tag_f1,
        "haz_exact": haz_exact,
        "haz_tp": haz_tp,
        "haz_fp": haz_fp,
        "haz_fn": haz_fn,
        "haz_p": haz_p,
        "haz_r": haz_r,
        "haz_f1": haz_f1,
        "flag_stats": flag_stats,
        "cw_exact": cw_exact,
        "cw_stated_ok": cw_stated_ok,
        "cw_stated_total": len(cw_stated),
        "scoping_ok": scoping_ok,
        "scoping_total": len(scoping_rows),
        "scoping_nc_ok": scoping_nc_ok,
        "scoping_nc_total": len(scoping_nc_rows),
    }


def _compute_label_stats(
    rows: list[dict[str, Any]],
    labels: tuple[str, ...],
    exp_key: str,
    pred_key: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for label in labels:
        tp = sum(1 for r in rows if label in r[exp_key] and label in r[pred_key])
        fp = sum(1 for r in rows if label not in r[exp_key] and label in r[pred_key])
        fn = sum(1 for r in rows if label in r[exp_key] and label not in r[pred_key])
        p, rec, f1 = _prf(tp, fp, fn)
        out.append(
            {
                "label": label,
                "support": tp + fn,
                "pred_count": tp + fp,
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "p": p,
                "r": rec,
                "f1": f1,
            }
        )
    return out


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def build_report(
    dataset: dict[str, Any],
    eval_data: dict[str, Any],
    pii_warnings: list[dict[str, str]],
) -> str:
    rows: list[dict[str, Any]] = eval_data["results"]
    forbidden_hits = eval_data["forbidden_hits"]
    non_fallback_ids = eval_data["non_fallback_ids"]

    overall = _compute_subset_metrics(rows)
    lang_counts = Counter(r["language"] for r in rows)
    categories = sorted({r["category"] for r in rows})
    by_lang = {lang: _compute_subset_metrics([r for r in rows if r["language"] == lang]) for lang in LANGUAGES}
    by_cat = {cat: _compute_subset_metrics([r for r in rows if r["category"] == cat]) for cat in categories}

    tag_label_stats = _compute_label_stats(rows, SUPPORTED_INJURY_TAGS, "exp_tags", "pred_tags")
    haz_label_stats = _compute_label_stats(rows, SUPPORTED_HAZARDS, "exp_hazards", "pred_hazards")

    failures = [r for r in rows if not r["all_fields_ok"]]
    pattern_counts: Counter[str] = Counter()
    for r in failures:
        for d in r["diffs"]:
            head = d.split(":")[0].split(" (")[0]
            pattern_counts[head] += 1

    # Compute macro F1 across labels with support > 0 or pred > 0
    tag_active = [s["f1"] for s in tag_label_stats if (s["support"] + s["pred_count"]) > 0]
    haz_active = [s["f1"] for s in haz_label_stats if (s["support"] + s["pred_count"]) > 0]
    tag_macro_f1 = sum(tag_active) / len(tag_active) if tag_active else 0.0
    haz_macro_f1 = sum(haz_active) / len(haz_active) if haz_active else 0.0

    lines: list[str] = [
        "# T21 Intake Evaluation Report (Hinglish / Hindi / English)",
        "",
        "## 1. Executive Summary & Methodology",
        "",
        f"- **Dataset:** `sim/intake_eval_dataset.json` — **{overall['n']} synthetic zero-PII road-crash reports** "
        f"({lang_counts['hinglish']} Hinglish, {lang_counts['hindi']} Hindi Devanagari, {lang_counts['english']} English) across {len(categories)} edge-case categories.",
        "- **Parser evaluated:** `backend.app.ai.intake.extract_intake_from_text` (unmodified, measured honestly as-is).",
        "- **Mode:** **100% deterministic fallback mode** (`model=\"\"`, temporary cleared `GEMINI_*` env vars, `_BlockedGeminiClient` sentinel). "
        f"Fallback used: **{overall['n'] - len(non_fallback_ids)}/{overall['n']}** samples.",
        "- **Live Gemini comparison:** **Skipped** intentionally to avoid reading/touching `.env`, exposing API keys, or hitting external rate limits.",
        f"- **Forbidden-key safety check** (`priority`, `provisional`, `unstable`, `medical_advice`, `first_aid`, `hospital_id`, `ambulance_id`, `diagnosis`, `advice`, `triage`, `hospital`, `recommendation`): **{len(forbidden_hits)} violations**.",
        f"- **Zero-PII audit check** (10-digit phones, 12-digit/grouped Aadhaar, emails, Aadhaar keyword, vehicle plates): **{len(pii_warnings)} warnings**.",
        f"- **Strict all-fields exact match:** **{_pct(overall['all_ok'], overall['n'])}** ({len(failures)} failing sample(s) listed in full in Section 6).",
        "- **Headline takeaway:** Fallback handles standard counts, Devanagari digits, basic hazards, and single-victim scoping (`count=1`) well, while exhibiting clear structural gaps on **negation** (no negation guard), **`glass_debris`** (missing keyword rule), **`airway_compromised` / `uncontrolled_bleeding`** (never extracted from text), **ambiguous / vehicle-noun false positives** (`vehicle_collision`), **revised counts without adjacent nouns**, and **multi-victim (>1) red-flag scoping** (single `V1` observation).",
        "",
        "## 2. Overall Per-Field Metrics",
        "",
        "| Field / Metric | Exact Match (all 120) | Stated-Only Accuracy | Precision | Recall | F1 (Micro / Macro) | Notes |",
        "|---|---:|---:|---:|---:|---:|---|",
        f"| `victim_count` | {_pct(overall['count_ok'], overall['n'])} | — | — | — | — | Exact integer match |",
        f"| `injury_tags` (multi-label) | {_pct(overall['tags_exact'], overall['n'])} | — | {100*overall['tag_p']:.1f}% | {100*overall['tag_r']:.1f}% | {100*overall['tag_f1']:.1f}% / {100*tag_macro_f1:.1f}% | TP={overall['tag_tp']}, FP={overall['tag_fp']}, FN={overall['tag_fn']} |",
        f"| `hazards` (multi-label) | {_pct(overall['haz_exact'], overall['n'])} | — | {100*overall['haz_p']:.1f}% | {100*overall['haz_r']:.1f}% | {100*overall['haz_f1']:.1f}% / {100*haz_macro_f1:.1f}% | TP={overall['haz_tp']}, FP={overall['haz_fp']}, FN={overall['haz_fn']} |",
    ]
    for f in BOOL_FLAGS:
        fs = overall["flag_stats"][f]
        lines.append(
            f"| `any_{f}` | {_pct(fs['exact'], fs['total'])} | {_pct(fs['stated_ok'], fs['stated_total'])} "
            f"| — | — | — | FP_true={fs['fp_true']}, FN_true={fs['fn_true']} |"
        )
    lines.extend(
        [
            f"| `can_walk_all` | {_pct(overall['cw_exact'], overall['n'])} | {_pct(overall['cw_stated_ok'], overall['cw_stated_total'])} | — | — | — | `null` kept unknown unless stated |",
            f"| `single_victim_scoping` (`count_red_flag_victims`) | — | {_pct(overall['scoping_ok'], overall['scoping_total'])} | — | — | — | Not copied to all victims: {_pct(overall['scoping_nc_ok'], overall['scoping_nc_total'])} |",
            f"| **All fields exact match** | **{_pct(overall['all_ok'], overall['n'])}** | — | — | — | — | {len(failures)} sample(s) with ≥1 diff |",
            "",
            "> **Note:** In `any_*` rows, `FP_true` counts samples where the text said `false` (negated) or `null` (unknown) yet the parser emitted `true`; `FN_true` counts samples where the text stated `true` yet the parser emitted `false`/`null`.",
            "",
            "## 3. Per-Language Breakdown",
            "",
            "| Language | Samples | All-Fields Exact | `victim_count` | `injury_tags` Exact / F1 | `hazards` Exact / F1 | `unresponsive` Exact | `abnormal_breathing` Exact | `heavy_bleeding` Exact | `can_walk_all` Exact | Scoping Exact |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for lang in LANGUAGES:
        m = by_lang[lang]
        lines.append(
            f"| `{lang}` | {m['n']} | {_pct(m['all_ok'], m['n'])} | {_pct(m['count_ok'], m['n'])} "
            f"| {_pct(m['tags_exact'], m['n'])} / {100*m['tag_f1']:.1f}% "
            f"| {_pct(m['haz_exact'], m['n'])} / {100*m['haz_f1']:.1f}% "
            f"| {_pct(m['flag_stats']['unresponsive']['exact'], m['n'])} "
            f"| {_pct(m['flag_stats']['abnormal_breathing']['exact'], m['n'])} "
            f"| {_pct(m['flag_stats']['heavy_bleeding']['exact'], m['n'])} "
            f"| {_pct(m['cw_exact'], m['n'])} "
            f"| {_pct(m['scoping_ok'], m['scoping_total'])} |"
        )

    lines.extend(
        [
            "",
            "## 4. Per-Category Breakdown",
            "",
            "| Category | n | All-Fields Exact | `victim_count` | `injury_tags` Exact / F1 | `hazards` Exact / F1 | Scoping Exact |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for cat in categories:
        m = by_cat[cat]
        tag_f1_s = _pct_float(m["tag_f1"], m["tag_tp"] + m["tag_fp"] + m["tag_fn"])
        haz_f1_s = _pct_float(m["haz_f1"], m["haz_tp"] + m["haz_fp"] + m["haz_fn"])
        lines.append(
            f"| `{cat}` | {m['n']} | {_pct(m['all_ok'], m['n'])} | {_pct(m['count_ok'], m['n'])} "
            f"| {_pct(m['tags_exact'], m['n'])} / {tag_f1_s} "
            f"| {_pct(m['haz_exact'], m['n'])} / {haz_f1_s} "
            f"| {_pct(m['scoping_ok'], m['scoping_total'])} |"
        )

    lines.extend(
        [
            "",
            "## 5. Per-Label Precision / Recall / F1",
            "",
            "### 5.1 Injury Tags (`SUPPORTED_INJURY_TAGS`)",
            "",
            "| Tag | Support | Predicted | TP | FP | FN | Precision | Recall | F1 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for s in tag_label_stats:
        lines.append(
            f"| `{s['label']}` | {s['support']} | {s['pred_count']} | {s['tp']} | {s['fp']} | {s['fn']} "
            f"| {_pct_float(s['p'], s['pred_count'])} | {_pct_float(s['r'], s['support'])} | {_pct_float(s['f1'], s['support'] + s['pred_count'])} |"
        )

    lines.extend(
        [
            "",
            "### 5.2 Hazards (`SUPPORTED_HAZARDS`)",
            "",
            "| Hazard | Support | Predicted | TP | FP | FN | Precision | Recall | F1 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for s in haz_label_stats:
        lines.append(
            f"| `{s['label']}` | {s['support']} | {s['pred_count']} | {s['tp']} | {s['fp']} | {s['fn']} "
            f"| {_pct_float(s['p'], s['pred_count'])} | {_pct_float(s['r'], s['support'])} | {_pct_float(s['f1'], s['support'] + s['pred_count'])} |"
        )

    lines.extend(
        [
            "",
            "## 6. Explicit Failure List (Zero Hidden Failures)",
            "",
            f"Total failing samples: **{len(failures)} / {overall['n']}**.",
            "",
            "Failure frequency by field:",
        ]
    )
    for field_name, cnt in pattern_counts.most_common():
        lines.append(f"- `{field_name}`: {cnt} sample(s)")

    lines.extend(
        [
            "",
            "| ID | Lang | Category | Input Text | Expected vs Predicted Diff |",
            "|---|---|---|---|---|",
        ]
    )
    for r in failures:
        diff_str = "; ".join(r["diffs"])
        lines.append(
            f"| `{r['id']}` | `{r['language']}` | `{r['category']}` | {_md_escape(r['text'])} | {_md_escape(diff_str)} |"
        )

    if forbidden_hits:
        lines.extend(["", "## Forbidden-Key Violations", ""])
        for h in forbidden_hits:
            lines.append(f"- `{h['sample_id']}`: {h['hits']}")

    if pii_warnings:
        lines.extend(["", "## Zero-PII Audit Warnings", ""])
        for w in pii_warnings:
            lines.append(f"- `{w['sample_id']}` ({w['field']} / {w['rule']}): `{w['match']}`")

    # Gather live numbers for recommendations cleanly from actual run
    glass_row = next(s for s in haz_label_stats if s["label"] == "glass_debris")
    vcol_row = next(s for s in haz_label_stats if s["label"] == "vehicle_collision")
    airway_fn = overall["flag_stats"]["airway_compromised"]["fn_true"]
    unctrl_fn = overall["flag_stats"]["uncontrolled_bleeding"]["fn_true"]
    neg_fail = by_cat["negation"]["n"] - by_cat["negation"]["all_ok"]
    neg_n = by_cat["negation"]["n"]
    conflict_fail = by_cat["counts_conflict"]["n"] - by_cat["counts_conflict"]["all_ok"]
    conflict_n = by_cat["counts_conflict"]["n"]
    ambig_fail = by_cat["ambiguous"]["n"] - by_cat["ambiguous"]["all_ok"]
    ambig_n = by_cat["ambiguous"]["n"]
    scoping_fail = overall["scoping_total"] - overall["scoping_ok"]

    lines.extend(
        [
            "",
            "## 7. Prioritized Recommendations for Attishay (`T08` / `T21` Follow-Up)",
            "",
            f"1. **[P0 — Safety] Add clause-local negation guards for injuries, hazards, and vitals** "
            f"(`negation` failed **{neg_fail}/{neg_n}** samples): "
            "Substring matching treats `\"aag nahi lagi\"`, `\"no fire\"`, `\"आग नहीं है\"`, `\"behosh nahi hai\"`, "
            "`\"not unconscious\"`, `\"petrol leak nahi hua\"`, `\"fracture nahi\"`, and `\"koi fasa nahi hai\"` as positive matches. "
            "Before asserting a tag/hazard/boolean, check a narrow negation window (`nahi`, `nahin`, `na `, `no `, `not `, `nobody`, `नहीं`) in the same clause; only flip booleans to `False` when explicitly negated.",
            f"2. **[P0 — Critical instability flags] Extract `airway_compromised` and `uncontrolled_bleeding` in fallback** "
            f"(currently **0% recall**: `airway_compromised` FN={airway_fn}, `uncontrolled_bleeding` FN={unctrl_fn}): "
            "Right now `build_button_fallback_report` leaves both fields `None` unless passed via quick buttons. Add conservative keyword rules for "
            "`\"airway\"`/`\"choking\"`/`\"saans ki nali band\"`/`\"सांस की नली बंद\"` and `\"uncontrolled\"`/`\"won't stop\"`/`\"will not stop\"`/`\"khoon ruk nahi raha\"`/`\"खून रुक नहीं रहा\"` (so Hard Rule 5 triggers even when Gemini is down).",
            f"3. **[P1 — Precision] Tighten `vehicle_collision` trigger rules** "
            f"(`vehicle_collision` FP={vcol_row['fp']}, TP={vcol_row['tp']}, Precision={_pct_float(vcol_row['p'], vcol_row['pred_count'])}): "
            "Bare vehicle nouns (`car`, `bus`, `truck`, `bike`, `auto`, `tempo`, and Devanagari equivalents) unconditionally emit `vehicle_collision`, causing false positives on single-vehicle rollovers, skids, parked trucks, and fuel leaks. Require an impact/crash verb (`takkar`, `crash`, `collision`, `accident`, `hit`, `टक्कर`, `टकरा`, `दुर्घटना`) unless no other hazard explains the vehicle mention.",
            f"4. **[P1 — Missing supported hazard] Add keyword rules for `glass_debris`** "
            f"(currently TP={glass_row['tp']}, FN={glass_row['fn']}, Recall={_pct_float(glass_row['r'], glass_row['support'])}): "
            "`glass_debris` is in `SUPPORTED_HAZARDS` but absent from `_HAZARD_KEYWORD_RULES`. Add `glass`, `windshield`, `shattered`, `kaanch`, `sheesha`, `कांच`, `काँच`, `शीशा`.",
            f"5. **[P1 — Counting & conflicts] Support revised counts without adjacent nouns & new count nouns** "
            f"(`counts_conflict` failed **{conflict_fail}/{conflict_n}** samples; `victim_count` exact **{_pct(overall['count_ok'], overall['n'])}**): "
            "`_COUNT_CONTEXT_RE` missed revised counts without an adjacent noun (`HL-015`, `HI-015`, `EN-015`: `\"pehle 4 bataya ab 6 lag rahe\"`, `\"पहले ४ ... अब १०\"`, `\"first said 4 ... now 6\"`) and "
            "`\"Two riders\"` (`EN-007`) because `riders` is absent from `_COUNT_NOUN_PATTERN`. Note that `\"5 ya 6 log\"` / `\"5 or 6 people\"` / `\"५ या ६ लोग\"` passed only because the second (larger) number sat next to the noun; reversing order (`\"6 ya 5 log\"`) would underestimate. Extend range separators to `(?:\\-|ya|or|या)` and add `riders` to `_COUNT_NOUN_PATTERN`.",
            f"6. **[P1 — Substring & word-boundary false positives / misses] Fix real keyword-rule bugs surfaced in Section 6**: "
            "**(a) `head_injury` FP:** `\"sir\"`/`\"सिर\"` matches `\"sirf\"`/`\"सिर्फ\"` (`HL-034`, `HL-037`, `HI-034`), `\"सर\"` matches `\"सर्कल\"` (`HI-035`), and `\"head\"` matches `\"head-on\"` (`EN-009`) — use word/token boundaries! "
            "**(b) `trapped` FP/FN:** `\"phase\"` matches Delhi location names like `\"Okhla Phase 2\"` (`HL-036`, `EN-036`), while Hinglish `\"fase\"` is missing (`HL-004`). "
            "**(c) `limb_fracture` FP:** `\"toot\"`/`\"टूटा\"` fires on broken glass `\"toota kaanch\"`/`\"टूटा काँच\"` (`HL-022`, `HI-003`). "
            "**(d) Missing variants:** oblique `\"माथे\"` (`HI-024`), `\"haanf\"` and `\"struggling to breathe\"` (`HL-026`, `EN-026`), and `\"not bleeding\"` for `heavy_bleeding=False` (`EN-031`). "
            "**(e) Ambiguous falls:** `\"gir gaya\"`/`\"गिर गया\"` forces `can_walk=False` even when mobility is unknown (`HL-039`, `HI-039`; `ambiguous` failed "
            f"**{ambig_fail}/{ambig_n}**).",
            f"7. **[P2 — Multi-victim scoping] Support explicit per-victim counts (`\"do behosh\"`, `\"two unconscious\"`, `\"दो बेहोश\"`)** "
            f"(`single_victim_scoping` failed **{scoping_fail}/{overall['scoping_total']}** samples): "
            "Fallback currently emits exactly one `VictimObservation` (`V1`), which safely prevents copying red flags to *all* victims (Rule checked: "
            f"{_pct(overall['scoping_nc_ok'], overall['scoping_nc_total'])}), but collapses `\"two unconscious\"` into 1 observation. Create `k` anonymous observations (`V1..Vk`) when a small number word precedes a red-flag phrase.",
            "8. **[P2 — Live Gemini benchmark] Run a gated `<=10`-sample live Gemini comparison separately** "
            "in a controlled environment with a configured `GEMINI_API_KEY` + `GEMINI_MODEL` to compare Gemini vs deterministic fallback on the hardest `negation`, `counts_conflict`, `single_victim_scoping`, and `ambiguous` slices from `sim/intake_eval_dataset.json`, without committing secrets.",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    samples = _validate_dataset_schema(dataset)
    pii_warnings = _scan_dataset_pii(samples)
    eval_data = evaluate_samples(samples)
    report_md = build_report(dataset, eval_data, pii_warnings)
    REPORT_PATH.write_text(report_md, encoding="utf-8")

    rows = eval_data["results"]
    overall = _compute_subset_metrics(rows)
    lang_counts = Counter(r["language"] for r in rows)

    print(f"T21 intake eval complete: {overall['n']} samples "
          f"(hinglish={lang_counts['hinglish']}, hindi={lang_counts['hindi']}, english={lang_counts['english']})")
    print(f"Fallback mode: {overall['n'] - len(eval_data['non_fallback_ids'])}/{overall['n']} "
          f"| Forbidden keys: {len(eval_data['forbidden_hits'])} | PII warnings: {len(pii_warnings)}")
    print(f"All-fields exact: {_pct(overall['all_ok'], overall['n'])} "
          f"| victim_count exact: {_pct(overall['count_ok'], overall['n'])}")
    print(f"injury_tags: exact={_pct(overall['tags_exact'], overall['n'])}, "
          f"P={100*overall['tag_p']:.1f}%, R={100*overall['tag_r']:.1f}%, F1={100*overall['tag_f1']:.1f}%")
    print(f"hazards:     exact={_pct(overall['haz_exact'], overall['n'])}, "
          f"P={100*overall['haz_p']:.1f}%, R={100*overall['haz_r']:.1f}%, F1={100*overall['haz_f1']:.1f}%")
    for f in BOOL_FLAGS:
        fs = overall["flag_stats"][f]
        print(f"any_{f}: exact={_pct(fs['exact'], fs['total'])}, "
              f"stated={_pct(fs['stated_ok'], fs['stated_total'])}, "
              f"FP_true={fs['fp_true']}, FN_true={fs['fn_true']}")
    print(f"can_walk_all: exact={_pct(overall['cw_exact'], overall['n'])}, "
          f"stated={_pct(overall['cw_stated_ok'], overall['cw_stated_total'])}")
    print(f"single_victim_scoping: exact={_pct(overall['scoping_ok'], overall['scoping_total'])}, "
          f"not_copied_to_all={_pct(overall['scoping_nc_ok'], overall['scoping_nc_total'])}")
    print(f"Report written to: {REPORT_PATH.relative_to(REPO_ROOT)}")

    if eval_data["forbidden_hits"] or pii_warnings or eval_data["non_fallback_ids"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
