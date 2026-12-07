# Application-layer protocols package
"""Application-layer protocols package (Member 2).

    from protocols import detect_protocol, get_protocol
"""

from __future__ import annotations

from protocols.base import CHAT_TYPES, Protocol, ProtocolError, validate_message
from protocols.protocol_a import ProtocolA
from protocols.protocol_b import ProtocolB

DEFAULT_PROTOCOL = ProtocolA.name
PROTOCOLS: dict[str, Protocol] = {p.name: p for p in (ProtocolA(), ProtocolB())}


def get_protocol(name: str | None) -> Protocol:
    """Look a protocol up by name (falls back to Protocol A)."""
    return PROTOCOLS.get(name or DEFAULT_PROTOCOL, PROTOCOLS[DEFAULT_PROTOCOL])


def detect_protocol(raw: str) -> Protocol | None:
    """Pick the protocol whose wire format matches this raw frame, if any."""
    for protocol in PROTOCOLS.values():
        if protocol.matches(raw):
            return protocol
    return None


__all__ = ["CHAT_TYPES", "PROTOCOLS", "Protocol", "ProtocolError", "ProtocolA",
           "ProtocolB", "detect_protocol", "get_protocol", "validate_message"]