"""Connection lifecycle, concurrency, and heartbeat management for connected clients."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

from fastapi import WebSocket


@dataclass
class ClientConnection:
    """Represents a single active WebSocket client session."""

    client_id: str
    websocket: WebSocket
    connected_at: float = field(default_factory=time.monotonic)
    last_seen: float = field(default_factory=time.monotonic)


class ConnectionManager:
    """Manages concurrent WebSocket clients and detects stale/airplane-mode drops."""

    def __init__(self, heartbeat_interval: float = 3.0, stale_timeout: float = 7.0) -> None:
        """Initialize the manager with heartbeat and stale-timeout thresholds (<10s)."""
        self._connections: dict[str, ClientConnection] = {}
        self._lock = asyncio.Lock()
        self.heartbeat_interval = heartbeat_interval
        self.stale_timeout = stale_timeout

    @property
    def active_count(self) -> int:
        """Return the current number of active client connections."""
        return len(self._connections)

    def online_users(self) -> list[str]:
        """Return a sorted list of currently connected client IDs."""
        return sorted(self._connections.keys())

    def is_online(self, client_id: str) -> bool:
        """Return True if client_id currently has an active connection."""
        return client_id in self._connections

    def connected_since(self, client_id: str) -> float | None:
        """time.monotonic() when client_id's current socket was registered (None if offline)."""
        conn = self._connections.get(client_id)
        return conn.connected_at if conn is not None else None

    async def connect(self, client_id: str, websocket: WebSocket) -> None:
        """Accept and register a client WebSocket, replacing any prior stale socket."""
        await websocket.accept()
        old_ws: WebSocket | None = None
        async with self._lock:
            existing = self._connections.get(client_id)
            if existing is not None:
                old_ws = existing.websocket
            self._connections[client_id] = ClientConnection(
                client_id=client_id,
                websocket=websocket,
            )
        if old_ws is not None and old_ws is not websocket:
            try:
                await old_ws.close(code=1000, reason="Replaced by new connection")
            except Exception:
                pass

    async def disconnect(self, client_id: str, websocket: WebSocket | None = None) -> bool:
        """Remove a client connection if it matches the provided socket (or unconditionally)."""
        async with self._lock:
            existing = self._connections.get(client_id)
            if existing is None:
                return False
            if websocket is not None and existing.websocket is not websocket:
                return False
            del self._connections[client_id]
            return True

    def touch(self, client_id: str) -> None:
        """Update last_seen timestamp when any message or heartbeat pong arrives."""
        conn = self._connections.get(client_id)
        if conn is not None:
            conn.last_seen = time.monotonic()

    async def send_json(self, client_id: str, payload: dict[str, Any]) -> bool:
        """Send a JSON payload to a specific client; return False if offline or send fails."""
        conn = self._connections.get(client_id)
        if conn is None:
            return False
        try:
            await conn.websocket.send_json(payload)
            return True
        except Exception:
            await self.disconnect(client_id, conn.websocket)
            return False

    async def send_text(self, client_id: str, text: str) -> bool:
        """Send a raw text frame (e.g., custom length-prefixed protocol) to a client."""
        conn = self._connections.get(client_id)
        if conn is None:
            return False
        try:
            await conn.websocket.send_text(text)
            return True
        except Exception:
            await self.disconnect(client_id, conn.websocket)
            return False

    async def broadcast_json(
        self, payload: dict[str, Any], exclude: set[str] | None = None
    ) -> None:
        """Send a JSON payload concurrently to all connected clients."""
        targets = [
            cid
            for cid in list(self._connections.keys())
            if not exclude or cid not in exclude
        ]
        if targets:
            await asyncio.gather(
                *(self.send_json(cid, payload) for cid in targets),
                return_exceptions=True,
            )

    async def heartbeat_loop(
        self,
        on_prune: Callable[[list[str]], Awaitable[None]] | None = None,
    ) -> None:
        """Periodically ping clients and prune any that fail to respond within stale_timeout."""
        while True:
            await asyncio.sleep(self.heartbeat_interval)
            now = time.monotonic()
            stale: list[ClientConnection] = []
            active_ids: list[str] = []

            async with self._lock:
                for cid, conn in self._connections.items():
                    if now - conn.last_seen > self.stale_timeout:
                        stale.append(conn)
                    else:
                        active_ids.append(cid)

            pruned_ids: list[str] = []
            for conn in stale:
                removed = await self.disconnect(conn.client_id, conn.websocket)
                if removed:
                    pruned_ids.append(conn.client_id)
                try:
                    await conn.websocket.close(code=1001, reason="Heartbeat timeout")
                except Exception:
                    pass

            if pruned_ids and on_prune is not None:
                await on_prune(pruned_ids)

            if active_ids:
                await asyncio.gather(
                    *(self.send_json(cid, {"type": "ping"}) for cid in active_ids),
                    return_exceptions=True,
                )
