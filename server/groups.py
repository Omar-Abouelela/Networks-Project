"""Group chat backend (Member 4).

Responsibilities:
  * Keep a registry of groups (each needs 3+ members).
  * Route a group message to every online member except the sender.
  * Store messages so members who were offline receive them on reconnect.
  * Stay isolated from 1-to-1 chat: group traffic uses its own message types
    ("group_create", "group_chat", "group_sync") and a "group" field
    instead of the 1-to-1 "to" field.
  * Resume from what the CLIENT says it holds ("group_sync"), so a message that
    was "sent" into a half-dead socket (airplane mode) is replayed, not lost.

When a sender enables encryption, only ciphertext is stored or forwarded.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from server.connection_manager import ConnectionManager

logger = logging.getLogger("csen503.groups")

MIN_GROUP_SIZE = 3


class GroupManager:
    """In-memory group registry, message history and per-member delivery cursors."""

    def __init__(
        self, manager: ConnectionManager,
        send_event: Callable[[str, dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> None:
        """Keep a reference to the ConnectionManager so we can send to clients."""
        self._manager = manager
        self._send_event = send_event or manager.send_json
        self._delivery_locks: dict[tuple[str, str], asyncio.Lock] = {}
        # group_id -> ordered list of member client_ids
        self._members: dict[str, list[str]] = {}
        # group_id -> every message in order; list index + 1 == group_seq
        self._history: dict[str, list[dict[str, Any]]] = {}
        # group_id -> member -> highest group_seq already delivered to that member
        self._cursor: dict[str, dict[str, int]] = {}
        # group_id -> (sender, client message id) pairs already stored (dedup)
        self._seen: dict[str, dict[tuple[str, str], int]] = {}

    # ------------------------------------------------------------------ groups

    def create_group(self, group_id: str, members: list[str]) -> None:
        """Create a group; raise ValueError if invalid or already existing."""
        unique = list(dict.fromkeys(members))  # drop duplicates, keep order
        if not group_id:
            raise ValueError("group id is required")
        if group_id in self._members:
            raise ValueError(f"group '{group_id}' already exists")
        if len(unique) < MIN_GROUP_SIZE:
            raise ValueError(f"a group needs at least {MIN_GROUP_SIZE} members")
        self._members[group_id] = unique
        self._history[group_id] = []
        self._cursor[group_id] = {m: 0 for m in unique}
        self._seen[group_id] = {}
        logger.info("Group created: %s members=%s", group_id, unique)

    def groups_for(self, client_id: str) -> list[str]:
        """Return the ids of all groups this client belongs to."""
        return [g for g, members in self._members.items() if client_id in members]

    def members_of(self, group_id: str) -> list[str]:
        """Return the members of a group (empty list if it does not exist)."""
        return list(self._members.get(group_id, []))

    # ------------------------------------------------------------- message flow

    async def handle(self, sender: str, data: dict[str, Any]) -> bool:
        """Handle a group-related message. Return True if it was a group message."""
        msg_type = data.get("type")
        if msg_type == "group_create":
            await self._handle_create(sender, data)
            return True
        if msg_type == "group_chat":
            await self._handle_chat(sender, data)
            return True
        if msg_type == "group_sync":
            await self._handle_sync(sender, data)
            return True
        return False

    async def _handle_create(self, sender: str, data: dict[str, Any]) -> None:
        """Create a group from {"group": id, "members": [...]}; creator is auto-added."""
        group_id = str(data.get("group", ""))
        members = [str(m) for m in data.get("members", [])]
        if sender not in members:
            members.append(sender)
        try:
            self.create_group(group_id, members)
        except ValueError as exc:
            await self._send_event(
                sender, {"type": "group_error", "group": group_id, "error": str(exc)}
            )
            return
        notice = {"type": "group_created", "group": group_id, "members": self._members[group_id]}
        for member in self._members[group_id]:
            await self._send_event(member, notice)

    async def _handle_chat(self, sender: str, data: dict[str, Any]) -> None:
        """Store a group message, deliver it to online members, ACK the sender."""
        group_id = str(data.get("group", ""))
        msg_id = str(data.get("id", ""))

        if sender not in self._members.get(group_id, []):
            await self._send_event(
                sender,
                {"type": "group_error", "group": group_id, "error": "not a member of this group"},
            )
            return

        # Deduplication: a retransmitted message gets re-ACKed but not stored again.
        key = (sender, msg_id)
        if msg_id and key in self._seen[group_id]:
            await self._send_ack(sender, data, self._seen[group_id][key])
            return

        history = self._history[group_id]
        group_seq = len(history) + 1
        message = {**data, "from": sender, "group_seq": group_seq}
        history.append(message)
        # Never include message contents in server logs.
        logger.info(
            "[group] %s -> %s #%d",
            sender, group_id, group_seq,
        )
        if msg_id:
            self._seen[group_id][key] = group_seq
        # The sender already has their own message, so mark it delivered to them.
        self._cursor[group_id][sender] = max(self._cursor[group_id][sender], group_seq)

        for member in self._members[group_id]:
            if member != sender:
                await self._deliver_pending(group_id, member)

        await self._send_ack(sender, data, group_seq)

    async def _send_ack(self, sender: str, data: dict[str, Any], group_seq: int) -> None:
        """Tell the sender the server stored the message."""
        group_id = str(data.get("group", ""))
        delivered_to = [
            m for m in self._members[group_id]
            if m != sender and self._cursor[group_id][m] >= group_seq
        ]
        await self._send_event(
            sender,
            {
                "type": "ack",
                "id": data.get("id"),
                "seq": data.get("seq"),
                "group": group_id,
                "group_seq": group_seq,
                "delivered_to": delivered_to,
            },
        )

    # -------------------------------------------------------------- offline sync

    async def _deliver_pending(
        self, group_id: str, member: str, resume_from: int | None = None
    ) -> int:
        """Send a member every stored message they have not received. Return count.

        ``resume_from`` is the highest group_seq the *client* says it holds with no
        gaps. The server's own cursor can run ahead of reality (a send into a dead
        socket "succeeds"), so on a group_sync the cursor is reset to the client's
        number. Replaying something the client already has is harmless: the client
        drops repeated message ids.
        """
        if not self._manager.is_online(member):
            return 0
        sent = 0
        history = self._history[group_id]
        lock = self._delivery_locks.setdefault((group_id, member), asyncio.Lock())
        async with lock:
            if resume_from is not None:
                self._cursor[group_id][member] = max(0, min(resume_from, len(history)))
            while self._cursor[group_id][member] < len(history):
                next_index = self._cursor[group_id][member]
                message = history[next_index]
                if message["from"] != member:
                    if not await self._send_event(member, message):
                        break
                    sent += 1
                self._cursor[group_id][member] = next_index + 1
        return sent

    async def _handle_sync(self, client_id: str, data: dict[str, Any]) -> None:
        """Replay from what the client holds: {"type": "group_sync", "groups": {"g1": 12}}.

        Groups the client does not list are replayed from the start, which also
        restores the full history on a phone that cleared its browser storage.
        """
        resume = data.get("groups")
        if not isinstance(resume, dict):
            resume = {}
        for group_id in self.groups_for(client_id):
            last = resume.get(group_id, 0)
            if isinstance(last, bool) or not isinstance(last, int):
                last = 0
            count = await self._deliver_pending(group_id, client_id, resume_from=last)
            if count:
                logger.info("Resynced %d group messages to %s (%s) from #%d",
                            count, client_id, group_id, last)

    async def sync_member(self, client_id: str) -> None:
        """Call when a client connects: announce its groups and replay missed messages."""
        group_ids = self.groups_for(client_id)
        if not group_ids:
            return
        await self._send_event(
            client_id,
            {
                "type": "group_list",
                "groups": [{"group": g, "members": self._members[g]} for g in group_ids],
            },
        )
        for group_id in group_ids:
            count = await self._deliver_pending(group_id, client_id)
            if count:
                logger.info("Synced %d missed group messages to %s (%s)", count, client_id, group_id)
