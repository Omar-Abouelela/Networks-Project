"""Protocol A vs Protocol B benchmarks (Member 2).

Three experiments, each reported as a Markdown table you can paste into the PDF:

  1. CODEC     - wire size and encode/decode CPU time (no network, no server).
  2. LATENCY   - sender -> server -> receiver latency, plus burst throughput,
                 measured over real WebSockets against the live server.
  3. RELIABILITY - numbered messages checked for loss, duplicates and ordering,
                 with everyone online and with the recipient offline + retransmits.

Run from the project root:

    python -m tests.bench_protocols                      # starts its own server
    python -m tests.bench_protocols --url http://192.168.1.10:8000 --out tests/bench_results.md
    python -m tests.bench_protocols --skip-live          # codec numbers only

Notes: latency is measured on ONE machine (one clock), so it is one-way latency
including the server hop. Run with --url from the laptop against a server on
the hotspot to include real Wi-Fi conditions.

The benchmark clients behave like the browser: every direct chat message they
receive is confirmed with a {"type": "received", "id": ...} receipt. Without
receipts the server treats messages as unconfirmed and replays them when the
client reconnects (see ReliabilityLayer.resend_unconfirmed).

See also tests/benchmark_protocols.py, which compares the two wire formats
against a fresh local server; this file adds the codec, latency and
loss/duplicate experiments.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import websockets

from protocols import ProtocolA, ProtocolB

PROTOCOLS = {"A": ProtocolA(), "B": ProtocolB()}
_SAMPLE = 'msg|"quoted" {x}\n\\ \t مرحبا 😀 hello world '


# ------------------------------------------------------------------ helpers

def make_text(chars: int) -> str:
    """Text of exactly `chars` characters containing the awkward characters."""
    return (_SAMPLE * (chars // len(_SAMPLE) + 1))[:chars]


def stats_row(samples: list[float]) -> dict[str, float]:
    """Summary statistics for a list of millisecond samples."""
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        "mean": statistics.mean(ordered),
        "median": statistics.median(ordered),
        "p95": ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))],
        "min": ordered[0],
        "max": ordered[-1],
        "stdev": statistics.pstdev(ordered),
    }


def table(headers: list[str], rows: list[list[Any]]) -> str:
    """Render a Markdown table."""
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


# -------------------------------------------------------- 1. codec benchmark

def bench_codec(iterations: int) -> str:
    """Wire size and CPU cost of encoding + decoding one message."""
    rows: list[list[Any]] = []
    cases: list[tuple[str, int, bool]] = [(f"plain {n} chars", n, False) for n in (20, 200, 1000, 4000)]
    cases.append(("encrypted 200 chars", 200, True))
    for label, chars, encrypted in cases:
        text = make_text(chars)
        for name, proto in PROTOCOLS.items():
            msg: dict[str, Any] = {"type": "chat", "id": str(uuid.uuid4()), "seq": 1,
                                   "to": "bob", "client_ts": 1700000000000}
            if encrypted:
                msg["ciphertext"] = base64.b64encode(os.urandom(len(text.encode()) + 16)).decode()
                msg["iv"] = base64.b64encode(os.urandom(12)).decode()
                body_bytes = len(msg["ciphertext"])
            else:
                msg["payload"] = text
                body_bytes = len(text.encode("utf-8"))
            if name == "A":
                msg["protocol"] = "protocol_a"  # the real client sends this label

            frame = proto.encode(msg)
            wire = len(frame.encode("utf-8"))
            assert proto.decode(frame)["type"] == "chat"

            t0 = time.perf_counter()
            for _ in range(iterations):
                proto.encode(msg)
            enc_us = (time.perf_counter() - t0) / iterations * 1e6
            t0 = time.perf_counter()
            for _ in range(iterations):
                proto.decode(frame)
            dec_us = (time.perf_counter() - t0) / iterations * 1e6
            rows.append([label, f"Protocol {name}", body_bytes, wire, wire - body_bytes,
                         f"{enc_us:.1f}", f"{dec_us:.1f}"])
    return table(["Message", "Protocol", "Body bytes", "Wire bytes", "Overhead bytes",
                  "Encode (us)", "Decode (us)"], rows)


# ------------------------------------------------------------ live helpers

def decode_any(raw: str) -> dict[str, Any]:
    """Decode a frame from the server in whichever protocol it arrived."""
    return PROTOCOLS["B"].decode(raw) if raw.startswith("PB1|") else json.loads(raw)


class BenchClient:
    """A WebSocket client that answers heartbeats and queues received frames."""

    def __init__(self, base_ws: str, name: str) -> None:
        self.base_ws, self.name = base_ws, name
        self.queue: asyncio.Queue[tuple[float, dict[str, Any]]] = asyncio.Queue()

    async def __aenter__(self) -> "BenchClient":
        self.ws = await websockets.connect(f"{self.base_ws}/ws/{self.name}", max_size=None)
        self._task = asyncio.create_task(self._reader())
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        self._task.cancel()
        await self.ws.close()

    async def _reader(self) -> None:
        try:
            async for message in self.ws:
                raw = message.decode("utf-8") if isinstance(message, bytes) else message
                frame = decode_any(raw)
                if frame.get("type") == "ping":
                    await self.ws.send(json.dumps({"type": "pong"}))
                    continue
                await self.queue.put((time.perf_counter(), frame))  # timestamp before replying
                if frame.get("type") == "chat" and frame.get("id"):
                    # Confirm like the browser does; control frames stay JSON.
                    await self.ws.send(json.dumps({"type": "received", "id": frame["id"]}))
        except (websockets.ConnectionClosed, asyncio.CancelledError):
            pass

    async def send_chat(self, proto: str, to: str, payload: str, msg_id: str, seq: int) -> None:
        frame = {"type": "chat", "id": msg_id, "seq": seq, "to": to, "payload": payload,
                 "protocol": f"protocol_{proto.lower()}", "client_ts": int(time.time() * 1000)}
        wire = PROTOCOLS["B"].encode(frame) if proto == "B" else json.dumps(frame, ensure_ascii=False)
        await self.ws.send(wire)

    async def next_chat(self, timeout: float) -> tuple[float, dict[str, Any]]:
        """Wait for the next chat message (skips presence / acks / etc.)."""
        deadline = time.perf_counter() + timeout
        while True:
            remaining = deadline - time.perf_counter()
            ts, frame = await asyncio.wait_for(self.queue.get(), max(remaining, 0.01))
            if frame.get("type") == "chat":
                return ts, frame

    async def collect_chats(self, expected: int, idle: float = 1.0, total: float = 8.0) -> list[dict[str, Any]]:
        """Collect chat messages until `expected` arrive, or traffic goes idle / time runs out."""
        got: list[dict[str, Any]] = []
        end = time.perf_counter() + total
        while time.perf_counter() < end:
            try:
                got.append((await self.next_chat(idle))[1])
            except asyncio.TimeoutError:
                break
            if len(got) >= expected and self.queue.empty():
                await asyncio.sleep(0.15)  # linger briefly to catch duplicates
                if self.queue.empty():
                    break
        return got


# ---------------------------------------------------------- 2. live latency

async def bench_latency(base_ws: str, proto: str, n: int, size: int) -> dict[str, float]:
    """Sequential send -> receive latency in ms (first 5 samples are warm-up)."""
    tag = uuid.uuid4().hex[:6]
    text = make_text(size)
    samples: list[float] = []
    async with BenchClient(base_ws, f"lat-s-{proto}-{tag}") as sender, \
               BenchClient(base_ws, f"lat-r-{proto}-{tag}") as receiver:
        for i in range(1, n + 6):
            t0 = time.perf_counter()
            await sender.send_chat(proto, receiver.name, text, f"{tag}-{i}", i)
            ts, frame = await receiver.next_chat(5.0)
            assert frame["payload"] == text, "payload corrupted in transit"
            if i > 5:
                samples.append((ts - t0) * 1000)
    return stats_row(samples)


async def bench_burst(base_ws: str, proto: str, n: int, size: int) -> tuple[float, int]:
    """Send n messages back-to-back; return (messages/sec, messages received)."""
    tag = uuid.uuid4().hex[:6]
    text = make_text(size)
    async with BenchClient(base_ws, f"bur-s-{proto}-{tag}") as sender, \
               BenchClient(base_ws, f"bur-r-{proto}-{tag}") as receiver:
        t0 = time.perf_counter()
        for i in range(1, n + 1):
            await sender.send_chat(proto, receiver.name, text, f"{tag}-{i}", i)
        got = await receiver.collect_chats(n, idle=2.0, total=15.0)
        elapsed = max(time.perf_counter() - t0 - 0.15, 1e-6)
    return len(got) / elapsed, len(got)


# ---------------------------------------------------- 3. live reliability

def analyze(received: list[dict[str, Any]], n: int) -> dict[str, Any]:
    """Check numbered messages '1'..'n' for loss, duplicates and ordering."""
    numbers = [int(m["payload"]) for m in received]
    counts = Counter(numbers)
    first_seen = list(dict.fromkeys(numbers))
    return {
        "received": len(numbers),
        "lost": sum(1 for i in range(1, n + 1) if counts[i] == 0),
        "dup": sum(c - 1 for c in counts.values() if c > 1),
        "ordered": first_seen == sorted(first_seen),
    }


async def reliability_online(base_ws: str, proto: str, n: int) -> dict[str, Any]:
    """Scenario A: everyone online, messages sent one by one."""
    tag = uuid.uuid4().hex[:6]
    async with BenchClient(base_ws, f"rel-a-{proto}-{tag}") as alice, \
               BenchClient(base_ws, f"rel-b-{proto}-{tag}") as bob:
        for i in range(1, n + 1):
            await alice.send_chat(proto, bob.name, str(i), f"{tag}-{i}", i)
        return analyze(await bob.collect_chats(n), n)


async def reliability_offline(base_ws: str, proto: str, n: int) -> dict[str, Any]:
    """Scenario B: recipient offline while messages are sent; it reconnects, and the
    sender retransmits the first fifth (as the real client's outbox does)."""
    tag = uuid.uuid4().hex[:6]
    bob_name = f"rel-b-{proto}-{tag}"
    async with BenchClient(base_ws, f"rel-a-{proto}-{tag}") as alice:
        for i in range(1, n + 1):
            await alice.send_chat(proto, bob_name, str(i), f"{tag}-{i}", i)
        await asyncio.sleep(0.3)
        async with BenchClient(base_ws, bob_name) as bob:
            for i in range(1, n // 5 + 1):  # retransmit storm
                await alice.send_chat(proto, bob_name, str(i), f"{tag}-{i}", i)
            return analyze(await bob.collect_chats(n), n)


# ------------------------------------------------------------ server control

def start_server(port: int) -> subprocess.Popen:
    """Launch uvicorn on `port` and wait until /api/metrics answers.

    The server logs one line per message. Its output goes to a file, not a pipe:
    a pipe that nobody reads fills up during a long run and freezes the server.
    """
    log_path = Path(tempfile.gettempdir()) / f"relay-bench-{port}.log"
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server.main:app", "--host", "127.0.0.1",
             "--port", str(port), "--log-level", "warning"],
            stdout=log, stderr=subprocess.STDOUT,
        )
    for _ in range(80):
        if proc.poll() is not None:
            raise RuntimeError(f"Server exited early: {log_path.read_text(errors='replace')}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/metrics", timeout=1):
                return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("Server failed to start")


async def run_live(base_ws: str, args: argparse.Namespace) -> list[str]:
    """Run latency, throughput and reliability experiments; return report sections."""
    out: list[str] = []
    rows = []
    for size in args.sizes:
        for proto in "AB":
            s = await bench_latency(base_ws, proto, args.messages, size)
            rows.append([f"{size} chars", f"Protocol {proto}", int(s["n"]), f"{s['mean']:.2f}",
                         f"{s['median']:.2f}", f"{s['p95']:.2f}", f"{s['min']:.2f}",
                         f"{s['max']:.2f}", f"{s['stdev']:.2f}"])
    out.append("### 2a. Latency (ms, sender -> server -> receiver, sequential sends)\n\n" + table(
        ["Message size", "Protocol", "Samples", "Mean", "Median", "p95", "Min", "Max", "Std dev"], rows))

    rows = []
    for proto in "AB":
        rate, got = await bench_burst(base_ws, proto, args.burst, 100)
        rows.append([f"Protocol {proto}", args.burst, got, f"{rate:.0f}"])
    out.append("### 2b. Burst throughput (100-char messages, sent back-to-back)\n\n" + table(
        ["Protocol", "Sent", "Received", "Messages/sec"], rows))

    rows = []
    for scenario, fn in (("A: all online", reliability_online),
                         ("B: recipient offline, reconnects, sender retransmits", reliability_offline)):
        for proto in "AB":
            r = await fn(base_ws, proto, args.reliability)
            rows.append([scenario, f"Protocol {proto}", args.reliability, r["received"],
                         r["lost"], r["dup"], "yes" if r["ordered"] else "NO"])
    out.append("### 3. Reliability (numbered messages)\n\n" + table(
        ["Scenario", "Protocol", "Sent", "Received", "Lost", "Duplicates", "In order"], rows))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Protocol A vs B benchmarks")
    parser.add_argument("--url", help="attach to an already running server, e.g. http://192.168.1.10:8000")
    parser.add_argument("--port", type=int, default=18082, help="port for the self-started server")
    parser.add_argument("--iterations", type=int, default=5000, help="codec loop iterations")
    parser.add_argument("--messages", type=int, default=100, help="latency samples per row")
    parser.add_argument("--burst", type=int, default=200, help="messages in the burst test")
    parser.add_argument("--reliability", type=int, default=50, help="numbered messages per scenario")
    parser.add_argument("--sizes", type=int, nargs="+", default=[20, 500, 3000], help="latency message sizes")
    parser.add_argument("--skip-live", action="store_true", help="only run the offline codec benchmark")
    parser.add_argument("--out", help="also write the report to this Markdown file")
    args = parser.parse_args()

    report = ["# Protocol A vs Protocol B benchmark results", "",
              "### 1. Codec: wire size and CPU cost per message\n\n" + bench_codec(args.iterations)]

    if not args.skip_live:
        proc = None
        if args.url:
            base_ws = args.url.rstrip("/").replace("https://", "wss://").replace("http://", "ws://")
        else:
            proc = start_server(args.port)
            base_ws = f"ws://127.0.0.1:{args.port}"
        try:
            report += asyncio.run(run_live(base_ws, args))
        finally:
            if proc:
                proc.terminate()
                proc.wait(timeout=5)

    text = "\n\n".join(report) + "\n"
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Saved to {args.out}")


if __name__ == "__main__":
    main()
