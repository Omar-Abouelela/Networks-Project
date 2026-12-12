"""Protocol B - custom length-prefixed text framing (Member 2).

A second, deliberately different application-layer protocol. Instead of JSON it
uses a delimiter-separated header followed by a *length-prefixed* body:

    PB1|type|id|seq|from|to|client_ts|iv|payload_len|<payload>
     0    1   2   3    4   5     6      7      8        9..

* Header fields are percent-encoded, so they can never contain a raw '|'.
* ``payload_len`` is the payload size in UTF-8 BYTES. The receiver splits off
  exactly 9 header fields and treats EVERYTHING after the 9th '|' as the
  payload, then checks its byte length. So the payload may freely contain
  '|', newlines, quotes, backslashes, braces, Arabic, emoji... without any
  escaping, and truncated/corrupted frames are detected, not misread.
* Chat frames carry the text (or base64 ciphertext when ``iv`` is non-empty)
  directly as the payload. Control frames (ack, errors, ...) carry their extra
  fields as a small JSON object in the payload.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote, unquote

from protocols.base import CHAT_TYPES, Protocol, ProtocolError, validate_message

MAGIC = "PB1"
SEP = "|"
HEADER_FIELDS = 9  # MAGIC .. payload_len
# Keys that live in the header of a *control* frame; every other key travels as JSON extras.
_CONTROL_HEADER_KEYS = {"type", "id", "seq", "from", "to", "client_ts", "protocol"}


def _esc(value: Any) -> str:
    return "" if value is None else quote(str(value), safe="")


class ProtocolB(Protocol):
    """Length-prefixed, delimiter-framed protocol."""

    name = "protocol_b"

    def matches(self, raw: str) -> bool:
        """Frames start with the magic marker 'PB1|'."""
        return raw.startswith(MAGIC + SEP)

    def decode(self, raw: str) -> dict[str, Any]:
        """Parse a frame, verifying the declared payload length."""
        parts = raw.split(SEP, HEADER_FIELDS)
        if len(parts) != HEADER_FIELDS + 1 or parts[0] != MAGIC:
            raise ProtocolError("malformed Protocol B frame (wrong field count)")
        _, mtype, mid, seq, sender, target, ts, iv, plen, body = parts

        try:
            declared = int(plen)
        except ValueError as exc:
            raise ProtocolError("payload length is not a number") from exc
        if len(body.encode("utf-8")) != declared:
            raise ProtocolError("payload length mismatch (truncated or corrupted frame)")

        mtype = unquote(mtype)
        msg: dict[str, Any] = {"type": mtype, "protocol": self.name}
        if mid:
            msg["id"] = unquote(mid)
        try:
            if seq:
                msg["seq"] = int(seq)
            if ts:
                msg["client_ts"] = float(ts)
        except ValueError as exc:
            raise ProtocolError("seq / client_ts must be numeric") from exc
        if sender:
            msg["from"] = unquote(sender)

        if mtype in CHAT_TYPES:
            if target:
                msg["group" if mtype == "group_chat" else "to"] = unquote(target)
            if iv:
                msg["iv"] = unquote(iv)
                msg["ciphertext"] = body
            else:
                msg["payload"] = body
        else:
            if target:
                msg["to"] = unquote(target)
            if body:
                try:
                    extras = json.loads(body)
                except json.JSONDecodeError as exc:
                    raise ProtocolError("control frame body is not valid JSON") from exc
                if not isinstance(extras, dict):
                    raise ProtocolError("control frame body must be a JSON object")
                for key, value in extras.items():
                    msg.setdefault(key, value)  # extras can never override header fields

        validate_message(msg)
        return msg

    def encode(self, message: dict[str, Any]) -> str:
        """Serialize a normalized message into a Protocol B frame."""
        mtype = str(message.get("type", "chat"))
        iv = ""
        if mtype in CHAT_TYPES:
            target = message.get("group") if mtype == "group_chat" else message.get("to")
            if message.get("iv"):
                iv = str(message["iv"])
                body = message.get("ciphertext")
            else:
                body = message.get("payload")
            body = "" if body is None else str(body)
        else:
            target = message.get("to")
            extras = {k: v for k, v in message.items() if k not in _CONTROL_HEADER_KEYS}
            body = json.dumps(extras, ensure_ascii=False, separators=(",", ":")) if extras else ""

        ts = message.get("client_ts")
        if isinstance(ts, float) and ts.is_integer():
            ts = int(ts)
        header = [
            MAGIC, _esc(mtype), _esc(message.get("id")), _esc(message.get("seq")),
            _esc(message.get("from")), _esc(target), _esc(ts), _esc(iv),
            str(len(body.encode("utf-8"))),
        ]
        return SEP.join(header) + SEP + body