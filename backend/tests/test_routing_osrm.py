"""Mocked unit tests for OsrmRouter HTTP caching and haversine fallback (T16).

Every HTTP call in this module is injected or monkeypatched — zero live sockets
or network requests are performed.
"""

from __future__ import annotations

import inspect
import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from backend.app.core.routing import (
    DEFAULT_MIN_ETA_MIN,
    DEFAULT_OSRM_CACHE_TTL_SEC,
    DEFAULT_OSRM_TIMEOUT_SEC,
    HaversineRouter,
    OsrmRouter,
    RouteEstimate,
    RoutingConfig,
    RoutingProvider,
    build_router,
    haversine_km,
)

MCI_104 = (28.7495, 77.1525)
SIM_H01 = (28.7362, 77.1294)
SIM_H05 = (28.6814, 77.2226)
SIM_H02 = (28.7111, 77.1102)


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status
        self.headers: dict[str, str] = {"Content-Type": "application/json"}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _ok_payload(distance_m: float = 3450.0, duration_s: float = 480.0) -> dict[str, Any]:
    return {"code": "Ok", "routes": [{"distance": distance_m, "duration": duration_s}]}


# --- Protocol & URL construction ---


def test_osrm_router_conforms_to_protocol_and_accepts_route_key() -> None:
    router = OsrmRouter(fetcher=lambda url, timeout: _ok_payload())
    assert isinstance(router, RoutingProvider)
    assert "route_key" in inspect.signature(router.estimate).parameters
    assert "route_key" in inspect.signature(router.travel_time_min).parameters

    est = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        route_key="MCI-104->SIM-H01",
        road_jam_extra_min={"MCI-104->SIM-H01": 2.5},
    )
    assert isinstance(est, RouteEstimate)
    assert est.jam_extra_min == 2.5
    assert est.duration_min == router.travel_time_min(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        route_key="MCI-104->SIM-H01",
        road_jam_extra_min={"MCI-104->SIM-H01": 2.5},
    )


def test_osrm_url_uses_lng_lat_order_and_strips_trailing_slash() -> None:
    seen: list[tuple[str, float]] = []

    def fake_fetch(url: str, timeout: float) -> bytes:
        seen.append((url, timeout))
        return json.dumps(_ok_payload(3200.0, 390.0)).encode("utf-8")

    router = OsrmRouter(
        base_url="http://osrm.local:5000///",
        timeout_sec=1.5,
        fetcher=fake_fetch,
    )
    est = router.estimate(MCI_104, SIM_H01)

    expected_url = (
        "http://osrm.local:5000/route/v1/driving/"
        "77.1525,28.7495;77.1294,28.7362?overview=false"
    )
    assert seen == [(expected_url, 1.5)]
    assert est.provider == "osrm"
    assert est.used_fallback is False


# --- Valid response parsing, floor & rounding ---


def test_osrm_parses_bytes_str_and_mapping_with_floor_and_rounding() -> None:
    # distance 3456.7 m -> 3.4567 km; duration 512.3 s -> 8.5383... min -> 8.54 min
    for payload in (
        json.dumps(_ok_payload(3456.7, 512.3)).encode("utf-8"),
        json.dumps(_ok_payload(3456.7, 512.3)),
        _ok_payload(3456.7, 512.3),
    ):
        router = OsrmRouter(fetcher=lambda url, timeout, p=payload: p)
        est = router.estimate(MCI_104, SIM_H01)
        assert est.distance_km == pytest.approx(3.4567, abs=1e-12)
        assert est.duration_min == 8.54
        assert est.jam_extra_min == 0.0
        assert est.provider == "osrm"
        assert est.used_fallback is False

    # Duration below min_eta_min gets floored cleanly.
    short_router = OsrmRouter(
        min_eta_min=DEFAULT_MIN_ETA_MIN,
        fetcher=lambda url, timeout: _ok_payload(120.0, 15.0),
    )
    short_est = short_router.estimate(MCI_104, SIM_H01)
    assert short_est.distance_km == pytest.approx(0.12, abs=1e-12)
    assert short_est.duration_min == DEFAULT_MIN_ETA_MIN


# --- Cache: hit, jam reuse, LRU eviction, TTL expiry, clear_cache ---


def test_osrm_cache_hit_and_jam_override_reuse_without_refetch() -> None:
    calls = 0

    def fake_fetch(url: str, timeout: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _ok_payload(3000.0, 360.0)  # 3.0 km, 6.0 min

    router = OsrmRouter(fetcher=fake_fetch)

    e1 = router.estimate(MCI_104, SIM_H01)
    assert (e1.duration_min, e1.jam_extra_min, calls) == (6.0, 0.0, 1)
    assert (router.cache_size, router.cache_hits, router.cache_misses) == (1, 0, 1)

    # Coordinate rounded to 5 decimals still hits the same cache slot.
    e2 = router.estimate(
        (28.749504, 77.152504),
        (28.736204, 77.129404),
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 4.5},
    )
    assert (e2.duration_min, e2.jam_extra_min, calls) == (10.5, 4.5, 1)
    assert (router.cache_size, router.cache_hits, router.cache_misses) == (1, 1, 1)

    # Clearing jam override reuses cached base route with 0.0 extra.
    e3 = router.estimate(
        MCI_104,
        SIM_H01,
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 0.0},
    )
    assert (e3.duration_min, e3.jam_extra_min, calls) == (6.0, 0.0, 1)
    assert (router.cache_size, router.cache_hits, router.cache_misses) == (1, 2, 1)

    router.clear_cache()
    assert router.cache_size == 0
    router.estimate(MCI_104, SIM_H01)
    assert calls == 2
    assert (router.cache_hits, router.cache_misses) == (2, 2)


def test_osrm_cache_lru_eviction_and_ttl_expiry() -> None:
    clock = _FakeClock(0.0)
    calls: list[str] = []

    def fake_fetch(url: str, timeout: float) -> dict[str, Any]:
        calls.append(url)
        return _ok_payload(2000.0, 300.0)

    router = OsrmRouter(
        cache_max_entries=2,
        cache_ttl_sec=60.0,
        fetcher=fake_fetch,
        clock=clock,
    )

    router.estimate(MCI_104, SIM_H01)  # miss #1 -> cache: [H01]
    clock.advance(10.0)
    router.estimate(MCI_104, SIM_H05)  # miss #2 -> cache: [H01, H05]
    clock.advance(10.0)
    router.estimate(MCI_104, SIM_H01)  # hit  #1 -> cache: [H05, H01] (H05 is LRU)
    clock.advance(10.0)
    router.estimate(MCI_104, SIM_H02)  # miss #3 -> evicts H05; cache: [H01, H02]
    assert len(calls) == 3
    assert router.cache_size == 2

    # H01 is still cached and unexpired (inserted at t=0, current t=30 < ttl=60).
    router.estimate(MCI_104, SIM_H01)
    assert len(calls) == 3

    # H05 was evicted, so it must refetch.
    router.estimate(MCI_104, SIM_H05)
    assert len(calls) == 4

    # Advance past TTL (t=90; H05 inserted at t=30, age 60s == ttl -> expired).
    clock.advance(60.0)
    router.estimate(MCI_104, SIM_H05)
    assert len(calls) == 5
    assert router.cache_misses == 5


def test_osrm_cache_disabled_when_zero_ttl_or_max_entries() -> None:
    calls = 0

    def fake_fetch(url: str, timeout: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _ok_payload(2500.0, 300.0)

    for kwargs in ({"cache_ttl_sec": 0.0}, {"cache_max_entries": 0}):
        calls = 0
        router = OsrmRouter(fetcher=fake_fetch, **kwargs)
        router.estimate(MCI_104, SIM_H01)
        router.estimate(MCI_104, SIM_H01)
        assert calls == 2
        assert router.cache_size == 0
        assert router.cache_hits == 0
        assert router.cache_misses == 2


# --- Fallback on offline / timeout / HTTP / malformed responses ---


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError("timed out"),
        urllib.error.URLError("connection refused"),
        urllib.error.HTTPError("http://osrm.local/route", 500, "Server Error", None, None),
        OSError("network unreachable"),
        b"{not valid json",
        b"\xff\xfe",
        {"code": "NoRoute", "routes": []},
        {"code": "Ok", "routes": []},
        {"code": "Ok", "routes": [{"distance": 1000.0}]},
        {"code": "Ok", "routes": [{"distance": -5.0, "duration": 100.0}]},
        {"code": "Ok", "routes": [{"distance": 1000.0, "duration": -1.0}]},
        {"code": "Ok", "routes": [{"distance": 1000.0, "duration": float("nan")}]},
        {"code": "Ok", "routes": [{"distance": float("inf"), "duration": 60.0}]},
        {"code": "Ok", "routes": [{"distance": True, "duration": 60.0}]},
        ["not", "an", "object"],
        12345,
    ],
)
def test_osrm_failures_fallback_cleanly_and_are_not_cached(failure: Any) -> None:
    calls = 0

    def fake_fetch(url: str, timeout: float) -> Any:
        nonlocal calls
        calls += 1
        if isinstance(failure, Exception):
            raise failure
        return failure

    fallback = HaversineRouter(avg_speed_kmh=30.0, min_eta_min=1.0)
    router = OsrmRouter(fallback=fallback, fetcher=fake_fetch)

    expected = fallback.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 4.0},
    )
    est = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 4.0},
    )

    assert est.provider == "haversine"
    assert est.used_fallback is True
    assert est.distance_km == pytest.approx(expected.distance_km, abs=1e-12)
    assert est.distance_km == pytest.approx(haversine_km(*MCI_104, *SIM_H01), abs=1e-12)
    assert est.jam_extra_min == 4.0
    assert est.duration_min == expected.duration_min
    assert router.cache_size == 0

    # Calling again must retry OSRM because failures are never cached.
    router.estimate(MCI_104, SIM_H01)
    assert calls == 2


# --- Jam override precedence & zero-clearing on hit and fallback ---


def test_osrm_jam_precedence_and_zero_clears_default_on_hit_and_fallback() -> None:
    should_fail = False

    def fake_fetch(url: str, timeout: float) -> dict[str, Any]:
        if should_fail:
            raise TimeoutError("offline")
        return _ok_payload(3000.0, 420.0)  # 3.0 km, 7.0 min

    fallback = HaversineRouter(
        avg_speed_kmh=30.0,
        min_eta_min=1.0,
        # Intentionally distinct fallback default to prove OsrmRouter never double-counts.
        road_jam_extra_min={("MCI-104", "SIM-H01"): 99.0},
    )
    router = OsrmRouter(
        fallback=fallback,
        fetcher=fake_fetch,
        road_jam_extra_min={
            ("MCI-104", "SIM-H01"): 9.5,
            "MCI-104->SIM-H01": 7.0,
            "SIM-H01": 4.0,
            "MCI-104": 2.0,
        },
    )

    # Full precedence on OSRM hit: (origin_id, dest_id) wins.
    assert router.estimate(
        MCI_104, SIM_H01, origin_id="MCI-104", dest_id="SIM-H01", route_key="MCI-104->SIM-H01"
    ).jam_extra_min == 9.5

    # route_key -> dest_id -> origin_id precedence.
    r_no_pair = OsrmRouter(
        fetcher=fake_fetch,
        road_jam_extra_min={"MCI-104->SIM-H01": 7.0, "SIM-H01": 4.0, "MCI-104": 2.0},
    )
    assert r_no_pair.estimate(
        MCI_104, SIM_H01, origin_id="MCI-104", dest_id="SIM-H01", route_key="MCI-104->SIM-H01"
    ).jam_extra_min == 7.0
    assert r_no_pair.estimate(
        MCI_104, SIM_H01, origin_id="MCI-104", dest_id="SIM-H01"
    ).jam_extra_min == 4.0
    assert OsrmRouter(fetcher=fake_fetch, road_jam_extra_min={"MCI-104": 2.0}).estimate(
        MCI_104, SIM_H01, origin_id="MCI-104", dest_id="SIM-H01"
    ).jam_extra_min == 2.0

    # Per-call 0.0 clears router default on OSRM hit.
    cleared_hit = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 0.0},
    )
    assert (cleared_hit.duration_min, cleared_hit.jam_extra_min) == (7.0, 0.0)

    # Switch to offline fallback: same resolved jam extra applies (no 99.0 leak/double-count).
    should_fail = True
    router.clear_cache()
    base_fb = HaversineRouter(avg_speed_kmh=30.0, min_eta_min=1.0).estimate(MCI_104, SIM_H01)

    default_fb = router.estimate(MCI_104, SIM_H01, origin_id="MCI-104", dest_id="SIM-H01")
    assert default_fb.used_fallback is True
    assert default_fb.jam_extra_min == 9.5
    assert default_fb.duration_min == round(base_fb.duration_min + 9.5, 2)

    cleared_fb = router.estimate(
        MCI_104,
        SIM_H01,
        origin_id="MCI-104",
        dest_id="SIM-H01",
        road_jam_extra_min={"SIM-H01": 0.0},
    )
    assert cleared_fb.used_fallback is True
    assert cleared_fb.jam_extra_min == 0.0
    assert cleared_fb.duration_min == base_fb.duration_min


# --- Degenerate zero-distance route ---


def test_osrm_same_origin_and_destination_skips_http_and_cache() -> None:
    def fail_if_called(url: str, timeout: float) -> dict[str, Any]:
        raise AssertionError("HTTP fetcher must not be called when origin == destination")

    router = OsrmRouter(min_eta_min=1.5, fetcher=fail_if_called)
    est = router.estimate(
        MCI_104,
        MCI_104,
        dest_id="MCI-104",
        road_jam_extra_min={"MCI-104": 3.0},
    )
    assert est.distance_km == 0.0
    assert est.duration_min == 4.5
    assert est.jam_extra_min == 3.0
    assert est.provider == "osrm"
    assert est.used_fallback is False
    assert router.cache_size == 0


# --- Default urllib.request.urlopen path (monkeypatched, zero live sockets) ---


def test_osrm_default_urlopen_path_monkeypatched(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, float | None]] = []

    def fake_urlopen(req: Any, timeout: float | None = None) -> _FakeResponse:
        url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
        seen.append((url, timeout))
        return _FakeResponse(json.dumps(_ok_payload(4100.0, 540.0)).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    router = OsrmRouter(base_url="http://osrm.test:5000", timeout_sec=1.25)
    est = router.estimate(MCI_104, SIM_H01)

    assert len(seen) == 1
    assert seen[0] == (
        "http://osrm.test:5000/route/v1/driving/77.1525,28.7495;77.1294,28.7362?overview=false",
        1.25,
    )
    assert est.distance_km == pytest.approx(4.1, abs=1e-12)
    assert est.duration_min == 9.0
    assert est.provider == "osrm"
    assert est.used_fallback is False

    # HTTP 500 via response.status triggers fallback cleanly.
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(b"err", status=500),
    )
    router.clear_cache()
    fb = router.estimate(MCI_104, SIM_H01)
    assert fb.provider == "haversine"
    assert fb.used_fallback is True


# --- Validation, env config & factory wiring ---


@pytest.mark.parametrize(
    "kwargs",
    [
        {"base_url": ""},
        {"base_url": "   "},
        {"base_url": "ftp://osrm.local:5000"},
        {"base_url": "localhost:5000"},
        {"base_url": "http://"},
        {"base_url": "http://osrm.local:5000?bad=1"},
        {"base_url": "http://osrm.local:5000#frag"},
        {"base_url": "http://osrm.local:5000/bad path"},
        {"timeout_sec": 0.0},
        {"timeout_sec": -1.0},
        {"timeout_sec": float("nan")},
        {"timeout_sec": True},
        {"cache_ttl_sec": -0.1},
        {"cache_ttl_sec": float("inf")},
        {"cache_ttl_sec": False},
        {"cache_max_entries": -1},
        {"cache_max_entries": 1.5},
        {"cache_max_entries": True},
    ],
)
def test_osrm_router_rejects_invalid_config(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        OsrmRouter(**kwargs)


def test_osrm_router_rejects_invalid_coordinates_and_jam_map() -> None:
    router = OsrmRouter(fetcher=lambda url, timeout: _ok_payload())
    with pytest.raises(ValueError):
        router.estimate((91.0, 77.0), SIM_H01)
    with pytest.raises(ValueError):
        router.estimate(MCI_104, (28.0, float("nan")))
    with pytest.raises(ValueError):
        router.estimate(MCI_104, SIM_H01, road_jam_extra_min={"SIM-H01": -2.0})


def test_routing_config_osrm_env_vars_and_build_router(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OSRM_TIMEOUT_SEC", raising=False)
    monkeypatch.delenv("OSRM_CACHE_TTL_SEC", raising=False)
    defaults = RoutingConfig.from_env()
    assert defaults.osrm_timeout_sec == DEFAULT_OSRM_TIMEOUT_SEC
    assert defaults.osrm_cache_ttl_sec == DEFAULT_OSRM_CACHE_TTL_SEC

    monkeypatch.setenv("ROUTING_PROVIDER", "osrm")
    monkeypatch.setenv("OSRM_BASE_URL", "https://osrm.example.org/")
    monkeypatch.setenv("OSRM_TIMEOUT_SEC", "3.5")
    monkeypatch.setenv("OSRM_CACHE_TTL_SEC", "120")
    cfg = RoutingConfig.from_env()
    assert cfg.provider == "osrm"
    assert cfg.osrm_base_url == "https://osrm.example.org"
    assert cfg.osrm_timeout_sec == 3.5
    assert cfg.osrm_cache_ttl_sec == 120.0

    router = build_router(cfg, road_jam_extra_min={"SIM-H01": 2.0})
    assert isinstance(router, OsrmRouter)
    assert isinstance(router, RoutingProvider)
    assert router.base_url == "https://osrm.example.org"
    assert router.timeout_sec == 3.5
    assert router.cache_ttl_sec == 120.0

    with pytest.raises(ValueError):
        RoutingConfig(provider="osrm", osrm_base_url="not-a-url")
    with pytest.raises(ValueError):
        RoutingConfig(provider="osrm", osrm_timeout_sec=0.0)
    with pytest.raises(ValueError):
        RoutingConfig(provider="osrm", osrm_cache_ttl_sec=-5.0)
