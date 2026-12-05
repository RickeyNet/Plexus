"""
crypto.py - AES-256-GCM encryption for stored credentials.

On first run, generates a 32-byte key file at ./netcontrol.key.
Keep this file safe - losing it means stored credentials are unrecoverable.

Uses AES-256-GCM which provides:
  - 256-bit key (vs Fernet's 128-bit)
  - Authenticated encryption (integrity + confidentiality in one pass)
  - Random 96-bit nonce per message (no nonce reuse)

Backward-compatible: transparently decrypts legacy Fernet-encrypted values
(detected by the "gAAAAA" base64 prefix) so existing credentials survive
the upgrade without a migration step.
"""

import base64
import binascii
import hashlib
import hmac
import logging
import os
import stat
import tempfile

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

LOGGER = logging.getLogger("plexus.crypto")

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
KEY_FILE = os.getenv("APP_ENCRYPTION_KEY_FILE", os.path.join(_REPO_ROOT, "netcontrol.key"))


def _migrate_legacy_key_file() -> None:
    """Move legacy routes/netcontrol.key to the new repo-root default.

    The default location moved from ``routes/netcontrol.key`` to the repo root.
    Auto-migrate when ``APP_ENCRYPTION_KEY_FILE`` is unset and the legacy file
    exists. A zero-byte file at the new path is treated as a stub and
    overwritten; any non-empty file is left untouched. Losing this key
    permanently breaks decryption of stored credentials, so the move uses
    ``os.replace`` (atomic) and falls back to no-op on error.
    """
    if os.getenv("APP_ENCRYPTION_KEY_FILE"):
        return
    legacy = os.path.join(os.path.dirname(__file__), "netcontrol.key")
    if not os.path.isfile(legacy):
        return
    try:
        new_size = os.path.getsize(KEY_FILE) if os.path.exists(KEY_FILE) else -1
    except OSError:
        return
    if new_size > 0:
        return
    try:
        os.makedirs(os.path.dirname(KEY_FILE) or ".", exist_ok=True)
        os.replace(legacy, KEY_FILE)
        LOGGER.info("Migrated legacy encryption key from %s to %s", legacy, KEY_FILE)
    except OSError as exc:
        LOGGER.warning("Could not migrate legacy encryption key (%s); using new default", exc)


_migrate_legacy_key_file()

# AES-256-GCM nonce size (96 bits per NIST recommendation)
_NONCE_SIZE = 12

# Prefix byte to identify AES-256-GCM ciphertext vs legacy Fernet
_V2_PREFIX = b"\x02"


def _load_or_create_key() -> bytes:
    """Load the 32-byte AES-256 key from disk, or create one atomically.

    Accepts both legacy 44-byte Fernet keys (for backward compat during
    decryption) and new 44-byte base64-encoded 32-byte keys.  On first
    run after upgrade, the old Fernet key is preserved - legacy values
    are decrypted with it and re-encrypted with AES-256-GCM on next write.

    New installations generate a 32-byte key directly.
    """
    if os.path.isdir(KEY_FILE):
        # Docker makes a directory where a file it should mount is missing on
        # the host. Without this check the creation below finds the name taken,
        # takes that for another process's key and calls itself without end.
        raise RuntimeError(
            f"Encryption key path {KEY_FILE} is a directory, not a key file. Docker creates such a directory "
            "when a key file it should mount does not exist on the host: remove the directory and put the "
            "key file in its place."
        )
    if os.path.isfile(KEY_FILE):
        with open(KEY_FILE, "rb") as f:
            raw = f.read().strip()

        # Validate: must be 44 bytes of url-safe base64
        if len(raw) != 44:
            raise RuntimeError(
                f"Encryption key file {KEY_FILE} is corrupt (expected 44 bytes, got {len(raw)}). "
                "Restore from backup or delete the file to generate a new key (existing credentials will be lost)."
            )
        try:
            base64.urlsafe_b64decode(raw)
        except Exception:
            raise RuntimeError(f"Encryption key file {KEY_FILE} contains invalid base64 data.")

        # Warn if file permissions are too open (Unix only)
        try:
            mode = os.stat(KEY_FILE).st_mode
            if mode & (stat.S_IRGRP | stat.S_IROTH):
                LOGGER.warning(
                    "Encryption key file %s is readable by group/other (mode %o). Run: chmod 600 %s",
                    KEY_FILE,
                    stat.S_IMODE(mode),
                    KEY_FILE,
                )
        except (OSError, AttributeError) as exc:
            LOGGER.debug("Key file permission check skipped (Windows or stat unavailable): %s", exc)
        return raw

    # Generate new 32-byte AES-256 key, base64-encoded to 44 bytes
    key_dir = os.path.dirname(KEY_FILE)
    if key_dir:
        os.makedirs(key_dir, exist_ok=True)
    key_bytes = AESGCM.generate_key(bit_length=256)  # 32 raw bytes
    key_b64 = base64.urlsafe_b64encode(key_bytes)  # 44 bytes on disk
    # Several processes may start at once with no key yet (app workers, test
    # workers importing this module in parallel). Each writes the whole key
    # to its own temporary file, then publishes it with a hard link, which
    # creates KEY_FILE only if it does not exist yet: the file never appears
    # half written, and exactly one process's key wins. A loser reads the
    # winner's key.
    fd, tmp_path = tempfile.mkstemp(prefix=".netcontrol-key-", dir=key_dir or ".")
    try:
        try:
            os.write(fd, key_b64)
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp_path, KEY_FILE)  # mkstemp made it 0600 already
        except FileExistsError:
            # Another process published its key first: use that one.
            return _load_or_create_key()
        except OSError:
            # No hard links on this filesystem: create the file exclusively
            # and write it (a concurrent reader could see it short here).
            try:
                excl = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                return _load_or_create_key()
            try:
                os.write(excl, key_b64)
            finally:
                os.close(excl)
    finally:
        try:
            os.remove(tmp_path)
        except OSError as exc:
            LOGGER.debug("Could not remove temporary key file %s: %s", tmp_path, exc)
    LOGGER.info("Generated new AES-256 encryption key at %s", KEY_FILE)
    return key_b64


_key_b64 = _load_or_create_key()
_key_raw = base64.urlsafe_b64decode(_key_b64)

# Fernet keys are 32 bytes decoded (16-byte signing + 16-byte encryption).
# AES-256 keys are 32 bytes decoded.  Both encode to 44 bytes base64.
# We determine which type the key is by trying to construct a Fernet instance.
_legacy_fernet = None
try:
    _legacy_fernet = Fernet(_key_b64)
except ValueError, TypeError, binascii.Error:
    LOGGER.debug("Key is not a legacy Fernet key; legacy Fernet decryption disabled")

# For AES-256-GCM: if this is a legacy Fernet key (32 bytes = 16 sign + 16 enc),
# we use the full 32 bytes as the AES-256 key.  New keys are already 32 bytes.
_aesgcm = AESGCM(_key_raw)


# A stand-in stored where a ciphertext is expected when the plaintext could
# not be obtained (an external secret that failed to resolve, see
# netcontrol/secrets_providers). ":" is outside the url-safe base64 alphabet,
# so no ciphertext starts with it; decrypt() raises RuntimeError(reason) at
# the point of use, as it does for a ciphertext it cannot read.
_UNAVAILABLE_PREFIX = "unavailable:"


def unavailable(reason: str) -> str:
    """A ciphertext stand-in whose ``decrypt`` raises ``RuntimeError(reason)``."""
    return _UNAVAILABLE_PREFIX + (reason or "Secret unavailable")


def encrypt(plaintext: str) -> str:
    """Encrypt a string with AES-256-GCM, return base64-encoded ciphertext.

    Each call generates a unique random 96-bit nonce.  Output format:
    base64( 0x02 || nonce(12) || ciphertext+tag )
    """
    if not plaintext:
        return ""
    nonce = os.urandom(_NONCE_SIZE)
    ct = _aesgcm.encrypt(nonce, plaintext.encode(), None)
    return base64.urlsafe_b64encode(_V2_PREFIX + nonce + ct).decode()


def decrypt(ciphertext: str) -> str:
    """Decrypt a base64-encoded ciphertext back to plaintext.

    Transparently handles both:
      - New AES-256-GCM tokens (prefix byte 0x02)
      - Legacy Fernet tokens (prefix byte 0x80, base64 starts with 'gAAAAA')

    Raises RuntimeError with a safe message if decryption fails.
    """
    if not ciphertext:
        return ""
    if ciphertext.startswith(_UNAVAILABLE_PREFIX):
        raise RuntimeError(ciphertext[len(_UNAVAILABLE_PREFIX) :])

    try:
        raw = base64.urlsafe_b64decode(ciphertext.encode())
    except Exception:
        raise RuntimeError("Failed to decrypt credential - ciphertext is not valid base64.")

    # New AES-256-GCM format: prefix 0x02 + 12-byte nonce + ciphertext+tag
    if raw[:1] == _V2_PREFIX:
        if len(raw) < 1 + _NONCE_SIZE + 16:  # prefix + nonce + min GCM tag
            raise RuntimeError("Failed to decrypt credential - ciphertext is too short.")
        nonce = raw[1 : 1 + _NONCE_SIZE]
        ct = raw[1 + _NONCE_SIZE :]
        try:
            return _aesgcm.decrypt(nonce, ct, None).decode()
        except Exception:
            raise RuntimeError(
                "Failed to decrypt credential - the encryption key may have changed. "
                "Re-enter the credential or restore the original netcontrol.key file."
            )

    # Legacy Fernet format (first byte 0x80, base64 starts with 'gAAAAA')
    if _legacy_fernet is not None:
        try:
            return _legacy_fernet.decrypt(ciphertext.encode()).decode()
        except InvalidToken:
            pass

    raise RuntimeError(
        "Failed to decrypt credential - the encryption key may have changed. "
        "Re-enter the credential or restore the original netcontrol.key file."
    )


def derive_key(purpose: str) -> bytes:
    """A 32-byte key for ``purpose`` derived from this install's encryption
    key (HMAC-SHA256), for keyed hashes that must not be reproducible
    without it, such as the fingerprints of masked secrets. The encryption
    key itself never leaves this module."""
    return hmac.new(_key_raw, b"plexus-derived-key:" + purpose.encode("utf-8"), hashlib.sha256).digest()
