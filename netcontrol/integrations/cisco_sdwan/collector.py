"""Collect Manager inventory, connectivity, path quality and forwarding evidence."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from ipaddress import IPv4Address
from time import time
from typing import Any

from netcontrol.integrations import link_metrics

from . import forwarding
from .client import BUCKETS, READS, CiscoSdwanApiError, CiscoSdwanClient
from .normalize import ADMIN_FIELDS, _fresh, manager_ids, observations

_INVENTORY = ("controllers", "edges", "devices")
_DEVICE = ("uuid", "host-name", "system-ip", "site-id", "version", "lastupdated", "reachability")
_DETAIL = (*_DEVICE, "deviceType", "deviceModel", "platformFamily")
_PAGED = {"tunnels": ("moreEntries", "endId"), "quality": ("hasMoreData", "scrollId")}
_MEASUREMENTS = ("latency", "jitter", "loss_percentage")
_FIELDS = {
    "controllers": _DETAIL,
    "edges": _DETAIL,
    "devices": (*_DEVICE, "device-type", "personality", "device-model", "status"),
    **dict.fromkeys(BUCKETS, ("site-id", "uuid", "system-ip", "lastupdated")),
    "transports": ("system-ip", "color", "bfdSessionsUp", "bfdSessionsDown",
                   "controlConnectionsUp", "controlConnectionsDown", "lastupdated"),
    "tunnels": ("vdevice-dataKey", "vdevice-name", "system-ip", "local-color", "color", "proto", "state", "lastupdated"),
    "quality": ("id", "entry_time", "local_system_ip", "remote_system_ip", "local_color", "remote_color",
                "proto", "app_probe_class", *_MEASUREMENTS),
}
_KEYS = {
    **dict.fromkeys(_INVENTORY, ("uuid",)),
    **dict.fromkeys(BUCKETS, ("site-id", "uuid")),
    "transports": ("system-ip", "color"),
    "tunnels": ("vdevice-dataKey",),
    "quality": ("id",),
}
MAX_PAGES = 100
MAX_TABLES = 500
MAX_ROUTES = 100_000
MAX_DEFINITIONS = 100


def _rows(name: str, body: Any) -> list:
    if isinstance(body, dict):
        if "error" in body or "errors" in body:
            raise CiscoSdwanApiError("Manager returned an error object")
        if name == "transports":
            if "system-ip" not in body:
                raise CiscoSdwanApiError("Missing transport identity")
            return [body]
        if name not in _PAGED and "pageInfo" in body:
            page = body["pageInfo"]
            if not isinstance(page, dict) or any(page.get(k, False) is not False for k in ("moreEntries", "hasMoreData")):
                raise CiscoSdwanApiError("Unexpected continuation on a single response")
            if isinstance(body.get("data"), list):
                for key in ("count", "totalCount"):
                    if key in page and (type(page[key]) is not int or page[key] != len(body["data"])):
                        raise CiscoSdwanApiError("Inconsistent Manager row count")
        body = body.get("data")
    elif name in BUCKETS or name in _PAGED:
        raise CiscoSdwanApiError("Missing Manager data envelope")
    if not isinstance(body, list):
        raise CiscoSdwanApiError("Missing Manager row list")
    return body


def _project(name: str, item: Any) -> dict:
    if not isinstance(item, dict) or "error" in item:
        raise CiscoSdwanApiError("Invalid Manager row")
    fields = _FIELDS[name] if name == "quality" else (*_FIELDS[name], *ADMIN_FIELDS)
    row = {key: item[key] for key in fields if key in item}
    for key, value in row.items():
        if value is None:
            continue
        if key in _MEASUREMENTS:
            # Bad telemetry is a missing value, not a failed window.
            row[key] = link_metrics.number(str(value) if type(value) is int else value)
            continue
        if key in ADMIN_FIELDS and type(value) is bool:
            continue
        if type(value) not in (int, str) or len(str(value)) > 1024:
            raise CiscoSdwanApiError("Invalid Manager field")
        if key in ("site-id", "id", "app_probe_class"):
            row[key] = str(value)
    for key in _KEYS[name]:
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise CiscoSdwanApiError("Missing Manager row identity")
    if name == "tunnels" and any(
        not isinstance(row.get(k), str) or not row[k].strip() for k in ("local-color", "color", "proto")
    ):
        raise CiscoSdwanApiError("Missing BFD path identity")
    addresses = ("local_system_ip", "remote_system_ip") if name == "quality" else ("system-ip", "vdevice-name")
    for key in addresses:
        if key == "vdevice-name" and name != "tunnels":
            continue
        if name in _INVENTORY and not row.get(key):
            continue  # An unassigned edge can have a UUID but no system IP.
        try:
            IPv4Address(str(row.get(key)))
        except ValueError:
            raise CiscoSdwanApiError("Invalid Manager system IP") from None
    return row


def _check_binding(raw: dict, binding: dict) -> None:
    """Never attach another Manager's data to an already confirmed source."""
    if (
        binding.get("address") != raw["address"]
        or binding.get("server") != raw["server"]
        or not set(binding.get("managers") or ()).intersection(raw["managers"])
    ):
        raise CiscoSdwanApiError("Manager binding could not be confirmed", "binding", stop=True)


async def _read(client: CiscoSdwanClient, name: str, size: int, probe: bool) -> tuple[list[dict], int, bool]:
    # This staging belongs to one attempt. Never return a prefix as a dataset.
    seen: dict[tuple, dict] = {}
    cursor = ""
    cursors: set[str] = set()
    total = None
    for number in range(1, MAX_PAGES + 1):
        body = await client.page(name, count=size, cursor=cursor)
        rows = _rows(name, body)
        before = len(seen)
        for item in rows:
            row = _project(name, item)
            key = tuple(row[k] for k in _KEYS[name])
            if seen.setdefault(key, row) != row:
                raise CiscoSdwanApiError("Conflicting rows for one Manager identity")
        if name not in _PAGED:
            return list(seen.values()), number, False
        more_key, cursor_key = _PAGED[name]
        info = body.get("pageInfo")
        if not isinstance(info, dict) or type(info.get(more_key)) is not bool:
            raise CiscoSdwanApiError("Missing Manager completion flag")
        if "count" in info and (type(info["count"]) is not int or info["count"] != len(rows)):
            raise CiscoSdwanApiError("Inconsistent Manager page count")
        if name == "quality" and "totalCount" in info:
            if type(info["totalCount"]) is not int or total is not None and info["totalCount"] != total:
                raise CiscoSdwanApiError("Inconsistent Manager total")
            total = info["totalCount"]
        if len(rows) > size or (number > 1 or info[more_key]) and len(seen) == before:
            raise CiscoSdwanApiError("Invalid or non-advancing Manager page")
        if not info[more_key]:
            if total is not None and total != len(seen):
                raise CiscoSdwanApiError("Incomplete Manager statistics")
            return list(seen.values()), number, False
        next_id = info.get(cursor_key)
        if not isinstance(next_id, str) or not next_id.strip() or len(next_id) > 8192 or next_id in cursors:
            raise CiscoSdwanApiError("Missing or repeated Manager cursor")
        cursor = next_id
        if probe:
            return list(seen.values()), number, True
        if name == "tunnels":  # Scroll IDs may repeat while the rows advance.
            cursors.add(cursor)
    raise CiscoSdwanApiError("Manager page limit reached", "limit")


async def _policies(client: CiscoSdwanClient) -> tuple[dict, int, bool]:
    bindings = forwarding.active(_rows("central", await client.path_data("central")))
    keys = sorted({binding["id"] for binding in bindings})
    if len(keys) > MAX_DEFINITIONS:
        raise CiscoSdwanApiError("Manager policy limit reached", "limit")
    lists = {}
    for name in ("site", "vpn", "dataprefix"):
        lists[name] = _rows(name, await client.path_data(name)) if keys else []
    definitions = {}
    for key in keys:
        body = await client.path_data("definition", key)
        if not isinstance(body, dict) or any(k in body for k in ("error", "errors", "pageInfo")):
            raise CiscoSdwanApiError("Incomplete Manager definition")
        definitions[key] = body
    return forwarding.centralized(bindings, lists, definitions), 1 + (3 if keys else 0) + len(keys), False


async def _routes(client: CiscoSdwanClient, raw: dict) -> tuple[dict, int, bool]:
    tables: dict[str, list[dict]] = {}
    count = reads = 0
    edges = {row["uuid"] for row in raw["edges"]}
    for uid, device in sorted(raw["observations"]["devices"].items()):
        address = device["system-ip"]
        if uid not in edges or device["role"] != "vedge" or not address or not device["site-id"]:
            continue
        if reads >= MAX_TABLES:
            return tables, reads, True
        reads += 1
        try:
            rows = _rows("routes", await client.path_data("routes", address))
            count += len(rows)
            if count > MAX_ROUTES:
                return tables, reads, True
            now = int(time() * 1000)
            if any(not isinstance(r, dict) or len(str(r.get("lastupdated"))) > 16 or not _fresh(r, now) for r in rows):
                raise CiscoSdwanApiError("Missing or stale Manager route timestamp")
            tables[uid] = forwarding.installed(rows, address)
        except CiscoSdwanApiError as exc:
            # A missing edge table must not erase the other edges' connected networks.
            # A session restart still discards this entire attempt.
            if exc.stop or exc.kind == "refused":
                raise
    return tables, reads, len(tables) < reads


async def _collect(
    client: CiscoSdwanClient, progress: Callable[[str], None] | None, page_size: int, probe: bool,
    binding: dict | None,
) -> dict[str, Any]:
    if not 1 <= page_size <= 10_000:
        raise ValueError("BFD count must be between 1 and 10000")
    parts: dict[str, dict] = {}
    errors: list[str] = []
    raw: dict[str, Any] = {"address": client.base_url, "parts": parts, "errors": errors}
    if binding is not None and binding.get("address") != client.base_url:
        raise CiscoSdwanApiError("Manager origin changed", "binding", stop=True)
    stopped = False
    async with client.session():
        raw["server"] = client.server
        for name in (*READS, "routes", "policies"):
            if name == "routes":
                raw["inventory_complete"] = bool(raw["managers"]) and all(parts[n]["complete"] for n in _INVENTORY)
                if probe or not raw["inventory_complete"]:
                    break
                raw["observations"] = observations(raw)
            if name == BUCKETS[0]:
                raw["managers"] = manager_ids(raw)
                if binding is not None:
                    # Don't disguise a refused inventory read as a changed Manager.
                    for required in _INVENTORY:
                        if not parts[required]["complete"]:
                            raise CiscoSdwanApiError(
                                "Inventory read failed", parts[required]["reason"], stop=True, read=required
                            )
                    _check_binding(raw, binding)
            raw[name] = None
            part: dict[str, Any] = {"complete": False, "items": 0, "pages": 0, "reason": "not_tried"}
            parts[name] = part
            if stopped:
                continue
            if progress:
                progress(f"Cisco SD-WAN: {name}")
            part["attempted_at"] = datetime.now(UTC).isoformat()
            rows: dict | list
            try:
                if name == "routes":
                    rows, pages, more = await client.dataset(partial(_routes, client, raw))
                elif name == "policies":
                    rows, pages, more = await client.dataset(partial(_policies, client))
                else:
                    rows, pages, more = await client.dataset(partial(_read, client, name, page_size, probe))
            except CiscoSdwanApiError as exc:
                errors.append(f"{name}: {exc.detail}")
                part.update(reason=exc.kind, error=exc.detail)
                stopped = exc.stop
            else:
                raw[name] = rows
                if name == "routes" and more:
                    errors.append("routes: one or more edge tables unavailable")
                count = len(rows["bindings"]) if name == "policies" and isinstance(rows, dict) else len(rows)
                part.update(complete=not more, items=count, pages=pages,
                            reason="partial" if more else "verified" if count else "empty")
    raw["stats"] = dict(client.stats)
    raw["stopped"] = stopped
    if not raw["managers"]:
        errors.append("No undisputed Manager identity was visible in inventory")
    raw["complete"] = not errors and all(part["complete"] for part in parts.values())
    return raw


async def collect_cisco_sdwan(
    client: CiscoSdwanClient, progress: Callable[[str], None] | None = None, *, page_size: int = 1000,
    binding: dict | None = None,
) -> dict[str, Any]:
    """Return projected evidence and observations, not a publishable snapshot.

    A failed sign-in or unsupported Manager raises. Individual read failures
    leave that part None and preserve successful parts, including empty lists.
    Pass the confirmed check_access binding on subsequent collections.
    Never replace inventory when inventory_complete is false.
    """
    raw = await _collect(client, progress, page_size, False, binding)
    if "observations" not in raw:
        raw["observations"] = observations(raw)
    return raw


async def check_access(client: CiscoSdwanClient, *, binding: dict | None = None) -> dict[str, Any]:
    """Check the required reads and probe optional ones without following BFD cursors."""
    raw = await _collect(client, None, 1000, True, binding)
    ok = raw["inventory_complete"] and not raw["stopped"]
    return {
        "ok": ok,
        "binding": {key: raw[key] for key in ("address", "server", "managers")} if ok else None,
        "parts": raw["parts"], "errors": raw["errors"],
    }
