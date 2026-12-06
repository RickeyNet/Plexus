"""
net_guard.py -- Outbound-request (SSRF) validation for admin-configurable URLs.

Several integrations let an admin store a URL/host that Plexus then fetches
server-side (IPAM, DHCP, federation peers, webhook/Teams notifications, SIEM
sinks, identity providers). Without validation these are SSRF sinks: an
internal URL could be pointed at the cloud instance-metadata endpoint
(169.254.169.254) or used as an internal-network oracle/port-scanner.

These integrations legitimately target on-prem appliances on RFC1918 ranges,
and local sidecar agents on loopback, so a blanket private/loopback deny would
break normal use. The policy, in order:

1. ``ALWAYS_BLOCKED``: the cloud instance-metadata and platform addresses
   (169.254.169.254, the AWS IPv6 endpoint fd00:ec2::254, ...). Refused
   whatever else is configured: no ``APP_SSRF_ALLOW`` entry opens them, and
   an allow-listed *name* that resolves to one is refused too.
2. ``APP_SSRF_ALLOW=host1,10.0.0.5``: exact hostnames / IPs an admin trusts.
   They skip the rules below, and an allow-listed name that does not resolve
   is let through (it fails at connect time).
3. A name that does not resolve is refused (fail closed): the check cannot
   judge an address it does not know, and a resolver that fails now can
   answer differently at connect time.
4. Link-local, multicast, reserved and unspecified addresses are refused.
   Loopback and private ranges are permitted unless
   ``APP_SSRF_BLOCK_PRIVATE=true``.

An IPv6 address that carries an IPv4 one (IPv4-mapped, 6to4, Teredo, the
NAT64 well-known prefix) must pass these rules both as itself and as the
IPv4 address it carries.

``validate_outbound_url`` / ``validate_outbound_host`` return the addresses
they checked. ``outbound_http.send_request`` connects only to those
(pinning: the first that accepts the connection), so a second DNS answer
cannot move the request to another address after the check (DNS rebinding).
A client that keeps its own ``httpx`` client gets the same from
``outbound_http.guarded_transport``. Callers that open connections outside
``httpx`` (git, the AWS SDK, SMTP, RADIUS / TACACS+ / LDAP, the syslog
forwarder) re-run the check before each use but are not pinned; see
docs/webhooks.md (Outbound address check).
"""

from __future__ import annotations

import ipaddress
import os
import socket
from typing import Any
from urllib.parse import urlsplit

from netcontrol.routes.state import _env_flag
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.net_guard")

_ALLOWED_SCHEMES = {"http", "https"}

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Cloud instance-metadata, credential and platform endpoints. Never a
# legitimate integration target, always the SSRF escalation target.
ALWAYS_BLOCKED: frozenset[IPAddress] = frozenset(
    ipaddress.ip_address(a)
    for a in (
        "169.254.169.254",  # AWS, Azure, GCP, Oracle, OpenStack instance metadata
        "fd00:ec2::254",  # AWS instance metadata over IPv6 (Nitro)
        "169.254.170.2",  # AWS ECS task metadata and credentials
        "169.254.170.23",  # AWS EKS Pod Identity agent
        "fd00:ec2::23",  # AWS EKS Pod Identity agent over IPv6
        "100.100.100.200",  # Alibaba Cloud instance metadata
        "168.63.129.16",  # Azure WireServer / platform endpoint
        "192.0.0.192",  # Oracle Cloud legacy instance metadata
    )
)


class OutboundRequestError(ValueError):
    """Raised when a target URL/host fails SSRF validation."""


def _allow_list() -> set[str]:
    raw = os.getenv("APP_SSRF_ALLOW", "")
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")


def _embedded_ipv4(ip: IPAddress) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 address carries and is delivered to:
    IPv4-mapped (``::ffff:a.b.c.d``), 6to4 (``2002::/16``), the client of a
    Teredo address (``2001::/32``) and the NAT64 well-known prefix
    (``64:ff9b::/96``). A relay or gateway on the path may hand the request
    to that IPv4 address, so it is judged as well."""
    if not isinstance(ip, ipaddress.IPv6Address):
        return None
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]
    if ip in _NAT64_WELL_KNOWN:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def is_always_blocked(ip: IPAddress) -> bool:
    """Whether ``ip`` is a cloud metadata/platform address (``ALWAYS_BLOCKED``),
    or an IPv6 address that carries one."""
    embedded = _embedded_ipv4(ip)
    return ip in ALWAYS_BLOCKED or (embedded is not None and embedded in ALWAYS_BLOCKED)


def _ip_is_blocked(ip: IPAddress, *, block_private: bool) -> bool:
    embedded = _embedded_ipv4(ip)
    if embedded is not None and _ip_is_blocked(embedded, block_private=block_private):
        return True
    # Loopback is judged first: ``::1`` lies in the reserved ``::/8`` block,
    # so ``is_reserved`` alone would refuse ``localhost`` on a dual-stack host.
    if is_always_blocked(ip):
        return True
    if ip.is_loopback:
        return block_private
    if ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    if block_private and ip.is_private:
        return True
    return False


def _getaddrinfo(host: str) -> list[Any]:
    """The resolver the guard uses (tests replace it; no test asks real DNS)."""
    return socket.getaddrinfo(host, None)


def _resolve_ips(host: str) -> list[IPAddress]:
    """The addresses ``host`` resolves to, in resolver order without repeats;
    ``[]`` when it does not resolve."""
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        infos = _getaddrinfo(host)
    except (OSError, UnicodeError) as exc:  # socket.gaierror is an OSError
        LOGGER.debug("net_guard: could not resolve host %r: %s", host, exc)
        return []
    ips: list[IPAddress] = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError, IndexError, TypeError:
            continue
        if ip not in ips:
            ips.append(ip)
    return ips


def validate_outbound_host(host: str, *, block_private: bool | None = None) -> list[IPAddress]:
    """Validate a bare hostname/IP (e.g. for a raw TCP/UDP SIEM sink).

    Returns the checked addresses (empty only for an allow-listed name that
    does not resolve). Raises ``OutboundRequestError`` when the host is
    refused."""
    host = (host or "").strip()
    if not host:
        raise OutboundRequestError("empty host")
    ips = _resolve_ips(host)
    for ip in ips:
        if is_always_blocked(ip):
            raise OutboundRequestError(
                f"host '{host}' resolves to a disallowed address ({ip}): a cloud metadata address, always refused"
            )
    if host.lower() in _allow_list():
        return ips
    if not ips:
        raise OutboundRequestError(
            f"host '{host}' does not resolve, so its address cannot be checked "
            "(an administrator can allow it with APP_SSRF_ALLOW)"
        )
    if block_private is None:
        block_private = _env_flag("APP_SSRF_BLOCK_PRIVATE", False)
    for ip in ips:
        if _ip_is_blocked(ip, block_private=block_private):
            raise OutboundRequestError(f"host '{host}' resolves to a disallowed address ({ip})")
    return ips


def validate_outbound_url(url: str, *, block_private: bool | None = None) -> list[IPAddress]:
    """Validate an http(s) URL. Returns the checked addresses of its host;
    raises ``OutboundRequestError`` on failure."""
    parts = urlsplit((url or "").strip())
    if parts.scheme.lower() not in _ALLOWED_SCHEMES:
        raise OutboundRequestError(f"URL scheme '{parts.scheme}' not allowed (use http/https)")
    host = parts.hostname
    if not host:
        raise OutboundRequestError("URL has no host")
    return validate_outbound_host(host, block_private=block_private)
