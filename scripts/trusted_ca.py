"""The CA bundle the app's outbound HTTPS trusts when an administrator adds
CA certificates: the public bundle (the one ``httpx`` reads by default) plus
the certificates of two directories.

* ``/usr/local/share/ca-certificates/plexus-build``: ``deploy/build-ca/`` of
  the build host, in an image built there.
* ``/app/certs/trusted-ca``: ``certs/trusted-ca/`` next to
  ``docker-compose.yml``, read at every start, so it also serves an image
  pulled from a registry.

A site whose firewall or proxy inspects HTTPS (it re-signs the server's
certificate with a CA of its own) puts that CA's certificate there; see
``deploy/FIREWALL.md``, section 7d.

``deploy/docker-entrypoint.sh`` runs this file as root before the app
starts and exports ``SSL_CERT_FILE`` with the path it prints. Nothing is
printed, and no bundle written, when no certificate is added: the app then
trusts the public bundle as before. The image keeps its own copy outside
``/app`` (the app user owns ``/app``), and it is run with ``python -I``, so
nothing the app user can write is run as root. Standard library and
``certifi`` only.

A file is PEM (one certificate or several) or one DER certificate, named
``*.crt``, ``*.pem`` or ``*.cer``. One that holds no certificate is skipped
and named on stderr: it never keeps the app from starting.
"""

from __future__ import annotations

import os
import re
import ssl
import sys
from collections.abc import Iterable
from pathlib import Path

BUILD_CA_DIR = Path("/usr/local/share/ca-certificates/plexus-build")
START_CA_DIR = Path("/app/certs/trusted-ca")
# Root-owned: the app user cannot add a CA to its own trust.
BUNDLE = Path("/etc/ssl/plexus-ca-bundle.pem")
SUFFIXES = frozenset({".crt", ".pem", ".cer"})
# A CA certificate is a few kilobytes; a chain a few more.
MAX_FILE_BYTES = 1024 * 1024

_PEM_BLOCK = re.compile(rb"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.S)


def public_bundle() -> Path:
    """The CA bundle ``httpx`` trusts without ``SSL_CERT_FILE``."""
    import certifi

    return Path(certifi.where())


def _parses(pem: str) -> bool:
    """Whether OpenSSL reads ``pem`` as a certificate."""
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=pem)
    except ssl.SSLError, ValueError:
        return False
    return True


def certificates_in(data: bytes) -> list[str]:
    """The certificates of a file's content as PEM text with LF line ends:
    every PEM block of it that parses, else the content as one DER
    certificate. Empty when it holds none."""
    blocks = [match.group(0).decode("ascii", "replace") for match in _PEM_BLOCK.finditer(data)]
    if not blocks and data:
        blocks = [ssl.DER_cert_to_PEM_cert(data)]
    return [pem.replace("\r\n", "\n").strip() + "\n" for pem in blocks if _parses(pem)]


def _files(directory: Path) -> list[Path]:
    try:
        found = [p for p in directory.iterdir() if p.suffix.lower() in SUFFIXES and p.is_file()]
    except OSError:
        return []  # no such directory: nothing was added there
    return sorted(found, key=lambda p: p.name)


def build_bundle(public: Path, directories: Iterable[Path], out: Path) -> tuple[list[str], list[str]]:
    """Write ``out``: the bundle ``public`` as it is, then every certificate
    of the files in ``directories``, each once. Returns the files that added
    a certificate and the ones skipped (no certificate, unreadable, or over
    ``MAX_FILE_BYTES``), as ``<directory name>/<file name>``. Nothing is
    written when no file adds one. ``OSError`` or ``ssl.SSLError`` when the
    bundle cannot be written or does not load; ``out`` is then left as it
    was."""
    added: list[str] = []
    skipped: list[str] = []
    certificates: dict[str, None] = {}
    for directory in directories:
        for path in _files(directory):
            label = f"{directory.name}/{path.name}"
            try:
                data = path.read_bytes() if path.stat().st_size <= MAX_FILE_BYTES else b""
            except OSError:
                data = b""
            found = certificates_in(data)
            if not found:
                skipped.append(label)
                continue
            added.append(label)
            certificates.update(dict.fromkeys(found))
    if not added:
        return added, skipped
    base = public.read_bytes()
    text = base + (b"" if base.endswith(b"\n") else b"\n") + "\n".join(certificates).encode("ascii")
    partial = out.with_name(out.name + ".new")
    try:
        partial.write_bytes(text)
        partial.chmod(0o644)
        ssl.create_default_context(cafile=str(partial))  # the app must be able to load it
        os.replace(partial, out)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return added, skipped


def main() -> int:
    try:
        added, skipped = build_bundle(public_bundle(), (BUILD_CA_DIR, START_CA_DIR), BUNDLE)
    except (OSError, ssl.SSLError) as exc:
        print(
            f"plexus: CA bundle {BUNDLE} not written ({type(exc).__name__}): added CA certificates are not trusted",
            file=sys.stderr,
        )
        return 1
    for label in skipped:
        print(f"plexus: {label} holds no certificate that can be read: not trusted", file=sys.stderr)
    if added:
        print(f"plexus: outbound HTTPS also trusts the CA certificates of {', '.join(added)}", file=sys.stderr)
        print(BUNDLE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
