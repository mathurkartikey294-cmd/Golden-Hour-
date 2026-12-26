"""Distance and ETA routing helpers with a swappable provider interface.

Owner: Kartikey
- T04 (this module): Pure stdlib haversine distance, ETA estimation with
  optional road-jam overrides, and the ``RoutingProvider`` seam.
- T16 (planned): Implement ``OsrmRouter`` conforming to ``RoutingProvider``
  (with HTTP caching, timeout/fallback to ``HaversineRouter`` setting
  ``RouteEstimate.used_fallback=True``, and road-jam injection), then wire it
  into ``build_router`` when ``config.provider == "osrm"``.

Defaults match ``backend/app/core/state.py`` (``EARTH_RADIUS_KM = 6371.0``,
``DEFAULT_AVG_SPEED_KMH = 30.0``, ``DEFAULT_MIN_ETA_MIN = 1.0``, rounded to
2 decimal places) so the optimizer and state layer can swap in without
changing baseline ETA behaviour.

Environment variables read by ``RoutingConfig.from_env()``:
- ``ROUTING_PROVIDER`` (default ``"haversine"``; ``"osrm"`` reserved for T16)
- ``OSRM_BASE_URL`` (default ``"http://localhost:5000"``)
- ``ROUTING_AVG_SPEED_KMH`` (fallback ``AVG_SPEED_KMH``, default ``30.0``)
- ``ROUTING_MIN_ETA_MIN`` (optional, default ``1.0``)
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Protocol, runtime_checkable

EARTH_RADIUS_KM: Final[float] = 6371.0
DEFAULT_AVG_SPEED_KMH: Final[float] = 30.0
DEFAULT_MIN_ETA_MIN: Final[float] = 1.0
DEFAULT_PROVIDER: Final[str] = "haversine"
DEFAULT_OSRM_BASE_URL: Final[str] = "http://localhost:5000"

JamOverrideKey = str | tuple[str, str]
JamOverrideMap = Mapping[JamOverrideKey, float]

__all__ = [
    "DEFAULT_AVG_SPEED_KMH",
    "DEFAULT_MIN_ETA_MIN",
    "DEFAULT_OSRM_BASE_URL",
    "DEFAULT_PROVIDER",
    "EARTH_RADIUS_KM",
    "HaversineRouter",
    "JamOverrideKey",
    "JamOverrideMap",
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

    def __post_init__(self) -> None:
        speed, floor_min = _validate_speed_and_floor(self.avg_speed_kmh, self.min_eta_min)
        normalized_provider = self.provider.strip().lower()
        normalized_url = self.osrm_base_url.strip()
        object.__setattr__(self, "provider", normalized_provider)
        object.__setattr__(self, "osrm_base_url", normalized_url)
        object.__setattr__(self, "avg_speed_kmh", speed)
        object.__setattr__(self, "min_eta_min", floor_min)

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
        return cls(
            provider=provider,
            osrm_base_url=osrm_base_url,
            avg_speed_kmh=avg_speed_kmh,
            min_eta_min=min_eta_min,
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
            self._default_jams,
            origin_id=origin_id,
            dest_id=dest_id,
            route_key=route_key,
        )
        return 0.0 if default_hit is None else default_hit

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


def build_router(
    config: RoutingConfig | None = None,
    *,
    road_jam_extra_min: JamOverrideMap | None = None,
) -> RoutingProvider:
    """Instantiate a ``RoutingProvider`` from ``config`` (or environment defaults).

    T16 extension point: replace the ``"osrm"`` branch below with an
    ``OsrmRouter(base_url=config.osrm_base_url, fallback=HaversineRouter(...))``
    instance that caches road lookups and falls back to haversine when OSRM is
    offline or times out.
    """
    resolved = RoutingConfig.from_env() if config is None else config
    if resolved.provider == "haversine":
        return HaversineRouter(
            avg_speed_kmh=resolved.avg_speed_kmh,
            min_eta_min=resolved.min_eta_min,
            road_jam_extra_min=road_jam_extra_min,
        )
    if resolved.provider == "osrm":
        raise NotImplementedError(
            "OSRM routing is scheduled for T16; set ROUTING_PROVIDER=haversine"
        )
    raise ValueError(
        f"Unknown routing provider {resolved.provider!r}; expected 'haversine' or 'osrm'"
    )
