"""Virtualization hosts on the topology map and at the ends of a path trace.

Pure (no I/O); ``netcontrol.routes.virtual_topology`` reads what this module
is given and owns the caching.

One list of hosts
-----------------
``vsphere_hosts`` (a stored vSphere collection) and ``hyperv_hosts`` (the
inventory of every reporting Hyper-V server) give the same record per host:
what the host reports about itself (its name, its physical adapters with
their MAC addresses where the source reads them), its networks (virtual
switches with their uplinks) and its virtual machines (name, state, guest
addresses, adapter MAC addresses), with the inventory host it is, if any.

On the map (``merge_virtual_hosts``)
------------------------------------
A host that is an inventory host is that host's node; any other gets a node
of its own, which takes over the unknown-neighbor node CDP / LLDP discovery
made under its name or under the MAC address of one of its adapters. The
node carries ``virtualization``: the machines and networks on the host.

A link between a host and a switch port is graded by its evidence:

``certain``
    A CDP or LLDP neighbor table names the host on that port (by
    its name or by the MAC address of one of its adapters). ``host_adapter``
    is the adapter the switch names, when the host reports one by that name
    or address.
``uncertain``
    Only the switch's MAC address table places the host on the port: it
    learned there the address of one of the host's adapters or of virtual
    machines the host runs. That fits a direct cable and also a switch in
    between that Plexus does not read. ``certainty_reason`` says which
    evidence it is. A port whose addresses belong to more than one host, or
    that already has a link to another device, is an uplink and gets none.

For a trace (``resolve_end``, ``machine_at``)
--------------------------------------------
An end given as the name of a virtual machine is traced from or to the
address its guest reports, and an end whose address a virtual machine
reports is named with that machine and the host it runs on.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Iterable
from typing import Any

from netcontrol.integrations.hyperv import availability as hyperv_availability, records as hyperv_records
from netcontrol.integrations.meraki.unified import external_key, external_keys
from netcontrol.integrations.vsphere import availability as vsphere_availability, records as vsphere_records
from netcontrol.interface_rules import port_key

PROVIDER_VSPHERE = "vsphere"
PROVIDER_HYPERV = hyperv_availability.PROVIDER
PROVIDER_NAMES = {PROVIDER_VSPHERE: "VMware vSphere", PROVIDER_HYPERV: hyperv_availability.SOURCE_NAME}

CERTAIN = "certain"
UNCERTAIN = "uncertain"
# The protocol of a link only a MAC address table shows (drawn dotted).
PROTOCOL_INFERRED = "inferred-fdb"
_NEIGHBOR_PROTOCOLS = ("cdp", "lldp")

# Availability state -> the status word of a map node.
_NODE_STATUS = {"up": "up", "degraded": "alerting", "down": "down"}
_VSPHERE_POWER = {"poweredOn": "running", "poweredOff": "off", "suspended": "suspended"}
_MAC_TEXT = re.compile(r"[0-9a-f]{12}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}|(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}")


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def mac_text(value: Any) -> str:
    """``aa:bb:cc:dd:ee:ff`` when ``value`` is written as a MAC address in
    any of the usual forms, else ``""`` (a name with hex letters is none)."""
    lowered = _text(value).lower()
    if not _MAC_TEXT.fullmatch(lowered):
        return ""
    digits = re.sub(r"[^0-9a-f]", "", lowered)
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _bare_addresses(interfaces: Iterable[dict[str, Any]] | None, first: str = "") -> list[str]:
    """The guest addresses of ``interfaces`` without their prefix lengths,
    ``first`` (the guest's primary one) leading. Link-local and loopback
    addresses are left out: no trace starts or ends at one."""
    out: list[str] = []
    for raw in [first, *(a for i in interfaces or [] for a in i.get("addresses") or [])]:
        try:
            address = ipaddress.ip_interface(_text(raw)).ip
        except ValueError:
            continue
        if address.is_link_local or address.is_loopback or address.is_unspecified:
            continue
        if str(address) not in out:
            out.append(str(address))
    return out


def _macs(interfaces: Iterable[dict[str, Any]] | None) -> list[str]:
    return list(dict.fromkeys(mac for i in interfaces or [] if (mac := mac_text(i.get("mac_address")))))


def host_key(provider: str, org_ref: int, ref: Any) -> str:
    """The stable id of a host across collections, and of its own map node."""
    return f"virt:{provider}:{org_ref}:{ref}"


# ── The hosts of each source ─────────────────────────────────────────────────


def vsphere_hosts(
    org_ref: int,
    snapshot: dict[str, Any],
    inventory_hosts: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """The hosts of one stored vSphere collection. A host is the inventory
    host that fits it now by name or address
    (``vsphere.records.match_inventory_host`` over ``inventory_hosts``), else
    the one noted when it was collected. ``adapters``, ``networks`` and
    ``machines`` are ``None`` when that part was not read: unknown, never
    "none"."""
    inventory = snapshot.get("inventory")
    if not isinstance(inventory, dict):
        return []
    rows = list(inventory_hosts)
    source = _text((snapshot.get("org") or {}).get("name")) or PROVIDER_NAMES[PROVIDER_VSPHERE]
    complete = inventory.get("complete_lists")

    def listed(part: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        # The rows that came back are true; none from a list that was not
        # read whole says nothing about the host.
        if rows or not isinstance(complete, dict) or complete.get(part) is not False:
            return rows
        return None

    switches = [s for s in inventory.get("virtual_switches") or [] if isinstance(s, dict)]
    machines_by_host: dict[str, list[dict[str, Any]]] = {}
    for vm in inventory.get("virtual_machines") or []:
        if not isinstance(vm, dict) or not _text(vm.get("host")):
            continue
        interfaces = vsphere_records.vm_interfaces(vm)
        machines_by_host.setdefault(_text(vm.get("host")), []).append(
            {
                "uid": vsphere_records.vm_uid(vm) or _text(vm.get("ref")),
                "name": _text(vm.get("name")) or _text(vm.get("ref")),
                "state": _VSPHERE_POWER.get(_text(vm.get("power_state")), "unknown"),
                "addresses": _bare_addresses(interfaces, _text(vm.get("ip_address"))),
                "macs": _macs(interfaces),
            }
        )

    hosts: list[dict[str, Any]] = []
    for host in inventory.get("hosts") or []:
        if not isinstance(host, dict) or not _text(host.get("ref")):
            continue
        ref = _text(host.get("ref"))
        name = _text(host.get("name")) or vsphere_records.ref_tail(ref)
        nics = host.get("nics")
        adapters = (
            [
                {"name": _text(nic.get("device")), "mac": mac_text(nic.get("mac")), "key": _text(nic.get("key"))}
                for nic in nics
                if isinstance(nic, dict) and (_text(nic.get("device")) or mac_text(nic.get("mac")))
            ]
            if isinstance(nics, list)
            else None
        )
        by_key = {a["key"]: a["name"] for a in adapters or [] if a["key"] and a["name"]}
        networks = []
        for switch in switches:
            if switch.get("kind") == "distributed":
                if ref not in (switch.get("hosts") or []):
                    continue
                networks.append({"name": _text(switch.get("name")), "kind": "distributed switch", "uplinks": []})
            elif _text(switch.get("host")) == ref:
                uplinks = [by_key.get(_text(key), _text(key)) for key in switch.get("uplinks") or []]
                networks.append({"name": _text(switch.get("name")), "kind": "virtual switch", "uplinks": uplinks})
        live = vsphere_records.match_inventory_host(name, rows) if rows else None
        noted = host.get(vsphere_availability.INVENTORY_HOST_KEY)
        if live is None and isinstance(noted, int) and any(int(row["id"]) == noted for row in rows):
            live = noted
        found = host.get("product")
        product: dict[str, Any] = found if isinstance(found, dict) else {}
        hosts.append(
            {
                "key": host_key(PROVIDER_VSPHERE, org_ref, ref),
                "provider": PROVIDER_VSPHERE,
                "source": source,
                "name": name,
                "status": _NODE_STATUS.get(vsphere_availability.host_state(host)[0], "unknown"),
                "model": " ".join(t for t in (_text(product.get("name")), _text(product.get("version"))) if t),
                "host_id": live,
                "adapters": [{"name": a["name"], "mac": a["mac"]} for a in adapters] if adapters is not None else None,
                "networks": listed("virtual_switches", networks),
                "machines": listed(
                    "virtual_machines", sorted(machines_by_host.get(ref, []), key=lambda m: m["name"].lower())
                ),
            }
        )
    return hosts


def hyperv_hosts(inventory: dict[str, Any]) -> list[dict[str, Any]]:
    """The servers of the Hyper-V inventory
    (``hyperv.availability.build_inventory``). Each is an inventory host;
    the agent reports no physical adapters, so ``adapters`` is ``None``. A
    machine is listed on the server that holds it."""
    machines_by_host: dict[int, list[dict[str, Any]]] = {}
    for vm in inventory.get("virtual_machines") or []:
        reported = vm.get("reported")
        holder = vm.get("holder_id")
        if not isinstance(holder, int):
            continue
        interfaces = hyperv_records.vm_interfaces(reported) if isinstance(reported, dict) else None
        machines_by_host.setdefault(holder, []).append(
            {
                "uid": _text(vm.get("uid")),
                "name": _text(vm.get("name")) or _text(vm.get("uid")),
                "state": _text(reported.get("state")) if isinstance(reported, dict) else "unknown",
                "addresses": _bare_addresses(interfaces),
                "macs": _macs(interfaces),
            }
        )
    hosts: list[dict[str, Any]] = []
    for host in inventory.get("hosts") or []:
        host_id = host.get("host_id")
        if not isinstance(host_id, int):
            continue
        switches = host.get("switches")
        hosts.append(
            {
                "key": host_key(PROVIDER_HYPERV, hyperv_availability.DOMAIN, host_id),
                "provider": PROVIDER_HYPERV,
                "source": PROVIDER_NAMES[PROVIDER_HYPERV],
                "name": _text(host.get("name")) or f"host {host_id}",
                "status": _NODE_STATUS.get(hyperv_availability.host_state(host)[0], "unknown"),
                "model": hyperv_availability.host_model(host),
                "host_id": host_id,
                "adapters": None,
                "networks": [
                    {"name": _text(s.get("name")) or _text(s.get("id")), "kind": "virtual switch", "uplinks": []}
                    for s in switches
                    if isinstance(s, dict)
                ]
                if isinstance(switches, list)
                else None,
                # ``None``: the server's machine list could not be read.
                "machines": sorted(machines_by_host.get(host_id, []), key=lambda m: m["name"].lower())
                if host.get("machines") is not None
                else None,
            }
        )
    return hosts


def mac_addresses(hosts: Iterable[dict[str, Any]]) -> list[str]:
    """Every MAC address the hosts report: their adapters' and their
    machines'. These are looked up in the switches' MAC address tables."""
    found: dict[str, None] = {}
    for host in hosts:
        for adapter in host.get("adapters") or []:
            if adapter.get("mac"):
                found[adapter["mac"]] = None
        for machine in host.get("machines") or []:
            for mac in machine.get("macs") or []:
                found[mac] = None
    return list(found)


# ── The map ──────────────────────────────────────────────────────────────────


def _block(host: dict[str, Any]) -> dict[str, Any]:
    """What a host's map node says of it: ``virtualization``."""
    return {
        "key": host["key"],
        "provider": host["provider"],
        "provider_name": PROVIDER_NAMES.get(host["provider"], host["provider"]),
        "source": host["source"],
        "host": host["name"],
        "adapters": [dict(a) for a in host["adapters"]] if host.get("adapters") is not None else None,
        "networks": [dict(n) for n in host["networks"]] if host.get("networks") is not None else None,
        "machines": [
            {"name": m["name"], "state": m["state"], "addresses": list(m["addresses"])} for m in host["machines"]
        ]
        if host.get("machines") is not None
        else None,
    }


def _name_keys(name: str) -> list[str]:
    """Neighbor ids a host can claim by name alone. Discovery uses
    ``ext_<name>@<address>`` when several addresses share a short name;
    the host name cannot tell us which switch link belongs to it."""
    if not name:
        return []
    if _is_address(name):
        return [external_key("", name)]
    return external_keys(name, "")


def _adapter_named(host: dict[str, Any], port: str) -> str:
    """The adapter of ``host`` a switch means by ``port`` (its name or its
    MAC address), or ``""``."""
    wanted_mac, wanted = mac_text(port), _text(port).lower()
    if not wanted:
        return ""
    for adapter in host.get("adapters") or []:
        if (wanted_mac and adapter.get("mac") == wanted_mac) or _text(adapter.get("name")).lower() == wanted:
            return _text(adapter.get("name")) or adapter.get("mac") or ""
    return ""


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def merge_virtual_hosts(
    nodes_by_id: dict[Any, dict],
    edges: list[dict],
    hosts: list[dict[str, Any]],
    sightings: dict[str, dict[str, Any]],
    *,
    host_node: Callable[[int], dict | None],
) -> None:
    """Put ``hosts`` on the topology graph in place and grade their links to
    switch ports (the module docstring has the rules).

    ``sightings``: ``mac -> {"host_id", "port_name"}``, the switch and access
    port each of ``mac_addresses(hosts)`` was last learned on
    (``get_mac_endpoint_locations``). ``host_node(host_id)`` returns the
    graph node of an inventory host, adding it when it was not on the graph
    (``None``: no such host)."""
    # A name two hosts share names neither: its neighbor node is left alone.
    name_claims: dict[str, set[str]] = {}
    for host in hosts:
        if host.get("host_id") is None:
            for key in _name_keys(host["name"]):
                name_claims.setdefault(key, set()).add(host["key"])
    ext_by_mac: dict[str, list[Any]] = {}
    for node_id, node in nodes_by_id.items():
        if isinstance(node_id, str) and node_id.startswith("ext_"):
            mac = mac_text(node.get("label"))
            if mac:
                ext_by_mac.setdefault(mac, []).append(node_id)

    node_of: dict[str, Any] = {}  # host key -> graph node id
    for host in hosts:
        target = host_node(int(host["host_id"])) if host.get("host_id") is not None else None
        if target is None:
            graph_id = host["key"]
            address = host["name"] if _is_address(host["name"]) else ""
            target = nodes_by_id[graph_id] = {
                "id": graph_id,
                "label": host["name"],
                "ip": address,
                "device_type": host["provider"],
                "device_category": "server",
                "model": host.get("model") or "",
                "group_id": None,
                "group_name": host["source"],
                "status": host.get("status") or "unknown",
                "in_inventory": False,
                "ipam_subnet": "",
                "ipam_utilization_pct": None,
                "ipam_source_types": [],
            }
            stale = {key for key in _name_keys(host["name"]) if len(name_claims.get(key, ())) == 1}
            for adapter in host.get("adapters") or []:
                stale.update(ext_by_mac.get(adapter.get("mac") or "", []))
            stale = {key for key in stale if key in nodes_by_id and key != graph_id}
            if stale:
                # The neighbor a switch saw is this host: its links are the host's.
                for edge in edges:
                    if edge["from"] in stale:
                        edge["from"] = graph_id
                    if edge["to"] in stale:
                        edge["to"] = graph_id
                for key in stale:
                    nodes_by_id.pop(key, None)
        elif not target.get("device_category"):
            target.setdefault("source_category", "server")
        target["virtualization"] = _block(host)
        node_of[host["key"]] = target["id"]
    by_node = {node_id: host for host in hosts if (node_id := node_of.get(host["key"])) is not None}

    # The links discovery already drew to a host.
    used_ports: dict[tuple[str, str], Any] = {}  # (device, its port) -> the far node
    for edge in edges:
        for near, far, port in (
            (edge["from"], edge["to"], edge.get("source_interface")),
            (edge["to"], edge["from"], edge.get("target_interface")),
        ):
            if port_key(_text(port)):
                used_ports.setdefault((str(near), port_key(_text(port))), far)
        ends = [(edge["to"], "target_interface"), (edge["from"], "source_interface")]
        found = next(((by_node[node_id], field) for node_id, field in ends if node_id in by_node), None)
        if found is None or edge["from"] == edge["to"]:
            continue
        host, field = found
        protocol = _text(edge.get("protocol")).lower()
        if protocol in _NEIGHBOR_PROTOCOLS:
            edge["certainty"] = CERTAIN
            edge["certainty_reason"] = f"A {protocol.upper()} neighbor table names {host['name']} on this port."
            adapter = _adapter_named(host, _text(edge.get(field)))
            if adapter:
                edge["host_adapter"] = adapter
        elif protocol == PROTOCOL_INFERRED:
            edge["certainty"] = UNCERTAIN
            edge["certainty_reason"] = (
                f"Only the switch's MAC address table places {host['name']} on this port; "
                "no CDP or LLDP neighbor confirms the cable."
            )

    # What only the MAC address tables show.
    owners: dict[str, tuple[dict[str, Any], str, str]] = {}  # mac -> (host, adapter name, machine name)
    shared: set[str] = set()
    for host in hosts:
        own = [(a.get("mac"), _text(a.get("name")), "") for a in host.get("adapters") or []]
        own.extend((mac, "", m["name"]) for m in host.get("machines") or [] for mac in m.get("macs") or [])
        for mac, adapter, machine in own:
            if not mac:
                continue
            if mac in owners and owners[mac][0]["key"] != host["key"]:
                shared.add(mac)  # two hosts report it: it places neither
            owners.setdefault(mac, (host, adapter, machine))
    ports: dict[tuple[int, str], dict[str, Any]] = {}
    for mac, seen in sightings.items():
        if mac not in owners or mac in shared or not isinstance(seen, dict):
            continue
        port = _text(seen.get("port_name"))
        try:
            switch_id = int(seen["host_id"])
        except KeyError, TypeError, ValueError:
            continue
        if not port:
            continue
        host, adapter, machine = owners[mac]
        entry = ports.setdefault((switch_id, port), {"hosts": {}, "adapters": [], "machines": []})
        entry["hosts"][host["key"]] = host
        if adapter and adapter not in entry["adapters"]:
            entry["adapters"].append(adapter)
        if machine and machine not in entry["machines"]:
            entry["machines"].append(machine)
    for (switch_id, port), entry in sorted(ports.items()):
        if len(entry["hosts"]) != 1:
            continue  # the addresses of several hosts: an uplink, not a host's port
        (host,) = entry["hosts"].values()
        host_graph_id = node_of.get(host["key"])
        switch = host_node(switch_id)
        if switch is None or host_graph_id is None or switch["id"] == host_graph_id:
            continue
        if (str(switch["id"]), port_key(port)) in used_ports:
            continue  # the port already has a link: to this host, or to another device
        adapter = entry["adapters"][0] if len(entry["adapters"]) == 1 else ""
        if entry["adapters"]:
            learned = f"the address of the host's adapter {', '.join(entry['adapters'])}"
        else:
            learned = f"the address of {_count(len(entry['machines']), 'virtual machine')} of this host"
        edges.append(
            {
                "id": f"{host['key']}|{switch['id']}|{port}",
                "from": switch["id"],
                "to": host_graph_id,
                "label": " -- ".join(p for p in (port, adapter) if p),
                "protocol": PROTOCOL_INFERRED,
                "source_interface": port,
                "target_interface": adapter,
                "color": "#808080",
                "width": 1,
                "certainty": UNCERTAIN,
                "certainty_reason": (
                    f"The switch learned {learned} on this port; no CDP or LLDP neighbor confirms the cable, "
                    "so a switch Plexus does not read may sit in between."
                ),
                **({"host_adapter": adapter} if adapter else {}),
            }
        )
        used_ports[(str(switch["id"]), port_key(port))] = host_graph_id


# ── The ends of a trace ──────────────────────────────────────────────────────


def _machine_end(host: dict[str, Any], machine: dict[str, Any]) -> dict[str, Any]:
    provider = PROVIDER_NAMES.get(host["provider"], host["provider"])
    return {
        "name": machine["name"],
        "state": machine["state"],
        "host": host["name"],
        # The host's map node: the inventory host it is, else its own node.
        "host_node": host["host_id"] if host.get("host_id") is not None else host["key"],
        "provider": host["provider"],
        "source": host["source"],
        "addresses": list(machine["addresses"]),
        "text": f"Virtual machine {machine['name']} on host {host['name']} ({provider})",
    }


def machine_at(hosts: Iterable[dict[str, Any]], address: str) -> dict[str, Any] | None:
    """The virtual machine whose guest reports ``address`` and the host it
    runs on, or ``None`` when no machine or more than one reports it (an
    address in use at two sites names neither)."""
    try:
        wanted = str(ipaddress.ip_address(_text(address)))
    except ValueError:
        return None
    found = [
        _machine_end(host, machine)
        for host in hosts
        for machine in host.get("machines") or []
        if wanted in machine.get("addresses") or []
    ]
    return found[0] if len(found) == 1 else None


def resolve_end(
    hosts: Iterable[dict[str, Any]], text: str, *, is_service_name: Callable[[str], bool] | None = None
) -> tuple[str, dict[str, Any] | None]:
    """``(what to trace, the virtual machine)`` for one end of a trace as it
    was typed. An address or a network is traced as it is, with the machine
    that reports the address when one does. The name of a virtual machine
    (any case) becomes the first IPv4 address its guest reports, else its
    first address. Names the tracer knows as cloud services and anything
    else that is not a machine come back unchanged.

    Raises ``ValueError`` (a message for the person) for a name several
    machines carry and for a machine that reports no address."""
    typed = _text(text)
    try:
        ipaddress.ip_network(typed, strict=False)
    except ValueError:
        pass
    else:
        return text, machine_at(hosts, typed)
    rows = list(hosts)
    named = [
        _machine_end(host, machine)
        for host in rows
        for machine in host.get("machines") or []
        if typed and machine["name"].lower() == typed.lower()
    ]
    if not named or (is_service_name is not None and is_service_name(typed)):
        return text, None
    if len(named) > 1:
        where = ", ".join(sorted({end["host"] for end in named}))
        raise ValueError(f"Several virtual machines are named {typed} (on {where}): trace by address instead")
    end = named[0]
    if not end["addresses"]:
        raise ValueError(
            f"Virtual machine {end['name']} on host {end['host']} reports no address "
            "(it is off, or its guest reports none): trace by address instead"
        )
    address = next((a for a in end["addresses"] if ":" not in a), end["addresses"][0])
    return address, end
