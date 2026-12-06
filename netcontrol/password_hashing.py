"""Hashing of local account passwords.

One definition for the application (``netcontrol.app``) and the admin reset
script (``scripts/reset_admin_password.py``).
"""

from __future__ import annotations

import hashlib
import secrets

ITERATIONS = 600_000

# One SHA-256 block. PBKDF2 computes every further block of output with a
# full pass of its own, and someone guessing passwords against a stored hash
# only ever needs the first block: a longer output costs the server more per
# sign-in and a guesser nothing.
HASH_BYTES = 32

# Releases up to 1.0.1 stored two blocks (64 bytes, 128 hex characters).
_LEGACY_HEX_CHARS = 128


def hash_password(password: str, salt: str = "") -> str:
    """The stored form of ``password`` for ``salt``: PBKDF2-HMAC-SHA256,
    hex encoded."""
    return hashlib.pbkdf2_hmac("sha256", password.encode(), f"{salt}:".encode(), ITERATIONS, dklen=HASH_BYTES).hex()


def stored_hash_matches(computed: str, stored: str | None) -> bool:
    """Whether ``computed`` (``hash_password`` of the password offered) is
    the password behind ``stored``, compared in constant time.

    A hash stored by an older release holds two blocks of the same
    function. The first block does not depend on the output length, so it
    is the whole of what ``hash_password`` computes now: such a hash is
    checked on its first half and needs no migration.
    """
    stored = stored or ""
    if len(stored) == _LEGACY_HEX_CHARS and len(computed) == 2 * HASH_BYTES:
        stored = stored[: len(computed)]
    return secrets.compare_digest(computed.encode(), stored.encode())
