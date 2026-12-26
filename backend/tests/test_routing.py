"""Unit tests for pure-stdlib haversine routing and provider seam (T04)."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest

from backend.app.core.routing import (
    DEFAULT_AVG_SPEED_KMH,
    DEFAULT_MIN_ETA_MIN,
    DEFAULT_OSRM_BASE_URL,
    EARTH_RADIUS_KM,
    HaversineRouter,
    RouteEstimate,
    RoutingConfig,
    RoutingProvider,
    build_router,
    estimate_eta_min,
    haversine_km,
    haversine_minutes,
)

ROOT = Path(__file__).resolve().parents[2]
STATE_PY = ROOT / "backend" / "app" / "core" / "state.py"
HOSPITALS_JSON = ROOT / "data" / "hospitals.json"
MCI_104_JSON = ROOT / "data" / "scenarios" / "mci_104.json"

MCI_104 = (28.7495, 77.1525)
SIM_H01 = (28.7362, 77.1294)
SIM_H05 = (28.6814, 77.2226)


def _state_py_haversine_minutes(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Exact formula copied from backend/app/core/state.py (avoids importing FastAPI)."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    distance_km = 2.0 * 6371.0 * math.asin(min(1.0, math.sqrt(a)))
    return round(max(1.0, (distance_km / 30.0) * 60.0), 2)


# --- haversine_km ---


def test_haversine_known_delhi_distance_mci_104_to_sim_h01() -> None:
    dist_km = haversine_km(*MCI_104, *SIM_H01)
    # Analytical check (~2.69 km): dlat ~ 1.48 km, dlng ~ 2.25 km at 28.74 deg N.
    assert dist_km == pytest.approx(2.6939, abs=0.01)


def test_haversine_identical_points_is_zero() -> None:
    assert haversine_km(*MCI_104, *MCI_104) == 0.0
    assert haversine_km(0.0, 0.0, 0.0, 0.0) == 0.0


def test_haversine_symmetry_and_triangle_inequality() -> None:
    d_ab = haversine_km(*MCI_104, *SIM_H01)
    d_ba = haversine_km(*SIM_H01, *MCI_104)
    d_bc = haversine_km(*SIM_H01, *SIM_H05)
    d_ac = haversine_km(*MCI_104, *SIM_H05)

    assert d_ab == pytest.approx(d_ba, abs=1e-12)
    assert d_ac <= d_ab + d_bc + 1e-12
    assert d_ab <= d_ac + d_bc + 1e-12
    assert d_bc <= d_ab + d_ac + 1e-12


def test_haversine_antipodal_and_poles_numerically_safe() -> None:
    assert haversine_km(90.0, 0.0, -90.0, 0.0) == pytest.approx(math.pi * EARTH_RADIUS_KM, rel=1e-12)
    assert haversine_km(0.0, 0.0, 0.0, 180.0) == pytest.approx(math.pi * EARTH_RADIUS_KM, rel=1e-12)
    assert haversine_km(0.0, -180.0, 0.0, 180.0) == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize(
    "coords",
    [
        (-90.1, 77.0, 28.0, 77.0),
        (90.1, 77.0, 28.0, 77.0),
        (28.0, -180.1, 28.0, 77.0),
        (28.0, 180.1, 28.0, 77.0),
        (28.0, 77.0, 91.0, 77.0),
        (28.0, 77.0, 28.0, 181.0),
        (float("nan"), 77.0, 28.0, 77.0),
        (28.0, float("inf"), 28.0, 77.0),
        (28.0, 77.0, float("-inf"), 77.0),
        (True, 77.0, 28.0, 77.0),
    ],
)
def test_haversine_rejects_invalid_coordinates(coords: tuple[float, float, float, float]) -> None:
    with pytest.raises(ValueError):
        haversine_km(*coords)


# --- estimate_eta_min & speed/floor ---


def test_estimate_eta_floor_and_rounding() -> None:
    assert estimate_eta_min(*MCI_104, *MCI_104) == DEFAULT_MIN_ETA_MIN
    assert estimate_eta_min(*MCI_104, *MCI_104, min_eta_min=0.0) == 0.0

    eta_30 = estimate_eta_min(*MCI_104, *SIM_H01, avg_speed_kmh=30.0)
    eta_60 = estimate_eta_min(*MCI_104, *SIM_H01, avg_speed_kmh=60.0)
    raw_30 = (haversine_km(*MCI_104, *SIM_H01) / 30.0) * 60.0

    assert eta_30 == round(raw_30, 2)
    assert eta_60 == round(raw_30 / 2.0, 2)


def test_estimate_eta_speed_halves_raw_time_on_longer_route() -> None:
    eta_30 = estimate_eta_min(*MCI_104, *SIM_H05, avg_speed_kmh=30.0, min_eta_min=0.0)
    eta_60 = estimate_eta_min(*MCI_104, *SIM_H05, avg_speed_kmh=60.0, min_eta_min=0.0)
    assert eta_60 == pytest.approx(eta_30 / 2.0, abs=0.01)


@pytest.mark.parametrize("bad_speed", [0.0, -10.0, float("nan"), float("inf"), False])
def test_estimate_eta_rejects_invalid_speed(bad_speed: float) -> None:
    with pytest.raises(ValueError):
        estimate_eta_min(*MCI_104, *SIM_H01, avg_speed_kmh=bad_speed)


@pytest.mark.parametrize("bad_floor", [-0.1, float("nan"), float("inf"), True])
def test_estimate_eta_rejects_invalid_min_eta(bad_floor: float) -> None:
    with pytest.raises(ValueError):
        estimate_eta_min(*MCI_104, *SIM_H01, min_eta_min=bad_floor)


# --- road_jam_extra_min overrides ---


def test_jam_override_keys_and_precedence_no_double_counting() -> None:
    base = estimate_eta_min(*MCI_104, *SIM_H01)
    jams = {
        ("MCI-104", "SIM-H01"): 9.5,
        "MCI-104->SIM-H01": 7.0,
        "SIM-H01": 4.0,
        "MCI-104": 2.0,
    }

    # Exact (origin_id, dest_id) pair wins over route_key, dest_id, and origin_id.
    assert estimate_eta_min(
        *MCI_104,
        *SIM_H01,
        road_jam_extra_min=jams,
        route_key="MCI-104->SIM-H01",
        origin_id="MCI-104",
        dest_id="SIM-H01",
    ) == round(base + 9.5, 2)

    # route_key wins over dest_id and origin_id when tuple pair is absent.
    jams_no_pair = {k: v for k, v in jams.items() if not isinstance(k, tuple)}
    assert estimate_eta_min(
        *MCI_104,
        *SIM_H01,
        road_jam_extra_min=jams_no_pair,
        route_key="MCI-104->SIM-H01",
        origin_id="MCI-104",
        dest_id="SIM-H01",
    ) == round(base + 7.0, 2)

    # dest_id wins over origin_id when pair and route_key are absent.
    assert estimate_eta_min(
        *MCI_104,
        *SIM_H01,
        road_jam_extra_min=jams_no_pair,
        origin_id="MCI-104",
        dest_id="SIM-H01",
    ) == round(base + 4.0, 2)

    # origin_id fallback applies when no more-specific key matches.
    assert estimate_eta_min(
        *MCI_104,
        *SIM_H01,
        road_jam_extra_min={"MCI-104": 2.0},
        origin_id="MCI-104",
        dest_id="SIM-H01",
    ) == round(base + 2.0, 2)


def test_jam_override_zero_is_honored_and_overrides_router_default() -> None:
    router = HaversineRouter(
        road_jam_extra_min={
            ("MCI-104", "SIM-H01"): 10.0,
            "SIM-H01": 6.0,
        }
    )
    base = estimate_eta_min(*MCI_104, *SIM_H01)

    default_est = router.estimate(MCI_104, SIM_H01, origin_id="MCI-104", dest_id="SIM-H01")
    assert default_est.jam_extra_min == 10.0
    assert default_est.duration_min == round(base + 10.0, 2)

    # Per-call 0.0 override clears the router default without falling through.
    cleared_est = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 0.0},
    )
    assert cleared_est.jam_extra_min == 0.0
    assert cleared_est.duration_min == base

    # Unrelated per-call override keeps the router default for SIM-H01.
    untouched_est = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H05": 5.0},
    )
    assert untouched_est.jam_extra_min == 10.0
    assert untouched_est.duration_min == round(base + 10.0, 2)


@pytest.mark.parametrize(
    "bad_map",
    [
        {"SIM-H01": -1.0},
        {("MCI-104", "SIM-H01"): -0.01},
        {"SIM-H01": float("nan")},
        {"SIM-H01": float("inf")},
        {"SIM-H01": float("-inf")},
        {"SIM-H01": True},
        {123: 5.0},  # type: ignore[dict-item]
    ],
)
def test_jam_override_rejects_invalid_entries(bad_map: dict) -> None:
    with pytest.raises(ValueError):
        estimate_eta_min(*MCI_104, *SIM_H01, road_jam_extra_min=bad_map)
    with pytest.raises(ValueError):
        HaversineRouter(road_jam_extra_min=bad_map)


# --- Provider protocol, config, factory ---


def test_haversine_router_conforms_to_protocol_and_returns_route_estimate() -> None:
    import inspect

    router = HaversineRouter()
    assert isinstance(router, RoutingProvider)
    assert "route_key" in inspect.signature(RoutingProvider.estimate).parameters
    assert "route_key" in inspect.signature(RoutingProvider.travel_time_min).parameters

    est = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"MCI-104->SIM-H01": 3.5},
        route_key="MCI-104->SIM-H01",
    )
    assert isinstance(est, RouteEstimate)
    assert est.distance_km == pytest.approx(haversine_km(*MCI_104, *SIM_H01), abs=1e-12)
    assert est.jam_extra_min == 3.5
    assert est.provider == "haversine"
    assert est.used_fallback is False
    assert est.duration_min == router.travel_time_min(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"MCI-104->SIM-H01": 3.5},
        route_key="MCI-104->SIM-H01",
    )


def test_routing_config_from_env_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "ROUTING_PROVIDER",
        "OSRM_BASE_URL",
        "ROUTING_AVG_SPEED_KMH",
        "AVG_SPEED_KMH",
        "ROUTING_MIN_ETA_MIN",
    ):
        monkeypatch.delenv(var, raising=False)

    default_cfg = RoutingConfig.from_env()
    assert default_cfg.provider == "haversine"
    assert default_cfg.osrm_base_url == DEFAULT_OSRM_BASE_URL
    assert default_cfg.avg_speed_kmh == DEFAULT_AVG_SPEED_KMH
    assert default_cfg.min_eta_min == DEFAULT_MIN_ETA_MIN

    monkeypatch.setenv("AVG_SPEED_KMH", "40")
    assert RoutingConfig.from_env().avg_speed_kmh == 40.0

    monkeypatch.setenv("ROUTING_PROVIDER", " OSRM ")
    monkeypatch.setenv("OSRM_BASE_URL", "http://osrm.local:5000")
    monkeypatch.setenv("ROUTING_AVG_SPEED_KMH", "45.5")
    monkeypatch.setenv("ROUTING_MIN_ETA_MIN", "0.5")
    override_cfg = RoutingConfig.from_env()
    assert override_cfg.provider == "osrm"
    assert override_cfg.osrm_base_url == "http://osrm.local:5000"
    assert override_cfg.avg_speed_kmh == 45.5
    assert override_cfg.min_eta_min == 0.5


def test_routing_config_rejects_bad_env_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROUTING_AVG_SPEED_KMH", "not-a-number")
    with pytest.raises(ValueError):
        RoutingConfig.from_env()

    monkeypatch.setenv("ROUTING_AVG_SPEED_KMH", "0")
    with pytest.raises(ValueError):
        RoutingConfig.from_env()


def test_build_router_factory() -> None:
    haversine_router = build_router(RoutingConfig(provider="haversine", avg_speed_kmh=36.0))
    assert isinstance(haversine_router, HaversineRouter)
    assert isinstance(haversine_router, RoutingProvider)
    assert haversine_router.avg_speed_kmh == 36.0

    osrm_router = build_router(RoutingConfig(provider="osrm"))
    assert isinstance(osrm_router, RoutingProvider) and type(osrm_router).__name__ == "OsrmRouter"

    with pytest.raises(ValueError, match="unknown|Unknown"):
        build_router(RoutingConfig(provider="magic"))


# --- Compatibility sanity check with state.py (no FastAPI import) ---


def test_haversine_minutes_matches_state_py_constants_and_formula() -> None:
    state_src = STATE_PY.read_text(encoding="utf-8")
    speed_match = re.search(r"_AVG_CITY_SPEED_KMH\s*=\s*([0-9.]+)", state_src)
    radius_match = re.search(r"_EARTH_RADIUS_KM\s*=\s*([0-9.]+)", state_src)
    assert speed_match is not None and float(speed_match.group(1)) == DEFAULT_AVG_SPEED_KMH
    assert radius_match is not None and float(radius_match.group(1)) == EARTH_RADIUS_KM

    scenario = json.loads(MCI_104_JSON.read_text(encoding="utf-8"))
    hospitals = json.loads(HOSPITALS_JSON.read_text(encoding="utf-8"))
    origin = (scenario["lat"], scenario["lng"])

    assert haversine_minutes(*origin, *origin) == _state_py_haversine_minutes(*origin, *origin)
    for hospital in hospitals:
        dest = (hospital["lat"], hospital["lng"])
        assert haversine_minutes(*origin, *dest) == _state_py_haversine_minutes(*origin, *dest)
