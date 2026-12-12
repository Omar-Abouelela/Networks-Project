"""Measure both chat wire formats against a fresh local Relay server."""

import argparse
import asyncio
import json
import math
import socket
import statistics
import time
from contextlib import asynccontextmanager

import websockets

from protocols import get_protocol
from tests.test_server_core import _start_server


@asynccontextmanager
async def peer(base, name, protocol):
    codec = get_protocol(protocol)
    async with websockets.connect(f"{base}/{name}?protocol={codec.name}") as ws:
        async def send(event):
            await ws.send(codec.encode(event))

        async def receive(kind, timeout=5):
            async with asyncio.timeout(timeout):
                while True:
                    raw = await ws.recv()
                    # Presence and transport heartbeats use the shared JSON format.
                    incoming = (get_protocol("protocol_b") if raw.startswith("PB1|") else get_protocol("protocol_a")).decode(raw)
                    if incoming["type"] == "ping":
                        await send({"type": "pong"})
                    elif incoming["type"] == "error":
                        raise AssertionError(incoming)
                    elif incoming["type"] == "ack" and incoming.get("confirmed"):
                        continue  # second ack (recipient confirmed); timings use the first
                    elif incoming["type"] == kind:
                        assert codec.matches(raw), (codec.name, raw[:12])
                        if kind == "chat":  # confirm receipt, like the browser client
                            await send({"type": "received", "id": incoming["id"]})
                        return incoming

        yield send, receive


async def measure(base, protocol, count):
    prefix = "json" if protocol == "protocol_a" else "pb"
    sender, recipient = f"{prefix}-sender", f"{prefix}-recipient"
    sample = 'line1\nline2\t"quotes"|{braces}\\ \u0645\u0631\u062d\u0628\u0627 \U0001f44b  '

    def event(seq):
        return {"type": "chat", "to": recipient, "id": f"m{seq}", "seq": seq, "payload": sample}

    def check(message, seq):
        assert (message["seq"], message["from"], message["payload"]) == (seq, sender, sample), message

    async with peer(base, sender, protocol) as (send, reply):
        async with peer(base, recipient, protocol) as (_, read):
            delay = []
            for seq in range(1, count + 1):
                start = time.perf_counter()
                await send(event(seq))
                check(await read("chat"), seq)
                delay.append((time.perf_counter() - start) * 1000)
                assert (await reply("ack"))["delivered_live"]
            burst = range(count + 1, count * 2 + 1)
            start = time.perf_counter()
            for seq in burst:
                await send(event(seq))
            for seq in burst:
                check(await read("chat"), seq)
            burst_rate = count / (time.perf_counter() - start)
            for _ in burst:
                assert (await reply("ack"))["delivered_live"]

        # Wait for the server to see the clean socket close before queuing traffic.
        await asyncio.sleep(.15)
        offline = range(count * 2 + 1, count * 2 + 4)
        for seq in offline:
            await send(event(seq))
            assert not (await reply("ack"))["delivered_live"]
        await send(event(offline.start))
        assert (await reply("ack"))["duplicate"]
        start = time.perf_counter()
        async with peer(base, recipient, protocol) as (_, read):
            for seq in offline:
                check(await read("chat"), seq)
            replay_ms = (time.perf_counter() - start) * 1000
            try:
                extra = await read("chat", timeout=.2)
            except TimeoutError:
                pass
            else:
                raise AssertionError(f"Repeated message: {extra['id']}")

    return {"protocol": protocol, "samples": count, "body_bytes": len(sample.encode("utf-8")),
            "median_delivery_ms": round(statistics.median(delay), 2),
            "p95_delivery_ms": round(sorted(delay)[math.ceil(count * .95) - 1], 2),
            "burst_messages_per_sec": round(burst_rate, 1), "burst_delivered": count,
            "offline_replay_ms": round(replay_ms, 2), "offline_delivered_once": len(offline)}


async def run(port, count):
    base = f"ws://127.0.0.1:{port}/ws"
    return [await measure(base, protocol, count) for protocol in ("protocol_a", "protocol_b")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=60, help="messages per protocol in each online phase")
    args = parser.parse_args()
    if args.count < 10:
        parser.error("use at least 10 messages")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    # A long run would otherwise fill the subprocess's unread log pipe.
    proc = _start_server(port, capture_logs=False)
    try:
        print(json.dumps(asyncio.run(run(port, args.count)), indent=2))
    finally:
        proc.terminate()
        proc.wait(timeout=5)


if __name__ == "__main__":
    main()
