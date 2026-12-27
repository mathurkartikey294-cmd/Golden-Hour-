"""Unit tests for pure-stdlib haversine routing and provider seam (T04)."""

from __future__ import annotations

import http.client
import json
import math
import re
import threading
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from backend.app.core.routing import (
    DEFAULT_AVG_SPEED_KMH,
    DEFAULT_MIN_ETA_MIN,
    DEFAULT_OSRM_BASE_URL,
    DEFAULT_OSRM_CACHE_TTL_SEC,
    DEFAULT_OSRM_TIMEOUT_SEC,
    EARTH_RADIUS_KM,
    HaversineRouter,
    OsrmRouter,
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


# --- T16 OSRM integration & edge-case hardening tests ---


def _osrm_ok_json(distance_m: float = 5236.5, duration_s: float = 512.4) -> dict[str, Any]:
    return {
        "code": "Ok",
        "routes": [
            {
                "distance": distance_m,
                "duration": duration_s,
                "legs": [],
                "weight_name": "routability",
                "weight": duration_s,
            }
        ],
        "waypoints": [],
    }


def test_haversine_mode_from_env_makes_zero_http_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_urlopen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("HTTP must not be called when ROUTING_PROVIDER=haversine")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    monkeypatch.setenv("ROUTING_PROVIDER", "haversine")
    monkeypatch.setenv("OSRM_BASE_URL", "http://127.0.0.1:5000")

    router = build_router(RoutingConfig.from_env())
    assert isinstance(router, HaversineRouter)
    est = router.estimate(MCI_104, SIM_H01)
    assert est.provider == "haversine"
    assert est.used_fallback is False
    assert est.distance_km == pytest.approx(haversine_km(*MCI_104, *SIM_H01), abs=1e-12)


def test_osrm_unreachable_closed_local_port_falls_back_cleanly() -> None:
    router = build_router(
        RoutingConfig(
            provider="osrm",
            osrm_base_url="http://127.0.0.1:1",
            osrm_timeout_sec=0.3,
        )
    )
    assert isinstance(router, OsrmRouter)
    expected = HaversineRouter().estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 3.0},
    )
    est = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 3.0},
    )
    assert est.provider == "haversine"
    assert est.used_fallback is True
    assert est.distance_km == pytest.approx(expected.distance_km, abs=1e-12)
    assert est.duration_min == expected.duration_min
    assert est.jam_extra_min == 3.0
    assert router.cache_size == 0


def test_osrm_mocked_response_converts_units_and_uses_lng_lat_order() -> None:
    seen_urls: list[str] = []

    def fake_fetch(url: str, timeout: float) -> str:
        seen_urls.append(url)
        return json.dumps(_osrm_ok_json(5236.5, 512.4))

    router = OsrmRouter(base_url="http://osrm.local:5000/", fetcher=fake_fetch)
    est = router.estimate(MCI_104, SIM_H01)

    assert seen_urls == [
        "http://osrm.local:5000/route/v1/driving/77.1525,28.7495;77.1294,28.7362?overview=false"
    ]
    assert est.distance_km == pytest.approx(5.2365, abs=1e-12)
    assert est.duration_min == round(512.4 / 60.0, 2)
    assert est.jam_extra_min == 0.0
    assert est.provider == "osrm"
    assert est.used_fallback is False


def test_osrm_cache_hit_reuses_single_fetch_across_jam_override_changes() -> None:
    calls = 0

    def fake_fetch(url: str, timeout: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _osrm_ok_json(4200.0, 600.0)  # 4.2 km, 10.0 min

    router = OsrmRouter(
        fetcher=fake_fetch,
        road_jam_extra_min={"SIM-H01": 5.0},
    )
    e_default = router.estimate(MCI_104, SIM_H01, origin_id="MCI-104", dest_id="SIM-H01")
    e_override = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 2.5},
    )
    e_cleared = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 0.0},
    )

    assert calls == 1
    assert router.cache_size == 1
    assert router.cache_hits == 2
    assert router.cache_misses == 1
    assert (e_default.duration_min, e_default.jam_extra_min) == (15.0, 5.0)
    assert (e_override.duration_min, e_override.jam_extra_min) == (12.5, 2.5)
    assert (e_cleared.duration_min, e_cleared.jam_extra_min) == (10.0, 0.0)


def test_jam_precedence_and_validation_match_between_haversine_and_osrm() -> None:
    should_fail = False

    def fake_fetch(url: str, timeout: float) -> dict[str, Any]:
        if should_fail:
            raise TimeoutError("down")
        return _osrm_ok_json(3000.0, 360.0)  # 6.0 min

    haversine = HaversineRouter()
    osrm = OsrmRouter(fetcher=fake_fetch)

    layers = [
        (
            {
                ("MCI-104", "SIM-H01"): 9.0,
                "MCI-104->SIM-H01": 7.0,
                "SIM-H01": 4.0,
                "MCI-104": 2.0,
            },
            9.0,
        ),
        (
            {"MCI-104->SIM-H01": 7.0, "SIM-H01": 4.0, "MCI-104": 2.0},
            7.0,
        ),
        (
            {"SIM-H01": 4.0, "MCI-104": 2.0},
            4.0,
        ),
        (
            {"MCI-104": 2.0},
            2.0,
        ),
    ]

    for jams, expected_extra in layers:
        h_est = haversine.estimate(
            MCI_104,
            SIM_H01,
            origin_id="MCI-104",
            dest_id="SIM-H01",
            route_key="MCI-104->SIM-H01",
            road_jam_extra_min=jams,
        )
        should_fail = False
        osrm.clear_cache()
        o_hit = osrm.estimate(
            MCI_104,
            SIM_H01,
            origin_id="MCI-104",
            dest_id="SIM-H01",
            route_key="MCI-104->SIM-H01",
            road_jam_extra_min=jams,
        )
        should_fail = True
        osrm.clear_cache()
        o_fb = osrm.estimate(
            MCI_104,
            SIM_H01,
            origin_id="MCI-104",
            dest_id="SIM-H01",
            route_key="MCI-104->SIM-H01",
            road_jam_extra_min=jams,
        )
        assert h_est.jam_extra_min == expected_extra
        assert o_hit.jam_extra_min == expected_extra and o_hit.used_fallback is False
        assert o_fb.jam_extra_min == expected_extra and o_fb.used_fallback is True
        assert o_fb.duration_min == h_est.duration_min

    for bad_jams in ({"SIM-H01": -0.5}, {"SIM-H01": float("nan")}):
        with pytest.raises(ValueError):
            haversine.estimate(MCI_104, SIM_H01, dest_id="SIM-H01", road_jam_extra_min=bad_jams)
        with pytest.raises(ValueError):
            osrm.estimate(MCI_104, SIM_H01, dest_id="SIM-H01", road_jam_extra_min=bad_jams)


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://osrm.local:5000?",
        "http://osrm.local:5000#",
        "http://:5000",
        "http://user@",
        "http://localhost:abc",
        "http://localhost:99999",
    ],
)
def test_osrm_base_url_hardening_rejects_malformed_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        RoutingConfig(provider="osrm", osrm_base_url=bad_url)
    with pytest.raises(ValueError):
        OsrmRouter(base_url=bad_url)


@pytest.mark.parametrize(
    "failure",
    [
        http.client.IncompleteRead(b'{"code":"Ok"', 50),
        http.client.BadStatusLine("GARBAGE"),
        {"code": "NoRoute", "routes": []},
        {"code": "Ok", "routes": []},
        b"not-json",
        {"code": "Ok", "routes": [{"distance": -1.0, "duration": 60.0}]},
        {"code": "Ok", "routes": [{"distance": 1000.0, "duration": float("nan")}]},
        {"code": "Ok", "routes": [{"distance": float("inf"), "duration": 60.0}]},
        {"code": "Ok", "routes": [{"distance": True, "duration": 60.0}]},
    ],
)
def test_osrm_http_exceptions_and_bad_payloads_never_cache(failure: Any) -> None:
    def fake_fetch(url: str, timeout: float) -> Any:
        if isinstance(failure, Exception):
            raise failure
        return failure

    router = OsrmRouter(fetcher=fake_fetch)
    est = router.estimate(MCI_104, SIM_H01)
    assert est.provider == "haversine"
    assert est.used_fallback is True
    assert router.cache_size == 0


def test_osrm_cache_expires_on_backward_clock_jump() -> None:
    now = 100.0
    calls = 0

    def clock() -> float:
        return now

    def fake_fetch(url: str, timeout: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _osrm_ok_json(3000.0, 300.0)

    router = OsrmRouter(cache_ttl_sec=60.0, fetcher=fake_fetch, clock=clock)
    router.estimate(MCI_104, SIM_H01)
    assert calls == 1

    # Simulate non-monotonic clock jumping backward.
    now = 90.0
    router.estimate(MCI_104, SIM_H01)
    assert calls == 2
    assert router.cache_hits == 0
    assert router.cache_misses == 2


def test_osrm_env_blank_url_defaults_and_numeric_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROUTING_PROVIDER", "osrm")
    monkeypatch.setenv("OSRM_BASE_URL", "   ")
    monkeypatch.delenv("OSRM_TIMEOUT_SEC", raising=False)
    monkeypatch.delenv("OSRM_CACHE_TTL_SEC", raising=False)

    cfg = RoutingConfig.from_env()
    assert cfg.osrm_base_url == DEFAULT_OSRM_BASE_URL
    assert cfg.osrm_timeout_sec == DEFAULT_OSRM_TIMEOUT_SEC
    assert cfg.osrm_cache_ttl_sec == DEFAULT_OSRM_CACHE_TTL_SEC

    for bad_timeout in (0.0, -1.0, float("nan"), True):
        with pytest.raises(ValueError):
            RoutingConfig(provider="osrm", osrm_timeout_sec=bad_timeout)
    for bad_ttl in (-1.0, float("nan"), False):
        with pytest.raises(ValueError):
            RoutingConfig(provider="osrm", osrm_cache_ttl_sec=bad_ttl)
    for bad_max in (-1, True, 2.5):
        with pytest.raises(ValueError):
            OsrmRouter(cache_max_entries=bad_max)  # type: ignore[arg-type]


def test_osrm_cache_thread_safety_under_concurrent_access() -> None:
    lock = threading.Lock()
    calls = 0

    def fake_fetch(url: str, timeout: float) -> dict[str, Any]:
        nonlocal calls
        with lock:
            calls += 1
        return _osrm_ok_json(3500.0, 420.0)

    router = OsrmRouter(cache_max_entries=2, fetcher=fake_fetch)
    routes = [(MCI_104, SIM_H01), (MCI_104, SIM_H05), (SIM_H01, SIM_H05)]
    errors: list[BaseException] = []

    def worker(idx: int) -> None:
        try:
            origin, dest = routes[idx % len(routes)]
            for step in range(25):
                est = router.estimate(
                    origin,
                    dest,
                    dest_id=f"D-{step % 2}",
                    road_jam_extra_min={f"D-{step % 2}": float(step % 3)},
                )
                assert est.provider == "osrm"
                assert est.used_fallback is False
                assert est.duration_min == pytest.approx(7.0 + (step % 3), abs=1e-9)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert router.cache_size <= 2
    assert calls >= len(routes)
