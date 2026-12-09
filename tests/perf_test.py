#!/usr/bin/env python3
"""Real-network performance test for Relay (Member 4).

It connects to a RUNNING Relay server and measures three things, each with
30 samples by default (the grading sheet needs at least 10):

  1. Latency        two clients, direct chat: time until the recipient receives
                    each message, and time until the sender gets the server ACK.
  2. Scalability    group chat with 3, 5 and 10 members: time until EVERY other
                    member has received each message.
  3. Encrypted vs   group of 3: the same message sent as plain text and as an
     plain          AES-GCM-sized ciphertext (+ IV), alternating so network drift
                    hits both equally. Compares the server + network cost only.
                    The AES-GCM encrypt/decrypt time itself happens in the
                    browser and is measured by tests/browser_protocol_check.cjs.

Run it from a SECOND computer on the same Wi-Fi/hotspot as the server computer,
otherwise the numbers are loopback numbers and say nothing about Wi-Fi:

    python tests/perf_test.py --server https://192.168.1.6:8443 --cafile .relay-tls/relay-demo-ca.pem
    python tests/perf_test.py --server http://192.168.1.6:8000
    python tests/perf_test.py --local          # rehearsal: starts its own server here

Output is plain text plus markdown tables that can be pasted into the report.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import math
import os
import platform
import socket
import ssl
import statistics
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import websockets

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PLAINTEXT = "x" * 48   # 48-byte body, the same size the protocol benchmark uses
WARMUP = 3             # unrecorded messages that open connections and warm caches
TIMEOUT = 8.0          # seconds to wait for any single reply before failing


# --------------------------------------------------------------------------- client
class Peer:
    """One WebSocket client. A background task answers heartbeats and files every
    other message into an inbox, stamped with the time it ARRIVED (so waiting
    later never inflates a measurement)."""

    def __init__(self, ws, name: str) -> None:
        self.ws, self.name = ws, name
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        try:
            async for raw in self.ws:
                stamp = time.perf_counter()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if msg.get("type") == "ping":      # server heartbeat: must answer or we get dropped
                    await self.ws.send('{"type":"pong"}')
                    continue
                msg["_t"] = stamp
                self.inbox.put_nowait(msg)
                if msg.get("type") == "chat" and msg.get("id"):  # confirm, like the browser
                    await self.ws.send(json.dumps({"type": "received", "id": msg["id"]}))
        except Exception:
            pass

    async def send(self, msg: dict) -> None:
        await self.ws.send(json.dumps(msg, ensure_ascii=False, separators=(",", ":")))

    async def wait(self, msg_type: str, **match) -> dict:
        """Return the next message of this type whose fields equal `match`."""
        async with asyncio.timeout(TIMEOUT):
            while True:
                msg = await self.inbox.get()
                if msg.get("type") == msg_type and all(msg.get(k) == v for k, v in match.items()):
                    return msg

    async def close(self) -> None:
        self.reader.cancel()
        try:
            await self.ws.close()
        except Exception:
            pass


async def connect(base: str, name: str, ctx) -> Peer:
    ws = await websockets.connect(f"{base}/ws/{name}?protocol=protocol_a", ssl=ctx,
                                  open_timeout=TIMEOUT, max_size=2**20)
    return Peer(ws, name)


async def make_group(base: str, run: str, ctx, size: int, tag: str):
    """Connect `size` clients and create a group containing all of them."""
    names = [f"{run}-{tag}{i}" for i in range(size)]
    peers = [await connect(base, n, ctx) for n in names]
    gid = f"{run}-{tag}"
    await peers[0].send({"type": "group_create", "group": gid, "members": names[1:]})
    await asyncio.gather(*(p.wait("group_created", group=gid) for p in peers))
    return gid, peers


def ms(start: float, end: float) -> float:
    return (end - start) * 1000.0


# ------------------------------------------------------------------------- metrics
async def run_latency(base, run, ctx, samples):
    """Direct chat between two clients."""
    a, b = await connect(base, f"{run}-lat-a", ctx), await connect(base, f"{run}-lat-b", ctx)
    delivery, ack = [], []
    try:
        for i in range(samples + WARMUP):
            mid = f"{run}-lat-{i}"
            t0 = time.perf_counter()
            await a.send({"type": "chat", "to": b.name, "id": mid, "seq": i + 1,
                          "payload": PLAINTEXT, "client_ts": int(time.time() * 1000)})
            got, ak = await asyncio.gather(b.wait("chat", id=mid), a.wait("ack", id=mid))
            if i >= WARMUP:
                delivery.append(ms(t0, got["_t"]))
                ack.append(ms(t0, ak["_t"]))
    finally:
        await asyncio.gather(a.close(), b.close())
    return {"Direct chat: recipient receives": delivery, "Direct chat: sender gets ACK": ack}


async def run_scalability(base, run, ctx, samples, sizes):
    """Group chat with a growing number of members; time until the LAST member has it."""
    out = {}
    for size in sizes:
        gid, peers = await make_group(base, run, ctx, size, f"sc{size}-")
        sender, others = peers[0], peers[1:]
        times = []
        try:
            for i in range(samples + WARMUP):
                mid = f"{run}-sc{size}-{i}"
                t0 = time.perf_counter()
                await sender.send({"type": "group_chat", "group": gid, "id": mid, "seq": i + 1,
                                   "payload": PLAINTEXT, "client_ts": int(time.time() * 1000)})
                got = await asyncio.gather(*(p.wait("group_chat", id=mid) for p in others),
                                           sender.wait("ack", id=mid))
                if i >= WARMUP:
                    times.append(ms(t0, max(g["_t"] for g in got[:-1])))
        finally:
            await asyncio.gather(*(p.close() for p in peers))
        out[f"Group of {size}: all members receive"] = times
    return out


async def run_encryption(base, run, ctx, samples):
    """Group of 3. Alternate plain and ciphertext-sized messages, message by message."""
    gid, peers = await make_group(base, run, ctx, 3, "enc-")
    sender, others = peers[0], peers[1:]
    plain, cipher = [], []
    frame_bytes = {}
    try:
        for i in range(samples + WARMUP):
            for mode in ("plain", "encrypted"):
                mid = f"{run}-enc-{mode}-{i}"
                seq = 2 * i + (1 if mode == "plain" else 2)
                msg = {"type": "group_chat", "group": gid, "id": mid, "seq": seq,
                       "client_ts": int(time.time() * 1000)}
                if mode == "plain":
                    msg["payload"] = PLAINTEXT
                else:   # AES-GCM output is plaintext length + 16-byte tag, sent as base64, plus a 12-byte IV
                    msg["ciphertext"] = base64.b64encode(os.urandom(len(PLAINTEXT) + 16)).decode()
                    msg["iv"] = base64.b64encode(os.urandom(12)).decode()
                frame_bytes[mode] = len(json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode())
                t0 = time.perf_counter()
                await sender.send(msg)
                got = await asyncio.gather(*(p.wait("group_chat", id=mid) for p in others),
                                           sender.wait("ack", id=mid))
                if i >= WARMUP:
                    (plain if mode == "plain" else cipher).append(ms(t0, max(g["_t"] for g in got[:-1])))
    finally:
        await asyncio.gather(*(p.close() for p in peers))
    return {f"Plain text ({frame_bytes['plain']} byte frame)": plain,
            f"Encrypted ({frame_bytes['encrypted']} byte frame)": cipher}


# ------------------------------------------------------------------------- output
def stats(values: list[float]) -> dict:
    ordered = sorted(values)
    return {"n": len(values), "mean": statistics.fmean(values), "median": statistics.median(values),
            "p95": ordered[math.ceil(len(values) * 0.95) - 1], "min": ordered[0], "max": ordered[-1],
            "stdev": statistics.stdev(values) if len(values) > 1 else 0.0}


def table(title: str, results: dict[str, list[float]]) -> str:
    lines = [f"### {title}", "",
             "| Case | n | mean (ms) | median (ms) | p95 (ms) | min (ms) | max (ms) |",
             "|---|---|---|---|---|---|---|"]
    for name, values in results.items():
        s = stats(values)
        lines.append(f"| {name} | {s['n']} | {s['mean']:.2f} | {s['median']:.2f} | "
                     f"{s['p95']:.2f} | {s['min']:.2f} | {s['max']:.2f} |")
    return "\n".join(lines)


# --------------------------------------------------------------------------- setup
def make_ssl(scheme: str, cafile: str | None, insecure: bool):
    if scheme != "wss":
        return None
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        return ctx
    return ssl.create_default_context(cafile=cafile)


def wait_for_port(port: int, seconds: float = 15.0) -> None:
    end = time.time() + seconds
    while time.time() < end:
        with socket.socket() as s:
            s.settimeout(0.3)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise SystemExit("local server did not start")


async def main_async(args) -> int:
    server_proc = None
    if args.local:
        from tests.test_server_core import _start_server   # reuse the team's local server starter
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        server_proc = _start_server(port, capture_logs=False)
        wait_for_port(port)
        args.server = f"http://127.0.0.1:{port}"
    if not args.server:
        raise SystemExit("give --server URL (for example https://192.168.1.6:8443) or use --local")

    url = urlparse(args.server)
    scheme = {"http": "ws", "https": "wss"}.get(url.scheme, url.scheme)
    if scheme not in ("ws", "wss") or not url.hostname:
        raise SystemExit("--server must look like http://IP:PORT or https://IP:PORT")
    base = f"{scheme}://{url.netloc}"
    ctx = make_ssl(scheme, args.cafile, args.insecure)
    loopback = url.hostname in ("127.0.0.1", "localhost", "::1")
    run = "p" + uuid.uuid4().hex[:6]
    sizes = [int(x) for x in args.group_sizes.split(",")]

    print("=" * 72)
    print("Relay performance test")
    print(f"  date            {datetime.now():%Y-%m-%d %H:%M}")
    print(f"  server          {base}   ({'LOOPBACK: same computer, not a Wi-Fi measurement' if loopback else 'remote'})")
    print(f"  client machine  {platform.node()} ({platform.system()}, Python {platform.python_version()})")
    print(f"  protocol        protocol_a (JSON over WebSocket)")
    print(f"  samples         {args.samples} per case (+{WARMUP} unrecorded warm-up messages)")
    print(f"  message body    {len(PLAINTEXT)} bytes of text")
    print(f"  group sizes     {sizes}")
    print("=" * 72, flush=True)

    try:
        results = {}
        print("[1/3] latency ...", flush=True)
        results["Latency"] = await run_latency(base, run, ctx, args.samples)
        print("[2/3] scalability ...", flush=True)
        results["Scalability"] = await run_scalability(base, run, ctx, args.samples, sizes)
        print("[3/3] encrypted vs plain ...", flush=True)
        results["Encrypted vs plain"] = await run_encryption(base, run, ctx, args.samples)
    finally:
        if server_proc is not None:
            server_proc.terminate()

    print()
    for title, data in results.items():
        print(table(title, data), "\n")
    if loopback:
        print("NOTE: server and client were on the same computer, so these are loopback numbers.")
    if args.json:
        Path(args.json).write_text(json.dumps(
            {"server": base, "samples": args.samples, "date": datetime.now().isoformat(timespec="seconds"),
             "results": {t: {k: stats(v) for k, v in d.items()} for t, d in results.items()}}, indent=2))
        print(f"saved {args.json}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--server", help="running Relay server, e.g. https://192.168.1.6:8443 or http://192.168.1.6:8000")
    p.add_argument("--local", action="store_true", help="start a server on this computer (rehearsal only)")
    p.add_argument("--samples", type=int, default=30, help="samples per case, at least 10 (default 30)")
    p.add_argument("--group-sizes", default="3,5,10", help="group sizes for the scalability test (default 3,5,10)")
    p.add_argument("--cafile", help="PEM file of the certificate authority that signed the server certificate")
    p.add_argument("--insecure", action="store_true", help="skip certificate checks (testing only)")
    p.add_argument("--json", help="also save the results to this JSON file")
    args = p.parse_args()
    if args.samples < 10:
        p.error("use at least 10 samples")
    if any(int(x) < 3 for x in args.group_sizes.split(",")):
        p.error("a group needs at least 3 members")
    try:
        return asyncio.run(main_async(args))
    except ssl.SSLCertVerificationError:
        print("\nERROR: the server's certificate is not trusted by this computer.\n"
              "  Pass the certificate authority file:  --cafile .relay-tls/relay-demo-ca.pem\n"
              "  (or --insecure for a quick test only).")
    except (ConnectionRefusedError, socket.gaierror, OSError) as exc:
        print(f"\nERROR: could not reach the server ({exc.__class__.__name__}).\n"
              "  Check the address and port, that the server is running, and that both\n"
              "  computers are on the same Wi-Fi/hotspot (and the firewall allows the port).")
    except TimeoutError:
        print("\nERROR: the server did not answer in time. Is it the Relay server, and is the address right?")
    except websockets.exceptions.WebSocketException as exc:
        print(f"\nERROR: WebSocket connection failed ({exc.__class__.__name__}: {exc}).")
    return 1


if __name__ == "__main__":
    sys.exit(main())
