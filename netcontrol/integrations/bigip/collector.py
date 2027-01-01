"""F5 BIG-IP collector: one read-only pass over a device.

Design: ``docs/superpowers/specs/2026-12-31-f5-big-ip-integration-design.md``
("The calls", rows 3 to 10, 12, 13 and 19; "Large installs"). It reads the
devices, the high availability state (device groups, traffic groups, and the
failover and configuration sync status), the virtual servers and the pools
with their members, part by part and page by page. ``collect_network``
reads, apart from a pass, what the topology map and path trace need (rows
14 and 16 and the static routes).

A partial read proves nothing about the rest
--------------------------------------------
Each part reports its own outcome. A part that failed, was refused or came
back incomplete is ``None`` in the result, never an empty list, so nothing
downstream can take "not read" for "no objects". A refused right (403) or a
call the release does not have (404) fails its part only and the pass goes
on; a failure that would repeat (the device unreachable, an untrusted
certificate, a refused sign-in, a rate limit that does not lift) ends the
pass, and what was read before it is kept.

What is kept
------------
Configuration objects keep only the properties in the allow-lists below,
keyed by ``fullPath`` (two partitions may hold the same name). The device
collection, which can carry a key and a certificate, is also read with
``$select``. Statistics keep every field as the device names it: the design
marks those names ``[lab]`` (no device was available), so nothing here
depends on them; :func:`statistics_tree` only unwraps the documented
``nestedStats`` nesting.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

from netcontrol.integrations.bigip.client import (
    DEFAULT_PAGE_SIZE,
    KIND_NOT_FOUND,
    BigIpApiError,
    BigIpClient,
)

SCHEMA = 1
# Pages are smaller where the children come with each object.
EXPANDED_PAGE_SIZE = 100
# The oldest release line the design accepts.
MIN_VERSION = (13, 1)
_MAX_ERROR_CHARS = 400

_NAMES = ("name", "partition", "fullPath")

DEVICE_FIELDS = (
    *_NAMES,
    "hostname",
    "selfDevice",
    "managementIp",
    "version",
    "build",
    "edition",
    "product",
    "platformId",
    "marketingName",
    "chassisId",
    "chassisType",
    "baseMac",
    "failoverState",
    "configsyncIp",
    "unicastAddress",
    "mirrorIp",
    "activeModules",
    "timeZone",
)
DEVICE_GROUP_FIELDS = (*_NAMES, "type", "autoSync", "networkFailover", "hidden")
DEVICE_GROUP_MEMBER_FIELDS = _NAMES
TRAFFIC_GROUP_FIELDS = (
    *_NAMES,
    "isFloating",
    "haOrder",
    "failoverMethod",
    "mac",
    "unitId",
    "autoFailbackEnabled",
)
VIRTUAL_FIELDS = (
    *_NAMES,
    "description",
    "destination",
    "mask",
    "source",
    "ipProtocol",
    "enabled",
    "disabled",
    "pool",
    "translateAddress",
    "translatePort",
    "sourcePort",
    "vlans",
    "vlansEnabled",
    "vlansDisabled",
    "rules",
    # The kinds of virtual server that take traffic without a pool, or refuse it.
    "ipForward",
    "l2Forward",
    "reject",
)
SOURCE_TRANSLATION_FIELDS = ("type", "pool")
PROFILE_FIELDS = (*_NAMES, "context")
POOL_FIELDS = (
    *_NAMES,
    "description",
    "monitor",
    "loadBalancingMode",
    "minActiveMembers",
    "minUpMembers",
    "allowNat",
    "allowSnat",
)
MEMBER_FIELDS = (
    *_NAMES,
    "address",
    "session",
    "state",
    "priorityGroup",
    "ratio",
    "connectionLimit",
    "monitor",
    "ephemeral",
)
VOLUME_FIELDS = ("name", "active", "product", "version", "build", "basebuild", "status")
SELF_IP_FIELDS = (*_NAMES, "address", "vlan", "floating", "trafficGroup")
ROUTE_FIELDS = (*_NAMES, "network", "gw", "tmInterface", "blackhole", "pool")
SNAT_POOL_FIELDS = (*_NAMES, "members")

_EXPAND = {"expandSubcollections": "true"}


def pick(item: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """``item`` reduced to ``fields``: every other property is dropped."""
    return {name: item[name] for name in fields if name in item}


def _children(item: dict[str, Any], reference: str, fields: tuple[str, ...]) -> list[dict[str, Any]] | None:
    """The expanded children under ``reference`` (``membersReference`` and
    the like), each reduced to ``fields``; ``None`` when the device sent the
    link without the children, so they are unknown, not absent."""
    found = item.get(reference)
    items = found.get("items") if isinstance(found, dict) else None
    if not isinstance(items, list):
        return None
    return [pick(child, fields) for child in items if isinstance(child, dict)]


def _device(item: dict[str, Any]) -> dict[str, Any]:
    return pick(item, DEVICE_FIELDS)


def _device_group(item: dict[str, Any]) -> dict[str, Any]:
    return {
        **pick(item, DEVICE_GROUP_FIELDS),
        "devices": _children(item, "devicesReference", DEVICE_GROUP_MEMBER_FIELDS),
    }


def _traffic_group(item: dict[str, Any]) -> dict[str, Any]:
    return pick(item, TRAFFIC_GROUP_FIELDS)


def _virtual(item: dict[str, Any]) -> dict[str, Any]:
    kept = pick(item, VIRTUAL_FIELDS)
    translation = item.get("sourceAddressTranslation")
    if isinstance(translation, dict):
        kept["sourceAddressTranslation"] = pick(translation, SOURCE_TRANSLATION_FIELDS)
    kept["profiles"] = _children(item, "profilesReference", PROFILE_FIELDS)
    return kept


def _member(item: dict[str, Any]) -> dict[str, Any]:
    kept = pick(item, MEMBER_FIELDS)
    fqdn = item.get("fqdn")
    if isinstance(fqdn, dict) and fqdn.get("name"):
        kept["fqdn"] = {"name": fqdn["name"]}
    return kept


def _pool(item: dict[str, Any]) -> dict[str, Any]:
    kept = pick(item, POOL_FIELDS)
    found = item.get("membersReference")
    items = found.get("items") if isinstance(found, dict) else None
    kept["members"] = (
        [_member(child) for child in items if isinstance(child, dict)] if isinstance(items, list) else None
    )
    return kept


def _volume(item: dict[str, Any]) -> dict[str, Any]:
    return pick(item, VOLUME_FIELDS)


def _self_ip(item: dict[str, Any]) -> dict[str, Any]:
    return pick(item, SELF_IP_FIELDS)


def _route(item: dict[str, Any]) -> dict[str, Any]:
    return pick(item, ROUTE_FIELDS)


def _snat_pool(item: dict[str, Any]) -> dict[str, Any]:
    return pick(item, SNAT_POOL_FIELDS)


# ── Statistics ───────────────────────────────────────────────────────────────


def entry_key(key: str) -> str:
    """The object a statistics entry is about, from the link that keys it:
    ``/Partition/name`` for ``.../~Partition~name/stats``, else the last
    part of the path that is not ``stats``. A key that is no link is kept."""
    if "/" not in key:
        return key
    try:
        path = unquote(urlsplit(key).path)
    except ValueError:
        return key
    parts = [part for part in path.split("/") if part and part != "stats"]
    for part in reversed(parts):
        if part.startswith("~"):
            return part.replace("~", "/")
    return parts[-1] if parts else key


def statistics_tree(entries: Any) -> dict[str, dict[str, Any]]:
    """The ``entries`` of a statistics answer as
    ``{object: {"fields": {...}, "children": {...}}}``.

    The vendor nests each object as ``{"nestedStats": {"entries": {...}}}``
    and each value as ``{"value": n}`` or ``{"description": "text"}``. A
    field keeps its own name and value; an entry that nests again (the
    members under a pool) becomes a child tree. Nothing is renamed or
    interpreted here."""
    tree: dict[str, dict[str, Any]] = {}
    if not isinstance(entries, dict):
        return tree
    for key, value in entries.items():
        nested = value.get("nestedStats") if isinstance(value, dict) else None
        inner = nested.get("entries") if isinstance(nested, dict) else None
        if not isinstance(inner, dict):
            continue
        fields: dict[str, Any] = {}
        children: dict[str, Any] = {}
        for name, found in inner.items():
            if isinstance(found, dict) and isinstance(found.get("nestedStats"), dict):
                children.update(statistics_tree({name: found}))
            elif isinstance(found, dict) and "value" in found:
                fields[name] = found["value"]
            elif isinstance(found, dict) and "description" in found:
                fields[name] = found["description"]
        tree[entry_key(str(key))] = {"fields": fields, "children": children}
    return tree


# ── The parts of a pass ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Read:
    """One call of a pass. ``paths`` are tried in order while the device
    answers 404 (a path the vendor's pages disagree on). ``shape`` reduces a
    configuration object to its allow-list; a read without one is a
    statistics read. ``counted`` says its objects count as the section's."""

    key: str
    section: str
    label: str
    paths: tuple[str, ...]
    shape: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    expand: bool = False
    select: tuple[str, ...] = ()
    counted: bool = False


SECTION_DEVICES = "devices"
SECTION_HA = "high_availability"
SECTION_VIRTUAL_SERVERS = "virtual_servers"
SECTION_POOLS = "pools"
SECTIONS = (SECTION_DEVICES, SECTION_HA, SECTION_VIRTUAL_SERVERS, SECTION_POOLS)
# Read by ``collect_network``, apart from the sections of a pass.
SECTION_NETWORK = "network"

DEVICES_READ = Read(
    "devices", SECTION_DEVICES, "devices", ("/mgmt/tm/cm/device",), _device, select=DEVICE_FIELDS, counted=True
)
# Only when the device collection gave no version.
VOLUMES_READ = Read("software_volumes", SECTION_DEVICES, "software volumes", ("/mgmt/tm/sys/software/volume",), _volume)
READS: tuple[Read, ...] = (
    DEVICES_READ,
    Read(
        "device_groups",
        SECTION_HA,
        "device groups",
        ("/mgmt/tm/cm/device-group",),
        _device_group,
        expand=True,
        counted=True,
    ),
    Read("traffic_groups", SECTION_HA, "traffic groups", ("/mgmt/tm/cm/traffic-group",), _traffic_group, counted=True),
    Read("traffic_group_status", SECTION_HA, "traffic group status", ("/mgmt/tm/cm/traffic-group/stats",)),
    Read("sync_status", SECTION_HA, "configuration sync status", ("/mgmt/tm/cm/sync-status",)),
    Read("failover_status", SECTION_HA, "failover status", ("/mgmt/tm/cm/failover-status",)),
    Read(
        "virtual_servers",
        SECTION_VIRTUAL_SERVERS,
        "virtual servers",
        ("/mgmt/tm/ltm/virtual",),
        _virtual,
        expand=True,
        counted=True,
    ),
    Read("virtual_server_status", SECTION_VIRTUAL_SERVERS, "virtual server status", ("/mgmt/tm/ltm/virtual/stats",)),
    Read("pools", SECTION_POOLS, "pools and members", ("/mgmt/tm/ltm/pool",), _pool, expand=True, counted=True),
    # The vendor's guide prints the request as the second path and the
    # answer's own link as the first.
    Read(
        "pool_status",
        SECTION_POOLS,
        "pool and member status",
        ("/mgmt/tm/ltm/pool/members/stats", "/mgmt/tm/ltm/pool/stats"),
    ),
)


# What the topology map and path trace need beside a pass (design rows 14
# and 16, and the route table): the self addresses with their VLANs, the
# static routes and the SNAT pools. They are no part of ``READS``: a device
# or an account that refuses them keeps its availability readings complete.
NETWORK_READS: tuple[Read, ...] = (
    Read("self_ips", SECTION_NETWORK, "self IP addresses", ("/mgmt/tm/net/self",), _self_ip),
    Read("routes", SECTION_NETWORK, "routes", ("/mgmt/tm/net/route",), _route),
    Read("snat_pools", SECTION_NETWORK, "SNAT pools", ("/mgmt/tm/ltm/snatpool",), _snat_pool),
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _error_text(exc: BigIpApiError) -> str:
    text = str(exc)
    if exc.detail and exc.detail not in text:
        text = f"{text}: {exc.detail}"
    return text[:_MAX_ERROR_CHARS]


def _new_part() -> dict[str, Any]:
    return {"complete": False, "items": 0, "pages": 0, "error": "", "reason": ""}


async def _run(client: BigIpClient, read: Read, page_size: int | None) -> tuple[Any, int, int]:
    """The data of one read, the pages it took and the objects it holds."""
    last: BigIpApiError | None = None
    for path in read.paths:
        try:
            if read.shape is None:
                entries, pages = await client.get_statistics(path, page_size=page_size or DEFAULT_PAGE_SIZE)
                tree = statistics_tree(entries)
                return tree, pages, len(tree)
            params = dict(_EXPAND) if read.expand else {}
            if read.select:
                params["$select"] = ",".join(read.select)
            size = page_size or (EXPANDED_PAGE_SIZE if read.expand else DEFAULT_PAGE_SIZE)
            items, pages = await client.get_collection(path, params=params, page_size=size)
            shaped = [read.shape(item) for item in items]
            return shaped, pages, len(shaped)
        except BigIpApiError as exc:
            if exc.kind != KIND_NOT_FOUND:
                raise
            last = exc
    assert last is not None  # a read names at least one path
    raise last


def is_true(value: Any) -> bool:
    """The device writes a yes as ``true`` or as the text ``"true"``."""
    return value is True or str(value).strip().lower() == "true"


def self_device(devices: list[dict[str, Any]] | None) -> dict[str, Any]:
    """The entry of the device that answered, among the devices it lists."""
    return next((device for device in devices or [] if is_true(device.get("selfDevice"))), {})


def version_tuple(version: str) -> tuple[int, int] | None:
    found = re.match(r"\s*(\d+)\.(\d+)", version or "")
    return (int(found.group(1)), int(found.group(2))) if found else None


async def reporting_device(read: Callable[[Read], Awaitable[list[dict[str, Any]] | None]]) -> dict[str, Any]:
    """Resolve the local version the same way during Test Login and collection."""
    source = dict(self_device(await read(DEVICES_READ)))
    if not source.get("version"):
        volumes = await read(VOLUMES_READ)
        volume = next((item for item in volumes or [] if is_true(item.get("active"))), {})
        for name in ("version", "build", "product"):
            if volume.get(name) and not source.get(name):
                source[name] = volume[name]
    return source


async def collect_bigip(
    client: BigIpClient,
    progress: Callable[[str], None] | None = None,
    *,
    page_size: int | None = None,
) -> dict[str, Any]:
    """One full read of the BIG-IP behind ``client``.

    Signs in when the client has no token; that step raises
    :class:`BigIpApiError` (nothing can be read without it). After it
    nothing raises: each part reports its outcome under ``parts``
    (``complete``, ``items``, ``pages``, ``error``, ``reason``) and each
    section under ``sections`` (``attempted_at``, ``complete``, ``items``,
    ``error``); ``errors`` lists the failures as sentences. A part that is
    not complete is ``None`` in the result. ``page_size`` overrides the page
    sizes (tests). The caller keeps or closes the client.
    """
    await client.sign_in()
    data: dict[str, Any] = {}
    parts: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    attempted: dict[str, str] = {}
    stopped = ""

    async def attempt(read: Read) -> Any:
        nonlocal stopped
        part = _new_part()
        parts[read.key] = part
        data[read.key] = None
        if stopped:
            part.update(error=f"not read: {stopped}", reason="not_read")
            return
        if progress is not None:
            progress(f"big-ip {read.label}")
        attempted.setdefault(read.section, _now())
        try:
            found, pages, count = await _run(client, read, page_size)
        except BigIpApiError as exc:
            part.update(error=_error_text(exc), reason=exc.kind)
            errors.append(f"{read.label}: {part['error']}")
            if exc.stop:
                stopped = part["error"]
            return
        data[read.key] = found
        part.update(complete=True, items=count, pages=pages)
        return found

    source = await reporting_device(attempt)
    found_version = version_tuple(str(source.get("version") or ""))
    if found_version is not None and found_version < MIN_VERSION and not stopped:
        stopped = (
            f"BIG-IP {source['version']} is older than "
            f"{MIN_VERSION[0]}.{MIN_VERSION[1]}, the oldest release Plexus reads"
        )
        errors.append(stopped)
    for read in READS:
        if read is not DEVICES_READ:
            await attempt(read)

    by_section: dict[str, list[Read]] = {name: [] for name in SECTIONS}
    for read in (*READS, VOLUMES_READ):
        if read.key in parts:
            by_section[read.section].append(read)
    sections = {
        name: {
            "attempted_at": attempted.get(name, ""),
            "complete": all(parts[read.key]["complete"] for read in reads),
            "items": sum(parts[read.key]["items"] for read in reads if read.counted),
            "error": "; ".join(
                f"{read.label}: {parts[read.key]['error']}" for read in reads if parts[read.key]["error"]
            ),
        }
        for name, reads in by_section.items()
    }
    return {
        "schema": SCHEMA,
        "address": client.base_url,
        "source": source,
        **data,
        "parts": parts,
        "sections": sections,
        "complete": not stopped and all(section["complete"] for section in sections.values()),
        "errors": errors,
        "stats": dict(client.stats),
    }


async def collect_network(
    client: BigIpClient,
    progress: Callable[[str], None] | None = None,
    *,
    page_size: int | None = None,
) -> dict[str, Any]:
    """The ``NETWORK_READS`` of the BIG-IP behind ``client``, after a pass
    (``collect_bigip``) on the same sign-in. Never raises: each read is a
    list, or ``None`` when it failed, with its outcome under ``parts`` as a
    pass reports it. A failure that would repeat ends the reads."""
    found: dict[str, Any] = {"parts": {}}
    stopped = ""
    for read in NETWORK_READS:
        part = _new_part()
        found["parts"][read.key] = part
        found[read.key] = None
        if stopped:
            part.update(error=f"not read: {stopped}", reason="not_read")
            continue
        if progress is not None:
            progress(f"big-ip {read.label}")
        try:
            items, pages, count = await _run(client, read, page_size)
        except BigIpApiError as exc:
            part.update(error=_error_text(exc), reason=exc.kind)
            if exc.stop:
                stopped = part["error"]
            continue
        found[read.key] = items
        part.update(complete=True, items=count, pages=pages)
    return found
