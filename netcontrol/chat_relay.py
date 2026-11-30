"""Identifiers and shared-secret format for operator-managed chat relays."""

from __future__ import annotations

import re

RELAY_PLATFORMS = ("matrix", "session")
_SECRET_RE = re.compile(r"[0-9a-f]{64}")
_SESSION_ID_RE = re.compile(r"05[0-9a-f]{64}")
_MATRIX_USER_RE = re.compile(r"@[^:\s]+:[!-~]+")
_MATRIX_ROOM_RE = re.compile(r"![!-~]+")


def valid_relay_secret(value: str) -> bool:
    """A 32-byte random key, represented as lowercase hex."""
    return _SECRET_RE.fullmatch(value) is not None


def valid_relay_id(platform: str, value: str, *, destination: bool = False) -> bool:
    """Session uses one-to-one account IDs; Matrix alerts go to room IDs."""
    if not (1 <= len(value) <= 200 and value.isascii() and value.isprintable()):
        return False
    if platform == "session":
        return _SESSION_ID_RE.fullmatch(value) is not None
    if platform == "matrix":
        pattern = _MATRIX_ROOM_RE if destination else _MATRIX_USER_RE
        return pattern.fullmatch(value) is not None
    return False
