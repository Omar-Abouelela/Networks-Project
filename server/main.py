"""Entry point for the CSEN 503 Real-Time Messaging Server."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from server.connection_manager import ConnectionManager
from server.groups import GroupManager
from server.metrics import MetricsTracker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("csen503.server")

BASE_DIR = Path(__file__).resolve().parent.parent
CLIENT_DIR = BASE_DIR / "client"
METRICS_HTML = Path(__file__).resolve().parent / "metrics_dashboard.html"

manager = ConnectionManager(heartbeat_interval=3.0, stale_timeout=7.0)
groups = GroupManager(manager)
metrics = MetricsTracker(throughput_window_sec=10.0, max_logs=50)


def _record_message_metrics(sender: str, recipient: str, data: dict[str, Any]) -> None:
    """Record latency, throughput, and payload preview for any routed chat message."""
    protocol = str(data.get("protocol", "protocol_a"))
    payload_preview = str(data.get("ciphertext") or data.get("payload") or "")
    sent_ts = data.get("client_ts")
    latency_ms: float | None = None
    if isinstance(sent_ts, (int, float)):
        latency_ms = max(0.0, (time.time() * 1000.0) - float(sent_ts))

    metrics.record_message(
        sender=sender,
        recipient=recipient,
        protocol=protocol,
        payload_preview=payload_preview,
        latency_ms=latency_ms,
    )


async def _sync_and_broadcast_metrics() -> None:
    """Update active connection count and push snapshot to live metrics dashboards."""
    metrics.set_active_connections(manager.active_count)
    await metrics.broadcast_snapshot(online_users=manager.online_users())


async def _metrics_ticker() -> None:
    """Push periodic metrics updates every second so throughput decays smoothly."""
    while True:
        await asyncio.sleep(1.0)
        await _sync_and_broadcast_metrics()


async def _on_clients_pruned(pruned_ids: list[str]) -> None:
    """Notify remaining clients and metrics dashboards when stale clients drop."""
    logger.info("Pruned stale clients (heartbeat timeout): %s", pruned_ids)
    await _sync_and_broadcast_metrics()
    await manager.broadcast_json(
        {"type": "presence", "online_users": manager.online_users()}
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Start background heartbeat pruning and metrics ticker tasks."""
    hb_task = asyncio.create_task(manager.heartbeat_loop(on_prune=_on_clients_pruned))
    ticker_task = asyncio.create_task(_metrics_ticker())
    try:
        yield
    finally:
        hb_task.cancel()
        ticker_task.cancel()


app = FastAPI(title="CSEN 503 Messaging Server", lifespan=lifespan)
app.mount("/client", StaticFiles(directory=CLIENT_DIR), name="client")


@app.get("/")
async def serve_client() -> FileResponse:
    """Serve the mobile-friendly web client."""
    return FileResponse(CLIENT_DIR / "index.html")


@app.get("/metrics")
async def serve_metrics_dashboard() -> FileResponse:
    """Serve the real-time server metrics dashboard."""
    return FileResponse(METRICS_HTML)


@app.get("/api/metrics")
async def get_metrics() -> JSONResponse:
    """Return a JSON snapshot of current server metrics."""
    metrics.set_active_connections(manager.active_count)
    return JSONResponse(metrics.snapshot(online_users=manager.online_users()))


@app.get("/api/users")
async def get_online_users() -> JSONResponse:
    """Return currently connected client IDs."""
    return JSONResponse({"online_users": manager.online_users()})


@app.websocket("/ws/metrics")
async def metrics_websocket(websocket: WebSocket) -> None:
    """Stream live metrics snapshots to the dashboard without page reload."""
    await metrics.subscribe(websocket)
    try:
        metrics.set_active_connections(manager.active_count)
        await websocket.send_json(metrics.snapshot(online_users=manager.online_users()))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        metrics.unsubscribe(websocket)


@app.websocket("/ws/{client_id}")
async def client_websocket(websocket: WebSocket, client_id: str) -> None:
    """Handle concurrent client WebSocket connections, heartbeats, and message routing."""
    await manager.connect(client_id, websocket)
    logger.info("Client connected: %s (active=%d)", client_id, manager.active_count)
    await _sync_and_broadcast_metrics()
    await manager.broadcast_json(
        {"type": "presence", "online_users": manager.online_users()}
    )
    await groups.sync_member(client_id)

    try:
        while True:
            raw = await websocket.receive_text()
            manager.touch(client_id)

            try:
                data: dict[str, Any] = json.loads(raw)
            except json.JSONDecodeError:
                # Hook for Member 2's custom non-JSON protocol framing
                logger.info("Raw frame from %s: %s", client_id, raw)
                continue

            msg_type = data.get("type", "chat")
            if msg_type == "pong":
                continue

            if await groups.handle(client_id, data):
                if msg_type == "group_chat":
                    _record_message_metrics(
                        sender=client_id,
                        recipient=f"group:{data.get('group', '')}",
                        data=data,
                    )
                    await _sync_and_broadcast_metrics()
                continue

            recipient = str(data.get("to", ""))
            protocol = str(data.get("protocol", "protocol_a"))
            payload_preview = str(data.get("ciphertext") or data.get("payload") or "")

            logger.info(
                "[%s] %s -> %s | payload=%s",
                protocol,
                client_id,
                recipient,
                payload_preview,
            )
            _record_message_metrics(sender=client_id, recipient=recipient, data=data)

            if recipient:
                delivered = await manager.send_json(
                    recipient,
                    {
                        **data,
                        "from": client_id,
                    },
                )
                # Send server ACK back to sender (Member 2 will extend with seq/offline queue)
                await manager.send_json(
                    client_id,
                    {
                        "type": "ack",
                        "id": data.get("id"),
                        "seq": data.get("seq"),
                        "delivered_live": delivered,
                    },
                )

            await _sync_and_broadcast_metrics()

    except WebSocketDisconnect:
        logger.info("Client disconnected cleanly: %s", client_id)
    except Exception as exc:
        logger.warning("Client socket error (%s): %s", client_id, exc)
    finally:
        removed = await manager.disconnect(client_id, websocket)
        if removed:
            await _sync_and_broadcast_metrics()
            await manager.broadcast_json(
                {"type": "presence", "online_users": manager.online_users()}
            )
