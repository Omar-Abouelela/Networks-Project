"""Protocol A - WebSocket + JSON (Member 2).

One WebSocket text frame == one JSON object. Self-describing, human readable,
and the browser handles all escaping of special characters (quotes, newlines,
backslashes, Arabic, emoji) through JSON.stringify / json.loads.

    {"type":"chat","id":"...","seq":3,"to":"bob","payload":"hi","client_ts":1700000000000}
"""

from __future__ import annotations

import json
from typing import Any

from protocols.base import Protocol, ProtocolError, validate_message


class ProtocolA(Protocol):
    """JSON-over-WebSocket protocol."""

    name = "protocol_a"

    def matches(self, raw: str) -> bool:
        """A JSON object frame starts with '{'."""
        return raw.lstrip().startswith("{")

    def decode(self, raw: str) -> dict[str, Any]:
        """Parse and validate a JSON frame."""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"invalid JSON: {exc.msg}") from exc
        if not isinstance(data, dict):
            raise ProtocolError("JSON frame must be an object")
        data.setdefault("type", "chat")
        validate_message(data)
        return data

    def encode(self, message: dict[str, Any]) -> str:
        """Serialize to compact JSON (ensure_ascii=False keeps Arabic readable)."""
        return json.dumps(message, ensure_ascii=False, separators=(",", ":"))