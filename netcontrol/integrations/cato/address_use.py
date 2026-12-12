"""Cato addresses in use: the leases and scopes of an account's IPAM DHCP server.

IPAM counts an address as in use (seen) when an inventory device's ARP
table, a DHCP server's lease, a Meraki client or a cloud resource has it
(``routes/db/ipam.py``, "Addresses seen live on the network"). Nothing of a Cato collection reaches an ARP
table, so ``address_use`` turns what one collection read into
``dhcp_leases`` and ``dhcp_scopes`` records of the shape
``replace_dhcp_server_snapshot`` takes, and the lease feed
(``netcontrol.routes.lease_feed``, feed ``CATO``) stores them as the leases
and scopes of the account's collection-fed DHCP server (provider ``cato``,
found by ``source_key``: ``cato:<account id>``). IPAM then counts the leases as seen
with no change of its own, and the DHCP pool monitoring
(``netcontrol.dhcp_pools.record_server_scopes``) tracks the scopes' fill.
The record builders, the pool table reader and the remote user leases and
pool scopes are the vendor-neutral ones of
``netcontrol.integrations.address_use``. Pure: no database, no network.

Leases, one per address, the first wins, in this order:

  - each connected remote user whose VPN IP (``accountSnapshot`` users,
    ``internalIP``) lies inside a VPN pool of the snapshot (the Cato
    Cloud's "VPN address pools" table: the dynamic IP allocation ranges and
    the default remote user range): ``active``. Cato's schema describes
    ``internalIP`` ambiguously, so an address in no pool is not stored; the
    build warns about it instead (``normalize.unpooled_users``).
  - each enabled rule of an enabled SDP static IP allocation policy
    (``normalize.static_ip_allocations``): ``static``.
  - each known host of a site (``site.knownHostList``) with an address, by
    its ``ipAllocationType``: ``DYNAMIC`` is ``active`` (``expired`` once
    ``expiresInSeconds`` is 0 or less), ``RESERVED`` is ``static``, ``NA``
    and ``UNKNOWN`` are ``active`` when the host was active within
    ``ACTIVE_WITHIN_SECONDS`` and left out otherwise.
  - each static host of a site (``site.staticHostList``): ``static``.

Scopes:

  - each network range of a site whose DHCP hands out a range of its own
    (``dhcpSettings.dhcpType`` ``DHCP_RANGE``, ``ipRange`` ``first-last``),
    for a site whose known hosts were read: used = that site's leases
    inside the range that hold their address. A range on the account
    default, on a relay or with DHCP disabled has no scope: Plexus does not
    know which addresses it hands out.
  - each IPv4 VPN pool, when the users were collected, up to
    ``MAX_POOL_SIZE`` addresses: its usable addresses, used = the remote
    user and static allocation leases inside it (``address_use.pool_scopes``).

The Cato Cloud's "IPAM addresses in use" section (``panels``) lists the
counts.
"""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.integrations.address_use import (
    by_specificity,
    holder,
    lease_record,
    pool_scopes,
    remote_user_leases,
    vpn_pools as snapshot_vpn_pools,
)
from netcontrol.integrations.cato.normalize import (
    CLOUD_NODE_ID,
    _connected_users,
    _obj,
    _text,
    _user_name,
    ip_of,
    static_ip_allocations,
    unpooled_users,
    users_read,
)
from netcontrol.integrations.dhcp_pools import covering_network, holding_addresses, range_scope
from netcontrol.integrations.meraki.subnets import _cidr

# A known host Cato gives no allocation type for (``NA``, ``UNKNOWN``) is in
# use when it was active this recently: IPAM's seen window
# (``SEEN_WINDOW_DAYS`` in ``routes/db/ipam.py``, 7 days).
ACTIVE_WITHIN_SECONDS = 7 * 86400


def source_key(raw: dict, _snapshot: dict | None = None) -> str:
    """The stable id of the account's IPAM DHCP server (its ``base_url``):
    ``cato:<account id>``; ``""`` when the collection names no account."""
    account = _text((raw.get("account") or {}).get("id"))
    return f"cato:{account}" if account else ""


def vpn_pools(snapshot: dict) -> list[tuple[str, str]]:
    """``(network, name)`` of every VPN pool of the snapshot's Cato Cloud
    (the "VPN address pools" table, read by column name), as the subnet
    index lists them."""
    return [(pool["cidr"], pool["name"]) for pool in snapshot_vpn_pools(snapshot, node_id=CLOUD_NODE_ID)]


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _collected_at(raw: dict, snapshot: dict) -> datetime | None:
    """When the account was read: its snapshot time, else the build's."""
    for text in (_text(raw.get("timestamp")), _text(snapshot.get("generated_at"))):
        try:
            when = datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None
        except ValueError:
            continue
        if when is not None:
            return when if when.tzinfo else when.replace(tzinfo=UTC)
    return None


def _stamp(when: datetime | None, seconds: int | None) -> str:
    if when is None or seconds is None:
        return ""
    return (when + timedelta(seconds=seconds)).astimezone(UTC).isoformat(timespec="seconds")


def _known_host_state(host: dict) -> str | None:
    """The lease state of a known host by its allocation type (``None``: not
    in use, left out)."""
    kind = _text(host.get("ipAllocationType")).upper()
    if kind == "RESERVED":
        return "static"
    if kind == "DYNAMIC":
        expires = _int(host.get("expiresInSeconds"))
        return "expired" if expires is not None and expires <= 0 else "active"
    active = _int(host.get("lastActivitySeconds"))
    return "active" if active is not None and 0 <= active <= ACTIVE_WITHIN_SECONDS else None


def _known_host_lease(host: dict, when: datetime | None, meta: dict[str, str]) -> dict[str, Any] | None:
    """A site's known host as a lease (``None``: no address, or not in use).
    The lease ends ``expiresInSeconds`` after the collection and started
    ``leaseTimeSeconds`` before that, when Cato reports them."""
    address = ip_of(host.get("ip"))
    state = _known_host_state(host) if address is not None else None
    if address is None or state is None:
        return None
    network = _obj(host.get("networkRange"))
    expires, lease_time = _int(host.get("expiresInSeconds")), _int(host.get("leaseTimeSeconds"))
    return lease_record(
        str(address),
        state,
        _cidr(network.get("subnet")) or _cidr(host.get("dhcpRange")),
        mac=host.get("macAddress"),
        hostname=host.get("hostName"),
        ends_at=_stamp(when, expires),
        starts_at=_stamp(when, expires - lease_time) if expires is not None and lease_time is not None else "",
        metadata={
            **meta,
            "source": "known_host",
            "allocation": _text(host.get("ipAllocationType")),
            "identity": _text(host.get("identity")),
            "range": _text(network.get("name")),
        },
    )


def _site_names(raw: dict) -> dict[str, str]:
    return {
        _text(s.get("id")): _text(_obj(s.get("info")).get("name")) or f"Site {_text(s.get('id'))}"
        for s in raw.get("sites") or []
        if isinstance(s, dict) and s.get("id") is not None
    }


def _dhcp_ranges(entry: dict) -> list[dict[str, Any]]:
    """The DHCP ranges a site's network ranges hand out themselves
    (``DHCP_RANGE``): ``name``, ``subnet``, ``start``, ``end``, ``vlan``,
    ``id``; IPv4 only."""
    found = []
    for item in entry.get("ranges") or []:
        if not isinstance(item, dict):
            continue
        dhcp = _obj(item.get("dhcpSettings"))
        if _text(dhcp.get("dhcpType")).upper() != "DHCP_RANGE":
            continue
        first_text, _sep, last_text = _text(dhcp.get("ipRange")).replace(" ", "").partition("-")
        first, last = ip_of(first_text), ip_of(last_text)
        if first is None or last is None or first.version != 4 or last.version != 4 or int(last) < int(first):
            continue
        found.append(
            {
                "id": _text(item.get("networkRangeId")),
                "name": _text(item.get("name")),
                "subnet": _cidr(item.get("subnet")) or covering_network(str(first), str(last)),
                "start": str(first),
                "end": str(last),
                "vlan": item.get("vlan"),
            }
        )
    return found


def _remote_users(raw: dict) -> list[dict[str, Any]]:
    """The connected users as ``address_use.remote_user_leases`` takes them:
    the VPN IP (``internalIP``), named by the user, on the device's name."""
    return [
        {
            "address": user.get("internalIP"),
            "name": _text(_user_name(user)),
            "user_id": _text(user.get("id")),
            "device": _text(user.get("deviceName")),
            "metadata": {"pop": _text(user.get("popName"))},
        }
        for user in _connected_users(raw)
    ]


def address_use(raw: dict, snapshot: dict) -> dict[str, Any] | None:
    """The ``leases`` and ``scopes`` of one collection (``raw``:
    ``collector.collect_account``'s output, ``snapshot``: the snapshot built
    from it), the ``counts`` and the Cato Cloud's section rows (``panels``);
    ``None`` when neither the users nor the site configuration were
    collected, so nothing is to change."""
    read_users = users_read(raw)
    site_config = raw.get("site_config")
    if not read_users and not isinstance(site_config, dict):
        return None
    pools = snapshot_vpn_pools(snapshot, node_id=CLOUD_NODE_ID)
    pool_networks = by_specificity((pool["cidr"], pool["name"]) for pool in pools)
    leases: dict[str, dict[str, Any]] = {}
    counts = {
        "remote_users": 0,
        "outside_pools": 0,
        "static_allocations": 0,
        "known_hosts": 0,
        "static_hosts": 0,
        "site_ranges": 0,
        "vpn_pools": 0,
    }

    if read_users:
        # Cato's schema describes ``internalIP`` ambiguously: only an
        # address inside a known pool is stored.
        counts["remote_users"], _outside = remote_user_leases(
            _remote_users(raw), pool_networks, leases, in_pool_only=True
        )
        counts["outside_pools"] = len(unpooled_users(raw, [pool["cidr"] for pool in pools]))
    for allocation in static_ip_allocations(raw):
        if allocation["ip"] in leases:
            continue
        pool, pool_name = holder(ipaddress.ip_address(allocation["ip"]), pool_networks)
        holders = ", ".join(allocation["users"])
        leases[allocation["ip"]] = lease_record(
            allocation["ip"],
            "static",
            pool,
            hostname=holders or allocation["rule"],
            client_id=holders,
            metadata={"source": "static_ip_allocation", "rule": allocation["rule"], "pool": pool_name},
        )
        counts["static_allocations"] += 1
    # The remote user and static allocation leases, which fill the VPN pools.
    pool_taken = holding_addresses(leases.values())

    when = _collected_at(raw, snapshot)
    names = _site_names(raw)
    site_ranges: dict[str, list[dict[str, Any]]] = {}
    sites = site_config.get("sites") if isinstance(site_config, dict) else None
    for key, entry in sites.items() if isinstance(sites, dict) else []:
        if not isinstance(entry, dict):
            continue
        site_id = _text(key)
        meta = {"site": names.get(site_id) or f"Site {site_id}", "site_id": site_id}
        for host in entry.get("known_hosts") or []:
            lease = _known_host_lease(host, when, meta) if isinstance(host, dict) else None
            if lease is not None and lease["address"] not in leases:
                leases[lease["address"]] = lease
                counts["known_hosts"] += 1
        subnets = [_cidr(r.get("subnet")) for r in entry.get("ranges") or [] if isinstance(r, dict)]
        networks = by_specificity([(cidr, "") for cidr in dict.fromkeys(subnets) if cidr])
        for host in entry.get("static_hosts") or []:
            address = ip_of(host.get("ip")) if isinstance(host, dict) else None
            if address is None or str(address) in leases:
                continue
            leases[str(address)] = lease_record(
                str(address),
                "static",
                holder(address, networks)[0],
                mac=host.get("macAddress"),
                hostname=host.get("name"),
                metadata={**meta, "source": "static_host"},
            )
            counts["static_hosts"] += 1
        # Without the known hosts a range's use is not known: no scope.
        if isinstance(entry.get("known_hosts"), list):
            site_ranges[site_id] = _dhcp_ranges(entry)

    scopes: list[dict[str, Any]] = []
    for site_id, ranges in site_ranges.items():
        taken = holding_addresses(
            lease for lease in leases.values() if (lease["metadata"] or {}).get("site_id") == site_id
        )
        site = names.get(site_id) or f"Site {site_id}"
        for r in ranges:
            scopes.append(
                range_scope(
                    subnet=r["subnet"],
                    name=f"{site} {r['name']}".strip(),
                    external_id=f"range:{site_id}:{r['id'] or r['subnet']}:{r['start']}-{r['end']}",
                    start=r["start"],
                    end=r["end"],
                    taken=taken,
                    metadata={
                        "kind": "site_range",
                        "site": site,
                        "site_id": site_id,
                        "range": r["name"],
                        "vlan": r["vlan"],
                    },
                )
            )
            counts["site_ranges"] += 1
    if read_users:
        # Cato does not document which addresses of a range it hands out
        # (its pool table gives no range): the network and broadcast
        # addresses are left out, as IPAM counts a subnet's usable addresses.
        pooled = pool_scopes(pools, pool_taken)
        scopes += pooled
        counts["vpn_pools"] = len(pooled)
    rows: list[tuple[str, Any]] = [
        ("Remote users in a VPN pool", counts["remote_users"]),
        ("Remote users in no known pool (not stored)", counts["outside_pools"] or ""),
        ("SDP static IP allocations", counts["static_allocations"]),
        ("Site known hosts", counts["known_hosts"]),
        ("Site static hosts", counts["static_hosts"]),
        ("Site DHCP ranges", counts["site_ranges"]),
        ("VPN pools", counts["vpn_pools"]),
    ]
    return {
        "leases": list(leases.values()),
        "scopes": scopes,
        "counts": counts,
        "panels": [{"node_id": CLOUD_NODE_ID, "rows": rows}],
    }
