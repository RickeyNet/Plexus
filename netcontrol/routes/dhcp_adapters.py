"""dhcp_adapters.py -- External DHCP server adapters for scope/lease sync.

Supports three providers:
  - kea       : ISC Kea DHCP control agent (HTTP JSON command API)
  - windows   : Windows DHCP via a REST shim that returns Get-DhcpServerv4Scope/
                Get-DhcpServerv4Lease as JSON (path: /scopes, /leases)
  - infoblox  : Infoblox WAPI (network + lease objects)

More kinds of server are never synced here: ``opnsense`` (an OPNsense
firewall's topology collection creates it and replaces its leases) and those
of the lease feed (``netcontrol.routes.lease_feed``: a Cato account's,
Appgate collective's, Cisco FMC's, Palo Alto Panorama's or Meraki
organization's topology collection creates it and replaces its leases and
scopes, provider ``cato``, ``appgate``, ``fmc``, ``panorama`` or
``meraki``); see ``COLLECTION_FED_PROVIDERS``.
"""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime
from typing import Any

import httpx
import routes.database as db

from netcontrol.integrations.dhcp_pools import pool_bounds
from netcontrol.sync.transport import canonical_address, canonical_subnet, coerce_list, request_json

_HTTP_TIMEOUT_SECONDS = 30.0
_VALID_PROVIDERS = {"kea", "windows", "infoblox"}
# Lease sources that are not pulled by this module: their rows are created
# and their leases replaced by another collection (an OPNsense firewall's
# topology source, ``netcontrol.routes.opnsense_collection``; the sources of
# the lease feed, ``netcontrol.routes.lease_feed.FEEDS``, by their topology
# provider; an OPNsense firewall has one server of each kind, see
# ``lease_feed``). They cannot be added or synced from the DHCP servers API.
DHCP_PROVIDER_OPNSENSE = "opnsense"
DHCP_PROVIDER_CATO = "cato"
LEASE_FEED_PROVIDERS = frozenset({DHCP_PROVIDER_CATO, DHCP_PROVIDER_OPNSENSE, "appgate", "fmc", "panorama", "meraki"})
COLLECTION_FED_PROVIDERS = frozenset({DHCP_PROVIDER_OPNSENSE, *LEASE_FEED_PROVIDERS})
# What refusing to sync such a server says.
COLLECTION_FED_SYNC_MESSAGE = (
    "collection_fed: this server's leases are updated by the topology source that feeds it; build that source"
)


def is_collection_fed(provider: str | None) -> bool:
    """Whether a DHCP server's leases (or an IPAM source's allocations, see
    ``netcontrol.routes.ipam_adapters``) come from another collection, not
    a sync: such a row is never contacted, synced, validated or pushed to."""
    return str(provider or "").strip().lower() in COLLECTION_FED_PROVIDERS


async def collection_fed_server(
    *, provider: str, base_url: str, name: str, notes: str, created_by: str, create: bool = True
) -> dict | None:
    """The ``dhcp_servers`` row a collection of a collection-fed
    ``provider`` fills, matched by ``base_url`` (its stable key), created on
    first use (unless ``create`` is off: ``None`` then) and renamed to
    ``name`` when its source was renamed."""
    servers = await db.list_dhcp_servers()
    server = next((s for s in servers if s.get("provider") == provider and s.get("base_url") == base_url), None)
    if server is None:
        if not create:
            return None
        return await db.create_dhcp_server(
            provider=provider, name=name, base_url=base_url, auth_type="none", notes=notes, created_by=created_by
        )
    if server.get("name") != name:
        server = await db.update_dhcp_server(int(server["id"]), name=name) or server
    return server


_PROVIDER_INFO = {
    "kea": {
        "name": "ISC Kea DHCP",
        "auth_types": ["none", "basic"],
        "notes": "Posts JSON commands (config-get, lease4-get-all) to the Kea control agent.",
    },
    "windows": {
        "name": "Windows DHCP",
        "auth_types": ["basic", "token"],
        "notes": (
            "Expects /scopes and /leases endpoints returning normalized JSON arrays. Exclusion ranges are read "
            "from an optional /exclusions endpoint or each scope's ExclusionRanges."
        ),
    },
    "infoblox": {
        "name": "Infoblox DHCP",
        "auth_types": ["basic", "token"],
        "notes": "Uses WAPI /network and /lease endpoints.",
    },
}


class DhcpAdapterError(RuntimeError):
    """Raised when a DHCP provider config or response is invalid."""


def normalize_dhcp_provider(raw: str | None) -> str:
    provider = str(raw or "").strip().lower()
    if provider not in _VALID_PROVIDERS:
        raise ValueError("invalid_provider")
    return provider


def get_dhcp_provider_catalog() -> list[dict]:
    return [
        {
            "id": provider,
            "name": info["name"],
            "auth_types": list(info["auth_types"]),
            "notes": info["notes"],
        }
        for provider, info in sorted(_PROVIDER_INFO.items())
    ]


async def _fetch_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | list[Any] | None = None,
    auth=None,
    verify: bool = True,
) -> Any:
    return await request_json(
        method,
        url,
        headers=headers,
        params=params,
        json_body=json_body,
        auth=auth,
        verify=verify,
        timeout_s=_HTTP_TIMEOUT_SECONDS,
        error_cls=DhcpAdapterError,
    )


def _normalize_subnet(value: str) -> str:
    try:
        return canonical_subnet(value)
    except ValueError as exc:
        raise DhcpAdapterError(f"Invalid subnet returned by DHCP provider: {str(value or '').strip()}") from exc


def _normalize_address(value: str) -> str:
    try:
        return canonical_address(value)
    except ValueError as exc:
        raise DhcpAdapterError(f"Invalid IP returned by DHCP provider: {str(value or '').strip()}") from exc


def _normalize_mac(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    cleaned = "".join(ch for ch in raw if ch in "0123456789abcdef")
    if len(cleaned) != 12:
        return raw
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


_coerce_list = coerce_list


def _build_auth(server: dict, auth_config: dict) -> tuple[dict[str, str], Any]:
    headers: dict[str, str] = {}
    auth = None
    auth_type = str(server.get("auth_type") or "none").strip().lower()
    if auth_type == "basic":
        username = str(auth_config.get("username") or "").strip()
        password = str(auth_config.get("password") or "")
        if not username:
            raise DhcpAdapterError("Basic auth requires auth_config.username")
        auth = (username, password)
    elif auth_type == "token":
        token = str(auth_config.get("token") or auth_config.get("api_token") or "").strip()
        if not token:
            raise DhcpAdapterError("Token auth requires auth_config.token")
        headers["Authorization"] = f"Token {token}"
    return headers, auth


def _scope_utilization(total: int, used: int) -> tuple[int, int, int]:
    total_int = max(0, int(total or 0))
    used_int = max(0, int(used or 0))
    if used_int > total_int and total_int > 0:
        used_int = total_int
    free_int = max(0, total_int - used_int)
    return total_int, used_int, free_int


def _kea_subnet_total(subnet: str) -> int:
    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return 0
    if net.prefixlen >= net.max_prefixlen - 1:
        return net.num_addresses
    return max(0, net.num_addresses - 2)


def _kea_pool_ranges(pools: object) -> list[tuple[str, str]]:
    """The (first, last) addresses of every pool of a Kea subnet, in the
    order given: a pool is ``<first> - <last>`` or a CIDR. One that is
    neither, or whose ends are no ascending pair of one family, is left out."""
    found: list[tuple[str, str]] = []
    for pool in pools if isinstance(pools, list) else []:
        bounds = pool_bounds(str(pool.get("pool") or "")) if isinstance(pool, dict) else None
        if not bounds:
            continue
        try:
            first, last = ipaddress.ip_address(bounds[0]), ipaddress.ip_address(bounds[1])
        except ValueError:
            continue
        if first.version == last.version and int(first) <= int(last):
            found.append((str(first), str(last)))
    return found


def _further_pool_rows(external_id: str, subnet_text: str, name: str, ranges: list[tuple[str, str]]) -> list[dict]:
    """The scope rows of every range of a subnet after its first, which is
    on the subnet's own row. A scope row holds one range, so each further
    pool is a row of its own: every reader of the ranges (next-IP, the fixed
    addresses inside a dynamic range) then sees all of them. The subnet's
    counts stay on its first row alone, so no sum counts them twice and a
    row without a size is no pool to the utilization alerts."""
    return [
        {
            "external_id": f"{external_id}:pool{number}",
            "subnet": subnet_text,
            "name": name,
            "range_start": start,
            "range_end": end,
            "total_addresses": 0,
            "used_addresses": 0,
            "free_addresses": 0,
            "state": "active",
            "metadata": {"pool_of": external_id, "pool": number},
        }
        for number, (start, end) in enumerate(ranges[1:], start=2)
    ]


def _address_pair(start: object, end: object) -> tuple[Any, Any] | None:
    """``start`` and ``end`` as addresses; ``None`` unless they are an
    ascending pair of one family."""
    try:
        first, last = ipaddress.ip_address(str(start or "").strip()), ipaddress.ip_address(str(end or "").strip())
    except ValueError:
        return None
    if first.version != last.version or int(first) > int(last):
        return None
    return first, last


def _windows_exclusions(payload: object) -> list[tuple[str, tuple[Any, Any]]]:
    """The exclusion ranges of a Windows DHCP read as (scope id, (first,
    last)): the rows of ``Get-DhcpServerv4ExclusionRange`` (``ScopeId``,
    ``StartRange``, ``EndRange``) or their snake_case form. The scope id is
    blank when the row names none. A row whose ends are no ascending pair of
    one family is left out."""
    found: list[tuple[str, tuple[Any, Any]]] = []
    for item in _coerce_list(payload):
        pair = _address_pair(
            item.get("StartRange") or item.get("range_start") or item.get("start"),
            item.get("EndRange") or item.get("range_end") or item.get("end"),
        )
        if pair:
            found.append((str(item.get("ScopeId") or item.get("scope_id") or "").strip(), pair))
    return found


def _ranges_less_exclusions(start: object, end: object, exclusions: list[tuple[Any, Any]]) -> list[tuple[str, str]]:
    """What a server leases from ``start``-``end`` once ``exclusions`` are
    taken out, as (first, last) in address order; empty when all of it is
    excluded. A range that is no ascending pair of one family is returned as
    it was given (nothing can be cut from it), a blank one as no range."""
    pair = _address_pair(start, end)
    if pair is None:
        text = (str(start or "").strip(), str(end or "").strip())
        return [text] if any(text) else []
    kind = type(pair[0])
    left = [(int(pair[0]), int(pair[1]))]
    for ex_first, ex_last in exclusions:
        if ex_first.version != pair[0].version:
            continue
        low_cut, high_cut = int(ex_first), int(ex_last)
        kept: list[tuple[int, int]] = []
        for low, high in left:
            if high_cut < low or low_cut > high:
                kept.append((low, high))
                continue
            if low < low_cut:
                kept.append((low, low_cut - 1))
            if high > high_cut:
                kept.append((high_cut + 1, high))
        left = kept
    return [(str(kind(low)), str(kind(high))) for low, high in sorted(left)]


def _infoblox_ranges(payload: object, subnets: list[str]) -> dict[str, list[tuple[str, str]]]:
    """The dynamic ranges of an Infoblox ``range`` read, by the subnet in
    ``subnets`` that holds them, each list ordered by first address. A range
    belongs to the network it names, or else to the first subnet that holds
    both its ends. Left out: a disabled range (the member leases nothing
    from it), one whose ends are no ascending pair of one family, and one in
    no subnet of ``subnets``."""
    networks = {text: ipaddress.ip_network(text, strict=False) for text in subnets}
    found: dict[str, list[tuple[Any, Any]]] = {}
    for item in _coerce_list(payload):
        if item.get("disable") is True:
            continue
        try:
            first = ipaddress.ip_address(str(item.get("start_addr") or "").strip())
            last = ipaddress.ip_address(str(item.get("end_addr") or "").strip())
        except ValueError:
            continue
        if first.version != last.version or int(first) > int(last):
            continue
        try:
            named = canonical_subnet(str(item.get("network") or ""))
        except ValueError:
            named = ""
        if named not in networks:
            named = next(
                (
                    text
                    for text, net in networks.items()
                    if net.version == first.version and first in net and last in net
                ),
                "",
            )
        if named:
            found.setdefault(named, []).append((first, last))
    return {
        text: [(str(first), str(last)) for first, last in sorted(set(pairs), key=lambda p: (int(p[0]), int(p[1])))]
        for text, pairs in found.items()
    }


# Kea's lifetime of a lease that never ends (RFC 2131: all 32 bits set).
_KEA_INFINITE_LIFETIME = 0xFFFFFFFF


def _kea_lease_end(lease: dict) -> str:
    """When a Kea lease ends, as UTC ISO text: its last client transaction
    (``cltt``, epoch seconds) plus its valid lifetime (``valid-lft``,
    seconds), since ``lease4-get-all`` gives no end time. ``""`` when either
    is missing or no number, or the lifetime is the infinite one."""
    try:
        cltt, lifetime = int(lease.get("cltt") or 0), int(lease.get("valid-lft") or 0)
    except TypeError, ValueError, OverflowError:
        return ""
    if cltt <= 0 or lifetime <= 0 or lifetime >= _KEA_INFINITE_LIFETIME:
        return ""
    try:
        return datetime.fromtimestamp(cltt + lifetime, UTC).isoformat(timespec="seconds")
    except OverflowError, OSError, ValueError:
        return ""


async def _collect_kea(server: dict, auth_config: dict, fetch_json) -> dict:
    base_url = str(server.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        raise DhcpAdapterError("Kea source requires a base_url")
    headers, auth = _build_auth(server, auth_config)
    verify = bool(server.get("verify_tls", 1))

    config_payload = await fetch_json(
        base_url,
        method="POST",
        headers=headers,
        json_body={"command": "config-get", "service": ["dhcp4"]},
        auth=auth,
        verify=verify,
    )
    cfg_list = config_payload if isinstance(config_payload, list) else [config_payload]
    subnets_raw: list[dict] = []
    for entry in cfg_list:
        if not isinstance(entry, dict):
            continue
        args = entry.get("arguments") or {}
        dhcp4 = args.get("Dhcp4") if isinstance(args, dict) else None
        if isinstance(dhcp4, dict):
            subs = dhcp4.get("subnet4")
            if isinstance(subs, list):
                subnets_raw.extend(s for s in subs if isinstance(s, dict))

    leases_payload = await fetch_json(
        base_url,
        method="POST",
        headers=headers,
        json_body={"command": "lease4-get-all", "service": ["dhcp4"]},
        auth=auth,
        verify=verify,
    )
    lease_list_raw: list[dict] = []
    leases_container = leases_payload if isinstance(leases_payload, list) else [leases_payload]
    for entry in leases_container:
        if not isinstance(entry, dict):
            continue
        args = entry.get("arguments") or {}
        if isinstance(args, dict):
            ll = args.get("leases")
            if isinstance(ll, list):
                lease_list_raw.extend(item for item in ll if isinstance(item, dict))

    used_by_subnet: dict[str, int] = {}
    leases: list[dict] = []
    for lease in lease_list_raw:
        addr = _normalize_address(lease.get("ip-address") or "")
        if not addr:
            continue
        subnet_id = lease.get("subnet-id")
        scope_subnet = ""
        for sub in subnets_raw:
            if sub.get("id") == subnet_id:
                scope_subnet = _normalize_subnet(str(sub.get("subnet") or ""))
                break
        if not scope_subnet:
            for sub in subnets_raw:
                subnet_text = _normalize_subnet(str(sub.get("subnet") or ""))
                if not subnet_text:
                    continue
                try:
                    if ipaddress.ip_address(addr) in ipaddress.ip_network(subnet_text, strict=False):
                        scope_subnet = subnet_text
                        break
                except ValueError:
                    continue
        used_by_subnet[scope_subnet] = used_by_subnet.get(scope_subnet, 0) + 1
        leases.append(
            {
                "address": addr,
                "scope_subnet": scope_subnet,
                "mac_address": _normalize_mac(lease.get("hw-address")),
                "hostname": str(lease.get("hostname") or "").strip(),
                "client_id": str(lease.get("client-id") or "").strip(),
                "state": "active" if int(lease.get("state") or 0) == 0 else "inactive",
                "starts_at": "",
                "ends_at": _kea_lease_end(lease),
                "metadata": lease,
            }
        )

    scopes: list[dict] = []
    for sub in subnets_raw:
        subnet_text = _normalize_subnet(str(sub.get("subnet") or ""))
        if not subnet_text:
            continue
        total = _kea_subnet_total(subnet_text)
        used = used_by_subnet.get(subnet_text, 0)
        total_n, used_n, free_n = _scope_utilization(total, used)
        ranges = _kea_pool_ranges(sub.get("pools"))
        range_start, range_end = ranges[0] if ranges else ("", "")
        external_id = str(sub.get("id") or subnet_text)
        name = str(sub.get("comment") or "").strip()
        scopes.append(
            {
                "external_id": external_id,
                "subnet": subnet_text,
                "name": name,
                "range_start": range_start,
                "range_end": range_end,
                "total_addresses": total_n,
                "used_addresses": used_n,
                "free_addresses": free_n,
                "state": "active",
                "metadata": sub,
            }
        )
        scopes.extend(_further_pool_rows(external_id, subnet_text, name, ranges))
    return {"scopes": scopes, "leases": leases}


async def _collect_windows(server: dict, auth_config: dict, fetch_json) -> dict:
    base_url = str(server.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        raise DhcpAdapterError("Windows DHCP source requires a base_url")
    headers, auth = _build_auth(server, auth_config)
    verify = bool(server.get("verify_tls", 1))

    scopes_payload = await fetch_json(
        f"{base_url}/scopes",
        headers=headers,
        auth=auth,
        verify=verify,
    )
    leases_payload = await fetch_json(
        f"{base_url}/leases",
        headers=headers,
        auth=auth,
        verify=verify,
    )
    # Exclusion ranges are not part of a scope on Windows
    # (Get-DhcpServerv4ExclusionRange), so they are a read of their own. A
    # gateway from before this read has no such endpoint: its 404 means no
    # exclusions are known, and any other failure fails the sync, so a range
    # is never widened again by a read that did not answer.
    try:
        exclusions_payload = await fetch_json(
            f"{base_url}/exclusions",
            headers=headers,
            auth=auth,
            verify=verify,
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:
            raise
        exclusions_payload = []
    server_exclusions = _windows_exclusions(exclusions_payload)

    scopes: list[dict] = []
    for item in _coerce_list(scopes_payload):
        scope_id = str(item.get("ScopeId") or item.get("scope_id") or item.get("id") or "").strip()
        mask = str(item.get("SubnetMask") or item.get("subnet_mask") or "").strip()
        subnet_text = ""
        if scope_id and mask:
            try:
                subnet_text = str(ipaddress.ip_network(f"{scope_id}/{mask}", strict=False))
            except ValueError:
                subnet_text = ""
        if not subnet_text:
            subnet_text = _normalize_subnet(str(item.get("subnet") or ""))
        if not subnet_text:
            continue
        in_use = item.get("AddressesInUse")
        free = item.get("AddressesFree")
        if isinstance(in_use, int) and isinstance(free, int):
            total_raw = in_use + free
            used_raw = in_use
        else:
            total_raw = int(item.get("total_addresses") or 0)
            used_raw = int(item.get("used_addresses") or 0)
        total_n, used_n, free_n = _scope_utilization(total_raw, used_raw)
        # The scope's own exclusions, and those of the /exclusions read that
        # name it (a row naming no scope is matched by its addresses alone).
        embedded = item.get("ExclusionRanges") or item.get("exclusion_ranges")
        excluded = [pair for _sid, pair in _windows_exclusions(embedded if isinstance(embedded, list) else [])]
        excluded.extend(pair for sid, pair in server_exclusions if not sid or sid == scope_id)
        ranges = _ranges_less_exclusions(
            item.get("StartRange") or item.get("range_start"),
            item.get("EndRange") or item.get("range_end"),
            excluded,
        )
        range_start, range_end = ranges[0] if ranges else ("", "")
        external_id = scope_id or subnet_text
        name = str(item.get("Name") or item.get("name") or "").strip()
        scopes.append(
            {
                "external_id": external_id,
                "subnet": subnet_text,
                "name": name,
                "range_start": range_start,
                "range_end": range_end,
                "total_addresses": total_n,
                "used_addresses": used_n,
                "free_addresses": free_n,
                "state": str(item.get("State") or item.get("state") or "").strip(),
                "metadata": item,
            }
        )
        scopes.extend(
            {**row, "state": scopes[-1]["state"]} for row in _further_pool_rows(external_id, subnet_text, name, ranges)
        )

    leases: list[dict] = []
    for item in _coerce_list(leases_payload):
        addr = _normalize_address(item.get("IPAddress") or item.get("ip_address") or item.get("address") or "")
        if not addr:
            continue
        scope_subnet = ""
        scope_id = str(item.get("ScopeId") or item.get("scope_id") or "").strip()
        if scope_id:
            for sc in scopes:
                if sc["external_id"] == scope_id or sc["subnet"].startswith(f"{scope_id}/"):
                    scope_subnet = sc["subnet"]
                    break
        if not scope_subnet:
            for sc in scopes:
                try:
                    if ipaddress.ip_address(addr) in ipaddress.ip_network(sc["subnet"], strict=False):
                        scope_subnet = sc["subnet"]
                        break
                except ValueError:
                    continue
        leases.append(
            {
                "address": addr,
                "scope_subnet": scope_subnet,
                "mac_address": _normalize_mac(item.get("ClientId") or item.get("mac_address") or item.get("MAC")),
                "hostname": str(item.get("HostName") or item.get("hostname") or "").strip(),
                "client_id": str(item.get("ClientId") or "").strip(),
                "state": str(item.get("AddressState") or item.get("state") or "").strip(),
                "starts_at": str(item.get("starts_at") or "").strip(),
                "ends_at": str(item.get("LeaseExpiryTime") or item.get("ends_at") or "").strip(),
                "metadata": item,
            }
        )
    return {"scopes": scopes, "leases": leases}


async def _collect_infoblox(server: dict, auth_config: dict, fetch_json) -> dict:
    base_url = str(server.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        raise DhcpAdapterError("Infoblox source requires a base_url")
    headers, auth = _build_auth(server, auth_config)
    verify = bool(server.get("verify_tls", 1))

    networks_payload = await fetch_json(
        f"{base_url}/network",
        headers=headers,
        params={"_return_fields": "network,comment,utilization,dhcp_utilization,total_hosts,used_hosts"},
        auth=auth,
        verify=verify,
    )
    # A network's dynamic ranges are objects of their own in WAPI. A failed
    # read fails the sync: scopes stored with no range would hide every
    # fixed address inside one, and next-IP would hand such addresses out.
    ranges_payload = await fetch_json(
        f"{base_url}/range",
        headers=headers,
        params={"_return_fields": "network,start_addr,end_addr,disable"},
        auth=auth,
        verify=verify,
    )
    network_items: list[tuple[str, dict]] = []
    for item in _coerce_list(networks_payload):
        subnet_text = _normalize_subnet(str(item.get("network") or ""))
        if subnet_text:
            network_items.append((subnet_text, item))
    ranges_by_subnet = _infoblox_ranges(ranges_payload, [text for text, _ in network_items])
    scopes: list[dict] = []
    # The same network in two network views is two rows: only the first
    # takes the ranges, so none is stored (and reported) twice.
    for subnet_text, item in network_items:
        ranges = ranges_by_subnet.pop(subnet_text, [])
        range_start, range_end = ranges[0] if ranges else ("", "")
        external_id = str(item.get("_ref") or subnet_text)
        name = str(item.get("comment") or "").strip()
        total = int(item.get("total_hosts") or 0)
        used = int(item.get("used_hosts") or 0)
        if total == 0:
            try:
                net = ipaddress.ip_network(subnet_text, strict=False)
                total = max(0, net.num_addresses - 2) if net.prefixlen < net.max_prefixlen - 1 else net.num_addresses
            except ValueError:
                total = 0
        total_n, used_n, free_n = _scope_utilization(total, used)
        scopes.append(
            {
                "external_id": external_id,
                "subnet": subnet_text,
                "name": name,
                "range_start": range_start,
                "range_end": range_end,
                "total_addresses": total_n,
                "used_addresses": used_n,
                "free_addresses": free_n,
                "state": "active",
                "metadata": item,
            }
        )
        scopes.extend(_further_pool_rows(external_id, subnet_text, name, ranges))

    leases_payload = await fetch_json(
        f"{base_url}/lease",
        headers=headers,
        params={"_return_fields": "address,binding_state,client_hostname,hardware,starts,ends,network"},
        auth=auth,
        verify=verify,
    )
    leases: list[dict] = []
    for item in _coerce_list(leases_payload):
        addr = _normalize_address(item.get("address") or "")
        if not addr:
            continue
        scope_subnet = _normalize_subnet(str(item.get("network") or ""))
        if not scope_subnet:
            for sc in scopes:
                try:
                    if ipaddress.ip_address(addr) in ipaddress.ip_network(sc["subnet"], strict=False):
                        scope_subnet = sc["subnet"]
                        break
                except ValueError:
                    continue
        leases.append(
            {
                "address": addr,
                "scope_subnet": scope_subnet,
                "mac_address": _normalize_mac(item.get("hardware")),
                "hostname": str(item.get("client_hostname") or "").strip(),
                "client_id": "",
                "state": str(item.get("binding_state") or "").strip().lower(),
                "starts_at": str(item.get("starts") or "").strip(),
                "ends_at": str(item.get("ends") or "").strip(),
                "metadata": item,
            }
        )
    return {"scopes": scopes, "leases": leases}


async def collect_dhcp_snapshot(
    server: dict,
    auth_config: dict,
    *,
    fetch_json=_fetch_json,
) -> dict:
    provider = normalize_dhcp_provider(server.get("provider"))
    if provider == "kea":
        snapshot = await _collect_kea(server, auth_config, fetch_json)
    elif provider == "windows":
        snapshot = await _collect_windows(server, auth_config, fetch_json)
    else:
        snapshot = await _collect_infoblox(server, auth_config, fetch_json)
    snapshot["summary"] = {
        "provider": provider,
        "scope_count": len(snapshot.get("scopes") or []),
        "lease_count": len(snapshot.get("leases") or []),
    }
    return snapshot
