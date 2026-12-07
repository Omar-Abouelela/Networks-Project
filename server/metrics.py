"""Real-time server metrics, throughput/latency tracking, and live log streaming."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket


@dataclass
class MessageLogEntry:
    """A message event with its content redacted from public metrics."""

    timestamp: str
    sender: str
    recipient: str
    protocol: str
    payload_preview: str
    latency_ms: float | None = None
    ciphertext_bytes: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize log entry for JSON API / live dashboard."""
        return {
            "timestamp": self.timestamp,
            "sender": self.sender,
            "recipient": self.recipient,
            "protocol": self.protocol,
            "payload_preview": self.payload_preview,
            "latency_ms": self.latency_ms,
            "ciphertext_bytes": self.ciphertext_bytes,
        }


class MetricsTracker:
    """Tracks live active connections, message throughput, average latency, and logs."""

    def __init__(self, throughput_window_sec: float = 10.0, max_logs: int = 50) -> None:
        """Initialize rolling metrics windows and dashboard WebSocket subscribers."""
        self.throughput_window_sec = throughput_window_sec
        self._active_connections = 0
        self._total_messages = 0
        self._msg_timestamps: deque[float] = deque()
        self._latencies_ms: deque[float] = deque(maxlen=100)
        self._logs: deque[MessageLogEntry] = deque(maxlen=max_logs)
        self._subscribers: set[WebSocket] = set()

    def set_active_connections(self, count: int) -> None:
        """Sync active connection count from ConnectionManager."""
        self._active_connections = count

    def record_message(
        self,
        sender: str,
        recipient: str,
        protocol: str,
        latency_ms: float | None = None,
        ciphertext_bytes: int | None = None,
    ) -> None:
        """Record a routed message for throughput, latency, and live server logs."""
        now = time.monotonic()
        self._total_messages += 1
        self._msg_timestamps.append(now)
        self._trim_old_timestamps(now)

        if latency_ms is not None and latency_ms >= 0:
            self._latencies_ms.append(round(latency_ms, 2))

        ts_str = time.strftime("%H:%M:%S")
        self._logs.appendleft(
            MessageLogEntry(
                timestamp=ts_str,
                sender=sender,
                recipient=recipient,
                protocol=protocol,
                payload_preview="[redacted]",
                latency_ms=round(latency_ms, 2) if latency_ms is not None else None,
                ciphertext_bytes=ciphertext_bytes,
            )
        )

    def _trim_old_timestamps(self, now: float) -> None:
        """Drop message timestamps older than the sliding throughput window."""
        cutoff = now - self.throughput_window_sec
        while self._msg_timestamps and self._msg_timestamps[0] < cutoff:
            self._msg_timestamps.popleft()

    def throughput_mps(self) -> float:
        """Compute messages per second over the recent sliding window."""
        now = time.monotonic()
        self._trim_old_timestamps(now)
        return round(len(self._msg_timestamps) / self.throughput_window_sec, 2)

    def avg_latency_ms(self) -> float:
        """Compute average observed server/client latency in milliseconds."""
        if not self._latencies_ms:
            return 0.0
        return round(sum(self._latencies_ms) / len(self._latencies_ms), 2)

    def snapshot(self, online_users: list[str] | None = None) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of all live server metrics."""
        return {
            "active_connections": self._active_connections,
            "online_users": online_users or [],
            "total_messages": self._total_messages,
            "throughput_mps": self.throughput_mps(),
            "avg_latency_ms": self.avg_latency_ms(),
            "recent_logs": [entry.to_dict() for entry in self._logs],
        }

    async def subscribe(self, websocket: WebSocket) -> None:
        """Register a metrics dashboard WebSocket subscriber."""
        await websocket.accept()
        self._subscribers.add(websocket)

    def unsubscribe(self, websocket: WebSocket) -> None:
        """Remove a metrics dashboard WebSocket subscriber."""
        self._subscribers.discard(websocket)

    async def broadcast_snapshot(self, online_users: list[str] | None = None) -> None:
        """Push the latest metrics snapshot to all open dashboard tabs."""
        if not self._subscribers:
            return
        data = self.snapshot(online_users=online_users)
        dead: list[WebSocket] = []
        for ws in list(self._subscribers):
            try:
                await ws.send_json(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._subscribers.discard(ws)
