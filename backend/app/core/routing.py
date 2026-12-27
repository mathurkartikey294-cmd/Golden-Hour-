"""Distance and ETA routing helpers with a swappable provider interface.

Owner: Kartikey
- T04 (this module): Pure stdlib haversine distance, ETA estimation with
  optional road-jam overrides, and the ``RoutingProvider`` seam.
- T16 (this module): ``OsrmRouter`` conforming to ``RoutingProvider`` (HTTP
  lookup with thread-safe LRU+TTL cache, timeout/offline/malformed fallback to
  ``HaversineRouter`` setting ``RouteEstimate.used_fallback=True``, and
  identical road-jam override semantics), wired into ``build_router`` when
  ``config.provider == "osrm"``.

Defaults match ``backend/app/core/state.py`` (``EARTH_RADIUS_KM = 6371.0``,
``DEFAULT_AVG_SPEED_KMH = 30.0``, ``DEFAULT_MIN_ETA_MIN = 1.0``, rounded to
2 decimal places) so the optimizer and state layer can swap in without
changing baseline ETA behaviour.

Environment variables read by ``RoutingConfig.from_env()``:
- ``ROUTING_PROVIDER`` (default ``"haversine"``; ``"osrm"`` uses ``OsrmRouter``)
- ``OSRM_BASE_URL`` (default ``"http://localhost:5000"``)
- ``OSRM_TIMEOUT_SEC`` (optional, default ``2.0``)
- ``OSRM_CACHE_TTL_SEC`` (optional, default ``300.0``)
- ``ROUTING_AVG_SPEED_KMH`` (fallback ``AVG_SPEED_KMH``, default ``30.0``)
- ``ROUTING_MIN_ETA_MIN`` (optional, default ``1.0``)
"""

from __future__ import annotations

import http.client
import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol, runtime_checkable
from urllib.parse import urlsplit

EARTH_RADIUS_KM: Final[float] = 6371.0
DEFAULT_AVG_SPEED_KMH: Final[float] = 30.0
DEFAULT_MIN_ETA_MIN: Final[float] = 1.0
DEFAULT_PROVIDER: Final[str] = "haversine"
DEFAULT_OSRM_BASE_URL: Final[str] = "http://localhost:5000"
DEFAULT_OSRM_TIMEOUT_SEC: Final[float] = 2.0
DEFAULT_OSRM_CACHE_TTL_SEC: Final[float] = 300.0
DEFAULT_OSRM_CACHE_MAX_ENTRIES: Final[int] = 512
_OSRM_CACHE_COORD_DECIMALS: Final[int] = 5

JamOverrideKey = str | tuple[str, str]
JamOverrideMap = Mapping[JamOverrideKey, float]
OsrmFetcher = Callable[[str, float], bytes | str | Mapping[str, Any]]

__all__ = [
    "DEFAULT_AVG_SPEED_KMH",
    "DEFAULT_MIN_ETA_MIN",
    "DEFAULT_OSRM_BASE_URL",
    "DEFAULT_OSRM_CACHE_MAX_ENTRIES",
    "DEFAULT_OSRM_CACHE_TTL_SEC",
    "DEFAULT_OSRM_TIMEOUT_SEC",
    "DEFAULT_PROVIDER",
    "EARTH_RADIUS_KM",
    "HaversineRouter",
    "JamOverrideKey",
    "JamOverrideMap",
    "OsrmRouter",
    "RouteEstimate",
    "RoutingConfig",
    "RoutingProvider",
    "build_router",
    "estimate_eta_min",
    "haversine_km",
    "haversine_minutes",
]


def _validate_finite_number(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite real number, got {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return numeric


def _validate_coord(lat: float, lng: float, label: str = "") -> tuple[float, float]:
    prefix = f"{label} " if label else ""
    lat_f = _validate_finite_number(lat, f"{prefix}lat")
    lng_f = _validate_finite_number(lng, f"{prefix}lng")
    if not (-90.0 <= lat_f <= 90.0):
        raise ValueError(f"{prefix}lat must be within [-90, 90], got {lat_f}")
    if not (-180.0 <= lng_f <= 180.0):
        raise ValueError(f"{prefix}lng must be within [-180, 180], got {lng_f}")
    return lat_f, lng_f


def _validate_speed_and_floor(avg_speed_kmh: float, min_eta_min: float) -> tuple[float, float]:
    speed = _validate_finite_number(avg_speed_kmh, "avg_speed_kmh")
    if speed <= 0.0:
        raise ValueError(f"avg_speed_kmh must be > 0, got {speed}")
    floor_min = _validate_finite_number(min_eta_min, "min_eta_min")
    if floor_min < 0.0:
        raise ValueError(f"min_eta_min must be >= 0, got {floor_min}")
    return speed, floor_min


def _validate_osrm_base_url(base_url: str) -> str:
    if not isinstance(base_url, str):
        raise ValueError(f"osrm base_url must be a string, got {base_url!r}")
    cleaned = base_url.strip().rstrip("/")
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"osrm base_url must be a non-empty http(s) URL, got {base_url!r}")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"osrm base_url must use http:// or https:// with a host, got {base_url!r}")
    # Accessing parsed.port validates numeric/in-range port syntax cleanly.
    _ = parsed.port
    if parsed.query or parsed.fragment or "?" in cleaned or "#" in cleaned:
        raise ValueError(f"osrm base_url must not include query or fragment, got {base_url!r}")
    return cleaned


def _validate_timeout_sec(timeout_sec: float) -> float:
    timeout = _validate_finite_number(timeout_sec, "timeout_sec")
    if timeout <= 0.0:
        raise ValueError(f"timeout_sec must be > 0, got {timeout}")
    return timeout


def _validate_cache_ttl_sec(cache_ttl_sec: float) -> float:
    ttl = _validate_finite_number(cache_ttl_sec, "cache_ttl_sec")
    if ttl < 0.0:
        raise ValueError(f"cache_ttl_sec must be >= 0, got {ttl}")
    return ttl


def _validate_cache_max_entries(cache_max_entries: int) -> int:
    if isinstance(cache_max_entries, bool) or not isinstance(cache_max_entries, int):
        raise ValueError(
            f"cache_max_entries must be a non-negative integer, got {cache_max_entries!r}"
        )
    if cache_max_entries < 0:
        raise ValueError(f"cache_max_entries must be >= 0, got {cache_max_entries}")
    return cache_max_entries


def _validate_jam_override_map(
    overrides: JamOverrideMap | None,
) -> dict[JamOverrideKey, float]:
    if overrides is None:
        return {}
    validated: dict[JamOverrideKey, float] = {}
    for key, raw_extra in overrides.items():
        if isinstance(key, str):
            pass
        elif (
            isinstance(key, tuple)
            and len(key) == 2
            and isinstance(key[0], str)
            and isinstance(key[1], str)
        ):
            pass
        else:
            raise ValueError(
                f"road_jam_extra_min key must be str or tuple[str, str], got {key!r}"
            )
        extra = _validate_finite_number(raw_extra, f"road_jam_extra_min[{key!r}]")
        if extra < 0.0:
            raise ValueError(
                f"road_jam_extra_min[{key!r}] must be >= 0, got {extra}"
            )
        validated[key] = extra
    return validated


def _lookup_jam_extra_min(
    overrides: Mapping[JamOverrideKey, float],
    *,
    origin_id: str | None = None,
    dest_id: str | None = None,
    route_key: str | None = None,
) -> float | None:
    """Look up a single jam override with strict precedence (no double-counting).

    Precedence order (first match wins):
    1. ``(origin_id, dest_id)`` tuple when both IDs are provided.
    2. ``route_key`` string (e.g. ``"SIM-A01->INC-1"`` or ``"INC-1:SIM-H01"``).
    3. ``dest_id`` string (e.g. jammed hospital approach).
    4. ``origin_id`` string (e.g. jammed incident or depot exit).
    """
    if not overrides:
        return None
    if origin_id is not None and dest_id is not None:
        pair_key = (origin_id, dest_id)
        if pair_key in overrides:
            return overrides[pair_key]
    if route_key is not None and route_key in overrides:
        return overrides[route_key]
    if dest_id is not None and dest_id in overrides:
        return overrides[dest_id]
    if origin_id is not None and origin_id in overrides:
        return overrides[origin_id]
    return None


def _resolve_jam_extra(
    default_jams: Mapping[JamOverrideKey, float],
    per_call_overrides: JamOverrideMap | None,
    *,
    origin_id: str | None,
    dest_id: str | None,
    route_key: str | None,
) -> float:
    """Resolve effective jam delay with per-call overrides taking priority over defaults."""
    validated_call = _validate_jam_override_map(per_call_overrides)
    # Per-call overrides take priority over router defaults so a call can
    # explicitly replace even a more-specific default (e.g. setting 0.0).
    call_hit = _lookup_jam_extra_min(
        validated_call,
        origin_id=origin_id,
        dest_id=dest_id,
        route_key=route_key,
    )
    if call_hit is not None:
        return call_hit
    default_hit = _lookup_jam_extra_min(
        default_jams,
        origin_id=origin_id,
        dest_id=dest_id,
        route_key=route_key,
    )
    return 0.0 if default_hit is None else default_hit


def _build_single_jam_override(
    extra_min: float,
    *,
    origin_id: str | None,
    dest_id: str | None,
    route_key: str | None,
) -> JamOverrideMap | None:
    """Pin an already-resolved jam extra at highest matching key precedence for fallback."""
    if origin_id is not None and dest_id is not None:
        return {(origin_id, dest_id): extra_min}
    if route_key is not None:
        return {route_key: extra_min}
    if dest_id is not None:
        return {dest_id: extra_min}
    if origin_id is not None:
        return {origin_id: extra_min}
    return None


def _default_osrm_fetch(url: str, timeout_sec: float) -> bytes:
    """Perform an HTTP GET against OSRM using stdlib urllib."""
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout_sec) as response:
        status = getattr(response, "status", None)
        if status is not None and status >= 400:
            raise urllib.error.HTTPError(
                url,
                status,
                f"OSRM returned HTTP {status}",
                getattr(response, "headers", None),
                None,
            )
        return response.read()


def _parse_osrm_response(payload: bytes | str | Mapping[str, Any]) -> tuple[float, float]:
    """Parse an OSRM route JSON response into raw ``(distance_km, duration_min)``."""
    if isinstance(payload, (bytes, bytearray)):
        data = json.loads(payload.decode("utf-8"))
    elif isinstance(payload, str):
        data = json.loads(payload)
    elif isinstance(payload, Mapping):
        data = payload
    else:
        raise TypeError(f"Unsupported OSRM response type: {type(payload).__name__}")

    if not isinstance(data, Mapping):
        raise ValueError("OSRM response JSON must be an object")
    if data.get("code") != "Ok":
        raise ValueError(f"OSRM returned non-Ok code: {data.get('code')!r}")

    routes = data.get("routes")
    if not isinstance(routes, (list, tuple)) or not routes:
        raise ValueError("OSRM response contained no routes")

    first = routes[0]
    if not isinstance(first, Mapping):
        raise ValueError("OSRM routes[0] must be an object")

    distance_m = _validate_finite_number(first["distance"], "OSRM routes[0].distance")
    duration_s = _validate_finite_number(first["duration"], "OSRM routes[0].duration")
    if distance_m < 0.0:
        raise ValueError(f"OSRM routes[0].distance must be >= 0, got {distance_m}")
    if duration_s < 0.0:
        raise ValueError(f"OSRM routes[0].duration must be >= 0, got {duration_s}")

    return distance_m / 1000.0, duration_s / 60.0


def _parse_env_float(env: Mapping[str, str], names: tuple[str, ...], default: float) -> float:
    for name in names:
        raw = env.get(name)
        if raw is None or not raw.strip():
            continue
        try:
            value = float(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid float for env var {name}: {raw!r}") from exc
        if not math.isfinite(value):
            raise ValueError(f"Env var {name} must be finite, got {raw!r}")
        return value
    return default


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Return great-circle distance in kilometres between two WGS-84 points."""
    lat1_f, lng1_f = _validate_coord(lat1, lng1, "origin")
    lat2_f, lng2_f = _validate_coord(lat2, lng2, "destination")
    if lat1_f == lat2_f and lng1_f == lng2_f:
        return 0.0

    phi1 = math.radians(lat1_f)
    phi2 = math.radians(lat2_f)
    dphi = math.radians(lat2_f - lat1_f)
    dlambda = math.radians(lng2_f - lng1_f)

    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    clamped_root = min(1.0, math.sqrt(min(1.0, max(0.0, a))))
    return 2.0 * EARTH_RADIUS_KM * math.asin(clamped_root)


def estimate_eta_min(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
    *,
    avg_speed_kmh: float = DEFAULT_AVG_SPEED_KMH,
    min_eta_min: float = DEFAULT_MIN_ETA_MIN,
    road_jam_extra_min: JamOverrideMap | None = None,
    route_key: str | None = None,
    origin_id: str | None = None,
    dest_id: str | None = None,
) -> float:
    """Estimate travel time in minutes from haversine distance plus optional jam delay.

    The base drive time is ``max(min_eta_min, (distance_km / avg_speed_kmh) * 60)``.
    If ``road_jam_extra_min`` matches the route, a single extra delay is added
    with precedence ``(origin_id, dest_id)`` -> ``route_key`` -> ``dest_id`` ->
    ``origin_id`` (no double-counting), and the total is rounded to 2 decimals.
    """
    speed, floor_min = _validate_speed_and_floor(avg_speed_kmh, min_eta_min)
    validated_jams = _validate_jam_override_map(road_jam_extra_min)
    distance_km = haversine_km(lat1, lng1, lat2, lng2)
    base_eta_min = max(floor_min, (distance_km / speed) * 60.0)
    extra_min = _lookup_jam_extra_min(
        validated_jams,
        origin_id=origin_id,
        dest_id=dest_id,
        route_key=route_key,
    )
    return round(base_eta_min + (0.0 if extra_min is None else extra_min), 2)


def haversine_minutes(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
    *,
    avg_speed_kmh: float = DEFAULT_AVG_SPEED_KMH,
    min_eta_min: float = DEFAULT_MIN_ETA_MIN,
) -> float:
    """Drop-in replacement for ``state._haversine_minutes``."""
    return estimate_eta_min(
        lat1,
        lng1,
        lat2,
        lng2,
        avg_speed_kmh=avg_speed_kmh,
        min_eta_min=min_eta_min,
    )


@dataclass(frozen=True)
class RoutingConfig:
    """Environment-driven routing settings (stdlib only, no network side effects)."""

    provider: str = DEFAULT_PROVIDER
    osrm_base_url: str = DEFAULT_OSRM_BASE_URL
    avg_speed_kmh: float = DEFAULT_AVG_SPEED_KMH
    min_eta_min: float = DEFAULT_MIN_ETA_MIN
    osrm_timeout_sec: float = DEFAULT_OSRM_TIMEOUT_SEC
    osrm_cache_ttl_sec: float = DEFAULT_OSRM_CACHE_TTL_SEC

    def __post_init__(self) -> None:
        speed, floor_min = _validate_speed_and_floor(self.avg_speed_kmh, self.min_eta_min)
        timeout_sec = _validate_timeout_sec(self.osrm_timeout_sec)
        cache_ttl_sec = _validate_cache_ttl_sec(self.osrm_cache_ttl_sec)
        normalized_provider = self.provider.strip().lower()
        normalized_url = (
            _validate_osrm_base_url(self.osrm_base_url)
            if normalized_provider == "osrm"
            else self.osrm_base_url.strip()
        )
        object.__setattr__(self, "provider", normalized_provider)
        object.__setattr__(self, "osrm_base_url", normalized_url)
        object.__setattr__(self, "avg_speed_kmh", speed)
        object.__setattr__(self, "min_eta_min", floor_min)
        object.__setattr__(self, "osrm_timeout_sec", timeout_sec)
        object.__setattr__(self, "osrm_cache_ttl_sec", cache_ttl_sec)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> RoutingConfig:
        """Build routing configuration from environment variables (or a mapping)."""
        source = os.environ if env is None else env
        raw_provider = source.get("ROUTING_PROVIDER")
        provider = raw_provider.strip().lower() if raw_provider and raw_provider.strip() else DEFAULT_PROVIDER
        raw_url = source.get("OSRM_BASE_URL")
        osrm_base_url = raw_url.strip() if raw_url and raw_url.strip() else DEFAULT_OSRM_BASE_URL
        avg_speed_kmh = _parse_env_float(
            source,
            ("ROUTING_AVG_SPEED_KMH", "AVG_SPEED_KMH"),
            DEFAULT_AVG_SPEED_KMH,
        )
        min_eta_min = _parse_env_float(
            source,
            ("ROUTING_MIN_ETA_MIN",),
            DEFAULT_MIN_ETA_MIN,
        )
        osrm_timeout_sec = _parse_env_float(
            source,
            ("OSRM_TIMEOUT_SEC",),
            DEFAULT_OSRM_TIMEOUT_SEC,
        )
        osrm_cache_ttl_sec = _parse_env_float(
            source,
            ("OSRM_CACHE_TTL_SEC",),
            DEFAULT_OSRM_CACHE_TTL_SEC,
        )
        return cls(
            provider=provider,
            osrm_base_url=osrm_base_url,
            avg_speed_kmh=avg_speed_kmh,
            min_eta_min=min_eta_min,
            osrm_timeout_sec=osrm_timeout_sec,
            osrm_cache_ttl_sec=osrm_cache_ttl_sec,
        )


@dataclass(frozen=True)
class RouteEstimate:
    """Structured travel estimate returned by any ``RoutingProvider``."""

    distance_km: float
    duration_min: float
    jam_extra_min: float
    provider: str
    used_fallback: bool = False


@runtime_checkable
class RoutingProvider(Protocol):
    """Contract implemented by ``HaversineRouter`` (T04) and ``OsrmRouter`` (T16)."""

    def estimate(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: JamOverrideMap | None = None,
    ) -> RouteEstimate:
        """Return distance, total ETA, applied jam extra, provider name, and fallback flag."""
        ...

    def travel_time_min(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: JamOverrideMap | None = None,
    ) -> float:
        """Return total ETA in minutes."""
        ...


class HaversineRouter:
    """Pure-stdlib great-circle router with optional road-jam overrides."""

    def __init__(
        self,
        *,
        avg_speed_kmh: float = DEFAULT_AVG_SPEED_KMH,
        min_eta_min: float = DEFAULT_MIN_ETA_MIN,
        road_jam_extra_min: JamOverrideMap | None = None,
    ) -> None:
        speed, floor_min = _validate_speed_and_floor(avg_speed_kmh, min_eta_min)
        self.avg_speed_kmh = speed
        self.min_eta_min = floor_min
        self._default_jams = _validate_jam_override_map(road_jam_extra_min)

    def _resolve_jam_extra(
        self,
        per_call_overrides: JamOverrideMap | None,
        *,
        origin_id: str | None,
        dest_id: str | None,
        route_key: str | None,
    ) -> float:
        return _resolve_jam_extra(
            self._default_jams,
            per_call_overrides,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
        )

    def estimate(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: JamOverrideMap | None = None,
    ) -> RouteEstimate:
        lat1, lng1 = origin
        lat2, lng2 = destination
        distance_km = haversine_km(lat1, lng1, lat2, lng2)
        extra_min = self._resolve_jam_extra(
            road_jam_extra_min,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
        )
        base_eta_min = max(self.min_eta_min, (distance_km / self.avg_speed_kmh) * 60.0)
        duration_min = round(base_eta_min + extra_min, 2)
        return RouteEstimate(
            distance_km=distance_km,
            duration_min=duration_min,
            jam_extra_min=extra_min,
            provider="haversine",
            used_fallback=False,
        )

    def travel_time_min(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: JamOverrideMap | None = None,
    ) -> float:
        return self.estimate(
            origin,
            destination,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
            road_jam_extra_min=road_jam_extra_min,
        ).duration_min


class OsrmRouter:
    """HTTP OSRM driving router with thread-safe LRU+TTL cache and haversine fallback.

    - Queries ``{base_url}/route/v1/driving/{lng1},{lat1};{lng2},{lat2}?overview=false``
      (OSRM uses ``lng,lat`` coordinate order).
    - Caches raw OSRM ``(distance_km, base_duration_min)`` keyed by coordinates
      rounded to 5 decimal places (~1.1 m). Jam overrides are NOT baked into cache
      entries, so changing ``road_jam_extra_min`` reuses cached base routes cleanly.
    - Same-origin/destination requests return ``0.0 km`` and
      ``round(max(min_eta_min, 0.0) + jam_extra_min, 2)`` immediately without
      issuing an HTTP request or consuming a cache slot.
    - Network timeouts, HTTP errors, malformed JSON, non-``Ok`` codes, or invalid
      distance/duration values fall back cleanly to ``self.fallback`` with
      ``provider="haversine"`` and ``used_fallback=True``. Failures are never cached.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_OSRM_BASE_URL,
        fallback: HaversineRouter | None = None,
        avg_speed_kmh: float = DEFAULT_AVG_SPEED_KMH,
        min_eta_min: float = DEFAULT_MIN_ETA_MIN,
        road_jam_extra_min: JamOverrideMap | None = None,
        timeout_sec: float = DEFAULT_OSRM_TIMEOUT_SEC,
        cache_ttl_sec: float = DEFAULT_OSRM_CACHE_TTL_SEC,
        cache_max_entries: int = DEFAULT_OSRM_CACHE_MAX_ENTRIES,
        fetcher: OsrmFetcher | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = _validate_osrm_base_url(base_url)
        speed, floor_min = _validate_speed_and_floor(avg_speed_kmh, min_eta_min)
        self.avg_speed_kmh = speed
        self.min_eta_min = floor_min
        self._default_jams = _validate_jam_override_map(road_jam_extra_min)
        self.timeout_sec = _validate_timeout_sec(timeout_sec)
        self.cache_ttl_sec = _validate_cache_ttl_sec(cache_ttl_sec)
        self.cache_max_entries = _validate_cache_max_entries(cache_max_entries)
        self.fallback = (
            HaversineRouter(
                avg_speed_kmh=speed,
                min_eta_min=floor_min,
                road_jam_extra_min=self._default_jams,
            )
            if fallback is None
            else fallback
        )
        self._fetcher: OsrmFetcher = _default_osrm_fetch if fetcher is None else fetcher
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple[float, float, float, float], tuple[float, float, float]] = (
            OrderedDict()
        )
        self._cache_hits = 0
        self._cache_misses = 0

    @property
    def cache_size(self) -> int:
        """Current number of cached OSRM base routes."""
        with self._lock:
            return len(self._cache)

    @property
    def cache_hits(self) -> int:
        """Cumulative count of unexpired cache hits."""
        with self._lock:
            return self._cache_hits

    @property
    def cache_misses(self) -> int:
        """Cumulative count of cache misses (including expired entries)."""
        with self._lock:
            return self._cache_misses

    def clear_cache(self) -> None:
        """Remove all cached route entries while preserving cumulative hit/miss stats."""
        with self._lock:
            self._cache.clear()

    @staticmethod
    def _cache_key(
        lat1: float, lng1: float, lat2: float, lng2: float
    ) -> tuple[float, float, float, float]:
        def _round_coord(val: float) -> float:
            rounded = round(val, _OSRM_CACHE_COORD_DECIMALS)
            return 0.0 if rounded == 0.0 else rounded

        return (
            _round_coord(lat1),
            _round_coord(lng1),
            _round_coord(lat2),
            _round_coord(lng2),
        )

    def _cache_get(self, key: tuple[float, float, float, float]) -> tuple[float, float] | None:
        if self.cache_max_entries == 0 or self.cache_ttl_sec == 0.0:
            with self._lock:
                self._cache_misses += 1
            return None
        with self._lock:
            entry = self._cache.get(key)
            if entry is not None:
                distance_km, base_duration_min, cached_at = entry
                age = self._clock() - cached_at
                if 0.0 <= age < self.cache_ttl_sec:
                    self._cache.move_to_end(key)
                    self._cache_hits += 1
                    return distance_km, base_duration_min
                del self._cache[key]
            self._cache_misses += 1
            return None

    def _cache_put(
        self,
        key: tuple[float, float, float, float],
        distance_km: float,
        base_duration_min: float,
    ) -> None:
        if self.cache_max_entries == 0 or self.cache_ttl_sec == 0.0:
            return
        with self._lock:
            self._cache[key] = (distance_km, base_duration_min, self._clock())
            self._cache.move_to_end(key)
            while len(self._cache) > self.cache_max_entries:
                self._cache.popitem(last=False)

    def _build_url(self, lat1: float, lng1: float, lat2: float, lng2: float) -> str:
        # OSRM expects longitude,latitude order (NOT lat,lng).
        return (
            f"{self.base_url}/route/v1/driving/"
            f"{lng1},{lat1};{lng2},{lat2}?overview=false"
        )

    def _fallback_estimate(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None,
        dest_id: str | None,
        route_key: str | None,
        extra_min: float,
    ) -> RouteEstimate:
        fallback_override = _build_single_jam_override(
            extra_min,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
        )
        fb_est = self.fallback.estimate(
            origin,
            destination,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
            road_jam_extra_min=fallback_override,
        )
        return RouteEstimate(
            distance_km=fb_est.distance_km,
            duration_min=fb_est.duration_min,
            jam_extra_min=fb_est.jam_extra_min,
            provider="haversine",
            used_fallback=True,
        )

    def estimate(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: JamOverrideMap | None = None,
    ) -> RouteEstimate:
        # Validate caller inputs before entering the OSRM fallback try-block so
        # bad coordinates or invalid jam maps fail fast instead of falling back.
        lat1, lng1 = _validate_coord(origin[0], origin[1], "origin")
        lat2, lng2 = _validate_coord(destination[0], destination[1], "destination")
        extra_min = _resolve_jam_extra(
            self._default_jams,
            road_jam_extra_min,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
        )

        # Degenerate zero-distance self-route: skip HTTP call and cache slot.
        if lat1 == lat2 and lng1 == lng2:
            base_eta_min = max(self.min_eta_min, 0.0)
            return RouteEstimate(
                distance_km=0.0,
                duration_min=round(base_eta_min + extra_min, 2),
                jam_extra_min=extra_min,
                provider="osrm",
                used_fallback=False,
            )

        key = self._cache_key(lat1, lng1, lat2, lng2)
        cached = self._cache_get(key)
        if cached is not None:
            distance_km, base_duration_min = cached
        else:
            url = self._build_url(lat1, lng1, lat2, lng2)
            try:
                payload = self._fetcher(url, self.timeout_sec)
                distance_km, base_duration_min = _parse_osrm_response(payload)
            except (
                TimeoutError,
                http.client.HTTPException,
                urllib.error.HTTPError,
                urllib.error.URLError,
                OSError,
                json.JSONDecodeError,
                ValueError,
                KeyError,
                TypeError,
                IndexError,
            ):
                return self._fallback_estimate(
                    (lat1, lng1),
                    (lat2, lng2),
                    origin_id=origin_id,
                    dest_id=dest_id,
                    route_key=route_key,
                    extra_min=extra_min,
                )
            self._cache_put(key, distance_km, base_duration_min)

        base_eta_min = max(self.min_eta_min, base_duration_min)
        duration_min = round(base_eta_min + extra_min, 2)
        return RouteEstimate(
            distance_km=distance_km,
            duration_min=duration_min,
            jam_extra_min=extra_min,
            provider="osrm",
            used_fallback=False,
        )

    def travel_time_min(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        origin_id: str | None = None,
        dest_id: str | None = None,
        route_key: str | None = None,
        road_jam_extra_min: JamOverrideMap | None = None,
    ) -> float:
        return self.estimate(
            origin,
            destination,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
            road_jam_extra_min=road_jam_extra_min,
        ).duration_min


def build_router(
    config: RoutingConfig | None = None,
    *,
    road_jam_extra_min: JamOverrideMap | None = None,
) -> RoutingProvider:
    """Instantiate a ``RoutingProvider`` from ``config`` (or environment defaults)."""
    resolved = RoutingConfig.from_env() if config is None else config
    if resolved.provider == "haversine":
        return HaversineRouter(
            avg_speed_kmh=resolved.avg_speed_kmh,
            min_eta_min=resolved.min_eta_min,
            road_jam_extra_min=road_jam_extra_min,
        )
    if resolved.provider == "osrm":
        return OsrmRouter(
            base_url=resolved.osrm_base_url,
            avg_speed_kmh=resolved.avg_speed_kmh,
            min_eta_min=resolved.min_eta_min,
            road_jam_extra_min=road_jam_extra_min,
            timeout_sec=resolved.osrm_timeout_sec,
            cache_ttl_sec=resolved.osrm_cache_ttl_sec,
        )
    raise ValueError(
        f"Unknown routing provider {resolved.provider!r}; expected 'haversine' or 'osrm'"
    )
