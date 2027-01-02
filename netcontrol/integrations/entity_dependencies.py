"""What the entities of a topology snapshot depend on, for the down root
cause of API-collected entities (``netcontrol.routes.entity_root_cause``).

Pure: no database, no network. ``dependency_graph`` turns one snapshot
(the shared format, ``netcontrol.integrations.availability``) and its
tracked entities into the ``ways_in`` groups of
``netcontrol.host_reachability.classify_groups``: an entity is down behind
another when one of its groups has every member down. A group of one is a
parent the entity is lost without; a group of several is redundant paths
(all must be down). Nodes are ``<entity type>:<entity id>`` keys, and
``host:<id>`` for an inventory host.

Relations used, from what the stored snapshot holds (never guessed):

- every provider: an uplink behind its device; a tunnel, VPN connection,
  circuit, peering or HA / peer link behind either tracked device at its
  ends (a cloud VPN connection or Direct Connect / ExpressRoute circuit
  behind its gateway when the gateway is tracked); a service, certificate
  or redundancy group behind the device it runs on (meta ``a``);
- an entity matched to an inventory host (``host_id``) behind that host,
  when the host is down (the same device seen twice);
- Cato and Appgate: a device behind its site; Cato: the second Socket of
  an HA pair behind the primary; a site behind the inventory hosts of its
  devices (all of them down);
- Meraki: a device with links in the stored link layer (LLDP / CDP, stack)
  behind those neighbors (all down); one without, behind its network's
  primary appliance; an appliance behind nothing of its network;
- OPNsense: a tunnel behind the firewall, and behind its gateways when
  every gateway is down; an OpenVPN server behind the firewall.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

# Edge entities that join two devices: lost when either end is.
_EDGE_TYPES = frozenset({"tunnel", "vpn_connection", "circuit", "peering", "link"})
# Entities that belong to one device (meta "a").
_DEVICE_OWNED = frozenset({"service", "certificate"})
# Providers whose sites carry a state of their own (``availability._SITE_PROVIDERS``).
_SITE_PROVIDERS = frozenset({"cato", "appgate", "cisco_sdwan"})
# Meraki link layer edges between devices.
_MERAKI_LAN_KINDS = frozenset({"lan", "stack"})

HOST_PREFIX = "host:"


def entity_key(entity_type: str, entity_id: str) -> str:
    return f"{entity_type}:{entity_id}"


def host_key(host_id: int) -> str:
    return f"{HOST_PREFIX}{int(host_id)}"


def host_of_key(key: str) -> int | None:
    """The inventory host id of a ``host:<id>`` key, else None."""
    if not key.startswith(HOST_PREFIX):
        return None
    try:
        return int(key[len(HOST_PREFIX) :])
    except ValueError:
        return None


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _host_id(value: Any) -> int | None:
    try:
        host_id = int(value or 0)
    except TypeError, ValueError:
        return None
    return host_id or None


class _Graph:
    def __init__(self, entities: Iterable[Mapping[str, Any]]) -> None:
        self.entities = {entity_key(str(e["entity_type"]), str(e["entity_id"])): e for e in entities}
        self.ways_in: dict[str, list[frozenset[str]]] = {}
        self.upstream: dict[str, set[str]] = {}

    def device(self, node_id: str) -> str | None:
        key = entity_key("device", node_id)
        return key if node_id and key in self.entities else None

    def each(self, key: str, parents: Iterable[str | None]) -> None:
        """``key`` is lost when any one of ``parents`` is."""
        for parent in parents:
            if parent and parent != key:
                self.ways_in.setdefault(key, []).append(frozenset({parent}))
                self.upstream.setdefault(key, set()).add(parent)

    def any_of(self, key: str, parents: Iterable[str]) -> None:
        """``key`` is lost only when every one of ``parents`` is."""
        found = frozenset(p for p in parents if p and p != key)
        if found:
            self.ways_in.setdefault(key, []).append(found)


def dependency_graph(
    provider: str, snapshot: Mapping[str, Any] | None, entities: Iterable[Mapping[str, Any]]
) -> tuple[dict[str, list[frozenset[str]]], dict[str, set[str]]]:
    """``(ways_in, upstream)`` for ``classify_groups`` over the tracked
    ``entities`` (``EntityState.as_dict()`` rows) of one ``snapshot``."""
    provider = _text(provider).lower()
    snapshot = snapshot or {}
    graph = _Graph(entities)
    nodes = {_text(n.get("id")): n for n in snapshot.get("nodes") or [] if isinstance(n, dict)}

    for key, e in graph.entities.items():
        entity_type = str(e["entity_type"])
        meta = e.get("meta") or {}
        if entity_type == "uplink":
            graph.each(key, [graph.device(_text(meta.get("b")))])
        elif entity_type in _EDGE_TYPES:
            graph.each(key, [graph.device(_text(meta.get(end))) for end in ("a", "b")])
        elif entity_type in _DEVICE_OWNED:
            graph.each(key, [graph.device(_text(meta.get("a")))])
        host_id = _host_id(e.get("host_id"))
        if host_id:
            graph.each(key, [host_key(host_id)])

    if provider in _SITE_PROVIDERS:
        _site_relations(graph, provider, nodes)
    if provider == "meraki":
        _meraki_relations(graph, snapshot, nodes)
    if provider == "opnsense":
        _opnsense_relations(graph)
    if provider == "bigip":
        _bigip_relations(graph)
    return graph.ways_in, graph.upstream


def _bigip_relations(graph: _Graph) -> None:
    """Use stored relationships too: a partial read can't release a held alert.
    A shared pool is behind its virtual servers only when all are down."""
    frontends: dict[str, list[str]] = {}
    for key, service in graph.entities.items():
        meta = service.get("meta") or {}
        if service["entity_type"] != "service" or not meta.get("pool"):
            continue
        pool = entity_key("service", meta["pool"])
        if meta["kind"] == "Pool member":
            graph.each(key, [pool])
        elif meta["kind"] == "Virtual server" and service["raw_status"] != "disabled":
            frontends.setdefault(pool, []).append(key)
    for pool, servers in frontends.items():
        graph.any_of(pool, servers)


def _site_relations(graph: _Graph, provider: str, nodes: Mapping[str, dict]) -> None:
    """Cato / Appgate: a device behind its site (sites are matched by name,
    as ``extract_entity_states`` names a device's site); a site behind the
    inventory hosts of its devices; Cato's secondary Socket behind the
    primary (the node with ``site_sections``)."""
    sites = {_text(e.get("site")): k for k, e in graph.entities.items() if e["entity_type"] == "site"}
    site_hosts: dict[str, set[str]] = {}
    by_site: dict[str, list[str]] = {}
    for key, e in graph.entities.items():
        if e["entity_type"] != "device":
            continue
        site = _text(e.get("site"))
        graph.each(key, [sites.get(site)])
        by_site.setdefault(site, []).append(key)
        host_id = _host_id(e.get("host_id"))
        if host_id:
            site_hosts.setdefault(site, set()).add(host_key(host_id))
    for site, site_key in sites.items():
        graph.any_of(site_key, site_hosts.get(site, ()))
    if provider != "cato":
        return
    for members in by_site.values():
        sockets = [
            k
            for k in members
            if _text((nodes.get(str(graph.entities[k]["entity_id"])) or {}).get("kind")) == "appliance"
        ]
        primary = next(
            (k for k in sockets if (nodes.get(str(graph.entities[k]["entity_id"])) or {}).get("site_sections")), None
        )
        if primary and len(sockets) > 1:
            for key in sockets:
                if key != primary:
                    graph.each(key, [primary])


def _meraki_relations(graph: _Graph, snapshot: Mapping[str, Any], nodes: Mapping[str, dict]) -> None:
    """A Meraki device behind its link layer neighbors, else behind its
    network's primary appliance. A neighbor that is not a tracked device
    (an LLDP / CDP neighbor that is not Meraki) is never down: a device
    seen through one is not behind anything of the network."""
    primary: dict[str, str] = {}
    for node_id, node in nodes.items():
        if node.get("kind") != "appliance" or not graph.device(node_id):
            continue
        site = _text(node.get("site"))
        if node.get("site_sections") or site not in primary:
            primary[site] = node_id
    neighbors: dict[str, set[str]] = {}
    for edge in snapshot.get("edges") or []:
        if not isinstance(edge, dict) or _text(edge.get("kind")) not in _MERAKI_LAN_KINDS:
            continue
        a, b = _text(edge.get("a")), _text(edge.get("b"))
        if a and b and a != b:
            neighbors.setdefault(a, set()).add(b)
            neighbors.setdefault(b, set()).add(a)
    for node_id, node in nodes.items():
        key = graph.device(node_id)
        if not key or node.get("kind") == "appliance":
            continue
        found = neighbors.get(node_id)
        if found:
            graph.any_of(key, [graph.device(n) or f"node:{n}" for n in found])
        else:
            graph.each(key, [graph.device(primary.get(_text(node.get("site")), ""))])


def _opnsense_relations(graph: _Graph) -> None:
    """An OPNsense tunnel behind the gateways of the firewall when every
    one is down (a tunnel leaves through one of them; which one is not in
    the snapshot); a device that is not the firewall (an OpenVPN server)
    behind the firewall."""
    firewalls = [
        k for k, e in graph.entities.items() if e["entity_type"] == "device" and str(e["entity_id"]).startswith("d:")
    ]
    gateways = [k for k, e in graph.entities.items() if e["entity_type"] == "uplink"]
    for key, e in graph.entities.items():
        if e["entity_type"] == "tunnel":
            graph.any_of(key, gateways)
        elif e["entity_type"] == "device" and key not in firewalls and len(firewalls) == 1:
            graph.each(key, firewalls)
