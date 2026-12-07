"""Integration tests for Member 1 server core against live uvicorn."""

import asyncio
import json
import subprocess
import sys
import time
import urllib.request

import websockets


def _start_server(port: int, *, capture_logs: bool = True) -> subprocess.Popen:
    output = subprocess.PIPE if capture_logs else subprocess.DEVNULL
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "server.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        stdout=output,
        stderr=output,
    )
    for _ in range(50):
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"Server exited early: {(err or b'').decode()}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/metrics", timeout=1) as resp:
                if resp.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("Server failed to start")


async def _verify_ws(port: int) -> None:
    base_http = f"http://127.0.0.1:{port}"
    base_ws = f"ws://127.0.0.1:{port}"

    with urllib.request.urlopen(f"{base_http}/", timeout=2) as r:
        assert r.status == 200
    with urllib.request.urlopen(f"{base_http}/metrics", timeout=2) as r:
        assert r.status == 200

    async with websockets.connect(f"{base_ws}/ws/alice") as ws_a, websockets.connect(
        f"{base_ws}/ws/bob"
    ) as ws_b:
        # Drain initial presence messages
        await ws_a.recv()
        await ws_b.recv()
        await ws_a.recv()

        with urllib.request.urlopen(f"{base_http}/api/metrics", timeout=2) as r:
            m1 = json.loads(r.read().decode())
            assert m1["active_connections"] == 2, m1

        special = 'line1\nline2\t"quotes"|{braces}\\ مرحبا'
        await ws_a.send(
            json.dumps(
                {
                    "id": "1",
                    "seq": 1,
                    "to": "bob",
                    "payload": special,
                    "protocol": "protocol_a",
                    "client_ts": time.time() * 1000,
                }
            )
        )
        delivered = json.loads(await ws_b.recv())
        ack = json.loads(await ws_a.recv())
        assert delivered["from"] == "alice"
        assert delivered["payload"] == special
        assert ack["type"] == "ack" and ack["delivered_live"] is True

    await asyncio.sleep(0.2)
    with urllib.request.urlopen(f"{base_http}/api/metrics", timeout=2) as r:
        m2 = json.loads(r.read().decode())
        assert m2["active_connections"] == 0, m2
        assert m2["total_messages"] == 1, m2
        assert m2["recent_logs"][0]["payload_preview"] == "[redacted]", m2
        assert special not in json.dumps(m2["recent_logs"]), m2["recent_logs"]


def main() -> None:
    proc = _start_server(18081)
    try:
        asyncio.run(_verify_ws(18081))
        print("ALL SERVER CORE CHECKS PASSED")
    finally:
        proc.terminate()
        proc.wait(timeout=5)


if __name__ == "__main__":
    main()
