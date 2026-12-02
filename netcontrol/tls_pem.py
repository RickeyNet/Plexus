"""TLS certificate helpers shared by the features that hold or read one.

- ``load_cert_chain_pem``: load a certificate chain and private key held as
  PEM text into an ``ssl.SSLContext``. ``SSLContext.load_cert_chain`` reads
  files only. The PEM text is written to private temporary files
  (``mkstemp``: mode 0600) for the call and removed right after, also when
  loading fails. Used by the SIEM forwarder (client certificate) and the
  syslog TLS receiver (server certificate).
- ``load_der_certificate`` / ``certificate_details`` / ``name_matches``:
  the one parser of a certificate a peer presented (DER, as
  ``ssl.SSLObject.getpeercert(binary_form=True)`` gives it): subject,
  issuer, names, serial, signature algorithm, key type and size, validity,
  SHA-256 fingerprint, self-signed. Used by the synthetic probes
  (``synthetic_probes.cert_expiry_from_der``) and the certificate inventory
  (``netcontrol.cert_inventory``).
"""

from __future__ import annotations

import ipaddress
import logging
import os
import ssl
import tempfile
from collections.abc import Iterable
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa
from cryptography.x509.oid import NameOID

LOGGER = logging.getLogger("plexus.tls_pem")


def load_cert_chain_pem(ctx: ssl.SSLContext, cert_pem: str, key_pem: str) -> None:
    """``ctx.load_cert_chain`` from PEM text. Raises ``ssl.SSLError`` when
    the certificate or key cannot be loaded or do not match."""
    cert_fd, cert_path = tempfile.mkstemp(suffix=".pem")
    key_fd, key_path = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(cert_fd, "w") as f:
            f.write(cert_pem)
        with os.fdopen(key_fd, "w") as f:
            f.write(key_pem)
        ctx.load_cert_chain(cert_path, key_path)
    finally:
        for path in (cert_path, key_path):
            try:
                os.unlink(path)
            except OSError as exc:
                LOGGER.debug("tls: temporary PEM file cleanup failed: %s", exc)


# ── Reading a peer's certificate ─────────────────────────────────────────────


def load_der_certificate(der: bytes | None) -> x509.Certificate | None:
    """The certificate of DER bytes, or None when they are not one."""
    if not der:
        return None
    try:
        return x509.load_der_x509_certificate(der)
    except ValueError:
        return None


def _attribute(name: x509.Name, oid: x509.ObjectIdentifier) -> str:
    found = name.get_attributes_for_oid(oid)
    value = found[0].value if found else ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _name_text(name: x509.Name) -> str:
    try:
        return name.rfc4514_string()
    except ValueError:
        return ""


def _key_type(cert: x509.Certificate) -> tuple[str, int | None]:
    """``("RSA", 2048)``, ``("EC", 256)``, ``("Ed25519", 256)``, ... or
    ``("", None)`` for a key type this parser does not know."""
    try:
        key = cert.public_key()
    except ValueError, UnsupportedAlgorithm:
        return "", None
    if isinstance(key, rsa.RSAPublicKey):
        return "RSA", key.key_size
    if isinstance(key, ec.EllipticCurvePublicKey):
        return "EC", key.curve.key_size
    if isinstance(key, dsa.DSAPublicKey):
        return "DSA", key.key_size
    if isinstance(key, ed25519.Ed25519PublicKey):
        return "Ed25519", 256
    if isinstance(key, ed448.Ed448PublicKey):
        return "Ed448", 456
    return type(key).__name__, None


def _signature(cert: x509.Certificate) -> tuple[str, str]:
    """(the signature algorithm's name, its hash: ``sha256``, ``sha1``,
    ``md5`` ...; ``""`` for one without a separate hash such as Ed25519)."""
    oid = cert.signature_algorithm_oid
    name = getattr(oid, "_name", "") or oid.dotted_string
    try:
        algorithm = cert.signature_hash_algorithm
    except UnsupportedAlgorithm:
        algorithm = None
    return str(name), (algorithm.name if algorithm is not None else "")


def _self_signed(cert: x509.Certificate) -> bool:
    """Whether the certificate names itself as issuer and its own key
    verifies its signature."""
    if cert.issuer != cert.subject:
        return False
    try:
        cert.verify_directly_issued_by(cert)
    except ValueError, TypeError, InvalidSignature, UnsupportedAlgorithm:
        return False
    return True


def _alt_names(cert: x509.Certificate) -> list[str]:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound, ValueError:
        return []
    names = [f"DNS:{n}" for n in san.get_values_for_type(x509.DNSName)]
    names += [f"IP:{a}" for a in san.get_values_for_type(x509.IPAddress)]
    return names


def _is_ca(cert: x509.Certificate) -> bool:
    try:
        return bool(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound, ValueError:
        return False


def certificate_details(cert: x509.Certificate) -> dict[str, Any]:
    """What the certificate inventory keeps of a certificate: ``subject``
    and ``issuer`` (RFC 4514 text), their ``common_name`` /
    ``issuer_common_name``, ``sans`` (``DNS:`` / ``IP:`` entries), ``serial``
    (hex), ``signature_algorithm`` and its ``signature_hash``, ``key_type``
    and ``key_bits``, ``not_before`` / ``not_after`` (aware UTC),
    ``fingerprint_sha256`` (lower-case hex of the DER), ``self_signed`` and
    ``is_ca``. Never the key or anything secret: a certificate is public."""
    key_type, key_bits = _key_type(cert)
    algorithm, digest = _signature(cert)
    return {
        "subject": _name_text(cert.subject),
        "common_name": _attribute(cert.subject, NameOID.COMMON_NAME),
        "issuer": _name_text(cert.issuer),
        "issuer_common_name": _attribute(cert.issuer, NameOID.COMMON_NAME),
        "sans": _alt_names(cert),
        "serial": format(cert.serial_number, "x"),
        "signature_algorithm": algorithm,
        "signature_hash": digest,
        "key_type": key_type,
        "key_bits": key_bits,
        "not_before": cert.not_valid_before_utc,
        "not_after": cert.not_valid_after_utc,
        "fingerprint_sha256": cert.fingerprint(hashes.SHA256()).hex(),
        "self_signed": _self_signed(cert),
        "is_ca": _is_ca(cert),
    }


def _dns_match(pattern: str, name: str) -> bool:
    """RFC 6125 matching of one DNS name: a ``*`` only as the whole
    left-most label, matching exactly one label."""
    pattern, name = pattern.lower().rstrip("."), name.lower().rstrip(".")
    if pattern == name:
        return True
    if not pattern.startswith("*.") or "." not in name:
        return False
    return name.split(".", 1)[1] == pattern[2:] and bool(name.split(".", 1)[0])


def name_matches(details: dict[str, Any], names: Iterable[str]) -> bool | None:
    """Whether the certificate is issued for any of ``names`` (the address
    and the name a device is reached by): an IP address against the
    ``IP:`` names, a host name against the ``DNS:`` names, with the common
    name as the fallback of a certificate without alternative names. None
    when no name was given."""
    wanted = [str(n).strip() for n in names if str(n or "").strip()]
    if not wanted:
        return None
    sans = [str(s) for s in details.get("sans") or []]
    dns = [s[4:] for s in sans if s.startswith("DNS:")]
    ips = [s[3:] for s in sans if s.startswith("IP:")]
    if not sans and details.get("common_name"):
        dns = [str(details["common_name"])]
    for name in wanted:
        try:
            address = ipaddress.ip_address(name)
        except ValueError:
            if any(_dns_match(pattern, name) for pattern in dns):
                return True
            continue
        if any(_same_ip(address, ip) for ip in ips) or str(address) in dns:
            return True
    return False


def _same_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address, text: str) -> bool:
    try:
        return ipaddress.ip_address(text) == address
    except ValueError:
        return False
