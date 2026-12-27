"""Tests for T18 login, RBAC roles, spoof-proof audit log, and intake rate limit."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.api.auth import (
    AuthManager,
    AuthUser,
    Role,
    SlidingWindowRateLimiter,
    hash_password,
    verify_password,
)
from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.main import create_app

_TEST_SECRET = "unit-test-only-signing-secret-do-not-use-in-prod"


def _make_auth() -> AuthManager:
    users = {
        "disp1": AuthUser(
            username="disp1",
            role=Role.DISPATCHER,
            password_hash=hash_password("disp-pass-test"),
        ),
        "crew_a01": AuthUser(
            username="crew_a01",
            role=Role.CREW,
            password_hash=hash_password("crew-pass-test"),
            ambulance_id="SIM-A01",
        ),
        "hosp_h01": AuthUser(
            username="hosp_h01",
            role=Role.HOSPITAL,
            password_hash=hash_password("hosp-pass-test"),
            hospital_id="SIM-H01",
        ),
    }
    return AuthManager(enabled=True, secret_key=_TEST_SECRET, users=users, token_ttl_sec=600)


def _login(client: TestClient, username: str, password: str) -> str:
    res = client.post("/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def _intake_payload() -> dict:
    return {
        "lat": 28.7495,
        "lng": 77.1525,
        "reported_at": "2026-12-27T06:00:00Z",
        "victim_count": 1,
        "observations": [{"label": "V1", "injury_tags": ["limb_fracture"], "can_walk": False}],
        "hazards": [],
        "confidence": 0.9,
    }


def test_password_hashing_and_auth_secret_required() -> None:
    pw_hash = hash_password("s3cret-test")
    assert pw_hash.startswith("scrypt$")
    assert verify_password("s3cret-test", pw_hash) is True
    assert verify_password("wrong", pw_hash) is False

    with pytest.raises(ValueError, match="AUTH_SECRET_KEY"):
        AuthManager(enabled=True, secret_key="short", users={})


def test_rbac_enforcement_scope_checks_and_spoof_proof_audit(tmp_path: Path) -> None:
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{(tmp_path / 'auth.db').as_posix()}"))
    auth = _make_auth()
    app = create_app(
        state_store=store,
        auth_manager=auth,
        intake_limiter=SlidingWindowRateLimiter(max_requests=50, window_sec=60.0),
    )
    try:
        with TestClient(app) as client:
            # Public intake & health stay accessible without login.
            assert client.get("/health").status_code == 200
            inc = client.post("/intake", json=_intake_payload())
            assert inc.status_code == 201
            inc_id = inc.json()["incident"]["id"]
            v1_id = inc.json()["incident"]["victims"][0]["id"]

            # Protected endpoints reject unauthenticated calls (401).
            assert client.get("/incidents").status_code == 401
            assert client.get("/audit/overrides").status_code == 401
            assert (
                client.post(
                    "/chaos",
                    json={"event_type": "CT_DOWN", "hospital_id": "SIM-H01"},
                ).status_code
                == 401
            )

            # Wrong password rejected (401).
            bad_login = client.post(
                "/auth/login", json={"username": "disp1", "password": "wrong"}
            )
            assert bad_login.status_code == 401

            disp_hdr = {"Authorization": f"Bearer {_login(client, 'disp1', 'disp-pass-test')}"}
            crew_hdr = {"Authorization": f"Bearer {_login(client, 'crew_a01', 'crew-pass-test')}"}
            hosp_hdr = {"Authorization": f"Bearer {_login(client, 'hosp_h01', 'hosp-pass-test')}"}

            assert client.get("/auth/me", headers=crew_hdr).json()["role"] == "CREW"

            # Role violations rejected (403).
            assert client.get("/audit/overrides", headers=crew_hdr).status_code == 403
            assert (
                client.post(
                    "/chaos",
                    headers=hosp_hdr,
                    json={"event_type": "CT_DOWN", "hospital_id": "SIM-H01"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/victims/{v1_id}/triage",
                    headers=hosp_hdr,
                    json={"triage_source": "PARAMEDIC", "can_walk": True},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/hospitals/SIM-H01/respond",
                    headers=crew_hdr,
                    json={"action": "CT_DOWN", "incident_id": inc_id},
                ).status_code
                == 403
            )

            # Scope checks: SIM-H01 token cannot mutate SIM-H02; SIM-A01 token cannot update SIM-A02.
            assert (
                client.post(
                    "/hospitals/SIM-H02/respond",
                    headers=hosp_hdr,
                    json={"action": "CT_DOWN", "incident_id": inc_id},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/ambulances/SIM-A02/status",
                    headers=crew_hdr,
                    json={"status": "EN_ROUTE_SCENE"},
                ).status_code
                == 403
            )

            # Spoof-proof audit log: body says "spoofed_boss", recorded actor_id MUST be "hosp_h01".
            ok_resp = client.post(
                "/hospitals/SIM-H01/respond",
                headers=hosp_hdr,
                json={"action": "CT_DOWN", "incident_id": inc_id, "actor_id": "spoofed_boss"},
            )
            assert ok_resp.status_code == 200

            audit = client.get("/audit/overrides", headers=disp_hdr)
            assert audit.status_code == 200
            entries = audit.json()["entries"]
            ct_entry = next(e for e in entries if e["action"] == "CT_DOWN")
            assert ct_entry["actor_id"] == "hosp_h01"
            assert any(e["action"] == "AUTH_DENIED" for e in entries)
            assert any(e["action"] == "AUTH_LOGIN_FAILED" for e in entries)

            # T20 event/alert endpoints must also enforce RBAC when AUTH_ENABLED=true.
            assert client.get("/events").status_code == 401
            assert client.get("/events", headers=crew_hdr).status_code == 403
            assert client.get("/events", headers=disp_hdr).status_code == 200
            assert client.get(f"/incidents/{inc_id}/events", headers=hosp_hdr).status_code == 200
            assert (
                client.post(f"/incidents/{inc_id}/alerts/evaluate", headers=crew_hdr).status_code
                == 403
            )
            assert (
                client.post(f"/incidents/{inc_id}/alerts/evaluate", headers=disp_hdr).status_code
                == 200
            )
    finally:
        store.close()


def test_expired_and_tampered_tokens_rejected() -> None:
    auth = _make_auth()
    principal = auth.authenticate("disp1", "disp-pass-test")
    assert principal is not None
    token = auth.issue_token(principal, now_sec=1000.0)
    assert auth.verify_token(token, now_sec=1200.0).actor_id == "disp1"

    with pytest.raises(ValueError, match="expired"):
        auth.verify_token(token, now_sec=2000.0)

    tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    with pytest.raises(ValueError, match="signature"):
        auth.verify_token(tampered, now_sec=1200.0)


def test_public_intake_rate_limit_returns_429(tmp_path: Path) -> None:
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{(tmp_path / 'rl.db').as_posix()}"))
    limiter = SlidingWindowRateLimiter(max_requests=2, window_sec=60.0)
    app = create_app(state_store=store, intake_limiter=limiter)
    try:
        with TestClient(app) as client:
            r1 = client.post("/intake", json=_intake_payload())
            r2 = client.post("/intake", json=_intake_payload())
            r3 = client.post("/intake", json=_intake_payload())
            assert r1.status_code in {200, 201}
            assert r2.status_code in {200, 201}
            assert r3.status_code == 429
            assert "Retry-After" in r3.headers
    finally:
        store.close()
