"""F5 BIG-IP on the topology map and in Path Mode.

The map: the networks of the device that answered, its link to the route
gateway and to its failover peer. Path trace: a flow to a virtual server is
translated to a pool member that is up, with the source translation the
virtual server applies, and the replies are translated back; a flow nothing
listens for, or whose pool has no member left, is blocked; what was not
read, or what an iRule decides, leaves it undecided. The HTML export's own
tracer gives the same answers. Invented data (``bigip.sample``).
"""

from __future__ import annotations

import copy
import json

from netcontrol.integrations.availability import extract_entity_states
from netcontrol.integrations.bigip import sample
from netcontrol.integrations.bigip.collector import NETWORK_READS, collect_bigip, collect_network
from netcontrol.integrations.bigip.forwarding import (
    NOT_READ,
    ROUTES_NOT_READ,
    RULE_SET,
    forwarding_block,
)
from netcontrol.integrations.bigip.normalize import build_snapshot
from netcontrol.integrations.meraki.forwarding import ANY
from netcontrol.integrations.meraki.normalize import InventoryIndex
from netcontrol.integrations.meraki.subnets import subnet_index
from netcontrol.integrations.meraki.unified import graph_to_snapshot, merge_meraki_into_graph
from netcontrol.integrations.pathtrace import offline
from netcontrol.integrations.pathtrace.engine import STATEFUL_REPLY, Tracer
from netcontrol.integrations.pathtrace.inventory import forwarding_for_host, subnets_for_host

from test_bigip_collection import _client, _FakeBigIp
from test_path_trace import _labels

ORG = 9
ROUTER = 31
DEVICE = "d:invented-chassis-a"
PEER = "d:invented-chassis-b"
BIGIP = f"meraki:{ORG}:{DEVICE}"
BIGIP_LABEL = "bigip-a.example.com"
CLIENT = "10.1.10.5"
VIP_WWW = "203.0.113.10"
VIP_SHOP = "203.0.113.20"
VIP_API = "203.0.113.21"
VIP_PARKED = "203.0.113.30"

# The router the BIG-IP's default route points at, with the client network.
_ROUTER_CONFIG = f"""\
hostname lab-rtr
!
interface GigabitEthernet0/0
 ip address {sample.GATEWAY} 255.255.255.0
!
interface GigabitEthernet0/1
 description Clients
 ip address 10.1.10.1 255.255.255.0
!
ip route 198.51.100.0 255.255.255.0 {sample.SELF_EXTERNAL}
!
end
"""
_ROUTER_HOST = {"id": ROUTER, "hostname": "lab-rtr", "ip_address": sample.GATEWAY, "device_type": "cisco_ios"}
_ROUTER_NODE = {"id": ROUTER, "label": "lab-rtr", "ip": sample.GATEWAY, "in_inventory": True, "device_type": "cisco_ios"}


def _raw() -> dict:
    raw = sample.build_sample_raw()
    raw["name"] = "Lab BIG-IP"
    return raw


def _snapshot(raw: dict | None = None) -> dict:
    return build_snapshot(raw or _raw(), InventoryIndex([_ROUTER_HOST]))


def _sources(raw: dict | None = None) -> dict:
    """What a trace reads: the map with the BIG-IP pair and the router, the
    snapshot, the router's block and every subnet."""
    snapshot = _snapshot(raw)
    router = forwarding_for_host(_ROUTER_HOST, [], None, [], config_backup={"config_text": _ROUTER_CONFIG})
    nodes: dict = {ROUTER: dict(_ROUTER_NODE)}
    edges: list = []
    merge_meraki_into_graph(
        nodes,
        edges,
        [(ORG, snapshot)],
        host_node=lambda host_id: nodes.get(host_id),
        resolve_external=lambda _name, _ip: None,
    )
    subnets = [{"org_ref": ORG, "provider": "bigip", **row} for row in subnet_index(snapshot)]
    subnets += subnets_for_host(_ROUTER_NODE, router)
    return {
        "graph": {"nodes": list(nodes.values()), "edges": edges},
        "snapshots": {ORG: snapshot},
        "hosts": {ROUTER: router},
        "subnets": subnets,
    }


def _tracer(raw: dict | None = None) -> Tracer:
    found = _sources(raw)
    return Tracer(found["graph"], found["snapshots"], {}, found["hosts"], found["subnets"])


def _to(tracer: Tracer, address: str, port: int, source: str = CLIENT) -> dict:
    return tracer.trace(source, address, destination_node=BIGIP, protocol="tcp", port=port)


def _hop(direction: dict) -> dict:
    return next(h for h in direction["hops"] if h["label"] == BIGIP_LABEL)


def _decided(result: dict) -> dict:
    return next(i for i in _hop(result["request"])["items"] if i["where"] == RULE_SET)


def _virtual(raw: dict, path: str) -> dict:
    return next(v for v in raw["virtual_servers"] if v["fullPath"] == path)


# ── The network reads ────────────────────────────────────────────────────────


async def test_the_network_reads_keep_their_allow_lists_and_fail_alone():
    fake = _FakeBigIp()
    client = _client(fake)
    try:
        raw = await collect_bigip(client)
        network = await collect_network(client)
    finally:
        await client.close()
    assert raw["complete"] is True and raw["errors"] == []
    assert [read.paths[0] for read in NETWORK_READS] == [
        sample.SELF_IP_PATH,
        sample.ROUTE_PATH,
        sample.SNAT_POOL_PATH,
    ]
    assert all(network["parts"][read.key]["complete"] for read in NETWORK_READS)
    assert {row["address"]: row["vlan"] for row in network["self_ips"]} == {
        f"{sample.SELF_EXTERNAL}/24": sample.VLAN_EXTERNAL,
        f"{sample.SELF_INTERNAL}/24": sample.VLAN_INTERNAL,
        f"{sample.FLOATING_INTERNAL}/24": sample.VLAN_INTERNAL,
    }
    assert [(row["network"], row["gw"]) for row in network["routes"]] == [("default", sample.GATEWAY)]
    assert network["snat_pools"] == [
        {
            "name": "snat_shop",
            "partition": "Shop",
            "fullPath": sample.SNAT_POOL,
            "members": [f"/Common/{sample.SNAT_POOL_ADDRESS}"],
        }
    ]
    # Only reads: nothing but GET after the sign-in.
    assert set(fake.paths("GET")) >= {sample.SELF_IP_PATH, sample.ROUTE_PATH, sample.SNAT_POOL_PATH}
    assert len(fake.paths("POST")) == 1 and not [p for p in fake.paths("GET") if not p.startswith("/mgmt/tm/")]

    # A call the device does not have fails its own read; the others are kept.
    fake = _FakeBigIp()
    fake.missing.add(sample.ROUTE_PATH)
    client = _client(fake)
    try:
        await client.sign_in()
        network = await collect_network(client)
    finally:
        await client.close()
    assert network["routes"] is None and network["parts"]["routes"]["reason"] == "not_found"
    assert len(network["self_ips"]) == 3 and len(network["snat_pools"]) == 1


# ── The map ──────────────────────────────────────────────────────────────────


def test_the_snapshot_links_the_device_to_its_gateway_and_its_peer_and_lists_its_networks():
    snapshot = _snapshot()
    assert [(e["a"], e["b"], e["kind"], e["a_port"], e["status"]) for e in snapshot["edges"]] == [
        (DEVICE, PEER, "stack", "", ""),
        (DEVICE, f"gw:{sample.GATEWAY}", "lan", sample.VLAN_EXTERNAL, ""),
    ]
    by_id = {node["id"]: node for node in snapshot["nodes"]}
    gateway = by_id[f"gw:{sample.GATEWAY}"]
    assert (gateway["kind"], gateway["ip"], gateway["label"]) == ("external", sample.GATEWAY, "lab-rtr")
    assert gateway["inventory"]["host_id"] == ROUTER
    # The gateway is no device of the source, and nothing is tracked for a link without a state.
    assert snapshot["summary"]["devices"] == 2 and snapshot["sites"][0]["device_count"] == 2
    assert snapshot["collection"]["errors"] == []
    # What is tracked is what a pass without the network reads gives.
    bare = _raw()
    del bare["network"]
    tracked = {(e.entity_type, e.entity_id, e.state) for e in extract_entity_states("bigip", ORG, snapshot)}
    assert tracked == {(e.entity_type, e.entity_id, e.state) for e in extract_entity_states("bigip", ORG, build_snapshot(bare))}

    sections = {s["title"]: s for s in by_id[DEVICE]["sections"]}
    assert sections["Connected subnets"]["rows"] == [
        ["203.0.113.0/24", sample.VLAN_EXTERNAL, sample.SELF_EXTERNAL, "No"],
        ["198.51.100.0/24", sample.VLAN_INTERNAL, sample.SELF_INTERNAL, "No"],
        ["198.51.100.0/24", sample.VLAN_INTERNAL, sample.FLOATING_INTERNAL, "Yes"],
    ]
    assert sections["Static routes"]["rows"] == [
        ["/Common/default_gateway", "0.0.0.0/0", sample.GATEWAY, "", "Yes"]
    ]
    assert {(row["cidr"], row["node_id"], row["kind"]) for row in subnet_index(snapshot)} == {
        ("203.0.113.0/24", DEVICE, "connected"),
        ("198.51.100.0/24", DEVICE, "connected"),
    }
    # The standby peer carries no traffic: no forwarding data of its own.
    assert "forwarding" in by_id[DEVICE] and "forwarding" not in by_id[PEER]


def test_the_map_joins_the_device_the_router_and_the_peer():
    graph = _sources()["graph"]
    by_id = {node["id"]: node for node in graph["nodes"]}
    # The gateway is the inventory router, not a node of its own.
    assert set(by_id) == {ROUTER, BIGIP, f"meraki:{ORG}:{PEER}"}
    links = {(e["from"], e["to"]): e for e in graph["edges"]}
    uplink = links[(BIGIP, ROUTER)]
    assert uplink["protocol"] == "lldp" and uplink["source_interface"] == sample.VLAN_EXTERNAL
    assert links[(BIGIP, f"meraki:{ORG}:{PEER}")]["protocol"] == "stack"


def test_a_standby_or_unread_device_gets_no_forwarding_data():
    raw = _raw()
    for device in raw["devices"]:
        device["failoverState"] = "standby" if device["selfDevice"] == "true" else "active"
    standby = build_snapshot(raw)
    assert standby["edges"] == [] and not any("forwarding" in node for node in standby["nodes"])
    assert subnet_index(standby) == []

    # The network was not read (an older pass): the device is on the map without networks.
    raw = _raw()
    del raw["network"]
    unread = build_snapshot(raw)
    assert not any("forwarding" in node for node in unread["nodes"])
    assert [e["kind"] for e in unread["edges"]] == ["stack"]

    # A refused read is a warning of the collection, and a route table that
    # was not read is said in the block.
    raw = _raw()
    raw["network"]["routes"] = None
    raw["network"]["parts"] = {"routes": {"complete": False, "reason": "forbidden", "error": "refused"}}
    partial = build_snapshot(raw)
    assert [w["path"] for w in partial["collection"]["errors"]] == ["routes"]
    block = next(n for n in partial["nodes"] if n["id"] == DEVICE)["forwarding"]
    assert ROUTES_NOT_READ in block["not_collected"]
    assert [r["kind"] for r in block["routes"]] == ["connected", "connected"]


# ── The forwarding block ─────────────────────────────────────────────────────


def test_the_block_writes_each_virtual_server_as_a_translation_and_a_rule():
    block = forwarding_block(_raw(), DEVICE)
    assert block is not None
    assert [(i["name"], i["ip"], i["cidr"], i["zone"], i.get("of", "")) for i in block["interfaces"]] == [
        (sample.VLAN_EXTERNAL, sample.SELF_EXTERNAL, "203.0.113.0/24", sample.VLAN_EXTERNAL, ""),
        (sample.VLAN_INTERNAL, sample.SELF_INTERNAL, "198.51.100.0/24", sample.VLAN_INTERNAL, ""),
        ("/Common/float_internal", sample.FLOATING_INTERNAL, "198.51.100.0/24", sample.VLAN_INTERNAL, sample.VLAN_INTERNAL),
    ]
    assert [(r["prefix"], r["kind"], r["next_hop"], r["interface"]) for r in block["routes"]] == [
        ("203.0.113.0/24", "connected", "", sample.VLAN_EXTERNAL),
        ("198.51.100.0/24", "connected", "", sample.VLAN_INTERNAL),
        ("0.0.0.0/0", "default", sample.GATEWAY, sample.VLAN_EXTERNAL),
    ]
    assert block["not_collected"] == [NOT_READ]
    assert block["virtual_addresses"] == [f"{VIP_WWW}/32", f"{VIP_SHOP}/32", f"{VIP_API}/32", f"{VIP_PARKED}/32"]

    translations = {n["name"]: n for n in block["nat"] if n["kind"] == "virtual_server"}
    # Only a virtual server with a member that is up translates.
    assert set(translations) == {sample.VS_WWW_HTTPS, sample.VS_SHOP}
    www = translations[sample.VS_WWW_HTTPS]
    assert (www["original_dst"], www["original_port"], www["translated_dst"], www["translated_port"]) == (
        [f"{VIP_WWW}/32"],
        "443",
        ["198.51.100.11/32"],
        "80",
    )
    assert www["protocol"] == "tcp" and www["original_src"] == [ANY]
    # Of the shop's members one is down and one disabled: the one left takes it.
    assert translations[sample.VS_SHOP]["translated_dst"] == ["198.51.100.21/32"]
    # Automap hides the client behind the floating self address of the members' VLAN.
    automap = {n["name"]: n for n in block["nat"] if n["kind"] == "snat_automap"}
    assert set(automap) == {sample.VS_WWW_HTTPS, sample.VS_SHOP}
    assert automap[sample.VS_WWW_HTTPS]["translated_src"] == [f"{sample.FLOATING_INTERNAL}/32"]
    assert automap[sample.VS_WWW_HTTPS]["original_dst"] == ["198.51.100.11/32"]

    [rules] = block["policies"]
    assert (rules["name"], rules["applies"], rules["default"], rules["stateful"]) == (RULE_SET, "traffic", "deny", True)
    by_name = {r["name"]: r for r in rules["rules"]}
    allowed = by_name[f"Virtual server {sample.VS_WWW_HTTPS}"]
    assert (allowed["action"], allowed["dst"], allowed["dst_ports"]) == ("allow", ["198.51.100.11/32"], "80")
    assert allowed["translated_by"] == sample.VS_WWW_HTTPS and not allowed["unresolved"]
    down = by_name[f"Virtual server {sample.VS_API}"]
    assert (down["action"], down["dst"], down["comment"]) == ("deny", [f"{VIP_API}/32"], "No member of pool /Shop/api is up.")
    parked = by_name[f"Virtual server {sample.VS_PARKED}"]
    assert (parked["action"], parked["comment"]) == ("deny", "The virtual server is disabled.")
    redirect = by_name[f"Virtual server {sample.VS_WWW_HTTP}"]
    assert redirect["opaque"] is True and redirect["unresolved"] == ["iRule /Common/redirect_to_https"]
    own = by_name["Self addresses"]
    assert own["opaque"] is True and f"{sample.SELF_EXTERNAL}/32" in own["dst"]


def test_the_most_specific_listener_comes_first_and_a_refusing_one_keeps_its_address():
    raw = _raw()
    wide = copy.deepcopy(_virtual(raw, sample.VS_WWW_HTTPS))
    wide.update(fullPath="/Common/vs_any", name="vs_any", destination="/Common/203.0.113.0:0", mask="255.255.255.0")
    raw["virtual_servers"].insert(0, wide)
    block = forwarding_block(raw, DEVICE)
    assert block is not None
    order = [n["name"] for n in block["nat"] if n["kind"] == "virtual_server"]
    # The network listener is last; the disabled and the memberless host
    # listeners stand before it so that it does not take their traffic.
    assert order[-1] == "/Common/vs_any" and set(order[:-1]) == {
        sample.VS_WWW_HTTPS,
        sample.VS_WWW_HTTP,
        sample.VS_SHOP,
        sample.VS_API,
        sample.VS_PARKED,
    }
    kept = next(n for n in block["nat"] if n["name"] == sample.VS_PARKED)
    assert kept["translated_dst"] == kept["original_dst"] == [f"{VIP_PARKED}/32"]
    assert [r["name"] for r in block["policies"][0]["rules"]][-2:] == ["Virtual server /Common/vs_any", "Self addresses"]


def test_vlans_source_translation_and_route_domains():
    raw = _raw()
    shop = _virtual(raw, sample.VS_SHOP)
    shop.update(vlansEnabled=True, vlans=[sample.VLAN_EXTERNAL], source="10.1.0.0/16")
    shop.pop("vlansDisabled", None)
    shop["sourceAddressTranslation"] = {"type": "snat", "pool": sample.SNAT_POOL}
    www = _virtual(raw, sample.VS_WWW_HTTPS)
    www["sourceAddressTranslation"] = {"type": "snat", "pool": "/Common/unread"}
    parked = _virtual(raw, sample.VS_PARKED)
    parked["destination"] = "/Common/203.0.113.30%2:443"
    block = forwarding_block(raw, DEVICE)
    assert block is not None
    translation = next(n for n in block["nat"] if n["name"] == sample.VS_SHOP and n["kind"] == "virtual_server")
    assert translation["src_interface"] == sample.VLAN_EXTERNAL and translation["original_src"] == ["10.1.0.0/16"]
    pool = next(n for n in block["nat"] if n["kind"] == "snat_pool")
    assert (pool["name"], pool["translated_src"]) == (sample.VS_SHOP, [f"{sample.SNAT_POOL_ADDRESS}/32"])
    rules = {r["name"]: r for r in block["policies"][0]["rules"]}
    # A SNAT pool that was not read: where the replies go is not known.
    unread = rules[f"Virtual server {sample.VS_WWW_HTTPS}"]
    assert unread["opaque"] is True and unread["unresolved"] == ["SNAT pool /Common/unread (not read)"]
    assert not [n for n in block["nat"] if n["name"] == sample.VS_WWW_HTTPS and n["kind"] != "virtual_server"]
    # A disabled virtual server refuses whatever else is not known about it.
    assert rules[f"Virtual server {sample.VS_PARKED}"]["action"] == "deny"


# ── Traces ───────────────────────────────────────────────────────────────────


def test_an_allowed_flow_goes_through_the_virtual_server_to_a_member_and_back():
    tracer = _tracer()
    result = _to(tracer, VIP_WWW, 443)
    assert result["verdict"] == "allowed", result["summary"]
    assert _labels(result["request"]) == ["lab-rtr", BIGIP_LABEL]
    router = result["request"]["hops"][0]
    assert any(BIGIP_LABEL in i["text"] and "answers for 203.0.113.10" in i["text"] for i in router["items"])
    hop = _hop(result["request"])
    assert hop["in"] == sample.VLAN_EXTERNAL and hop["out"] == sample.VLAN_INTERNAL
    translations = [i for i in hop["items"] if i["stage"] == "nat"]
    assert [(i["where"], i["text"]) for i in translations] == [
        (f"Virtual server {sample.VS_WWW_HTTPS}", "Destination 203.0.113.10 becomes 198.51.100.11, port 80."),
        (f"SNAT automap {sample.VS_WWW_HTTPS}", f"Source {CLIENT} becomes {sample.FLOATING_INTERNAL}."),
    ]
    decided = _decided(result)
    assert decided["status"] == "ok" and sample.VS_WWW_HTTPS in decided["text"]
    assert "Pool /Common/web, member 198.51.100.11:80" in decided["text"]

    # The replies: both translations are undone, and the rule set keeps state.
    assert _labels(result["reply"]) == [BIGIP_LABEL, "lab-rtr"]
    back = _hop(result["reply"])["items"]
    undone = [i["text"] for i in back if i["stage"] == "nat"]
    assert len(undone) == 2 and all("translated back" in text for text in undone)
    assert any(CLIENT in text for text in undone) and any(VIP_WWW in text for text in undone)
    assert any(i["where"] == RULE_SET and i["text"] == STATEFUL_REPLY for i in back)

    # The shop: the member that is down and the one a person disabled are passed over.
    shop = _to(tracer, VIP_SHOP, 443)
    assert shop["verdict"] == "allowed", shop["summary"]
    first = next(i for i in _hop(shop["request"])["items"] if i["stage"] == "nat")
    assert first["text"] == "Destination 203.0.113.20 becomes 198.51.100.21, port 8080."


def test_a_blocked_flow_names_what_refuses_it():
    tracer = _tracer()
    # Every member of the pool is down.
    down = _to(tracer, VIP_API, 443)
    assert down["verdict"] == "blocked", down["summary"]
    decided = _decided(down)
    assert decided["status"] == "blocked" and "No member of pool /Shop/api is up." in decided["text"]
    assert not [i for i in _hop(down["request"])["items"] if i["stage"] == "nat"]

    # A disabled virtual server.
    parked = _to(tracer, VIP_PARKED, 443)
    assert parked["verdict"] == "blocked" and "The virtual server is disabled." in _decided(parked)["text"]

    # A port no virtual server listens on: the BIG-IP drops it.
    ssh = _to(tracer, VIP_WWW, 22)
    assert ssh["verdict"] == "blocked"
    assert _decided(ssh)["text"] == "No rule matches: the default action denies it."

    # Straight to a pool member: no virtual server translated it, so its rule does not let it in.
    direct = tracer.trace(CLIENT, "198.51.100.11", protocol="tcp", port=80)
    assert _labels(direct["request"]) == ["lab-rtr", BIGIP_LABEL]
    assert direct["verdict"] == "blocked", direct["summary"]
    assert _decided(direct)["text"] == "No rule matches: the default action denies it."

    # A source the virtual server does not listen for.
    raw = _raw()
    _virtual(raw, sample.VS_WWW_HTTPS)["source"] = "192.0.2.0/24"
    limited = _to(_tracer(raw), VIP_WWW, 443)
    assert limited["verdict"] == "blocked"
    assert not [i for i in _hop(limited["request"])["items"] if i["stage"] == "nat"]


def test_what_is_not_known_leaves_the_flow_undecided():
    # An iRule decides what the virtual server does.
    redirect = _to(_tracer(), VIP_WWW, 80)
    assert redirect["verdict"] == "unknown", redirect["summary"]
    decided = _decided(redirect)
    assert decided["status"] == "unknown" and "iRule /Common/redirect_to_https" in decided["text"]

    # The state of the pool members was not read: a member is followed, and nothing is promised.
    raw = _raw()
    raw["pool_status"] = None
    unread = _to(_tracer(raw), VIP_WWW, 443)
    assert unread["verdict"] == "unknown", unread["summary"]
    decided = _decided(unread)
    assert decided["status"] == "unknown"
    assert "the state of the members of pool /Common/web (not known)" in decided["text"]

    # The pools were not read at all.
    raw = _raw()
    raw["pools"] = None
    assert "pool /Common/web (not read)" in _decided(_to(_tracer(raw), VIP_WWW, 443))["text"]

    # The virtual servers were not read: what the device listens for is not known.
    raw = _raw()
    raw["virtual_servers"] = None
    nothing = _to(_tracer(raw), VIP_WWW, 443)
    assert nothing["verdict"] == "unknown", nothing["summary"]
    assert _labels(nothing["request"]) == ["lab-rtr", BIGIP_LABEL]
    missing = _decided(nothing)
    assert missing["status"] == "unknown" and "not collected" in missing["text"]

    # A self address the flow is routed to: its port lockdown is not read.
    own = _to(_tracer(), sample.SELF_INTERNAL, 443)
    assert own["verdict"] == "unknown" and "port lockdown" in _decided(own)["text"]

    # The routes were not read: a member that is not on a connected network has no known way.
    raw = _raw()
    raw["network"]["routes"] = None
    for member in raw["pools"][0]["members"]:
        member["address"] = member["address"].replace("198.51.100.", "10.99.0.")
    far = _to(_tracer(raw), VIP_WWW, 443)
    assert far["verdict"] == "unknown", far["summary"]
    assert any(i["stage"] == "route" and i["status"] == "unknown" for i in _hop(far["request"])["items"])


# ── The HTML export ──────────────────────────────────────────────────────────

_EXPORT_CASES = (
    (CLIENT, VIP_WWW, 443, "allowed"),
    (CLIENT, VIP_API, 443, "blocked"),
    (CLIENT, VIP_WWW, 80, "unknown"),
    (CLIENT, VIP_WWW, 22, "blocked"),
)


def test_the_html_export_carries_the_device_its_links_and_the_same_traces():
    found = _sources()
    server = Tracer(found["graph"], found["snapshots"], {}, found["hosts"], found["subnets"])
    exported = graph_to_snapshot(found["graph"], found["snapshots"], {})
    by_id = {str(node["id"]): node for node in exported["nodes"]}
    assert by_id[BIGIP]["label"] == BIGIP_LABEL and str(ROUTER) in by_id
    node_ids, edge_ids = offline.export_ids(exported)
    uplink = next(e for e in exported["edges"] if {str(e["a"]), str(e["b"])} == {BIGIP, str(ROUTER)})
    assert uplink["gid"] == f"meraki:{ORG}:e2" and edge_ids[uplink["gid"]] == uplink["id"]
    assert any({str(e["a"]), str(e["b"])} == {BIGIP, f"meraki:{ORG}:{PEER}"} for e in exported["edges"])

    text = offline.dumps(
        offline.inputs(found["graph"], found["snapshots"], {}, found["hosts"], found["subnets"], exported)
    )
    rebuilt = offline.build(json.loads(text))
    for source, destination, port, verdict in _EXPORT_CASES:
        asked = {"destination_node": BIGIP, "protocol": "tcp", "port": port}
        expected = offline.export_trace(server.trace(source, destination, **asked), node_ids, edge_ids)
        got = offline.trace(rebuilt, source, destination, node_ids=node_ids, edge_ids=edge_ids, **asked)
        assert got["verdict"] == verdict, (destination, port, got["summary"])
        assert json.loads(json.dumps(got)) == json.loads(json.dumps(expected)), (destination, port)
    # The path of the allowed flow is drawn over the exported link.
    allowed = offline.trace(
        rebuilt, CLIENT, VIP_WWW, destination_node=BIGIP, protocol="tcp", port=443, node_ids=node_ids, edge_ids=edge_ids
    )
    assert [h["node"] for h in allowed["request"]["hops"]] == [str(ROUTER), BIGIP]
    assert allowed["request"]["hops"][1]["edge"] == uplink["id"]
