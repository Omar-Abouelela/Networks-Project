"""Tests for server/groups.py (Member 4). Run from the project root:

    python -m tests.test_groups
"""

from __future__ import annotations

import asyncio
from typing import Any

from server.connection_manager import ConnectionManager
from server.groups import GroupManager


class FakeWebSocket:
    """Minimal stand-in for a FastAPI WebSocket that records what it was sent."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def accept(self) -> None:
        pass

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        pass

    def of_type(self, msg_type: str) -> list[dict[str, Any]]:
        """Return only the received messages with this type."""
        return [m for m in self.sent if m.get("type") == msg_type]


async def make_world(online: list[str]) -> tuple[ConnectionManager, GroupManager, dict[str, FakeWebSocket]]:
    """Build a manager + group manager with the given clients connected."""
    cm = ConnectionManager()
    gm = GroupManager(cm)
    sockets = {name: FakeWebSocket() for name in online}
    for name, ws in sockets.items():
        await cm.connect(name, ws)  # type: ignore[arg-type]
    return cm, gm, sockets


async def test_group_needs_three_members() -> None:
    _, gm, ws = await make_world(["a", "b"])
    await gm.handle("a", {"type": "group_create", "group": "g", "members": ["b"]})
    assert ws["a"].of_type("group_error"), "2-member group must be rejected"
    assert gm.members_of("g") == []


async def test_create_and_live_delivery() -> None:
    _, gm, ws = await make_world(["a", "b", "c"])
    await gm.handle("a", {"type": "group_create", "group": "g", "members": ["b", "c"]})
    assert all(ws[n].of_type("group_created") for n in "abc")

    await gm.handle("a", {"type": "group_chat", "group": "g", "id": "m1", "seq": 1, "ciphertext": "xx"})
    assert len(ws["b"].of_type("group_chat")) == 1
    assert len(ws["c"].of_type("group_chat")) == 1
    assert ws["a"].of_type("group_chat") == [], "sender must not get own message back"
    ack = ws["a"].of_type("ack")[0]
    assert ack["group_seq"] == 1 and sorted(ack["delivered_to"]) == ["b", "c"]


async def test_offline_member_catches_up_in_order() -> None:
    cm, gm, ws = await make_world(["a", "b"])
    # c is offline when the group is created and when messages are sent
    await gm.handle("a", {"type": "group_create", "group": "g", "members": ["b", "c"]})
    for i in range(1, 4):
        await gm.handle("a", {"type": "group_chat", "group": "g", "id": f"m{i}", "seq": i, "ciphertext": f"c{i}"})
    assert gm._cursor["g"]["c"] == 0

    ws["c"] = FakeWebSocket()
    await cm.connect("c", ws["c"])  # type: ignore[arg-type]
    await gm.sync_member("c")
    got = ws["c"].of_type("group_chat")
    assert [m["ciphertext"] for m in got] == ["c1", "c2", "c3"], "must arrive in order"
    assert ws["c"].of_type("group_list")

    # reconnecting again must not replay anything (no duplication)
    await gm.sync_member("c")
    assert len(ws["c"].of_type("group_chat")) == 3


async def test_retransmit_is_deduplicated() -> None:
    _, gm, ws = await make_world(["a", "b", "c"])
    await gm.handle("a", {"type": "group_create", "group": "g", "members": ["b", "c"]})
    msg = {"type": "group_chat", "group": "g", "id": "same", "seq": 1, "ciphertext": "xx"}
    await gm.handle("a", msg)
    await gm.handle("a", msg)
    assert len(ws["b"].of_type("group_chat")) == 1
    assert len(ws["a"].of_type("ack")) == 2, "a retransmit is re-ACKed so the sender stops retrying"


async def test_isolation() -> None:
    _, gm, ws = await make_world(["a", "b", "c", "x"])
    await gm.handle("a", {"type": "group_create", "group": "g", "members": ["b", "c"]})
    await gm.handle("a", {"type": "group_chat", "group": "g", "id": "m1", "seq": 1, "ciphertext": "xx"})
    assert ws["x"].of_type("group_chat") == [], "non-members get nothing"
    await gm.handle("x", {"type": "group_chat", "group": "g", "id": "m2", "seq": 1, "ciphertext": "yy"})
    assert ws["x"].of_type("group_error"), "non-members cannot post"
    assert len(ws["a"].of_type("group_chat")) == 0
    # 1-to-1 messages are not ours
    assert await gm.handle("a", {"type": "chat", "to": "b"}) is False


async def test_group_sync_recovers_messages_lost_in_a_dead_socket() -> None:
    cm, gm, ws = await make_world(["a", "b", "c"])
    await gm.handle("a", {"type": "group_create", "group": "g", "members": ["b", "c"]})
    for i in (1, 2):
        await gm.handle("a", {"type": "group_chat", "group": "g", "id": f"m{i}", "seq": i, "ciphertext": f"c{i}"})
    # The server believes c got both, but the phone (airplane mode) only holds #1.
    assert gm._cursor["g"]["c"] == 2
    ws["c"] = FakeWebSocket()
    await cm.connect("c", ws["c"])  # type: ignore[arg-type]
    assert await gm.handle("c", {"type": "group_sync", "groups": {"g": 1}}) is True
    assert [m["ciphertext"] for m in ws["c"].of_type("group_chat")] == ["c2"]
    # A client claiming more than exists is clamped: nothing is replayed.
    await gm.handle("c", {"type": "group_sync", "groups": {"g": 99}})
    assert len(ws["c"].of_type("group_chat")) == 1
    # A phone with nothing stored gets the full history back.
    await gm.handle("c", {"type": "group_sync", "groups": {}})
    assert [m["ciphertext"] for m in ws["c"].of_type("group_chat")][-2:] == ["c1", "c2"]


async def main() -> None:
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for t in tests:
        await t()
        print(f"PASS  {t.__name__}")
    print(f"\nAll {len(tests)} group tests passed.")


if __name__ == "__main__":
    asyncio.run(main())
