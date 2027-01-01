"""Subnet index of a topology snapshot: which device owns which subnet.

Path mode lets a user pick subnets instead of devices. The index is derived
from the detail sections a snapshot already carries (VLANs, single LAN,
static routes, the local networks advertised into AutoVPN, switch SVIs, VPN
participation, non-Meraki VPN peers, the
network ranges of a Cato site, the subnets of an AWS VPC, the remote access
VPN address pools of an FTD, a Panorama firewall, the Cato Cloud and the
Appgate collective, the "Connected subnets" and node-level
"Static routes" tables of an appliance such as a Cisco FMC's FTDs, the
address of every user connected with a remote access client, the
private address of every virtual machine of an AWS VPC, an Azure VNet or a
GCP network, and every address of an Amazon FSx file system or of a cloud
service endpoint such as an RDS database, an AWS, Azure or GCP load
balancer, an Azure private endpoint or a GCP Private Service Connect
endpoint), so it works
on snapshots collected before the index existed and on the merged snapshot
of the HTML export alike.

The appliance tables are read by column name rather than position, so any
integration can adopt the titles without matching another's layout.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from typing import Any

from netcontrol.prefix_index import Network, PrefixIndex

# A VPC's own router owns its subnets even when the VPC holds an appliance.
_GATEWAY_ORDER = ("vpc", "appliance", "switch", "wireless")
NON_DEVICE_KINDS = ("wan", "external", "vpn_peer", "cloud", "users", "user", "epg", "aci_out")
# The hosts a cloud network lists: (table title, entry label, address column).
# The AWS FSx endpoints table has a row per address of a file system or SVM;
# the AWS, Azure and GCP service endpoints table one per address of any service resource,
# labelled by its own Service column (an empty label).
_HOST_TABLES = (
    ("Virtual machines", "Virtual machine", "Private IP"),
    ("Instances", "Instance", "Private IP"),
    ("VM instances", "VM instance", "Internal IP"),
    ("FSx endpoints", "FSx", "IP address"),
    ("Service endpoints", "", "IP address"),
)


# The overview table of an AWS VPC, an Azure VNet and a GCP network, whose
# "Account" row names the account it was discovered in.
_CLOUD_OVERVIEWS = ("VPC overview", "VNet overview", "VPC network overview")


def _cidr(raw: Any) -> str:
    """Canonical network for ``raw``, or ``""`` when it is not one."""
    try:
        return str(ipaddress.ip_network(str(raw or "").strip(), strict=False))
    except ValueError:
        return ""


def _rows(sections: list[dict], title: str) -> list[list[str]]:
    for section in sections:
        if section.get("title") == title and section.get("kind") in ("table", "kv"):
            return [row for row in section.get("rows") or [] if isinstance(row, list)]
    return []


def _cell(row: list[str], index: int) -> str:
    return str(row[index]) if len(row) > index else ""


def _table(sections: list[dict], title: str) -> tuple[dict[str, int], list[list[str]]]:
    """A table section's column positions by header name, and its rows."""
    for section in sections:
        if section.get("title") == title and section.get("kind") == "table":
            columns = {str(c): i for i, c in enumerate(section.get("columns") or [])}
            return columns, [row for row in section.get("rows") or [] if isinstance(row, list)]
    return {}, []


def _named(row: list[str], columns: dict[str, int], name: str) -> str:
    return _cell(row, columns[name]) if name in columns else ""


# What the entry of a remote user's address says of the user (``_remote_user``).
REMOTE_USER_FIELDS = ("name", "email", "device")


def _remote_user(node: dict[str, Any]) -> dict[str, str]:
    """Who the user of a remote access client is, to be found by: the user's
    name (the map may add the device to it, for one with several), the
    e-mail address and the name of the device, each ``""`` when the source
    does not say."""
    sections = node.get("sections") or []
    facts = {_cell(row, 0): _cell(row, 1) for title in ("Device", "Remote user") for row in _rows(sections, title)}
    return {
        "name": facts.get("User") or str(node.get("label") or ""),
        "email": facts.get("Email", ""),
        "device": str(node.get("device_name") or facts.get("Device") or facts.get("Hostname") or ""),
    }


def _vpn_off(sections: list[dict]) -> bool:
    """Whether a site's site-to-site VPN settings were read and turn the VPN
    off: its "Site-to-site VPN" section's Mode reads none. A snapshot from
    before that section was kept for such a site has none: not known."""
    for section in sections:
        if section.get("title") == "Site-to-site VPN" and section.get("kind") == "kv":
            rows = [row for row in section.get("rows") or [] if isinstance(row, list)]
            return any(_cell(row, 0) == "Mode" and _cell(row, 1).strip().lower() == "none" for row in rows)
    return False


class VpnLocalSubnets:
    """What a site's sections say about the local networks it advertises
    into the site-to-site VPN: its "VPN local subnets" table (the local
    networks of its VPN settings, then those its VPN status reports
    exported), indexed for longest-prefix lookups, and whether its VPN is
    off. ``rows`` is the table as the snapshot holds it."""

    def __init__(self, sections: list[dict]) -> None:
        self.rows = _rows(sections, "VPN local subnets")
        held = [
            (ipaddress.ip_network(cidr), _cell(row, 1) == "Yes") for row in self.rows if (cidr := _cidr(_cell(row, 0)))
        ]
        self._index: PrefixIndex[bool] = PrefixIndex(held)
        self._listed = bool(held)
        self.off = _vpn_off(sections)

    def listed(self, network: Network) -> bool | None:
        """The "In VPN" of the most specific row that holds ``network`` (the
        network itself or a larger one of the same IP version; the first
        of rows listing one network twice): ``None`` when no row does."""
        return self._index.match(network)

    def advertises(self, network: Network) -> bool | None:
        """Whether the site advertises ``network`` into the VPN: never when
        its VPN is off; ``None`` (not known) when the table lists no
        network; else as the most specific row that holds it says, so an
        exact row excluded from the VPN stays out under a larger advertised
        network, and not when no row holds it."""
        if self.off:
            return False
        if not self._listed:
            return None
        return self.listed(network) is True


def site_gateways(nodes: Iterable[dict]) -> dict[str, str]:
    """The node that stands for each site, by site id: the device the site's
    subnets enter and leave by. A VPC's router comes before an appliance, an
    appliance before a switch, a switch before an access point. Among devices
    of one kind, the one the snapshot marks as the site's own (``site_sections``:
    the primary of a warm-spare pair, which holds the site's VPN tunnels)
    comes before the others, and the first listed decides the rest."""
    best: dict[str, tuple[int, int, str]] = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        kind, site = str(node.get("kind") or ""), str(node.get("site") or "")
        if kind in NON_DEVICE_KINDS or not site:
            continue
        rank = _GATEWAY_ORDER.index(kind) if kind in _GATEWAY_ORDER else len(_GATEWAY_ORDER)
        own = 0 if node.get("site_sections") else 1
        if site not in best or (rank, own) < best[site][:2]:
            best[site] = (rank, own, str(node["id"]))
    return {site: node_id for site, (_rank, _own, node_id) in best.items()}


# The tables of a site's configuration whose "Subnet" column is a range the
# site has configured: a Cato site's ranges and its Wi-Fi SSIDs' subnets.
_CONFIGURED_RANGE_TABLES = ("Network range settings", "Wi-Fi SSIDs")


def _configured_ranges(nodes: list[dict]) -> dict[str, set[str]]:
    """The ranges each site has configured, by site id, from the
    configuration tables on its nodes; a site whose configuration was not
    read (no such table) is left out."""
    found: dict[str, set[str]] = {}
    for node in nodes:
        site = str(node.get("site") or "")
        if not site:
            continue
        for title in _CONFIGURED_RANGE_TABLES:
            columns, rows = _table(node.get("sections") or [], title)
            if "Subnet" not in columns:
                continue
            cidrs = found.setdefault(site, set())
            cidrs.update(_cidr(_named(row, columns, "Subnet")) for row in rows)
            cidrs.discard("")
    return found


def subnet_index(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Every subnet the snapshot knows an owner for, sorted by address.

    ``node_id`` is the device traffic for the subnet enters and leaves by: the
    site's appliance, the L3 switch holding the SVI, the non-Meraki VPN
    peer the subnet sits behind, or the remote user whose client holds the
    address. ``in_vpn`` is whether the site advertises the
    subnet into the VPN (``None`` when the snapshot does not say). For a
    range of a Meraki site (a VLAN, the single LAN, a static route, a VPN
    local network, a switch SVI) it is ``VpnLocalSubnets.advertises``:
    ``False`` when the site's VPN is off, ``None`` when the snapshot lists
    no VPN local subnets for the site, else the "In VPN" of the most
    specific VPN local subnet that holds the range (the range itself or a
    larger network), ``False`` when none does; a static route no VPN local
    subnet holds keeps its own "In VPN". A Cato network range is always
    advertised; a pool, a cloud subnet or host, a firewall's connected
    subnet or route, a peer's subnet and a remote user are ``None``. A host
    listed with a DNS name (an FSx or service endpoint) also has
    ``dns_names``, lower case. A cloud subnet or host has ``account``, the
    name of the account its network was discovered in (``""`` when the
    snapshot does not say). A VLAN has ``vpn_nat_subnet``: the range it
    is advertised into the VPN as under Meraki VPN subnet translation
    (``""`` when none). A remote user has ``user``: its ``name``, ``email``
    and ``device`` (``_remote_user``).
    """
    nodes = [n for n in snapshot.get("nodes") or [] if isinstance(n, dict)]
    gateways = site_gateways(nodes)
    peers: dict[str, dict] = {}
    for node in nodes:
        if node.get("kind") == "vpn_peer":
            peers.setdefault(str(node.get("label") or ""), node)

    site_names = {s["id"]: s.get("name") or s["id"] for s in snapshot.get("sites") or []}
    configured_by_site = _configured_ranges(nodes)
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    accounts: dict[str, str] = {}  # cloud network (site id) -> its account

    def add(cidr: str, node_id: str, site_id: str, kind: str, name: str, in_vpn: bool | None) -> None:
        if not cidr or not node_id or cidr in ("0.0.0.0/0", "::/0"):
            return
        entries.setdefault(
            (cidr, node_id),
            {
                "cidr": cidr,
                "name": name.strip(),
                "kind": kind,
                "site_id": site_id,
                "site_name": site_names.get(site_id, ""),
                "node_id": node_id,
                "in_vpn": in_vpn,
            },
        )

    # What each site's VPN settings say it advertises (``VpnLocalSubnets``):
    # every range of a Meraki site takes its ``in_vpn`` from there.
    vpn_by_site: dict[str, VpnLocalSubnets] = {}

    def advertised(vpn: VpnLocalSubnets | None, cidr: str) -> bool | None:
        return vpn.advertises(ipaddress.ip_network(cidr)) if vpn is not None and cidr else None

    for site in snapshot.get("sites") or []:
        sections = site.get("sections") or []
        vpn = vpn_by_site[site["id"]] = VpnLocalSubnets(sections)
        gateway = gateways.get(site["id"], "")

        # A VLAN's "VPN NAT subnet" (Meraki VPN subnet translation): the
        # range the VPN carries for it in its place. By name: older
        # snapshots have no such column. Path Mode reads the translation
        # from the appliance's forwarding block, so the translated range
        # gets no entry of its own here.
        vlan_columns = _table(sections, "VLANs")[0]
        for row in _rows(sections, "VLANs"):
            cidr = _cidr(_cell(row, 2))
            add(cidr, gateway, site["id"], "vlan", f"VLAN {_cell(row, 0)} {_cell(row, 1)}", advertised(vpn, cidr))
            entry = entries.get((cidr, gateway))
            if entry is not None and entry["kind"] == "vlan":
                entry["vpn_nat_subnet"] = _cidr(_named(row, vlan_columns, "VPN NAT subnet"))
        # A Cato site: the cloud routes every range of every site. When the
        # site's configuration was read, ``configured`` says whether a range
        # is one of its configured ranges (IPAM lists only those).
        configured = configured_by_site.get(site["id"])
        for row in _rows(sections, "Network ranges"):
            vlan = f" (VLAN {_cell(row, 3)})" if _cell(row, 3) else ""
            cidr = _cidr(_cell(row, 0))
            add(cidr, gateway, site["id"], "range", f"{_cell(row, 1)}{vlan}", True)
            entry = entries.get((cidr, gateway))
            if configured is not None and entry is not None and entry["kind"] == "range":
                entry["configured"] = cidr in configured
        # A remote access VPN headend (an FTD of a Cisco FMC, a Panorama or
        # OPNsense firewall, a Meraki MX's Client VPN and AnyConnect): the
        # pools its clients get.
        for row in _rows(sections, "VPN address pools"):
            add(_cidr(_cell(row, 0)), gateway, site["id"], "pool", f"VPN pool {_cell(row, 1)}", None)
        # An AWS VPC: Subnet, Name, Availability zone...
        for row in _rows(sections, "Subnets"):
            zone = f" ({_cell(row, 2)})" if _cell(row, 2) else ""
            add(_cidr(_cell(row, 0)), gateway, site["id"], "subnet", f"{_cell(row, 1)}{zone}", None)
        for title in _CLOUD_OVERVIEWS:
            accounts.update({site["id"]: _cell(row, 1) for row in _rows(sections, title) if _cell(row, 0) == "Account"})
        # The virtual machines of a cloud network, each private address as a
        # network of its own: the most specific entry wins, so a typed address
        # starts or ends at the network that holds the machine even when the
        # same range is declared elsewhere too (the VLAN of a vMX site, the
        # routed range of a Cato site).
        for title, label, column in _HOST_TABLES:
            columns, rows = _table(sections, title)
            if column not in columns:
                continue
            for row in rows:
                kind = label or _named(row, columns, "Service")
                name = f"{kind} {_named(row, columns, 'Name')}".strip()
                cidr = _cidr(_named(row, columns, column))
                add(cidr, gateway, site["id"], "host", name, None)
                # The names the address answers to (an endpoint table's "DNS
                # name" column), so a typed name finds the host like its address.
                dns_name = _named(row, columns, "DNS name").strip().rstrip(".").lower()
                entry = entries.get((cidr, gateway))
                if dns_name and entry is not None and entry["kind"] == "host":
                    names = entry.setdefault("dns_names", [])
                    if dns_name not in names:
                        names.append(dns_name)
        for row in _rows(sections, "Single LAN"):
            if _cell(row, 0) == "Subnet":
                cidr = _cidr(_cell(row, 1))
                add(cidr, gateway, site["id"], "lan", "Single LAN", advertised(vpn, cidr))
        for row in _rows(sections, "Static routes"):
            if _cell(row, 3) == "No":
                continue
            cidr = _cidr(_cell(row, 1))
            # A route no VPN local subnet holds keeps its own "In VPN".
            listed = vpn.listed(ipaddress.ip_network(cidr)) if cidr else None
            add(
                cidr,
                gateway,
                site["id"],
                "static",
                f"Static route {_cell(row, 0)}",
                False if vpn.off else listed if listed is not None else _cell(row, 4) == "Yes",
            )
        # The local networks the site advertises into AutoVPN that are none of
        # the above: those an MX in VPN concentrator mode is given on its VPN
        # page, or a subnet the VPN status reports exported (a learned route)
        # with no VLAN or static route of its own collected. A row of the
        # table that is a VLAN or a static route already has its entry.
        for row in vpn.rows:
            name = _cell(row, 2).strip()
            cidr = _cidr(_cell(row, 0))
            add(cidr, gateway, site["id"], "vpn", f"VPN local network {name}".strip(), advertised(vpn, cidr))
        for row in _rows(sections, "Effective routes (derived)"):
            peer = peers.get(_cell(row, 2))
            if _cell(row, 1) == "Non-Meraki VPN" and peer:
                add(
                    _cidr(_cell(row, 0)),
                    peer["id"],
                    peer.get("site") or "",
                    "peer",
                    f"Behind {peer.get('label')}",
                    None,
                )

    # An appliance's own interfaces and routes (an FTD of a Cisco FMC).
    for node in nodes:
        if node.get("kind") == "epg":
            # A BD subnet may span many EPGs. Only a learned host belongs
            # to this group; external security prefixes are not routes.
            for row in _rows(node.get("sections") or [], "ACI endpoints"):
                add(_cidr(_cell(row, 0)), node["id"], node["site"], "aci_endpoint", node["label"], None)
            continue
        # The HTML map draws SD-WAN appliances as routers, including imported ones.
        if not node.get("site") or (node.get("kind") != "appliance" and node.get("provider") != "cisco_sdwan"):
            continue
        sections = node.get("sections") or []
        columns, rows = _table(sections, "Connected subnets")
        if "Subnet" in columns:
            for row in rows:
                cidr = _cidr(_named(row, columns, "Subnet"))
                ifname = _named(row, columns, "Name") or _named(row, columns, "Interface")
                zone = _named(row, columns, "Zone")
                add(
                    cidr,
                    node["id"],
                    node["site"],
                    "connected",
                    f"{ifname} ({zone})" if zone else ifname,
                    None,
                )
        columns, rows = _table(sections, "Static routes")
        if "Subnet" in columns:
            for row in rows:
                if _named(row, columns, "Enabled") == "No":
                    continue
                cidr = _cidr(_named(row, columns, "Subnet"))
                add(
                    cidr,
                    node["id"],
                    node["site"],
                    "static",
                    f"Static route {_named(row, columns, 'Destination')}",
                    None,
                )

    # The address pools a cloud service hands its remote access clients
    # (the Cato Cloud: the ranges of its dynamic IP allocation policy; the
    # Appgate collective: the networks of its IP pools).
    for node in nodes:
        if node.get("kind") != "cloud" or not node.get("site"):
            continue
        columns, rows = _table(node.get("sections") or [], "VPN address pools")
        if "Subnet" in columns:
            for row in rows:
                name = _named(row, columns, "Name")
                add(_cidr(_named(row, columns, "Subnet")), node["id"], node["site"], "pool", f"VPN pool {name}", None)

    # Subnets routed by an L3 switch rather than the appliance.
    for node in nodes:
        if node.get("kind") != "switch" or not node.get("site"):
            continue
        site_vpn = vpn_by_site.get(node["site"])
        for row in _rows(node.get("sections") or [], "Layer 3 interfaces (SVIs)"):
            cidr = _cidr(_cell(row, 2))
            add(
                cidr,
                node["id"],
                node["site"],
                "svi",
                f"VLAN {_cell(row, 1)} {_cell(row, 0)}",
                advertised(site_vpn, cidr),
            )

    # A user connected with a remote access client (a Cato Client, an Appgate
    # Client): the address the service gave it, as a network of its own. The
    # most specific entry wins, so a typed address starts a trace at the user
    # rather than at the placeholder another source keeps for the whole
    # client range (a Meraki site's non-Meraki VPN peer that covers it).
    for node in nodes:
        if node.get("kind") != "user" or not node.get("site"):
            continue
        cidr = _cidr(node.get("ip"))
        name = f"{node.get('model') or 'Remote user'} {node.get('label') or ''}"
        add(cidr, node["id"], node["site"], "user", name, None)
        entry = entries.get((cidr, node["id"]))
        if entry is not None:
            entry["user"] = _remote_user(node)

    def order(entry: dict[str, Any]) -> tuple:
        network = ipaddress.ip_network(entry["cidr"])
        return (network.version, int(network.network_address), network.prefixlen, entry["site_name"], entry["node_id"])

    for entry in entries.values():
        if entry["kind"] in ("subnet", "host"):
            entry["account"] = accounts.get(entry["site_id"], "")
    return sorted(entries.values(), key=order)


def subnets_containing(subnets: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """The entries of ``subnets`` (``subnet_index`` rows) whose network holds
    the address or network ``text``, the most specific first; none when
    ``text`` is not an address or a network."""
    try:
        wanted = ipaddress.ip_network(text.strip(), strict=False)
    except ValueError:
        return []
    found = []
    for entry in subnets:
        network = ipaddress.ip_network(entry["cidr"])
        if network.version == wanted.version and network.supernet_of(wanted):  # type: ignore[arg-type]
            found.append((-network.prefixlen, entry))
    return [entry for _depth, entry in sorted(found, key=lambda pair: pair[0])]


def hosts_named(subnets: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """The host entries of ``subnets`` with a DNS name (``dns_names``) that
    holds ``text``, one per address, in index order: a whole name finds the
    addresses it resolves to, part of one every host it is part of."""
    wanted = text.strip().rstrip(".").lower()
    if not wanted:
        return []
    return [entry for entry in subnets if any(wanted in name for name in entry.get("dns_names") or ())]
