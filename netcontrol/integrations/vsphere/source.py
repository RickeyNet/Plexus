"""A vCenter or an ESXi host as a source: its settings, the messages of a
failed test or collection, and what a collection stores.

The entry is stored like every other source (``meraki_orgs``, provider
``vsphere``): the address, the user name and an optional CA certificate are
its settings, the password is its write-only secret (encrypted at rest) and
its ``org_id`` is the vCenter's instance ID, pinned the first time the
vCenter answers so that another server behind the same address is refused
before it is sent the password. An ESXi host gives no such ID and has none.

A collection stores the inventory as it was read (``snapshot["inventory"]``,
the collector's result) with its counts. The snapshot has no nodes, sites or
edges: its hosts are put on the map from the stored inventory
(``netcontrol.integrations.virtual_hosts``).
Availability tracking reads the hosts, clusters, datastores and virtual
machines from the stored inventory (``vsphere.availability``).
"""

from __future__ import annotations

import re
import ssl
from datetime import UTC, datetime
from typing import Any

from netcontrol.integrations.vsphere.client import VsphereApiError

PROVIDER = "vsphere"
SOURCE = "VMware vSphere API"
# The shared snapshot format (``meraki.normalize.SCHEMA_VERSION``).
SCHEMA_VERSION = 1
# The snapshot key that holds the collector's result.
INVENTORY_KEY = "inventory"

MAX_USERNAME_CHARS = 120
# A CA bundle: a few certificates of some 2 KB each.
MAX_CA_PEM_CHARS = 65536

DEFAULT_OPTIONS: dict[str, Any] = {
    # The account Plexus signs in with; its password is the entry's secret.
    "username": "",
    # PEM certificates to trust instead of the system store (a private CA).
    # The certificate is always checked: there is no switch to turn that off.
    "ca_pem": "",
}

CA_PEM_INVALID = (
    "CA certificate: paste one or more certificates in PEM form "
    "(-----BEGIN CERTIFICATE----- ... -----END CERTIFICATE-----), and no private key"
)

_PEM_ANY_BEGIN = "-----BEGIN"
_PEM_CERT_BEGIN = "-----BEGIN CERTIFICATE-----"
_PEM_CERT_END = "-----END CERTIFICATE-----"
_UUID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")

READ_ONLY_ROLE_HINT = (
    "Give the account the Read-only role at the top of the inventory and let it apply to everything below"
)


def _certificate_blocks(text: str) -> list[str]:
    """The certificate blocks of ``text`` in order, or none when it holds a
    PEM block of another kind (a private key) or one that never ends. One
    pass with plain searches: the text is what a person pasted, and a
    pattern that looks ahead for each block's end is slow on crafted text."""
    blocks: list[str] = []
    pos = 0
    while (start := text.find(_PEM_ANY_BEGIN, pos)) >= 0:
        if not text.startswith(_PEM_CERT_BEGIN, start):
            return []
        end = text.find(_PEM_CERT_END, start + len(_PEM_CERT_BEGIN))
        if end < 0:
            return []
        pos = end + len(_PEM_CERT_END)
        blocks.append(text[start:pos])
    return blocks


def clean_ca_pem(raw: object) -> str:
    """The CA bundle as it is stored: its certificate blocks, each on its
    own lines. Raises ``ValueError`` for text that holds anything else in
    PEM form (a private key), no certificate, or one that does not parse."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if len(text) > MAX_CA_PEM_CHARS:
        raise ValueError(CA_PEM_INVALID)
    blocks = _certificate_blocks(text)
    if not blocks:
        raise ValueError(CA_PEM_INVALID)
    bundle = "\n".join("\n".join(line.strip() for line in b.splitlines() if line.strip()) for b in blocks)
    try:
        # With ``cadata`` nothing but the bundle is loaded: it only has to parse.
        ssl.create_default_context(cadata=bundle)
    except (ssl.SSLError, ValueError):
        raise ValueError(CA_PEM_INVALID) from None
    return bundle + "\n"


def sanitize_options(raw: object) -> dict[str, Any]:
    """Coerce stored or submitted options onto the known ones. A CA bundle
    that is not one is dropped (``check_options`` refuses it at save time,
    with the reason)."""
    src = raw if isinstance(raw, dict) else {}
    opts = dict(DEFAULT_OPTIONS)
    opts["username"] = str(src.get("username") or "").strip()[:MAX_USERNAME_CHARS]
    try:
        opts["ca_pem"] = clean_ca_pem(src.get("ca_pem"))
    except ValueError:
        opts["ca_pem"] = ""
    return opts


def check_options(raw: object) -> None:
    """Raise ``ValueError`` (a message for the person) for an option that
    cannot be stored."""
    if isinstance(raw, dict):
        clean_ca_pem(raw.get("ca_pem"))


def pinned_instance_uuid(org_id: object) -> str:
    """The vCenter instance ID an entry is pinned to, or ``""`` when its
    ``org_id`` holds none (not yet answered, or an ESXi host)."""
    text = str(org_id or "").strip().lower()
    return text if _UUID.match(text) else ""


def error_message(exc: VsphereApiError) -> str:
    """Why a test or a collection failed, for the person: a refused user
    name or password, a certificate Plexus does not trust and a right the
    account lacks each read differently and say what to change. Never holds
    the password, the session or a SOAP body."""
    if exc.certificate:
        # The client's own sentence: what was refused and the two ways out.
        return str(exc)
    if exc.invalid_login:
        return (
            "vSphere rejected the user name or password. Check both on this source; "
            "the account may also be locked or disabled"
        )
    if exc.no_permission:
        right = f" ({exc.privilege})" if exc.privilege else ""
        return f"The vSphere account signed in but lacks a right it needs{right}. {READ_ONLY_ROLE_HINT}"
    detail = f": {exc.detail}" if exc.detail and exc.detail not in str(exc) else ""
    if exc.status_code is None or exc.fault:
        # No HTTP answer, a check Plexus makes itself, or another fault.
        return f"{exc}{detail}"
    return f"vSphere API error (HTTP {exc.status_code}){detail}"


# Why a test failed, for the screen that shows it: each gets its own heading.
REASON_PASSWORD = "password"  # nosec B105 - the name of a failure, not a password
REASON_CERTIFICATE = "certificate"
REASON_PERMISSION = "permission"


def failure_reason(exc: VsphereApiError) -> str:
    """Which of the three failures a person can fix on the entry or the
    account this is, or ``""`` for any other."""
    if exc.certificate:
        return REASON_CERTIFICATE
    if exc.invalid_login:
        return REASON_PASSWORD
    return REASON_PERMISSION if exc.no_permission else ""


def nothing_visible_message() -> str:
    """The account signed in and no call was refused, yet it sees no host
    and no virtual machine: that is how a missing right usually shows."""
    return f"The vSphere account signed in but can see no host and no virtual machine. {READ_ONLY_ROLE_HINT}"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def access_message(about: dict[str, str], seen: dict[str, int]) -> str:
    """What a successful test says: what answered and what the account sees."""
    kind = "vCenter" if about.get("apiType") == "VirtualCenter" else "ESXi host"
    version = f" {about['version']}" if about.get("version") else ""
    return (
        f"Sign-in OK: {kind}{version}, {_count(seen.get('hosts', 0), 'host')}, "
        f"{_count(seen.get('virtual_machines', 0), 'virtual machine')} (templates included)"
    )


def source_detail(summary: dict[str, Any]) -> str:
    """One line about the newest collection, for the list of sources."""
    return (
        f"{_count(int(summary.get('hosts') or 0), 'host')}, "
        f"{_count(int(summary.get('virtual_machines') or 0), 'virtual machine')}"
    )


def build_snapshot(raw: dict, _inventory: object = None) -> dict[str, Any]:
    """What a collection stores: the inventory as read, its counts and the
    parts that could not be read as collection warnings. No nodes, sites or
    edges: the hosts are drawn from the inventory (see the module docstring)."""
    found = raw.get("source")
    source: dict[str, Any] = found if isinstance(found, dict) else {}
    name = str(raw.get("name") or source.get("name") or "vSphere")
    lists = ("datacenters", "clusters", "hosts", "virtual_machines", "datastores", "virtual_switches")
    counts = {key: len(raw.get(key) or []) for key in lists}
    parts = raw.get("sections")
    sections: dict[str, Any] = parts if isinstance(parts, dict) else {}
    errors: list[dict[str, Any]] = [
        {"scope": name, "path": key, "status": None, "message": str(status.get("error"))}
        for key, status in sections.items()
        if isinstance(status, dict) and status.get("error")
    ]
    errors.extend(
        {
            "scope": name,
            "path": f"{key}: {refused.get('object')} {refused.get('property')}",
            "status": None,
            "message": f"The account may not read this value ({refused.get('fault') or 'refused'})",
        }
        for key, status in sections.items()
        if isinstance(status, dict)
        for refused in status.get("refused") or []
        if isinstance(refused, dict)
    )
    performance = raw.get("performance")
    if isinstance(performance, dict) and performance.get("error"):
        errors.append(
            {
                "scope": name,
                "path": "disk latency and network traffic",
                "status": None,
                "message": str(performance["error"]),
                # Leaves hosts and machines without these values; it says
                # nothing about what exists (``availability.clean_entity_types``).
                "measurement": True,
            }
        )
    return {
        "schema": SCHEMA_VERSION,
        "provider": PROVIDER,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "org": {"id": str(source.get("instance_uuid") or ""), "name": name, "url": str(raw.get("url") or "")},
        "summary": {
            # The snapshot itself holds no map site or device.
            "sites": 0,
            "devices": 0,
            "kind": str(source.get("kind") or ""),
            "version": str(source.get("version") or ""),
            "complete": bool(raw.get("complete")),
            **counts,
        },
        "collection": {
            "sources": [SOURCE],
            "stats": raw.get("stats") or {},
            "errors": errors,
            "options": {},
        },
        "sites": [],
        "nodes": [],
        "edges": [],
        INVENTORY_KEY: {key: value for key, value in raw.items() if key not in ("name", "url")},
    }
