"""WebSocket /live broadcaster (T05).

Owner: Pushpit.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket

from contracts.schemas import LiveEvent


def build_live_event(
    event_type: str,
    *,
    incident_id: str | None = None,
    payload: dict[str, Any] | None = None,
    data_mode: str = "SIMULATED",
) -> LiveEvent:
    """Create a schema-valid `LiveEvent` envelope."""
    return LiveEvent(
        type=event_type,
        timestamp=datetime.now(timezone.utc),
        incident_id=incident_id,
        data_mode=data_mode,
        payload=payload or {},
    )


class LiveConnectionManager:
    """Manages active `WS /live` clients with cap and per-client send timeout."""

    def __init__(self, *, max_connections: int = 100, send_timeout_sec: float = 1.5) -> None:
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()
        self.max_connections = max_connections
        self.send_timeout_sec = send_timeout_sec

    async def connect(self, websocket: WebSocket) -> bool:
        async with self._lock:
            if len(self._connections) >= self.max_connections:
                return False
        await websocket.accept()
        async with self._lock:
            if len(self._connections) >= self.max_connections:
                await websocket.close(code=1013)
                return False
            self._connections.add(websocket)
            return True

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(websocket)

    async def active_count(self) -> int:
        async with self._lock:
            return len(self._connections)

    async def broadcast(self, event: LiveEvent) -> None:
        message = event.model_dump(mode="json")
        async with self._lock:
            targets = list(self._connections)

        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await asyncio.wait_for(ws.send_json(message), timeout=self.send_timeout_sec)
            except Exception:
                stale.append(ws)

        if stale:
            async with self._lock:
                for ws in stale:
                    self._connections.discard(ws)
