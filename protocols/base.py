"""Shared protocol interface, validation rules and errors (Member 2).

Every application-layer protocol turns a raw WebSocket text frame into the same
normalized ``dict`` the server already understands, and back again. That is what
lets the rest of the server (routing, groups, metrics) stay protocol-agnostic.

Normalized message keys:
    type, id, seq, from, to, group, payload, ciphertext, iv, protocol, client_ts
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

CHAT_TYPES = ("chat", "group_chat")
MAX_FIELD_CHARS = 64_000  # generous: base64 ciphertext of a 4000-char message is ~16k


class ProtocolError(ValueError):
    """Raised when a frame is malformed, truncated, or violates the protocol."""


class Protocol(ABC):
    """Interface implemented by Protocol A and Protocol B."""

    name: str

    @abstractmethod
    def matches(self, raw: str) -> bool:
        """Cheap check: does this raw frame look like it belongs to this protocol?"""

    @abstractmethod
    def decode(self, raw: str) -> dict[str, Any]:
        """Parse a raw frame into a normalized message dict (raises ProtocolError)."""

    @abstractmethod
    def encode(self, message: dict[str, Any]) -> str:
        """Serialize a normalized message dict into a raw frame."""


def validate_message(msg: dict[str, Any]) -> None:
    """Check the fields a chat message must have. Raises ProtocolError if invalid."""
    mtype = msg.get("type")
    if not isinstance(mtype, str) or not mtype:
        raise ProtocolError("message 'type' is required")
    if mtype not in CHAT_TYPES:
        return  # control frames (ping/pong/group_create/...) have their own rules

    target = msg.get("group") if mtype == "group_chat" else msg.get("to")
    if not target or not isinstance(target, str):
        raise ProtocolError("'group' is required" if mtype == "group_chat" else "'to' is required")

    has_plain = isinstance(msg.get("payload"), str)
    has_cipher = isinstance(msg.get("ciphertext"), str) and isinstance(msg.get("iv"), str)
    if not (has_plain or has_cipher):
        raise ProtocolError("message needs 'payload' or 'ciphertext' + 'iv'")

    body: str = msg["ciphertext"] if has_cipher else msg["payload"]  # checked to be str above
    if len(body) > MAX_FIELD_CHARS:
        raise ProtocolError("message too large")