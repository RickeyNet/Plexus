"""The collected cloud resource a looked-up name leads to: the machine, load
balancer, firewall or other resource that holds the address, with its network
and subscription; and the collected Azure DNS record that sets the name. Pure:
reads the rows of the cloud engines."""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.pathtrace.model import is_public, net

# What the account of each cloud is called.
_ACCOUNT_TERMS = {"aws": "account", "azure": "subscription", "gcp": "project"}
_KINDS = {
    "instance": "Virtual machine",
    "vm": "Virtual machine",
    "azure_firewall": "Azure Firewall",
    "nat_gateway": "NAT gateway",
    "ha_vpn_gateway": "HA VPN gateway",
    "cloud_router": "Cloud Router",
    "public_ip": "Public IP",
}
_NETWORKS = ("vpc", "vnet")
# Records of the far end of a VPN (on-premises or another cloud): the cloud
# only notes its address, and does not own it.
_REMOTE_PEERS = frozenset({"customer_gateway", "local_network_gateway", "external_vpn_gateway"})


def _t(value: Any) -> str:
    return str(value or "").strip()


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _addresses(meta: dict) -> set[str]:
    """Every address a resource record holds. ``address`` is an Azure public IP's."""
    found = {_t(meta.get(key)) for key in ("public_ip", "private_ip", "address")}
    found.update(_t(a) for key in ("public_ips", "private_ips") for a in _list(meta.get(key)))
    for interface in _list(meta.get("interfaces")):
        if isinstance(interface, dict):
            found.update(_t(a) for key in ("public_ips", "private_ips") for a in _list(interface.get(key)))
    for nat in _list(meta.get("nats")):  # the Cloud NATs of a GCP Cloud Router
        if isinstance(nat, dict):
            found.update(_t(a) for a in _list(nat.get("nat_ips")))
    for endpoint in _list(meta.get("endpoints")):
        if isinstance(endpoint, dict):
            found.update(_t(a) for a in _list(endpoint.get("ip_addresses")))
    return found - {""}


def network_of(meta: dict) -> str:
    """The id of the VPC or VNet a resource record is in, ``""`` when it names
    none. GCP gateways and routers call it ``network_id``."""
    for record in (meta, *_list(meta.get("interfaces"))):
        if isinstance(record, dict):
            network = _t(record.get("vnet_id") or record.get("vpc_id") or record.get("network_id"))
            if network:
                return network
    return ""


def _describe(adapter: Any, row: dict, rows: list[dict]) -> dict[str, str]:
    meta = row["meta"]
    network = network_of(meta)
    named = next((r for r in rows if r.get("resource_type") in _NETWORKS and r["rid"] == network), None)
    kind = _t(row.get("resource_type"))
    return {
        "provider": adapter.provider,
        "kind": _KINDS.get(kind) or _t(meta.get("kind")) or kind.replace("_", " ").capitalize(),
        "name": _t(row.get("name")) or row["rid"],
        "network": _t((named or {}).get("name")) or network,
        "account_term": _ACCOUNT_TERMS.get(adapter.provider, "account"),
        "account": _t(row.get("account_name")),
        "account_id": _t(row.get("account_identifier")),
    }


def owners(clouds: Any, address: str, names: tuple[str, ...] = (), at: Any = None) -> list[dict[str, str]]:
    """The resources of the ``CloudAdapter``s ``clouds`` that hold
    ``address``, else (a public address) the one service with a collected DNS
    name among ``names``: a load balancer is often collected by name, with no
    address. Several may hold it (the forwarding rules of one GCP load
    balancer share its address): all are returned. ``at(adapter, row)``,
    whether the trace ended at that resource, narrows them to where the trace
    ended, as networks may reuse a private address. The record of a VPN's far
    end never counts. Empty only when none has it."""
    parsed = net(address)
    if parsed is None:
        return []
    public = is_public(parsed)
    by_address: list[tuple[Any, dict, list[dict]]] = []
    by_name: list[tuple[Any, dict, list[dict]]] = []
    for adapter in clouds:
        rows = [row for row in adapter.engine.resources() if row.get("resource_type") not in _REMOTE_PEERS]
        by_address += [(adapter, row, rows) for row in rows if address in _addresses(row["meta"])]
        if public:
            held = {s.rid for name in names if name for s in adapter.services.holding(name)}
            by_name += [(adapter, row, rows) for row in rows if row["rid"] in held]
    found = by_address or by_name
    # A public IP record only says the address is allocated: what it is attached to comes first.
    found = [hit for hit in found if hit[1].get("resource_type") != "public_ip"] or found
    if len(found) > 1 and at is not None:
        found = [hit for hit in found if at(hit[0], hit[1])] or found
    return [_describe(*hit) for hit in found]


# A CNAME chain is followed this far.
_MAX_CNAMES = 8


def _fqdn(value: Any) -> str:
    return _t(value).rstrip(".").lower()


def _matching(records: list[dict], name: str) -> list[dict]:
    """The records named ``name``, else those of the closest wildcard over it."""
    exact = [r for r in records if _fqdn(r.get("name")) == name]
    if exact:
        return exact
    labels = name.split(".")
    for start in range(1, len(labels)):
        wildcard = "*." + ".".join(labels[start:])
        found = [r for r in records if _fqdn(r.get("name")) == wildcard]
        if found:
            return found
    return []


def _outside(name: str) -> str:
    return f"The DNS record for {name} is managed outside the collected Azure zones."


def _differs(row: dict, name: str, addresses: tuple[str, ...]) -> str:
    """The warning for an address record that holds none of the looked-up
    ``addresses`` of its IP version, else ``""``."""
    meta = row["meta"]
    version = {"A": 4, "AAAA": 6}.get(_t(meta.get("record_type")))
    held = {net(value) for value in _list(meta.get("values"))} - {None}  # an alias holds no address
    given = [a for a in addresses if (parsed := net(a)) is not None and parsed.version == version]
    if not held or not given or held & {net(a) for a in given}:
        return ""
    return (
        f"The {meta['record_type']} record {meta.get('record_name')} in zone {meta.get('zone')} points at "
        f"{', '.join(_list(meta.get('values')))}, but the lookup of {name} gave {', '.join(given)}."
    )


def dns_records(clouds: Any, name: str, addresses: tuple[str, ...] = ()) -> dict[str, Any] | None:
    """The records of the collected Azure DNS zones that set ``name``, CNAMEs
    followed into other collected zones: ``records`` in the order followed,
    ``warnings`` for those that point elsewhere than the looked-up
    ``addresses``, and ``notes`` for each name no collected zone holds.
    ``None`` when no Azure cloud is collected."""
    azure = [adapter for adapter in clouds if adapter.provider == "azure"]
    if not azure:
        return None
    rows = [row for a in azure for row in a.engine.resources() if row.get("resource_type") == "dns_record"]
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    notes: list[str] = []
    wanted: list[str] = [_fqdn(name)]
    seen: set[str] = set()
    while wanted and len(seen) <= _MAX_CNAMES:
        current = wanted.pop(0)
        if current in seen:
            continue
        seen.add(current)
        matches = _matching(rows, current)
        if not matches:
            notes.append(_outside(current))
        for row in matches:
            meta = row["meta"]
            values = [_t(v) for v in _list(meta.get("values"))]
            if meta.get("alias"):
                values = [v.rsplit("/", 1)[-1] for v in values]
            records.append(
                {
                    "name": current,
                    "record": _t(meta.get("record_name")),
                    "type": _t(meta.get("record_type")),
                    "values": values,
                    "alias": bool(meta.get("alias")),
                    "zone": _t(meta.get("zone")),
                    "private": bool(meta.get("private")),
                    "subscription": _t(row.get("account_name")),
                    "subscription_id": _t(meta.get("subscription_id")),
                }
            )
            if meta.get("record_type") == "CNAME" and not meta.get("alias"):
                wanted += [_fqdn(v) for v in values]
            elif warning := _differs(row, _fqdn(name), addresses):
                warnings.append(warning)
    return {"records": records, "warnings": warnings, "notes": notes}


def not_owned(address: str) -> str:
    """What to say of an address no collected resource owns: ``""`` for a private one."""
    parsed = net(address)
    if parsed is None or not is_public(parsed):
        return ""
    return (
        f"No collected cloud resource owns {address}. Likely reasons: it belongs to an account that is not "
        "collected, the DNS record is old, or the public IP was released."
    )
