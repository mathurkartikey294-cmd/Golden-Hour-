"""Tests for T23 deploy configs, scripts, and demo reset endpoint."""

from __future__ import annotations

from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from backend.app.api.auth import AuthManager, AuthUser, Role, hash_password
from backend.app.core.state import RuntimeConfig, StateStore
from backend.app.main import create_app

ROOT = Path(__file__).resolve().parents[2]
HOSPITALS_SEED = ROOT / "data" / "hospitals.json"


def test_deploy_assets_exist_and_docker_compose_valid() -> None:
    expected = [
        ROOT / "Dockerfile.backend",
        ROOT / "docker-compose.yml",
        ROOT / "docs" / "DEPLOY.md",
        ROOT / "scripts" / "run_local.ps1",
        ROOT / "scripts" / "run_local.sh",
        ROOT / "scripts" / "reset_demo.ps1",
        ROOT / "scripts" / "reset_demo.sh",
    ]
    for path in expected:
        assert path.exists(), f"Missing deploy asset: {path}"

    dockerfile = (ROOT / "Dockerfile.backend").read_text(encoding="utf-8")
    assert "USER appuser" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "DATA_MODE=SIMULATED" in dockerfile

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "backend" in compose["services"]
    assert compose["services"]["backend"]["environment"]["DATA_MODE"] == "SIMULATED"


def test_demo_reset_endpoint_clears_state_and_blocks_production_and_crew(
    tmp_path: Path,
    monkeypatch,
) -> None:
    seed_bytes_before = HOSPITALS_SEED.read_bytes()
    db_path = tmp_path / "reset.db"
    store = StateStore(RuntimeConfig(database_url=f"sqlite:///{db_path.as_posix()}"))
    auth = AuthManager(
        enabled=True,
        secret_key="test-secret-key-for-demo-reset-only",
        users={
            "disp": AuthUser("disp", Role.DISPATCHER, hash_password("d-pass")),
            "crew": AuthUser("crew", Role.CREW, hash_password("c-pass")),
        },
    )
    app = create_app(state_store=store, auth_manager=auth)
    try:
        with TestClient(app) as client:
            monkeypatch.setenv("APP_ENV", "development")
            created = client.post(
                "/intake",
                json={
                    "lat": 28.7495,
                    "lng": 77.1525,
                    "reported_at": "2026-12-27T06:00:00Z",
                    "victim_count": 2,
                    "observations": [],
                    "hazards": ["vehicle_collision"],
                    "confidence": 0.9,
                },
            )
            assert created.status_code == 201
            assert len(store.list_incidents()) == 1

            disp_tok = client.post(
                "/auth/login", json={"username": "disp", "password": "d-pass"}
            ).json()["access_token"]
            crew_tok = client.post(
                "/auth/login", json={"username": "crew", "password": "c-pass"}
            ).json()["access_token"]

            # CREW rejected (403).
            assert (
                client.post(
                    "/demo/reset",
                    headers={"Authorization": f"Bearer {crew_tok}"},
                ).status_code
                == 403
            )

            # Production environment blocks demo reset (403).
            monkeypatch.setenv("APP_ENV", "production")
            assert (
                client.post(
                    "/demo/reset",
                    headers={"Authorization": f"Bearer {disp_tok}"},
                ).status_code
                == 403
            )

            # DISPATCHER in development resets cleanly.
            monkeypatch.setenv("APP_ENV", "development")
            res = client.post(
                "/demo/reset",
                headers={"Authorization": f"Bearer {disp_tok}"},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["status"] == "reset"
            assert body["hospitals"] == 8
            assert body["ambulances"] == 4
            assert store.list_incidents() == []
            assert len(store.list_ambulances()) == 4
            assert any(e["action"] == "DEMO_RESET" for e in store.list_override_audit())
    finally:
        store.close()

    assert HOSPITALS_SEED.read_bytes() == seed_bytes_before
