"""Reliability layer: sequence numbers, ACKs, deduplication, offline sync (Member 2).

Sits between the WebSocket loop in server/main.py and the ConnectionManager:

  raw frame --decode--> normalized dict --route_direct--> recipient (live or queued)
                                                     \\--> ACK back to sender

Guarantees for 1-to-1 chat:
  * Every message is ACKed (``delivered_live`` says whether the recipient got it now).
  * Retransmissions (same sender + id) are never delivered twice; they are re-ACKed.
  * Messages for offline users are queued and delivered IN ORDER on reconnect, and
    the original sender is told "delivered" once that happens.
  * A message pushed onto a socket is kept as "unconfirmed" until the recipient's
    browser answers with a ``received`` receipt. A phone that enters airplane mode
    cannot close its TCP connection, so for a few seconds the server still writes
    into a dead socket and the write "succeeds". Without receipts those messages
    would be lost; with them, everything unconfirmed is resent on reconnect (the
    client drops ids it already has and simply re-sends the receipt).
  * A message arriving in Protocol B is translated for a Protocol A recipient (and
    vice versa), because the server always works on the normalized dict.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from typing import Any

from protocols import DEFAULT_PROTOCOL, PROTOCOLS, ProtocolError, detect_protocol, get_protocol
from server.connection_manager import ConnectionManager

logger = logging.getLogger("csen503.reliability")


# --------------------------------------------------------------- deduplication

class Deduplicator:
    """Remembers (sender, message id) pairs so retransmissions are dropped."""

    def __init__(self, capacity: int = 50_000) -> None:
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._capacity = capacity

    def is_duplicate(self, sender: str, msg_id: str) -> bool:
        """True if this exact message was already accepted."""
        return (sender, msg_id) in self._seen

    def remember(self, sender: str, msg_id: str) -> None:
        """Record an accepted message; evict the oldest entries beyond capacity."""
        self._seen[(sender, msg_id)] = None
        while len(self._seen) > self._capacity:
            self._seen.popitem(last=False)


# ------------------------------------------------------------ sequence numbers

class SeqStatus(str, Enum):
    """Result of checking a message's sequence number."""

    IN_ORDER = "in_order"
    GAP = "gap"              # a lower seq is still missing (message arrived early)
    DUPLICATE = "duplicate"  # this seq was already received
    NONE = "none"            # message had no usable seq


class SequenceTracker:
    """Per (sender, conversation) sequence tracking.

    Used for diagnostics (gap / reorder detection). The authoritative duplicate
    check is the message *id*, because a client that clears its browser storage
    legitimately restarts its sequence at 1.
    """

    def __init__(self) -> None:
        self._next: dict[tuple[str, str], int] = {}
        self._early: dict[tuple[str, str], set[int]] = {}

    def check(self, sender: str, conversation: str, seq: Any) -> SeqStatus:
        """Classify ``seq`` and update the expected-next counter."""
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
            return SeqStatus.NONE
        key = (sender, conversation)
        nxt = self._next.get(key, 1)
        early = self._early.setdefault(key, set())
        if seq < nxt or seq in early:
            return SeqStatus.DUPLICATE
        if seq == nxt:
            nxt += 1
            while nxt in early:
                early.discard(nxt)
                nxt += 1
            self._next[key] = nxt
            return SeqStatus.IN_ORDER
        early.add(seq)
        self._next[key] = nxt
        return SeqStatus.GAP


# ---------------------------------------------------------------- offline queue

@dataclass
class QueuedMessage:
    """A message waiting for an offline recipient, or pushed and awaiting its receipt."""

    msg_id: str
    sender: str
    recipient: str
    message: dict[str, Any]
    enqueued_at: float  # time.monotonic(): same clock as ConnectionManager.connected_since()


class OfflineQueue:
    """Per-recipient FIFO queue (bounded) of undelivered messages."""

    def __init__(self, max_per_recipient: int = 1000) -> None:
        self._queues: dict[str, OrderedDict[str, QueuedMessage]] = {}
        self._max = max_per_recipient

    def enqueue(self, item: QueuedMessage) -> None:
        """Append a message; drop the oldest if the recipient's queue is full."""
        queue = self._queues.setdefault(item.recipient, OrderedDict())
        queue[item.msg_id] = item
        while len(queue) > self._max:
            dropped, _ = queue.popitem(last=False)
            logger.warning("Offline queue full for %s, dropped %s", item.recipient, dropped)

    def peek(self, recipient: str) -> QueuedMessage | None:
        """Oldest undelivered message for ``recipient`` (or None)."""
        queue = self._queues.get(recipient)
        return next(iter(queue.values())) if queue else None

    def remove(self, recipient: str, msg_id: str) -> None:
        """Remove a delivered message."""
        queue = self._queues.get(recipient)
        if queue is not None:
            queue.pop(msg_id, None)
            if not queue:
                del self._queues[recipient]

    def contains(self, recipient: str, msg_id: str) -> bool:
        """True if the message is still waiting."""
        return msg_id in self._queues.get(recipient, {})

    def has_pending(self, recipient: str) -> bool:
        """True if anything is waiting for ``recipient``."""
        return bool(self._queues.get(recipient))

    def total(self) -> int:
        """Total queued messages across all recipients."""
        return sum(len(q) for q in self._queues.values())

    def items(self, recipient: str) -> list[QueuedMessage]:
        """Snapshot of everything waiting for ``recipient``, oldest first."""
        return list(self._queues.get(recipient, {}).values())

    def pop(self, recipient: str, msg_id: str) -> QueuedMessage | None:
        """Remove and return one message (None if it is not there)."""
        queue = self._queues.get(recipient)
        if queue is None:
            return None
        item = queue.pop(msg_id, None)
        if not queue:
            del self._queues[recipient]
        return item


# ------------------------------------------------------------ the main service

@dataclass
class RouteResult:
    """Outcome of routing one 1-to-1 message."""

    delivered_live: bool
    duplicate: bool
    seq_status: SeqStatus


class ReliabilityLayer:
    """Decode, route, ACK, deduplicate and queue 1-to-1 chat traffic."""

    def __init__(self, manager: ConnectionManager) -> None:
        self.manager = manager
        self.dedup = Deduplicator()
        self.seq = SequenceTracker()
        self.queue = OfflineQueue()
        # Sent onto a socket but not yet confirmed by the recipient's browser.
        self.unconfirmed = OfflineQueue()
        self._client_proto: dict[str, str] = {}
        self._flushing: set[str] = set()
        self.duplicates_dropped = 0
        self.gaps_detected = 0

    # -- protocol handling ------------------------------------------------

    def set_protocol_hint(self, client_id: str, name: str | None) -> None:
        """Optionally pick a client's wire protocol at connect time (?protocol=b)."""
        if name in ("a", "b"):
            name = f"protocol_{name}"
        self._client_proto[client_id] = name if name in PROTOCOLS else DEFAULT_PROTOCOL

    def forget_client(self, client_id: str) -> None:
        """Drop per-connection state when a client disconnects."""
        self._client_proto.pop(client_id, None)

    async def decode(self, client_id: str, raw: str) -> dict[str, Any] | None:
        """Turn a raw frame into a normalized dict, or send an error and return None."""
        protocol = detect_protocol(raw)
        if protocol is None:
            logger.info("Unrecognised frame format from %s", client_id)
            await self._send(client_id, {"type": "error", "error": "unrecognised frame format"})
            return None
        try:
            msg = protocol.decode(raw)
        except ProtocolError as exc:
            logger.info("Bad %s frame from %s", protocol.name, client_id)
            await self._send(client_id, {"type": "error", "error": str(exc)})
            return None

        msg.pop("from", None)  # never trust a client-supplied sender
        msg["protocol"] = protocol.name
        if msg["type"] in ("chat", "group_chat"):
            # Reply to this client in the format it actually speaks.
            self._client_proto[client_id] = protocol.name
        return msg

    async def _send(self, client_id: str, message: dict[str, Any]) -> bool:
        """Send a message to a client, encoded in that client's protocol."""
        protocol = get_protocol(self._client_proto.get(client_id, DEFAULT_PROTOCOL))
        if protocol.name == DEFAULT_PROTOCOL:
            return await self.manager.send_json(client_id, message)
        return await self.manager.send_text(client_id, protocol.encode(message))

    async def send_event(self, client_id: str, event: dict[str, Any]) -> bool:
        """Send a group event or response using the recipient's chat protocol."""
        return await self._send(client_id, event)

    # -- routing ----------------------------------------------------------

    async def route_direct(self, sender: str, msg: dict[str, Any]) -> RouteResult | None:
        """Deliver (or queue) a 1-to-1 message and ACK the sender."""
        recipient = str(msg.get("to", ""))
        if not recipient:
            return None
        msg_id = str(msg.get("id") or "")
        if not msg_id:
            msg_id = uuid.uuid4().hex
            msg["id"] = msg_id

        seq_status = self.seq.check(sender, f"direct:{recipient}", msg.get("seq"))
        if seq_status is SeqStatus.GAP:
            self.gaps_detected += 1
            logger.info("Sequence gap from %s to %s (seq=%s)", sender, recipient, msg.get("seq"))

        # Retransmission: do not deliver again, just re-ACK with the current state.
        if self.dedup.is_duplicate(sender, msg_id):
            self.duplicates_dropped += 1
            delivered = not self.queue.contains(recipient, msg_id)
            await self._ack(sender, msg, delivered, duplicate=True)
            return RouteResult(delivered, True, seq_status)
        self.dedup.remember(sender, msg_id)

        outgoing = {**msg, "from": sender}
        delivered = False
        # Keep order: if older messages are still queued for this user, go behind them.
        if not self.queue.has_pending(recipient):
            delivered = await self._send(recipient, outgoing)
            if delivered:
                self._await_receipt(msg_id, sender, recipient, outgoing)
        if not delivered:
            self.queue.enqueue(QueuedMessage(msg_id, sender, recipient, outgoing, time.monotonic()))
            if self.manager.is_online(recipient):
                await self.flush(recipient, silent_ids={msg_id})
                delivered = not self.queue.contains(recipient, msg_id)

        await self._ack(sender, msg, delivered)
        return RouteResult(delivered, False, seq_status)

    async def _ack(self, sender: str, msg: dict[str, Any], delivered: bool,
                   duplicate: bool = False) -> None:
        ack: dict[str, Any] = {
            "type": "ack", "id": msg.get("id"), "seq": msg.get("seq"),
            "delivered_live": delivered,
        }
        if duplicate:
            ack["duplicate"] = True
        await self._send(sender, ack)

    # -- offline sync -----------------------------------------------------

    async def flush(self, recipient: str, silent_ids: set[str] | frozenset[str] = frozenset()) -> int:
        """Deliver queued messages to ``recipient`` in order. Returns how many were sent."""
        if recipient in self._flushing or not self.manager.is_online(recipient):
            return 0
        self._flushing.add(recipient)
        sent = 0
        try:
            while (item := self.queue.peek(recipient)) is not None:
                if not await self._send(recipient, item.message):
                    break  # still unreachable: keep it queued, retry next time
                self.queue.remove(recipient, item.msg_id)
                self._await_receipt(item.msg_id, item.sender, recipient, item.message)
                sent += 1
                if item.msg_id not in silent_ids and self.manager.is_online(item.sender):
                    await self._send(item.sender, {
                        "type": "ack", "id": item.msg_id, "seq": item.message.get("seq"),
                        "delivered_live": True, "was_queued": True,
                    })
        finally:
            self._flushing.discard(recipient)
        if sent:
            logger.info("Offline sync: delivered %d queued message(s) to %s", sent, recipient)
        return sent

    # -- end-to-end receipts ---------------------------------------------

    def _await_receipt(self, msg_id: str, sender: str, recipient: str,
                       message: dict[str, Any]) -> None:
        """Remember a pushed message until the recipient confirms it arrived."""
        self.unconfirmed.enqueue(QueuedMessage(msg_id, sender, recipient, message, time.monotonic()))

    async def on_receipt(self, recipient: str, msg_id: Any) -> None:
        """The recipient's browser confirmed ``msg_id``: stop tracking it, tell the sender."""
        item = self.unconfirmed.pop(recipient, str(msg_id or ""))
        if item is None:
            return  # already confirmed (a receipt for a resent duplicate)
        await self._send(item.sender, {
            "type": "ack", "id": item.msg_id, "seq": item.message.get("seq"),
            "delivered_live": True, "confirmed": True,
        })

    async def resend_unconfirmed(self, recipient: str) -> int:
        """Resend every message an EARLIER connection never confirmed, oldest first.

        A message pushed after the current socket was registered (it arrived in the
        short gap between connect and this replay) is already on the new socket, so
        it is skipped; resending it would deliver a duplicate.
        """
        sent = 0
        since = self.manager.connected_since(recipient)
        for item in self.unconfirmed.items(recipient):
            if since is not None and item.enqueued_at > since:
                continue  # pushed over the current connection, not lost
            if not await self._send(recipient, item.message):
                break
            sent += 1
        if sent:
            logger.info("Resent %d unconfirmed message(s) to %s", sent, recipient)
        return sent

    async def on_connect(self, client_id: str) -> None:
        """Call right after a client connects: replay what it missed while offline.

        Unconfirmed messages are always older than queued ones (a message is only
        queued once the recipient is known to be unreachable), so they go first.
        """
        await self.resend_unconfirmed(client_id)
        await self.flush(client_id)

    def stats(self) -> dict[str, int]:
        """Counters that can be shown on the metrics dashboard."""
        return {
            "queued_messages": self.queue.total(),
            "unconfirmed_messages": self.unconfirmed.total(),
            "duplicates_dropped": self.duplicates_dropped,
            "sequence_gaps": self.gaps_detected,
        }
