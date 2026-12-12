"""Tests for protocols/ (Member 2). Run from the project root:

    python -m tests.test_protocols
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from protocols import ProtocolA, ProtocolB, ProtocolError, detect_protocol
from protocols.reliability import ReliabilityLayer, SeqStatus, SequenceTracker
from server.connection_manager import ConnectionManager

SPECIAL = 'line1\nline2\t"quotes"|{braces}|\\ مرحبا 😀 PB1|x|'


class FakeWebSocket:
    """Records everything the server sends to a client (JSON and raw text)."""

    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def accept(self) -> None: pass
    async def close(self, code: int = 1000, reason: str = "") -> None: pass
    async def send_json(self, payload: dict[str, Any]) -> None: self.sent.append(payload)
    async def send_text(self, text: str) -> None: self.sent.append(text)

    def of_type(self, t: str) -> list[dict[str, Any]]:
        return [m for m in self.sent if isinstance(m, dict) and m.get("type") == t]


async def world(online: list[str]):
    cm = ConnectionManager()
    layer = ReliabilityLayer(cm)
    socks = {n: FakeWebSocket() for n in online}
    for n, ws in socks.items():
        await cm.connect(n, ws)  # type: ignore[arg-type]
    return cm, layer, socks


async def decoded(layer: ReliabilityLayer, client: str, raw: str) -> dict[str, Any]:
    """Decode a frame that must be accepted (fails the test if the layer rejects it)."""
    msg = await layer.decode(client, raw)
    assert msg is not None, f"frame was unexpectedly rejected: {raw!r}"
    return msg


def proto_name(raw: str) -> str:
    """Name of the protocol detected for a raw frame."""
    proto = detect_protocol(raw)
    assert proto is not None, f"no protocol detected for {raw!r}"
    return proto.name


def chat(to: str, i: int, payload: str = "hi", proto: str = "protocol_a") -> dict[str, Any]:
    return {"type": "chat", "id": f"m{i}", "seq": i, "to": to, "payload": payload,
            "protocol": proto, "client_ts": 1700000000000 + i}


# ---------------------------------------------------------------- codecs

async def test_protocol_a_roundtrip() -> None:
    a = ProtocolA()
    msg = chat("bob", 1, SPECIAL)
    assert a.decode(a.encode(msg))["payload"] == SPECIAL
    for bad in ["not json", "[1,2]", '{"type":"chat","payload":"x"}']:
        try:
            a.decode(bad)
        except ProtocolError:
            continue
        raise AssertionError(f"should reject {bad!r}")


async def test_protocol_b_special_characters() -> None:
    b = ProtocolB()
    for body in [SPECIAL, "", "|||", "\n", "a|b|c|d|e|f|g|h|i|j"]:
        frame = b.encode({**chat("bob", 1, body), "from": "al|ice"})
        out = b.decode(frame)
        assert out["payload"] == body and out["to"] == "bob" and out["from"] == "al|ice", body
        assert out["seq"] == 1 and out["id"] == "m1"


async def test_protocol_b_encrypted_and_control_frames() -> None:
    b = ProtocolB()
    enc = {"type": "chat", "id": "e1", "seq": 2, "to": "bob", "ciphertext": "QUJD+/=", "iv": "aXY="}
    out = b.decode(b.encode(enc))
    assert out["ciphertext"] == "QUJD+/=" and out["iv"] == "aXY=" and "payload" not in out
    ack = {"type": "ack", "id": "m1", "seq": 1, "delivered_live": True}
    out = b.decode(b.encode(ack))
    assert out["delivered_live"] is True and out["id"] == "m1"


async def test_protocol_b_group_control_frame() -> None:
    b = ProtocolB()
    create = {"type": "group_create", "group": "team", "members": ["a", "b", "c"]}
    out = b.decode(b.encode(create))
    assert out["group"] == "team" and out["members"] == ["a", "b", "c"]
    gchat = {"type": "group_chat", "id": "g1", "seq": 1, "group": "team", "payload": SPECIAL}
    out = b.decode(b.encode(gchat))
    assert out["group"] == "team" and out["payload"] == SPECIAL


async def test_protocol_b_rejects_corruption() -> None:
    b = ProtocolB()
    frame = b.encode(chat("bob", 1, "hello world"))
    for bad in [frame[:-3], frame + "x", "PB1|chat|x", frame.replace("|11|", "|abc|")]:
        try:
            b.decode(bad)
        except ProtocolError:
            continue
        raise AssertionError(f"should reject {bad!r}")


async def test_detect_protocol() -> None:
    assert proto_name('{"a":1}') == "protocol_a"
    assert proto_name("PB1|chat|") == "protocol_b"
    assert detect_protocol("garbage") is None


async def test_sequence_tracker() -> None:
    t = SequenceTracker()
    assert t.check("a", "c", 1) is SeqStatus.IN_ORDER
    assert t.check("a", "c", 3) is SeqStatus.GAP
    assert t.check("a", "c", 3) is SeqStatus.DUPLICATE
    assert t.check("a", "c", 2) is SeqStatus.IN_ORDER  # fills the gap
    assert t.check("a", "c", 3) is SeqStatus.DUPLICATE
    assert t.check("a", "c", None) is SeqStatus.NONE


# ------------------------------------------------------------ reliability

async def test_live_delivery_and_ack() -> None:
    _, layer, ws = await world(["alice", "bob"])
    msg = await decoded(layer, "alice", json.dumps(chat("bob", 1, SPECIAL)))
    res = await layer.route_direct("alice", msg)
    assert res and res.delivered_live
    assert ws["bob"].sent[0]["payload"] == SPECIAL and ws["bob"].sent[0]["from"] == "alice"
    ack = ws["alice"].of_type("ack")[0]
    assert ack["delivered_live"] is True and ack["id"] == "m1" and ack["seq"] == 1


async def test_offline_queue_flushes_in_order() -> None:
    cm, layer, ws = await world(["alice"])
    for i in range(1, 4):
        msg = await decoded(layer, "alice", json.dumps(chat("bob", i, f"p{i}")))
        res = await layer.route_direct("alice", msg)
        assert res and not res.delivered_live
    assert layer.stats()["queued_messages"] == 3
    assert [a["delivered_live"] for a in ws["alice"].of_type("ack")] == [False] * 3

    ws["bob"] = FakeWebSocket()
    await cm.connect("bob", ws["bob"])  # type: ignore[arg-type]
    await layer.on_connect("bob")
    assert [m["payload"] for m in ws["bob"].sent] == ["p1", "p2", "p3"]
    delivered = [a for a in ws["alice"].of_type("ack") if a["delivered_live"]]
    assert [a["id"] for a in delivered] == ["m1", "m2", "m3"], "sender is told once delivered"
    assert layer.stats()["queued_messages"] == 0
    for i in range(1, 4):
        await layer.on_receipt("bob", f"m{i}")  # bob's browser confirms each one
    assert layer.stats()["unconfirmed_messages"] == 0
    await layer.on_connect("bob")
    assert len(ws["bob"].sent) == 3, "no replay on a second sync once confirmed"


async def test_receipt_confirms_to_sender() -> None:
    _, layer, ws = await world(["alice", "bob"])
    await layer.route_direct("alice", await layer.decode("alice", json.dumps(chat("bob", 1)))) # type: ignore
    assert layer.stats()["unconfirmed_messages"] == 1
    receipt = await layer.decode("bob", json.dumps({"type": "received", "id": "m1"}))
    assert receipt == {"type": "received", "id": "m1", "protocol": "protocol_a"}
    await layer.on_receipt("bob", receipt["id"]) # type: ignore
    acks = ws["alice"].of_type("ack")
    assert acks[-1]["confirmed"] is True and acks[-1]["id"] == "m1"
    assert layer.stats()["unconfirmed_messages"] == 0
    await layer.on_receipt("bob", "m1")  # a repeated receipt is harmless
    assert len(ws["alice"].of_type("ack")) == 2
    # Receipts also work in Protocol B (id travels in the header).
    frame = ProtocolB().encode({"type": "received", "id": "m9"})
    assert (await layer.decode("bob", frame))["id"] == "m9" # type: ignore


async def test_airplane_mode_dead_socket_is_resent() -> None:
    """A phone in airplane mode cannot close its socket, so sends into it 'succeed'.

    Nothing reaches the phone, so it never confirms; on reconnect the server must
    resend everything unconfirmed, in order, and nothing twice once confirmed.
    """
    cm, layer, ws = await world(["alice", "bob"])
    for i in range(1, 4):  # written into bob's (secretly dead) socket
        res = await layer.route_direct("alice", await layer.decode("alice", json.dumps(chat("bob", i, f"p{i}")))) # type: ignore
        assert res and res.delivered_live
    assert layer.stats()["unconfirmed_messages"] == 3

    new_bob = FakeWebSocket()  # bob comes back on a fresh connection
    await cm.connect("bob", new_bob)  # type: ignore[arg-type]
    await layer.on_connect("bob")
    assert [m["payload"] for m in new_bob.sent] == ["p1", "p2", "p3"], "lost messages resent in order"
    for i in range(1, 4):
        await layer.on_receipt("bob", f"m{i}")
    confirmed = [a["id"] for a in ws["alice"].of_type("ack") if a.get("confirmed")]
    assert confirmed == ["m1", "m2", "m3"], "sender sees Delivered only after bob confirms"
    await layer.on_connect("bob")
    assert len(new_bob.sent) == 3, "confirmed messages are not resent"


async def test_message_arriving_during_connect_is_not_resent() -> None:
    """Regression: a message that reaches a client between connect and on_connect().

    The server registers the socket first and replays missed messages a moment later.
    A message pushed in that gap is already on the new socket, so the replay must not
    send it a second time (it used to: duplicates showed up on raw sockets).
    """
    _, layer, ws = await world(["alice", "bob"])  # bob is registered, on_connect not run yet
    await layer.route_direct("alice", await decoded(layer, "alice", json.dumps(chat("bob", 1, "p1"))))
    assert [m["payload"] for m in ws["bob"].sent] == ["p1"]
    await layer.on_connect("bob")
    assert [m["payload"] for m in ws["bob"].sent] == ["p1"], "must not be delivered twice"
    assert layer.stats()["unconfirmed_messages"] == 1, "still waiting for bob's receipt"


async def test_reconnect_resends_old_messages_but_not_new_ones_twice() -> None:
    """Old messages (dead socket) are replayed once; one that arrived during connect is not."""
    cm, layer, ws = await world(["alice", "bob"])
    await layer.route_direct("alice", await decoded(layer, "alice", json.dumps(chat("bob", 1, "p1"))))  # dead socket
    new_bob = FakeWebSocket()
    await cm.connect("bob", new_bob)  # type: ignore[arg-type]
    await layer.route_direct("alice", await decoded(layer, "alice", json.dumps(chat("bob", 2, "p2"))))  # during connect
    await layer.on_connect("bob")
    got = sorted(m["payload"] for m in new_bob.sent)
    assert got == ["p1", "p2"], f"each message exactly once, got {got}"


async def test_retransmit_is_deduplicated() -> None:
    _, layer, ws = await world(["alice", "bob"])
    raw = json.dumps(chat("bob", 1))
    await layer.route_direct("alice", await decoded(layer, "alice", raw))
    res = await layer.route_direct("alice", await decoded(layer, "alice", raw))
    assert res and res.duplicate
    assert len(ws["bob"].sent) == 1, "bob must get it exactly once"
    acks = ws["alice"].of_type("ack")
    assert len(acks) == 2 and acks[1]["duplicate"] is True and acks[1]["delivered_live"] is True


async def test_cross_protocol_translation() -> None:
    _, layer, ws = await world(["alice", "bob", "carol"])
    layer.set_protocol_hint("carol", "b")
    frame_b = ProtocolB().encode(chat("bob", 1, SPECIAL, "protocol_b"))
    msg = await decoded(layer, "alice", frame_b)
    await layer.route_direct("alice", msg)
    assert ws["bob"].sent[0]["payload"] == SPECIAL, "B sender -> A (JSON) recipient"
    assert isinstance(ws["alice"].sent[0], str) and ws["alice"].sent[0].startswith("PB1|ack|"), \
        "ACK goes back in the sender's own protocol"
    await layer.route_direct("bob", await decoded(layer, "bob", json.dumps(chat("carol", 1, SPECIAL))))
    got = ProtocolB().decode(ws["carol"].sent[0])
    assert got["payload"] == SPECIAL and got["from"] == "bob", "A sender -> B recipient"


async def test_bad_frames_and_spoofing() -> None:
    _, layer, ws = await world(["alice", "bob"])
    assert await layer.decode("alice", "garbage") is None
    assert await layer.decode("alice", "PB1|chat|truncated") is None
    assert len(ws["alice"].of_type("error")) == 2
    spoof = {**chat("bob", 1), "from": "mallory"}
    msg = await decoded(layer, "alice", json.dumps(spoof))
    await layer.route_direct("alice", msg)
    assert ws["bob"].sent[0]["from"] == "alice"


async def main() -> None:
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for t in tests:
        await t()
        print(f"PASS  {t.__name__}")
    print(f"\nAll {len(tests)} protocol/reliability tests passed.")


if __name__ == "__main__":
    asyncio.run(main())