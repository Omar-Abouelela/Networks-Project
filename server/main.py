"""Entry point for the CSEN 503 Real-Time Messaging Server."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from protocols.reliability import ReliabilityLayer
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

# Ping every 2 s; drop a client after 5 s of silence (dead phone noticed in <= ~7 s).
manager = ConnectionManager(heartbeat_interval=2.0, stale_timeout=5.0)
reliability = ReliabilityLayer(manager)
groups = GroupManager(manager, reliability.send_event)
metrics = MetricsTracker(throughput_window_sec=10.0, max_logs=50)
DEMO_CIPHERTEXT = os.environ.get("RELAY_DEMO_CIPHERTEXT") == "1"


def _ciphertext_info(data: dict[str, Any]) -> tuple[str, int] | None:
    """Recognize the shape of browser AES-GCM output without retaining its body."""
    ciphertext, iv = data.get("ciphertext"), data.get("iv")
    if "payload" in data or not isinstance(ciphertext, str) or not isinstance(iv, str):
        return None
    if len(iv) != 16 or not 24 <= len(ciphertext) <= 64_000:
        return None
    try:
        nbytes = len(base64.b64decode(ciphertext, validate=True))
        if len(base64.b64decode(iv, validate=True)) != 12 or nbytes < 16:
            return None
    except (ValueError, binascii.Error):
        return None
    return ciphertext, nbytes


def _record_message_metrics(sender: str, recipient: str, data: dict[str, Any]) -> None:
    """Record routing metrics without exposing message contents."""
    protocol = str(data.get("protocol", "protocol_a"))
    sent_ts = data.get("client_ts")
    latency_ms: float | None = None
    if isinstance(sent_ts, (int, float)):
        latency_ms = max(0.0, (time.time() * 1000.0) - float(sent_ts))

    encrypted = _ciphertext_info(data)
    metrics.record_message(
        sender=sender,
        recipient=recipient,
        protocol=protocol,
        latency_ms=latency_ms,
        ciphertext_bytes=encrypted[1] if encrypted else None,
    )
    if DEMO_CIPHERTEXT and encrypted:
        logger.info("Encryption demo: %s -> %s ciphertext=%s… (%d bytes)",
                    sender, recipient, encrypted[0][:48], encrypted[1])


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
    for cid in pruned_ids:
        reliability.forget_client(cid)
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
    reliability.set_protocol_hint(client_id, websocket.query_params.get("protocol"))
    logger.info("Client connected: %s (active=%d)", client_id, manager.active_count)
    await _sync_and_broadcast_metrics()
    await manager.broadcast_json(
        {"type": "presence", "online_users": manager.online_users()}
    )
    await groups.sync_member(client_id)
    await reliability.on_connect(client_id)

    try:
        while True:
            raw = await websocket.receive_text()
            manager.touch(client_id)

            data = await reliability.decode(client_id, raw)
            if data is None:
                continue

            msg_type = data.get("type", "chat")
            if msg_type == "pong":
                continue
            if msg_type == "received":
                # Recipient confirms a direct message really reached the phone.
                await reliability.on_receipt(client_id, data.get("id"))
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

            if msg_type != "chat":
                continue
            recipient = str(data.get("to", ""))
            protocol = str(data.get("protocol", "protocol_a"))
            logger.info(
                "[%s] %s -> %s",
                protocol,
                client_id,
                recipient,
            )
            _record_message_metrics(sender=client_id, recipient=recipient, data=data)

            if recipient:
                await reliability.route_direct(client_id, data)

            await _sync_and_broadcast_metrics()

    except WebSocketDisconnect:
        logger.info("Client disconnected cleanly: %s", client_id)
    except Exception as exc:
        logger.warning("Client socket error (%s): %s", client_id, type(exc).__name__)
    finally:
        removed = await manager.disconnect(client_id, websocket)
        if removed:
            reliability.forget_client(client_id)
            await _sync_and_broadcast_metrics()
            await manager.broadcast_json(
                {"type": "presence", "online_users": manager.online_users()}
            )
