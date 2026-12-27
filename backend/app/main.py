"""FastAPI entrypoint (T05, T07, T18).

Owner: Pushpit.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.api.auth import AuthManager, SlidingWindowRateLimiter
from backend.app.api.routes import AppServices, router
from backend.app.api.ws import LiveConnectionManager
from backend.app.core.state import OptimizerFn, RuntimeConfig, StateStore, default_optimize

load_dotenv()


def create_app(
    *,
    state_store: StateStore | None = None,
    optimizer_fn: OptimizerFn = default_optimize,
    auth_manager: AuthManager | None = None,
    intake_limiter: SlidingWindowRateLimiter | None = None,
) -> FastAPI:
    """Create configured FastAPI app with injectable state store, optimizer, auth, and limiter."""
    owns_store = state_store is None
    store = state_store or StateStore(RuntimeConfig.from_env())
    ws_manager = LiveConnectionManager()
    resolved_auth = auth_manager if auth_manager is not None else AuthManager.from_env()
    resolved_limiter = (
        intake_limiter if intake_limiter is not None else SlidingWindowRateLimiter.from_env()
    )
    services = AppServices(
        store=store,
        ws_manager=ws_manager,
        optimizer_fn=optimizer_fn,
        auth=resolved_auth,
        intake_limiter=resolved_limiter,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if owns_store:
                store.close()

    application = FastAPI(title="Golden Hour API", version="0.1.0", lifespan=lifespan)
    application.state.services = services

    raw_origins = os.getenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
    allow_origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    application.include_router(router)
    return application


app = create_app()
