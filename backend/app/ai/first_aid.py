"""Verified first-aid JSON protocol router (T10).

Owner: Pushpit.
Hard rules:
- Return ONLY entries loaded from `data/first_aid.json`.
- Never generate, paraphrase, or hardcode medical advice.
- Unknown or missing tags return the safe `fallback` entry from JSON.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict

PLACEHOLDER_TEXT = "TODO_VERIFIED_TEXT"
DEFAULT_FIRST_AID_PATH = Path(__file__).resolve().parents[3] / "data" / "first_aid.json"

_NORMALIZE_RE = re.compile(r"[^a-z0-9]+")
_CATALOG_CACHE: dict[tuple[Path, int], dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()


class FirstAidCard(BaseModel):
    """Schema-validated protocol record returned verbatim from `data/first_aid.json`."""

    model_config = ConfigDict(extra="forbid")

    tag: str
    requested_tag: str | None = None
    matched: bool
    is_placeholder: bool
    title: str
    steps: list[str]
    do_not: list[str]
    source_name: str | None = None
    source_url: str | None = None


def normalize_tag(injury_tag: str | None) -> str:
    """Normalize an injury tag into snake_case lookup form."""
    if not injury_tag:
        return ""
    cleaned = _NORMALIZE_RE.sub("_", injury_tag.strip().lower()).strip("_")
    return cleaned


def _validate_entry(name: str, entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise ValueError(f"First-aid entry '{name}' must be a JSON object.")

    for required_key in ("title", "steps", "do_not"):
        if required_key not in entry:
            raise ValueError(f"First-aid entry '{name}' missing required key '{required_key}'.")

    title = entry["title"]
    steps = entry["steps"]
    do_not = entry["do_not"]

    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"First-aid entry '{name}' field 'title' must be a non-empty string.")
    if not isinstance(steps, list) or not all(isinstance(s, str) and s.strip() for s in steps):
        raise ValueError(f"First-aid entry '{name}' field 'steps' must be a list of strings.")
    if not isinstance(do_not, list) or not all(isinstance(s, str) and s.strip() for s in do_not):
        raise ValueError(f"First-aid entry '{name}' field 'do_not' must be a list of strings.")

    source_name = entry.get("source_name")
    source_url = entry.get("source_url")
    if source_name is not None and not isinstance(source_name, str):
        raise ValueError(f"First-aid entry '{name}' field 'source_name' must be string or null.")
    if source_url is not None and not isinstance(source_url, str):
        raise ValueError(f"First-aid entry '{name}' field 'source_url' must be string or null.")

    return {
        "title": title,
        "steps": list(steps),
        "do_not": list(do_not),
        "source_name": source_name,
        "source_url": source_url,
    }


def _validate_catalog(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("First-aid catalog root must be a JSON object.")
    if "fallback" not in raw:
        raise ValueError("First-aid catalog must define a 'fallback' entry.")
    if "protocols" not in raw or not isinstance(raw["protocols"], dict):
        raise ValueError("First-aid catalog must define a 'protocols' object.")

    fallback = _validate_entry("fallback", raw["fallback"])
    protocols: dict[str, dict[str, Any]] = {}
    for raw_key, raw_entry in raw["protocols"].items():
        key = normalize_tag(str(raw_key))
        if not key:
            raise ValueError(f"Invalid protocol tag key: {raw_key!r}")
        protocols[key] = _validate_entry(key, raw_entry)

    return {"fallback": fallback, "protocols": protocols}


def load_first_aid_catalog(path: Path | str | None = None) -> dict[str, Any]:
    """Load and validate the first-aid JSON catalog (cached by path + mtime_ns)."""
    target = Path(path) if path is not None else DEFAULT_FIRST_AID_PATH
    resolved = target.resolve()
    mtime_ns = resolved.stat().st_mtime_ns
    cache_key = (resolved, mtime_ns)

    with _CACHE_LOCK:
        cached = _CATALOG_CACHE.get(cache_key)
        if cached is not None:
            return cached

    raw = json.loads(resolved.read_text(encoding="utf-8"))
    validated = _validate_catalog(raw)
    with _CACHE_LOCK:
        stale_keys = [k for k in _CATALOG_CACHE if k[0] == resolved]
        for k in stale_keys:
            _CATALOG_CACHE.pop(k, None)
        _CATALOG_CACHE[cache_key] = validated
    return validated


def _is_valid_http_url(url: str | None) -> bool:
    if not url or not url.strip():
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _is_placeholder_entry(entry: dict[str, Any]) -> bool:
    texts = [entry["title"], *entry["steps"], *entry["do_not"]]
    has_placeholder = any(PLACEHOLDER_TEXT in t for t in texts)
    missing_source = not _is_valid_http_url(entry.get("source_url"))
    empty_guidance = not entry["steps"]
    return has_placeholder or missing_source or empty_guidance


def _build_card(
    *,
    tag: str,
    requested_tag: str | None,
    matched: bool,
    entry: dict[str, Any],
) -> FirstAidCard:
    return FirstAidCard(
        tag=tag,
        requested_tag=requested_tag,
        matched=matched,
        is_placeholder=_is_placeholder_entry(entry),
        title=entry["title"],
        steps=list(entry["steps"]),
        do_not=list(entry["do_not"]),
        source_name=entry.get("source_name"),
        source_url=entry.get("source_url"),
    )


def get_first_aid_card(
    injury_tag: str | None,
    *,
    path: Path | str | None = None,
    catalog: dict[str, Any] | None = None,
) -> FirstAidCard:
    """Return a single verified protocol card or the safe fallback card."""
    loaded = _validate_catalog(catalog) if catalog is not None else load_first_aid_catalog(path)
    normalized = normalize_tag(injury_tag)

    if normalized and normalized in loaded["protocols"]:
        return _build_card(
            tag=normalized,
            requested_tag=injury_tag,
            matched=True,
            entry=loaded["protocols"][normalized],
        )

    return _build_card(
        tag="fallback",
        requested_tag=injury_tag,
        matched=False,
        entry=loaded["fallback"],
    )


def get_first_aid_cards(
    injury_tags: Sequence[str],
    *,
    path: Path | str | None = None,
    catalog: dict[str, Any] | None = None,
) -> list[FirstAidCard]:
    """Return deduplicated cards preserving input order; falls back safely when empty/unknown."""
    loaded = _validate_catalog(catalog) if catalog is not None else load_first_aid_catalog(path)
    if not injury_tags:
        return [get_first_aid_card(None, catalog=loaded)]

    cards: list[FirstAidCard] = []
    seen_tags: set[str] = set()
    for raw_tag in injury_tags:
        card = get_first_aid_card(raw_tag, catalog=loaded)
        if card.tag in seen_tags:
            continue
        seen_tags.add(card.tag)
        cards.append(card)
    return cards


def list_supported_tags(
    *,
    path: Path | str | None = None,
    catalog: dict[str, Any] | None = None,
) -> list[str]:
    """Return sorted list of protocol keys present in `data/first_aid.json`."""
    loaded = _validate_catalog(catalog) if catalog is not None else load_first_aid_catalog(path)
    return sorted(loaded["protocols"].keys())
