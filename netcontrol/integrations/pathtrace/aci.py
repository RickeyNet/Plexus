"""Trace learned Cisco ACI endpoints and common-filter contracts from one APIC snapshot."""

from __future__ import annotations

import ipaddress
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .model import (
    BLOCKED,
    FULL,
    LINK,
    NONE,
    OK,
    PART,
    POLICY,
    ROUTE,
    UNKNOWN,
    Network,
    contains,
    item,
    net,
    ports_match,
    protocol_match,
    show,
)

if TYPE_CHECKING:
    from .engine import Flow, Tracer, _Arrival, _Walk


class Undecided(Exception):
    """A missing or unsupported part of the collected model."""


_LABELS = ("vzConsLbl", "vzProvLbl", "vzConsCtrctLbl", "vzProvCtrctLbl", "vzConsSubjLbl", "vzProvSubjLbl")


@dataclass(frozen=True)
class End:
    group: str
    bd: str
    vrf: str
    leaf: str
    edge: str
    out: str = ""


def _one(rows: list, what: str) -> Any:
    if len(rows) != 1:
        raise Undecided(f"Expected one {what}; found {len(rows)}.")
    return rows[0]


def _ports(entry: dict, side: str, asked: tuple[int, int] | None) -> int:
    low, high = (entry.get(side + key, "") for key in ("FromPort", "ToPort"))
    if low == high == "unspecified":
        return FULL
    named = {"http": "80", "https": "443", "ssh": "22", "dns": "53", "domain": "53"}
    low, high = named.get(low, low), named.get(high, high)
    if not all(p.isdecimal() and len(p) <= 5 for p in (low, high)) or not 0 <= int(low) <= int(high) <= 65535:
        return PART
    return ports_match(f"{low}-{high}", asked)


def _matches(entry: dict, flow: Flow, swap: bool) -> bool:
    ether = entry.get("etherT")
    if ether in ("ip", "ipv4", "ipv6") and (ether == "ipv6") != (flow.src.version == 6):
        return False
    protocol = entry.get("prot")
    if ether not in ("ip", "ipv4", "ipv6", "unspecified") or protocol not in (
        "tcp", "udp", "icmp", "icmpv6", "6", "17", "1", "58", "unspecified",
    ):
        raise Undecided("The filter has an unknown Ethernet type or protocol.")
    src, dst = flow.src_ports, flow.dst_ports
    tests = (protocol_match("any" if protocol == "unspecified" else protocol, flow.protocol),
             _ports(entry, "s", dst if swap else src), _ports(entry, "d", src if swap else dst))
    if NONE in tests:
        return False
    if (
        PART in tests or entry.get("tcpRules") not in ("", "unspecified")
        or entry.get("stateful") != "no" or entry.get("applyToFrag") != "no"
        or any(entry.get(k) not in (None, "", "unspecified") for k in ("icmpv4T", "icmpv6T"))
    ):
        raise Undecided("A filter term is incomplete, unsupported or covers only some of the requested traffic.")
    return True


class Fabric:
    def __init__(self, snapshot: dict) -> None:
        parts = (snapshot.get("collection") or {}).get("parts") or {}
        fabric = snapshot.get("fabric") or {}
        self.complete = {name for name, part in parts.items()
                         if part.get("complete") and (name.startswith("l3ext") or fabric.get(name) is not None)}
        self.nodes = {n["id"]: n for n in snapshot.get("nodes") or []}
        self.edges = {e["id"]: e for e in snapshot.get("edges") or []}
        self.rows: dict[str, dict[str, dict]] = defaultdict(dict)
        self.children: dict[tuple[str, str], list[dict]] = defaultdict(list)
        self.clients: dict[str, list[dict]] = defaultdict(list)
        for name, rows in fabric.items():
            if name.startswith(("fv", "vz")):
                for row in rows or []:
                    self.rows[name][row["dn"]] = row
                    self.children[name, row["parent"]].append(row)
        for row in snapshot.get("external") or []:
            self.rows[row["class"]][row["dn"]] = row
            self.children[row["class"], row["parent"]].append(row)
        for row in self.rows["fvIp"].values():
            try:
                addr = str(ipaddress.ip_address(row.get("addr", "")))
            except ValueError:
                continue
            self.clients[addr].append(row)

    def _require(self, *names: str) -> None:
        for name in names:
            if name not in self.complete:
                raise Undecided(f"APIC did not return a complete {name} collection.")

    def _object(self, name: str, dn: str) -> dict:
        if dn not in self.rows[name]:
            raise Undecided(f"The {name} target is not visible.")
        return self.rows[name][dn]

    def _target(self, relation: dict, name: str) -> dict:
        if relation.get("state") != "formed":
            raise Undecided(f"The relation to {name} is not formed.")
        return self._object(name, relation.get("tDn", ""))

    def _related(self, parent: str, relation: str, name: str) -> dict:
        return self._target(_one(self.children[relation, parent], relation), name)

    def _attachment(self, owner: str, path: str) -> tuple[str, str]:
        block = self.nodes.get(owner, {}).get("forwarding") or {}
        edge = self.edges.get(block.get("attachments", {}).get(path))
        if not edge or edge["a"] != owner or self.nodes.get(edge["b"], {}).get("role") != "leaf":
            raise Undecided("The path does not resolve to a single physical leaf port.")
        return edge["b"], edge["id"]

    def _endpoint(self, address: Network, group: str) -> End:
        self._require("fvCEp", "fvIp", "fvRsCEpToPathEp", "fabricPathEp", "fvAEPg", "fvRsBd", "fvRsCtx",
                      "fvTenant", "fvAp", "fvBD", "fvCtx", "fvSubnet")
        ip = _one(self.clients.get(show(address), []), f"learned endpoint for {show(address)}")
        client = self._object("fvCEp", ip["parent"])
        if not group or client["parent"] != group or not client.get("mac"):
            raise Undecided("The learned endpoint does not identify the selected group.")
        app = self._object("fvAp", self._object("fvAEPg", group)["parent"])
        self._object("fvTenant", app["parent"])
        bd = self._related(group, "fvRsBd", "fvBD")["dn"]
        vrf = self._related(bd, "fvRsCtx", "fvCtx")["dn"]
        if client.get("bdDn") != bd or client.get("vrfDn") != vrf:
            raise Undecided("The endpoint's bridge domain or VRF is missing or conflicts with its group.")
        path = _one(self.children["fvRsCEpToPathEp", client["dn"]], "learned attachment")
        if path.get("state") != "formed":
            raise Undecided("The learned path is not formed.")
        return End(group, bd, vrf, *self._attachment(group, path.get("tDn", "")))

    def _local(self, end: End, address: Network) -> tuple[Network, bool]:
        # A subnet without a gateway still locates a host on its own LAN.
        # For routing, require explicit, understood controls on every match.
        networks: dict[Network, bool] = {}
        for parent in (end.group, end.bd):
            for row in self.children["fvSubnet", parent]:
                prefix = net(row.get("ip"))
                if prefix and prefix.prefixlen and contains(prefix, address):
                    controls = set(row.get("ctrl", "").split(","))
                    gateway = controls <= {"nd", "querier", "unspecified"}
                    networks[prefix] = networks.get(prefix, True) and gateway
        prefix, gateway = _one(list(networks.items()), f"connected subnet for {show(address)}")
        return prefix, gateway and self.rows["fvBD"][end.bd].get("unicastRoute") == "yes"

    def _subnet_vrf(self, row: dict) -> str:
        parent = row["parent"]
        if parent in self.rows["fvAEPg"]:
            parent = self._related(parent, "fvRsBd", "fvBD")["dn"]
        self._object("fvBD", parent)
        return self._related(parent, "fvRsCtx", "fvCtx")["dn"]

    def _exit(self, address: Network, source: End) -> End:
        self._require("fvSubnet", "l3extOut", "l3extInstP", "l3extSubnet", "l3extRsEctx", "l3extLNodeP",
                      "l3extLIfP", "l3extRsNodeL3OutAtt", "l3extRsPathL3OutAtt")
        for row in self.rows["fvSubnet"].values():
            subnet = net(row.get("ip"))
            if (not subnet or contains(subnet, address)) and self._subnet_vrf(row) == source.vrf:
                raise Undecided("A local subnet cannot be ruled out and no unique endpoint was learned.")
        matches = []
        for row in self.rows["l3extSubnet"].values():
            prefix = net(row.get("ip"))
            if prefix is None:
                raise Undecided("An external policy prefix is unreadable.")
            if not contains(prefix, address):
                continue
            if not row.get("scope"):
                raise Undecided("An external prefix has no policy scope.")
            if "import-security" not in row["scope"].split(","):
                continue
            group = self._object("l3extInstP", row["parent"])
            out = self._object("l3extOut", group["parent"])["dn"]
            if self._related(out, "l3extRsEctx", "fvCtx")["dn"] == source.vrf:
                matches.append((prefix.prefixlen, group["dn"], out))
        longest = max((length for length, _, _ in matches), default=-1)
        _, group_dn, out = _one([m for m in matches if m[0] == longest], "matching external group in this VRF")
        paths = [r for r in self.rows["l3extRsPathL3OutAtt"].values() if r["out"] == out]
        path = _one(paths, "L3Out attachment")
        leaf, edge = self._attachment(out, path.get("target", ""))
        profile = self._object("l3extLIfP", path["parent"])["parent"]
        router = _one(self.children["l3extRsNodeL3OutAtt", profile], "border leaf")
        if router.get("target") != leaf:
            raise Undecided("The L3Out node and path do not confirm the same border leaf.")
        return End(group_dn, "", source.vrf, leaf, edge, out)

    def _unlabelled(self, row: dict, *criteria: str) -> None:
        # Group, relationship and subject labels are independent constraints.
        # Do not infer a match from a shared contract or filter name.
        if any(row.get(key) != "AtleastOne" for key in criteria) or any(
            self.children.get((name, row["dn"])) for name in _LABELS
        ):
            raise Undecided(f"Label matching on {row['dn']} is not confirmed.")

    def _policy(self, left: End, right: End, flow: Flow) -> tuple[str, str]:
        self._require("fvRsProv", "fvRsCons", "vzBrCP", "vzSubj", "vzRsSubjFiltAtt", "vzFilter", "vzEntry",
                      "vzRsFiltAtt", "vzRsSubjGraphAtt", "fvRsConsIf", "fvRsSecInherited", "fvRsProtBy",
                      "vzRsAnyToProv", "vzRsAnyToCons", *_LABELS)
        if left.vrf != right.vrf or self.rows["fvCtx"][left.vrf].get("pcEnfPref") != "enforced":
            raise Undecided("A single enforced VRF is not confirmed.")
        if left.group == right.group:
            raise Undecided("Intra-group isolation is not evaluated.")
        for name in ("vzRsAnyToProv", "vzRsAnyToCons"):
            if any(dn.startswith(left.vrf + "/") for dn in self.rows[name]):
                raise Undecided("The VRF has additional policy for all endpoint groups.")
        roles = {}
        for end in (left, right):
            self._unlabelled(self.rows["l3extInstP" if end.out else "fvAEPg"][end.group], "matchT")
            if not end.out and self.rows["fvAEPg"][end.group].get("prefGrMemb") != "exclude":
                raise Undecided("Preferred group policy cannot be ruled out.")
            if any(self.children[name, end.group] for name in ("fvRsConsIf", "fvRsSecInherited", "fvRsProtBy")):
                raise Undecided("Imported, inherited or taboo policy is not evaluated.")
            for role in ("fvRsCons", "fvRsProv"):
                contracts = set()
                for relation in self.children[role, end.group]:
                    self._unlabelled(relation, *(("matchT",) if role == "fvRsProv" else ()))
                    contracts.add(self._target(relation, "vzBrCP")["dn"])
                roles[end.group, role] = contracts
        hits: dict[str, list[str]] = defaultdict(list)
        for consumer, provider in ((left.group, right.group), (right.group, left.group)):
            for dn in sorted(roles[consumer, "fvRsCons"] & roles[provider, "fvRsProv"]):
                contract = self.rows["vzBrCP"][dn]
                scope = contract.get("scope")
                if scope not in ("context", "global", "tenant", "application-profile") or (
                    scope == "tenant" and not all(g.startswith(contract["parent"] + "/") for g in (consumer, provider))
                ) or (scope == "application-profile" and consumer.rpartition("/")[0] != provider.rpartition("/")[0]):
                    raise Undecided("The contract scope is uncertain.")
                subjects = self.children["vzSubj", dn]
                if not subjects:
                    raise Undecided(f"No subject was read for {dn}.")
                for subject in subjects:
                    self._unlabelled(subject, "consMatchT", "provMatchT")
                    key = subject["dn"]
                    reverse = subject.get("revFltPorts")
                    relations = self.children["vzRsSubjFiltAtt", key]
                    if reverse not in ("yes", "no") or not relations or self.children["vzRsSubjGraphAtt", key] or any(
                        path.startswith(key + "/") for path in self.rows["vzRsFiltAtt"]
                    ):
                        raise Undecided(f"Missing or unsupported directional or service policy on {key}.")
                    for relation in relations:
                        filt = self._target(relation, "vzFilter")
                        entries = self.children["vzEntry", filt["dn"]]
                        action = relation.get("action")
                        if not entries or action not in ("permit", "deny"):
                            raise Undecided(f"Unknown action or missing terms for {filt['dn']}.")
                        for entry in entries:
                            if _matches(entry, flow, consumer == right.group and reverse == "yes"):
                                hits[action].append(f"{key}, {entry['dn']} ({consumer} consumes, {provider} provides)")
        if len(hits) > 1:
            raise Undecided("Conflicting permit and deny terms match this traffic.")
        if not hits:
            return BLOCKED, "No contract term permits this traffic between the groups in the enforced VRF."
        action, names = next(iter(hits.items()))
        return (OK if action == "permit" else BLOCKED), f"{action.capitalize()}: {', '.join(names)}."

    def walk(self, tracer: Tracer, at: _Arrival, walk: _Walk, org: int, group: str) -> None:
        """Use the graph's actual edge IDs, including after inventory collapse or export."""
        flow = walk.flow
        current = tracer._new_hop(at.node, at.edge, at.label)
        walk.hops.append(current)

        def cross(edge_id: str, target: str) -> None:
            nonlocal current
            gid = tracer.graph_of.get((org, target))
            pair = frozenset((current["node"], gid))
            edge = _one([e for e in tracer.between.get(pair, []) if e["id"] == f"meraki:{org}:{edge_id}"],
                        "matching map link")
            if edge.get("status") != "reachable" or self.edges[edge_id].get("status") != "reachable":
                raise Undecided("The attachment or fabric link is not confirmed up.")
            if self.nodes[target].get("role") in ("leaf", "spine") and self.nodes[target].get("status") != "online":
                raise Undecided(f"The state of {target} is not confirmed up.")
            forward = edge["from"] == current["node"]
            current["out"] = edge["source_interface" if forward else "target_interface"]
            current = tracer._new_hop(gid, edge["id"], edge["target_interface" if forward else "source_interface"])
            walk.hops.append(current)
            current["items"].append(item(LINK, OK, "Cisco ACI", f"Via {target}."))

        stage = ROUTE
        try:
            if not at.first or flow.dst_unknown or any(n.prefixlen != n.max_prefixlen for n in (flow.src, flow.dst)):
                raise Undecided("The fabric requires two individual addresses and a learned source.")
            left = self._endpoint(flow.src, group)
            current["items"].append(item(ROUTE, OK, "Learned endpoint", f"{show(flow.src)} in {group}, {left.vrf}."))
            cross(left.edge, left.leaf)
            local, gateway = self._local(left, flow.src)
            if show(flow.dst) in self.clients:
                dest = next((dn for ref, dn, _ in tracer.refs_of.get(walk.dest, []) if ref == org), "")
                right = self._endpoint(flow.dst, dest)
                if left.vrf != right.vrf:
                    raise Undecided("Routing between different VRFs is not confirmed.")
                remote, remote_gateway = self._local(right, flow.dst)
                if left.bd != right.bd or local != remote:
                    if local.overlaps(remote) or not gateway or not remote_gateway:
                        raise Undecided("A gateway between the connected subnets is not confirmed.")
                    current["items"].append(item(ROUTE, OK, "Bridge domains", f"{local} → {remote} in {left.vrf}."))
            else:
                if not gateway:
                    raise Undecided("The source subnet has no confirmed gateway to an external connection.")
                right = self._exit(flow.dst, left)
            stage = POLICY
            status, text = self._policy(left, right, flow)
            current["items"].append(item(POLICY, status, "ACI contracts", f"{group} → {right.group}. {text}"))
            if status != OK:
                return
            stage = LINK
            if left.leaf != right.leaf:
                self._require("fabricLink")
                ways: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
                for edge in self.edges.values():
                    if edge["kind"] == "fabric" and edge.get("status") == "reachable":
                        for a, b in ((edge["a"], edge["b"]), (edge["b"], edge["a"])):
                            if self.nodes[b].get("role") == "spine":
                                ways[b][a].append(edge["id"])
                spine = _one([s for s, ends in ways.items() if left.leaf in ends and right.leaf in ends], "spine path")
                cross(_one(ways[spine][left.leaf], "ingress fabric link"), spine)
                cross(_one(ways[spine][right.leaf], "egress fabric link"), right.leaf)
            cross(right.edge, right.out or right.group)
            stage = ROUTE
            if right.out:
                if walk.dest is not None and current["node"] != walk.dest:
                    raise Undecided(f"No confirmed handoff from this L3Out to {tracer.label(walk.dest)} or return path.")
                raise Undecided(f"{right.group} selects this L3Out by policy. Installed routes and return path are unknown.")
            current["items"].append(item(ROUTE, OK, "Learned endpoint", f"{show(flow.dst)} in {right.group}."))
            walk.delivered = True
        except Undecided as exc:
            current["items"].append(item(stage, UNKNOWN, "Cisco ACI", str(exc)))
