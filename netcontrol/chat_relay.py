"""Identifiers and shared-secret format for operator-managed chat relays."""

from __future__ import annotations

import re

RELAY_PLATFORMS = ("matrix", "session")
_SECRET_RE = re.compile(r"[0-9a-f]{64}")
_SESSION_ID_RE = re.compile(r"05[0-9a-f]{64}")


def _visible_ascii(text: str) -> bool:
    """Non-empty, and every character in ``!``..``~`` (no space)."""
    return bool(text) and all("!" <= ch <= "~" for ch in text)


def _valid_matrix_user(value: str) -> bool:
    """``@localpart:server``: the localpart up to the first colon, no
    whitespace in it; the server part visible ASCII. Plain string checks,
    so the time is linear in the length whatever the input."""
    if not value.startswith("@"):
        return False
    local, colon, server = value[1:].partition(":")
    return bool(colon) and _visible_ascii(local) and _visible_ascii(server)


def _valid_matrix_room(value: str) -> bool:
    """``!opaque``, visible ASCII after the sigil."""
    return value.startswith("!") and _visible_ascii(value[1:])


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
        return _valid_matrix_room(value) if destination else _valid_matrix_user(value)
    return False
