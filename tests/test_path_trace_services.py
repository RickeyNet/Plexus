"""Managed cloud services as ends of a path trace
(``netcontrol.integrations.pathtrace.services`` and ``pathtrace.cloud``),
built from the bundled AWS, Azure and GCP samples: a private service
address places in its network and names the service and the listener or
rule that takes the flow, a collected DNS name stands for the service's
addresses, a public frontend is entered at the service, and an Azure
Firewall's public address meets its DNAT rules."""

from __future__ import annotations

import asyncio
import json

import pytest
from netcontrol import trace_compare
from netcontrol.integrations.aws import collect as aws_collect
from netcontrol.integrations.aws.normalize import build_snapshot as build_aws
from netcontrol.integrations.aws.reachability import Reachability as AwsReachability
from netcontrol.integrations.aws.sample import build_sample as aws_sample
from netcontrol.integrations.azure.normalize import build_snapshot as build_azure
from netcontrol.integrations.azure.reachability import Reachability as AzureReachability
from netcontrol.integrations.azure.sample import build_sample as azure_sample
from netcontrol.integrations.cato import sample as cato
from netcontrol.integrations.cato.normalize import build_snapshot as build_cato
from netcontrol.integrations.gcp.normalize import build_snapshot as build_gcp
from netcontrol.integrations.gcp.reachability import Reachability as GcpReachability
from netcontrol.integrations.gcp.sample import build_sample as gcp_sample
from netcontrol.integrations.meraki.forwarding import route
from netcontrol.integrations.meraki.subnets import subnet_index
from netcontrol.integrations.meraki.unified import merge_meraki_into_graph
from netcontrol.integrations.pathtrace import offline, services
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.integrations.pathtrace.model import net
from netcontrol.routes import meraki_topology
from netcontrol.routes.path_details import _cloud_holder_at

from test_path_trace import _edge, _mx, _node, _snapshot, _vmx_map

ACCOUNT = {"id": 1, "name": "Prod", "last_sync_at": "2026-10-01T12:00:00+00:00", "last_sync_status": "success"}
_CLOUDS = {
    "aws": (-1, build_aws, aws_sample, AwsReachability),
    "azure": (-2, build_azure, azure_sample, AzureReachability),
    "gcp": (-3, build_gcp, gcp_sample, GcpReachability),
}


def _tracer(provider: str, rows: tuple[list[dict], list[dict]] | None = None) -> Tracer:
    org_ref, build, sample, engine = _CLOUDS[provider]
    resources, connections = rows or sample()
    snapshot = build([ACCOUNT], resources, connections)
    nodes: dict = {}
    edges: list = []
    merge_meraki_into_graph(
        nodes, edges, [(org_ref, snapshot)], host_node=lambda _h: None, resolve_external=lambda _n, _i: None
    )
    subnets = [{"org_ref": org_ref, "provider": provider, **row} for row in subnet_index(snapshot)]
    graph = {"nodes": list(nodes.values()), "edges": edges}
    return Tracer(graph, {org_ref: snapshot}, {org_ref: engine(resources, connections)}, {}, subnets)


def _items(direction: dict) -> list[tuple[str, str, str, str]]:
    return [(i["stage"], i["status"], i["where"], i["text"]) for h in direction["hops"] for i in h["items"]]


def _find(direction: dict, stage: str, where: str) -> tuple[str, str]:
    found = [(status, text) for s, status, w, text in _items(direction) if s == stage and w.startswith(where)]
    assert found, (stage, where, _items(direction))
    return found[0]


# ── The service record ──────────────────────────────────────────────────────


def test_listeners_rules_and_dns_names_are_read_from_the_record():
    resources, connections = azure_sample()
    index = services.index(AzureReachability(resources, connections))
    lb = index.at("sample:rg-prod:prod-vnet", "10.231.10.100")
    assert lb is not None and lb.label == "Internal load balancer lb-app"
    assert [(entry.protocol, entry.ports) for entry in lb.listeners] == [("tcp", "443"), ("tcp", "50000-50009")]
    gateway = index.frontends["203.0.113.75"]
    assert gateway.pairs == {"203.0.113.75": "10.230.4.10"}
    assert [(e.ports, e.scope) for e in gateway.listeners] == [("443", "public")]
    assert [s.name for s, _a in index.named("STSampleData.blob.example.com.")] == ["pe-sampledata-blob"]
    assert {f["name"] for f in index.firewalls} >= {"azfw-hub"}
    assert index.dnat["203.0.113.70"]["name"] == "azfw-hub"


def test_the_offline_export_carries_the_services_module():
    assert "netcontrol/integrations/pathtrace/services.py" in offline.MODULES


# ── Private addresses and DNS names ─────────────────────────────────────────


def test_an_aws_load_balancer_by_its_dns_name_checks_its_security_groups():
    name = "internal-core-api-0c0re0001.us-east-1.elb.amazonaws.com"
    result = _tracer("aws").trace("10.200.10.10", name, protocol="tcp", port=443)
    assert result["destination"]["address"] == "10.200.10.80"
    assert result["notes"][0].startswith(f"{name} is the DNS name of Application load balancer core-api")
    assert "also stands for 10.200.11.80" in result["notes"][0]
    assert result["verdict"] == "allowed"
    status, text = _find(result["request"], "security_group", "Security groups of Application load balancer core-api")
    assert status == "ok" and "core-app" in text
    status, text = _find(result["request"], "policy", "Application load balancer core-api")
    assert status == "info" and "Which ports it takes is not collected" in text


def test_an_azure_load_balancer_rule_decides_the_port():
    tracer = _tracer("azure")
    allowed = tracer.trace("10.231.10.21", "10.231.10.100", protocol="tcp", port=443)
    status, text = _find(allowed["request"], "policy", "Internal load balancer lb-app")
    assert status == "ok" and "load-balancing rule https: Tcp 443 -> 443 takes tcp/443" in text
    refused = tracer.trace("10.231.10.21", "10.231.10.100", protocol="tcp", port=8080)
    status, text = _find(refused["request"], "policy", "Internal load balancer lb-app")
    assert status == "blocked" and "No listener or rule takes tcp/8080" in text
    assert refused["verdict"] == "blocked"
    nat = tracer.trace("10.231.10.21", "10.231.10.100", protocol="tcp", port=50003)
    assert "inbound NAT rule ssh-app" in _find(nat["request"], "policy", "Internal load balancer lb-app")[1]


def test_a_private_endpoint_names_what_it_connects_to():
    result = _tracer("azure").trace("10.231.10.21", "stsampledata.blob.example.com", protocol="tcp", port=443)
    assert result["destination"]["address"] == "10.231.20.40"
    status, text = _find(result["request"], "policy", "Private endpoint pe-sampledata-blob")
    assert status == "info"
    assert "It connects to stsampledata (Microsoft.Storage/storageAccounts, blob)." in text


def test_a_gcp_internal_load_balancer_and_a_psc_endpoint():
    tracer = _tracer("gcp")
    result = tracer.trace("10.241.10.5", "db.ilb-db.il4.us-central1.lb.sample.internal", protocol="tcp", port=5432)
    assert result["destination"]["address"] == "10.241.20.100"
    status, text = _find(result["request"], "policy", "Internal passthrough Network Load Balancer ilb-db")
    assert status == "ok" and "forwarding rule TCP 5432 takes tcp/5432" in text
    psc = tracer.trace("10.240.1.10", "10.240.1.50", protocol="tcp", port=5432)
    assert "It connects to sample:us-central1:sa-db." in _find(psc["request"], "policy", "Private Service Connect")[1]


def _service_rows(**meta) -> tuple[list[dict], list[dict]]:
    """``_twin_rows`` with the metadata of the service in VPC a changed."""
    resources, connections = _twin_rows()
    for row in resources:
        if row["resource_uid"] == "aws:rds_db_instance:a":
            row["metadata"] = {**row["metadata"], **meta}
    return resources, connections


def test_a_trace_of_any_traffic_offers_the_one_known_port_of_the_service():
    tracer = _tracer("aws")
    cluster = next(s for s in tracer.clouds[-1].services.services if s.resource_type == "redshift_cluster")
    for end in (cluster.private[0], next(iter(cluster.names))):
        assert tracer.trace("10.200.10.10", end)["destination"]["service_ports"] == ["tcp/5439"]
    # Traffic that was asked about is not asked about again.
    assert "service_ports" not in tracer.trace("10.200.10.10", end, protocol="tcp", port=443)["destination"]
    assert "service_ports" not in tracer.trace("10.200.10.10", end, protocol="icmp")["destination"]
    # The rest of the answer is the one of any traffic: nothing is narrowed.
    assert tracer.trace("10.200.10.10", end)["traffic"] == "any traffic"


def test_a_trace_offers_each_of_several_known_ports_once():
    tracer = _tracer("aws", _service_rows(listener_ports=[80, 443, 80]))
    for side, ports in (("a", ["tcp/80", "tcp/443"]), ("b", ["tcp/5432"])):
        # Both VPCs use the address: each answers with the ports of its own service.
        result = tracer.trace(_TWIN_CLIENT[side], _twin_name(side))
        assert result["destination"]["service_ports"] == ports


def test_a_trace_offers_no_port_it_does_not_know():
    tracer = _tracer("aws")
    balancer = "internal-core-api-0c0re0001.us-east-1.elb.amazonaws.com"  # its listeners are not collected
    for end in (balancer, "10.200.10.10", "10.200.10.0/24", _INTERNET):
        assert "service_ports" not in tracer.trace("10.200.11.10", end)["destination"], end
    twins = _tracer("aws", _twin_rows())
    asks_which = twins.trace(_INTERNET, _TWIN_ADDRESS)
    assert "several places" in asks_which["summary"] and "service_ports" not in asks_which["destination"]


def test_a_port_range_is_not_offered_and_a_frontend_offers_its_own_ports():
    tracer = _tracer("azure")
    assert tracer.trace("10.231.10.21", "10.231.10.100")["destination"]["service_ports"] == ["tcp/443"]
    assert tracer.trace(_INTERNET, "203.0.113.75")["destination"]["service_ports"] == ["tcp/443"]
    gateway = tracer.clouds[-2].services.frontends["203.0.113.75"]
    assert services.single_ports(gateway, public=True) == ["tcp/443"]
    assert services.single_ports(gateway) == []


def test_an_unknown_name_is_still_an_error():
    try:
        _tracer("aws").trace("10.200.10.10", "nothing.example.com")
    except ValueError as exc:
        assert "is not an IP address or network" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


# ── One private address in two networks ─────────────────────────────────────

_TWIN_ADDRESS = "10.99.1.10"
_TWIN_CLIENT = {"a": "10.99.2.5", "b": "10.99.3.5"}
_INTERNET = "198.51.100.7"


def _twin_name(side: str) -> str:
    return f"db-{side}.example.com"


def _twin_rows(shared_name: str = "", *, addressed: bool = True) -> tuple[list[dict], list[dict]]:
    """Two VPCs with the same range, each with a database at the same private
    address and a subnet of its own (``_TWIN_CLIENT``); ``shared_name`` is a
    DNS name both databases have too. Not ``addressed``: the collector
    reported no address for their names."""

    def row(uid: str, resource_type: str, name: str, cidr: str = "", **meta) -> dict:
        return {
            "resource_uid": f"aws:{uid}",
            "resource_type": resource_type,
            "name": name,
            "region": "us-east-1",
            "cidr": cidr,
            "status": "available",
            "metadata": meta,
        }

    resources = []
    for side in ("a", "b"):
        vpc = f"vpc-{side}"
        names = [_twin_name(side), shared_name] if shared_name else [_twin_name(side)]
        resources += [
            row(f"vpc:{vpc}", "vpc", f"twin-{side}", "10.99.0.0/16", cidr_blocks=["10.99.0.0/16"]),
            row(
                f"subnet:subnet-{side}",
                "subnet",
                f"data-{side}",
                "10.99.1.0/24",
                subnet_id=f"subnet-{side}",
                vpc_id=vpc,
            ),
            row(
                f"subnet:subnet-{side}-app",
                "subnet",
                f"app-{side}",
                f"{_TWIN_CLIENT[side].rsplit('.', 1)[0]}.0/24",
                subnet_id=f"subnet-{side}-app",
                vpc_id=vpc,
            ),
            row(
                f"rds_db_instance:{side}",
                "rds_db_instance",
                f"db-{side}",
                kind="RDS instance",
                vpc_id=vpc,
                subnet_ids=[f"subnet-{side}"],
                endpoints=[
                    {"dns_name": n, "port": 5432, "ip_addresses": [_TWIN_ADDRESS] if addressed else []} for n in names
                ],
            ),
        ]
    return resources, []


def _offline_tracer(rows: tuple[list[dict], list[dict]], tmp_path) -> tuple:
    """The offline tracer over the same map as ``_tracer``, and its session."""
    live = _tracer("aws", rows)
    snapshot = build_aws([ACCOUNT], *rows)
    clouds = {-1: {"provider": "aws", "resources": rows[0], "connections": rows[1]}}
    exported = {"nodes": [{"id": n} for n in live.nodes], "edges": []}
    path = tmp_path / "inputs.json"
    graph = {"nodes": list(live.nodes.values()), "edges": []}
    path.write_text(
        offline.dumps(offline.inputs(graph, {-1: snapshot}, clouds, {}, live.subnets, exported)), encoding="utf-8"
    )
    return offline.build(json.loads(path.read_text(encoding="utf-8"))), offline.open_session(str(path))


@pytest.mark.parametrize("mode", ["live", "offline", "session"])
def test_a_dns_name_keeps_its_vpc_when_another_uses_the_same_address(mode, tmp_path):
    rows = _twin_rows()
    live = _tracer("aws", rows)
    built, run = _offline_tracer(rows, tmp_path)

    def trace(source: str, destination: str) -> dict:
        asked = {"source": source, "destination": destination, "protocol": "tcp", "port": 5432}
        if mode == "session":
            return json.loads(run(json.dumps(asked)))
        return (live if mode == "live" else built).trace(**asked)

    def node(side: str):
        gid = live.graph_of[(-1, f"vpc:vpc-{side}")]
        return str(gid) if mode == "session" else gid

    for side, other in (("a", "b"), ("b", "a")):
        inbound = trace(_TWIN_CLIENT[side], _twin_name(side))
        outbound = trace(_twin_name(side), _TWIN_CLIENT[side])
        for end, result, start in (("destination", inbound, "app"), ("source", outbound, "data")):
            assert result[end]["address"] == _TWIN_ADDRESS
            assert result[end]["node"] == node(side), result["summary"]
            # The walk starts in this VPC's subnet and reads none of the other's.
            walked = str(result["request"]["hops"])
            assert f"{start}-{side}" in walked
            assert f"data-{other}" not in walked and f"app-{other}" not in walked
            visited = {hop["node"] for hop in result["request"]["hops"]}
            assert node(side) in visited and node(other) not in visited
    both = trace(_twin_name("a"), _twin_name("b"))
    assert (both["source"]["node"], both["destination"]["node"]) == (node("a"), node("b"))
    # The address itself still names no one network.
    assert "is in several places" in trace(_INTERNET, _TWIN_ADDRESS)["summary"]


def _one_host_rows() -> tuple[list[dict], list[dict]]:
    """The twin VPCs with the database of the first only: the second holds
    its address in a plain subnet."""
    resources, connections = _twin_rows()
    kept = [r for r in resources if r["resource_uid"] != "aws:rds_db_instance:b"]
    return [{**r, "account_id": ACCOUNT["id"]} for r in kept], connections


@pytest.mark.parametrize("mode", ["live", "offline"])
def test_a_collected_host_does_not_hide_another_vpc_with_its_address(mode, tmp_path):
    rows = _one_host_rows()
    live = _tracer("aws", rows)
    tracer = live if mode == "live" else _offline_tracer(rows, tmp_path)[0]
    a, b = (live.graph_of[(-1, f"vpc:vpc-{side}")] for side in ("a", "b"))
    assert sum(s["cidr"] == f"{_TWIN_ADDRESS}/32" for s in live.subnets) == 1
    for source, destination in ((_INTERNET, _TWIN_ADDRESS), (_TWIN_ADDRESS, _INTERNET)):
        result = tracer.trace(source, destination)
        assert result["summary"] == (
            f"{_TWIN_ADDRESS} is in several places (Prod / twin-a (us-east-1), Prod / twin-b (us-east-1)). "
            "Pick the subnet of the one you mean."
        )
        assert result["verdict"] == "unknown" and result["request"]["hops"] == []
    # The node the caller gives says which, the plain subnet's included.
    for node, side, other in ((a, "a", "b"), (b, "b", "a")):
        picked = tracer.trace(_TWIN_CLIENT[side], _TWIN_ADDRESS, destination_node=node)
        assert picked["destination"]["node"] == node and "several places" not in picked["summary"]
        walked = str(picked["request"]["hops"])
        assert f"app-{side}" in walked and f"app-{other}" not in walked


def test_two_vpcs_with_ranges_of_different_sizes_are_both_offered():
    resources, connections = _one_host_rows()
    for row in resources:
        if row["resource_uid"] == "aws:subnet:subnet-b":
            row["cidr"] = "10.99.0.0/23"
    tracer = _tracer("aws", (resources, connections))
    assert "is in several places" in tracer.trace(_INTERNET, "10.99.1.77")["summary"]
    # An address only one of them holds is still traced there.
    only = tracer.trace(_INTERNET, "10.99.0.5")
    assert only["destination"]["node"] == tracer.graph_of[(-1, "vpc:vpc-b")]


@pytest.mark.parametrize("kind", ["range", "vlan", "static"])
def test_a_cloud_host_beats_a_site_that_declares_its_range(kind):
    resources, connections = _one_host_rows()
    only_a = [r for r in resources if "-b" not in r["resource_uid"]]
    tracer = _tracer("aws", (only_a, connections))
    tracer.graph_of[(1, "site-gateway")] = site = "meraki:1:site-gateway"
    tracer.nodes[site] = {"id": site, "label": "Branch"}
    declared = {"org_ref": 1, "node_id": "site-gateway", "site_name": "Branch", "name": "Same range", "kind": kind}
    tracer.subnets.insert(0, {**declared, "cidr": "10.99.1.0/24"})
    vpc = tracer.graph_of[(-1, "vpc:vpc-a")]
    assert tracer.trace(_INTERNET, _TWIN_ADDRESS)["destination"]["node"] == vpc
    # A site's narrower range still beats a cloud subnet with no host on the address.
    tracer.subnets.insert(0, {**declared, "cidr": "10.99.1.64/26"})
    assert tracer.trace(_INTERNET, "10.99.1.77")["destination"]["node"] == site


@pytest.mark.parametrize("provider", list(_CLOUDS))
def test_the_subnet_index_names_the_account_of_a_cloud_network(provider):
    resources, connections = _CLOUDS[provider][2]()
    stored = [{**r, "account_id": ACCOUNT["id"]} for r in resources]
    rows = [row for row in _tracer(provider, (stored, connections)).subnets if row["kind"] in ("subnet", "host")]
    assert rows and {row["account"] for row in rows} == {"Prod"}


def test_a_dns_name_that_services_in_two_vpcs_share_asks_which():
    tracer = _tracer("aws", _twin_rows("db.example.com"))
    a, b = (tracer.graph_of[(-1, f"vpc:vpc-{side}")] for side in ("a", "b"))
    for source, destination in ((_INTERNET, "db.example.com"), ("db.example.com", _INTERNET)):
        result = tracer.trace(source, destination)
        assert "db.example.com is the DNS name of services in several networks" in result["summary"]
        assert "Which do you mean?" in result["summary"]
        assert tracer.label(a) in result["summary"] and tracer.label(b) in result["summary"]
        assert result["request"]["hops"] == []
    # The node the caller gives says which.
    for node in (a, b):
        picked = tracer.trace(_INTERNET, "db.example.com", destination_node=node)
        assert picked["destination"]["node"] == node and "several networks" not in picked["summary"]
        picked = tracer.trace("db.example.com", _INTERNET, source_node=node)
        assert picked["source"]["node"] == node and "several networks" not in picked["summary"]


# ── A Cato user to a server whose range two AWS accounts use ────────────────

_SIDES = {"dev": 11, "prod": 12}  # side -> the id of its AWS account
_USER = "10.88.0.11"
_SERVER = "db.dev.example.com"
# Their public addresses: what ties a Cato site to AWS must be a global
# address, which the documentation ranges are not.
_LINKED = {"dev": "8.8.4.4", "prod": "8.8.8.8"}
_PLACES = {side: f"{side.title()} / {side}-vpc (us-east-1)" for side in _SIDES}
# The zone of the second name each database has, as a provider gives the
# endpoints of one service in one region.
_ZONE = "eu.db.example.com"


def _account_rows(kind: str, prod: str) -> tuple[list[dict], list[dict]]:
    """An account per side, each a VPC of the same range with a database
    (the dev one is ``_SERVER``) in a subnet, ``prod`` the address of the
    prod one: the same or one of a subnet dev has not; a vSocket in a
    subnet of its own, and the gateway of a site-to-site VPN. The way in
    of ``kind`` has the public address ``_LINKED`` gives."""
    resources: list[dict] = []
    connections: list[dict] = []
    for n, (side, account) in enumerate(_SIDES.items(), start=1):
        vpc, data, edge = f"vpc-{side}", f"subnet-{side}", f"subnet-{side}-edge"
        address = prod if side == "prod" else _TWIN_ADDRESS
        instance_ip = _LINKED[side] if kind == "vsocket" else f"203.0.113.{n}"
        tunnel_ip = _LINKED[side] if kind == "ipsec" else f"198.51.100.{n}"

        def row(resource_type: str, rid: str, name: str, cidr: str = "", /, *, account: int = account, **meta) -> None:
            resources.append(
                {
                    "resource_uid": f"aws:{resource_type}:{rid}",
                    "resource_type": resource_type,
                    "name": name,
                    "region": "us-east-1",
                    "cidr": cidr,
                    "status": "available",
                    "account_id": account,
                    "metadata": meta,
                }
            )

        net16 = address.rsplit(".", 2)[0]
        row("vpc", vpc, f"{side}-vpc", f"{net16}.0.0/16", cidr_blocks=[f"{net16}.0.0/16"])
        row("subnet", data, f"data-{side}", f"{address.rsplit('.', 1)[0]}.0/24", subnet_id=data, vpc_id=vpc)
        row("subnet", edge, f"edge-{side}", f"{net16}.9.0/24", subnet_id=edge, vpc_id=vpc)
        everywhere = [
            {"rule_number": 100, "egress": out, "action": "allow", "protocol": "all", "cidr": "0.0.0.0/0"}
            for out in (False, True)
        ]
        row("network_acl", f"acl-{side}", "open", vpc_id=vpc, subnet_ids=[data, edge], entries=everywhere)
        row(
            "instance",
            f"i-{side}",
            f"vsocket-{side}",
            vpc_id=vpc,
            subnet_id=edge,
            private_ip=f"{net16}.9.10",
            public_ip=instance_ip,
            source_dest_check=False,
            interfaces=[{"id": f"eni-{side}", "private_ips": [f"{net16}.9.10"], "public_ip": instance_ip}],
        )
        row(
            "rds_db_instance",
            f"db-{side}",
            f"db-{side}",
            kind="RDS instance",
            vpc_id=vpc,
            subnet_ids=[data],
            endpoints=[
                {"dns_name": name, "port": 5432, "ip_addresses": [address]}
                for name in (f"db.{side}.example.com", f"db-{side}.{_ZONE}")
            ],
        )
        row("vpn_gateway", f"vgw-{side}", f"vgw-{side}", vpc_ids=[vpc])
        row("customer_gateway", f"cgw-{side}", f"cgw-{side}", ip_address=f"192.0.2.{n}")
        row(
            "vpn_connection",
            f"vpn-{side}",
            f"vpn-{side}",
            customer_gateway_id=f"cgw-{side}",
            vpn_gateway_id=f"vgw-{side}",
            tunnels=[{"outside_ip": tunnel_ip, "status": "UP"}],
        )
        for src, dst, joins in (
            (f"vpn_gateway:vgw-{side}", f"vpc:{vpc}", "vpn_gateway_attachment"),
            (f"vpn_connection:vpn-{side}", f"vpn_gateway:vgw-{side}", "vpn_attachment"),
            (f"vpn_connection:vpn-{side}", f"customer_gateway:cgw-{side}", "customer_gateway_attachment"),
        ):
            connections.append(
                {
                    "source_resource_uid": f"aws:{src}",
                    "target_resource_uid": f"aws:{dst}",
                    "connection_type": joins,
                    "state": "available",
                    "metadata": {},
                }
            )
    return resources, connections


def _cato_site(side: str, kind: str, public: str) -> dict:
    n = list(_SIDES).index(side) + 1
    name, pop = f"AWS-{side.title()}", "Ashburn"
    if kind == "ipsec":
        tunnel = {"isPrimary": True, "catoIP": f"192.0.2.{n}", "remoteIP": public, "ikeVersion": "2"}
        return cato._site(f"200{n}", name, pop=pop, city=pop, conn_type="IPSEC_V2", ipsec=[tunnel])
    wan = cato._iface("1", "WAN 01", pop=pop, ip=public, provider="AWS", role="wan_1", up=100, down=100)
    socket = cato._socket(f"600{n}", name, f"VSOCKET-{n}", "AWS1500", pop=pop, wans=[wan])
    return cato._site(f"200{n}", name, pop=pop, city=pop, conn_type="SOCKET_AWS1500", devices=[socket])


def _cato_aws_tracer(
    kind: str,
    ranges: dict[str, list[str]],
    *,
    linked: bool = True,
    prod: str = _TWIN_ADDRESS,
    collected: tuple[str, ...] = tuple(_SIDES),
    interfaces: dict[str, list[str]] | None = None,
    extra: dict[int, dict] | None = None,
    extra_subnets: tuple[dict, ...] = (),
) -> Tracer:
    """A Cato user's way into the accounts of ``_account_rows`` over a site
    each, a vSocket or an IPsec tunnel; ``ranges`` are the ranges each
    site has in Cato. Not ``linked``: nothing ties a site to its VPC.
    ``collected``: the sides whose AWS account was discovered.
    ``interfaces``: side -> the addresses its VPC has a network interface
    at, as an unfiltered DescribeNetworkInterfaces lists them (a Redshift
    cluster's, whose own permissions the account lacks). ``extra``: the
    snapshots of other sources, with ``extra_subnets`` their subnet rows."""
    raw = cato.build_sample_raw()
    raw["sites"] = [_cato_site(side, kind, _LINKED[side] if linked else "") for side in _SIDES]
    raw["interfaces"] = []
    raw["ranges"] = [
        cato._range(f"AWS-{side.title()}", "LAN 01", f"VPC {cidr}", cidr)
        for side, held in ranges.items()
        for cidr in held
    ]
    raw["wan_firewall"]["rules"] = [cato._fw_rule(1, "Allow all", "ALLOW")]
    resources, connections = _account_rows(kind, prod)
    for side in _SIDES:
        target = f"eni-{side}" if kind == "vsocket" else f"vgw-{side}"
        routes = [
            {"destination": "10.99.0.0/16", "target": "local", "state": "active"},
            {"destination": "10.88.0.0/16", "target": target, "state": "active"},
        ]
        table = {"vpc_id": f"vpc-{side}", "main": True, "associated_subnet_ids": [], "routes": routes}
        resources.append(
            {
                "resource_uid": f"aws:route_table:rtb-{side}",
                "resource_type": "route_table",
                "name": f"rtb-{side}",
                "region": "us-east-1",
                "account_id": _SIDES[side],
                "metadata": table,
            }
        )
    for side, held in (interfaces or {}).items():
        enis = [
            {
                "NetworkInterfaceId": f"eni-{side}-dw{n}",
                "VpcId": f"vpc-{side}",
                "SubnetId": f"subnet-{side}",
                "Description": "RedshiftNetworkInterface",
                "InterfaceType": "interface",
                "RequesterManaged": True,
                "RequesterId": "amazon-redshift",
                "PrivateIpAddress": address,
            }
            for n, address in enumerate(held, start=1)
        ]
        resources += [
            {**row, "account_id": _SIDES[side]}
            for row in aws_collect.vpc_network_interfaces_resources(enis, "us-east-1")
        ]
    known = {_SIDES[side] for side in collected}
    resources = [r for r in resources if r["account_id"] in known]
    connections = [c for c in connections if c["source_resource_uid"].rsplit("-", 1)[-1] in collected]
    accounts = [
        {**ACCOUNT, "id": account, "name": side.title()} for side, account in _SIDES.items() if account in known
    ]
    snapshots = {3: build_cato(raw), -1: build_aws(accounts, resources, connections), **(extra or {})}
    nodes: dict = {}
    edges: list = []
    merge_meraki_into_graph(
        nodes, edges, list(snapshots.items()), host_node=lambda _h: None, resolve_external=lambda _n, _i: None
    )
    subnets = [
        {"org_ref": ref, "provider": snapshot["provider"], **row}
        for ref, snapshot in snapshots.items()
        for row in subnet_index(snapshot)
    ]
    subnets += list(extra_subnets)
    engine = AwsReachability(resources, connections)
    return Tracer({"nodes": list(nodes.values()), "edges": edges}, snapshots, {-1: engine}, {}, subnets)


_SHARED_RANGE = "10.99.0.0/16"
# An address of the shared range in a subnet only the prod VPC has, which has none at the dev server's.
_PROD_ONLY = "10.99.2.10"


def _routed_to(side: str) -> dict[str, list[str]]:
    """Both sites have the shared range; ``side`` has the server's subnet too, so Cato sends it there."""
    return {each: [_SHARED_RANGE, "10.99.1.0/24"] if each == side else [_SHARED_RANGE] for each in _SIDES}


@pytest.mark.parametrize("prod", [_TWIN_ADDRESS, _PROD_ONLY], ids=["same_subnet", "other_subnet"])
@pytest.mark.parametrize("kind", ["vsocket", "ipsec"])
@pytest.mark.parametrize("ranges", [{"dev": [_SHARED_RANGE]}, _routed_to("dev")], ids=["only", "narrower"])
def test_a_cato_user_reaches_the_named_server_when_cato_routes_its_range_to_its_account(kind, ranges, prod):
    tracer = _cato_aws_tracer(kind, ranges, prod=prod)
    result = tracer.trace(_USER, _SERVER, protocol="tcp", port=5432)
    dev, prod = (tracer.graph_of[(-1, f"vpc:vpc-{side}")] for side in ("dev", "prod"))
    assert result["destination"]["node"] == dev
    visited = [hop["node"] for hop in result["request"]["hops"]]
    assert visited[-1] == dev and prod not in visited
    assert result["verdict"] == "allowed", result["summary"]
    assert (
        f"{_TWIN_ADDRESS} is in the range of several networks: this traffic reaches {_PLACES['dev']}."
        in result["notes"]
    )


@pytest.mark.parametrize("prod", [_TWIN_ADDRESS, _PROD_ONLY], ids=["same_subnet", "other_subnet"])
@pytest.mark.parametrize("kind", ["vsocket", "ipsec"])
@pytest.mark.parametrize("ranges", [{"prod": [_SHARED_RANGE]}, _routed_to("prod")], ids=["only", "narrower"])
def test_a_cato_user_does_not_reach_the_named_server_when_cato_routes_its_range_to_another_account(kind, ranges, prod):
    tracer = _cato_aws_tracer(kind, ranges, prod=prod)
    result = tracer.trace(_USER, _SERVER, protocol="tcp", port=5432)
    dev, prod = (tracer.graph_of[(-1, f"vpc:vpc-{side}")] for side in ("dev", "prod"))
    assert result["destination"]["node"] == dev
    visited = [hop["node"] for hop in result["request"]["hops"]]
    assert visited[-1] == prod and dev not in visited
    assert result["verdict"] == "unreachable", result["summary"]
    assert (
        f"traffic to {_TWIN_ADDRESS} reaches {_PLACES['prod']}, not the server asked about in {_PLACES['dev']}"
        in result["summary"]
    )
    # No port of the dev server is called open, and no reply comes from it.
    assert result["ports"]["allowed"] == {}
    assert result["reply"]["hops"] == []
    # Asked about the prod server, the same way is allowed, unless only the range both sites have holds it.
    other = tracer.trace(_USER, "db.prod.example.com", protocol="tcp", port=5432)
    if other["destination"]["address"] == _PROD_ONLY and len(ranges) == 2:
        assert other["verdict"] == "unknown" and "is a range of several Cato sites" in other["summary"]
        return
    assert other["verdict"] == "allowed", other["summary"]
    assert f"this traffic reaches {_PLACES['prod']}." in " ".join(other["notes"])


@pytest.mark.parametrize("prod", [_TWIN_ADDRESS, _PROD_ONLY], ids=["same_subnet", "other_subnet"])
@pytest.mark.parametrize("kind", ["vsocket", "ipsec"])
@pytest.mark.parametrize("server", [_SERVER, "db.prod.example.com"])
def test_a_range_two_cato_sites_have_alike_leaves_the_account_reached_unknown(kind, server, prod):
    result = _cato_aws_tracer(kind, {side: [_SHARED_RANGE] for side in _SIDES}, prod=prod).trace(
        _USER, server, protocol="tcp", port=5432
    )
    assert result["verdict"] == "unknown"
    for side, place in _PLACES.items():
        assert f"AWS-{side.title()} ({place})" in result["summary"]
    assert result["reply"]["hops"] == []


@pytest.mark.parametrize("prod", [_TWIN_ADDRESS, _PROD_ONLY], ids=["same_subnet", "other_subnet"])
@pytest.mark.parametrize("server", [_SERVER, "db.prod.example.com"])
def test_a_cato_site_with_no_link_to_a_vpc_does_not_stand_for_the_named_server(server, prod):
    tracer = _cato_aws_tracer("ipsec", {"prod": [_SHARED_RANGE]}, linked=False, prod=prod)
    result = tracer.trace(_USER, server, protocol="tcp", port=5432)
    assert result["verdict"] == "unknown"
    assert "which of the networks that use this address is behind AWS-Prod is not known" in result["summary"]


@pytest.mark.parametrize("kind", ["vsocket", "ipsec"])
def test_a_range_cato_sends_to_a_vpc_that_does_not_have_it_names_that_vpc(kind):
    ranges = {"prod": [_SHARED_RANGE]}
    tracer = _cato_aws_tracer(kind, ranges, prod="10.98.1.10")
    result = tracer.trace(_USER, _SERVER, protocol="tcp", port=5432)
    assert result["verdict"] == "unknown"
    assert f"the traffic reaches {_PLACES['prod']}, where no collected range or subnet has" in result["summary"]
    # Both sites alike: the dev VPC is not taken for the one behind the prod site.
    both = _cato_aws_tracer(kind, {side: [_SHARED_RANGE] for side in _SIDES}, prod="10.98.1.10")
    result = both.trace(_USER, _SERVER, protocol="tcp", port=5432)
    assert result["verdict"] == "unknown" and "is a range of several Cato sites" in result["summary"]


@pytest.mark.parametrize("kind", ["vsocket", "ipsec"])
def test_an_address_in_a_vpcs_range_but_no_subnet_of_it_is_not_called_reached(kind):
    tracer = _cato_aws_tracer(kind, {"prod": [_SHARED_RANGE]}, prod=_PROD_ONLY)
    prod = tracer.graph_of[(-1, "vpc:vpc-prod")]
    result = tracer.trace(_USER, _TWIN_ADDRESS, destination_node=prod, protocol="tcp", port=5432)
    assert result["verdict"] == "unknown" and result["request"]["hops"][-1]["node"] == prod
    assert f"reaches {_PLACES['prod']}: the address is in its range, but in no collected subnet" in result["summary"]


# ── Names that were looked up ───────────────────────────────────────────────


def _looked_up(tracer: Tracer, source: str, name: str, address: str, monkeypatch, **asked) -> dict:
    """``trace_flow`` of a typed name that the lookup finds at ``address``."""

    async def lookup(_domain: str, _version: int):
        return meraki_topology._Lookup((address,) if address else ())

    monkeypatch.setattr(meraki_topology, "_app_address", lookup)
    flow = meraki_topology.trace_flow(tracer, source, None, destination_app=name, **asked)
    result, traced = asyncio.run(flow)
    assert traced == address
    return result


def test_a_service_name_with_no_address_is_traced_in_its_vpc(monkeypatch):
    tracer = _tracer("aws", _twin_rows(addressed=False))
    for side in ("a", "b"):
        node = tracer.graph_of[(-1, f"vpc:vpc-{side}")]
        result = _looked_up(tracer, _INTERNET, _twin_name(side), _TWIN_ADDRESS, monkeypatch)
        assert result["destination"] == {**result["destination"], "address": _TWIN_ADDRESS, "node": node}
        assert "destination_app" not in result
        assert result["destination_name"] == {"name": _twin_name(side), "address": _TWIN_ADDRESS}
        assert f"traced to {_TWIN_ADDRESS}, as looked up." in " ".join(result["notes"])
        assert "several places" not in result["summary"]
        assert result["destination"]["service_ports"] == ["tcp/5432"]


def test_a_service_name_with_no_address_in_two_vpcs_asks_which(monkeypatch):
    tracer = _tracer("aws", _twin_rows("db.example.com", addressed=False))
    result = _looked_up(tracer, _INTERNET, "db.example.com", _TWIN_ADDRESS, monkeypatch)
    assert "db.example.com is the DNS name of services in several networks" in result["summary"]
    assert result["request"]["hops"] == [] and "destination_app" not in result
    node = tracer.graph_of[(-1, "vpc:vpc-b")]
    picked = _looked_up(tracer, _INTERNET, "db.example.com", _TWIN_ADDRESS, monkeypatch, destination_node=node)
    assert picked["destination"]["node"] == node and "several networks" not in picked["summary"]


def test_a_private_server_name_is_not_an_internet_application(monkeypatch):
    tracer = _tracer("aws", _twin_rows())
    note = "files.example.com gives the private address {}, so it is not taken for an internet application."
    # One no network holds, from a placed and from an unplaced source.
    for source in (_TWIN_CLIENT["a"], _INTERNET):
        result = _looked_up(tracer, source, "files.example.com", "10.123.0.9", monkeypatch)
        assert "destination_app" not in result
        assert note.format("10.123.0.9") in result["notes"]
    assert not result["applies"] and note.format("10.123.0.9") in result["summary"]
    # One several networks hold.
    result = _looked_up(tracer, _INTERNET, "files.example.com", _TWIN_ADDRESS, monkeypatch)
    assert f"{_TWIN_ADDRESS} is in several places" in result["summary"]
    assert note.format(_TWIN_ADDRESS) in result["notes"] and "destination_app" not in result


@pytest.mark.parametrize("kind", ["vsocket", "ipsec"])
def test_a_name_no_collected_service_has_is_not_the_server_at_its_address(kind, monkeypatch):
    """The dev account is not collected: the name of its database is looked
    up at an address the prod VPC has too, which is where Cato sends it."""
    name, asked = f"db-dev.{_ZONE}", {"protocol": "tcp", "port": 5432}
    tracer = _cato_aws_tracer(kind, {"prod": [_SHARED_RANGE]}, collected=("prod",))
    prod = tracer.graph_of[(-1, "vpc:vpc-prod")]
    result = _looked_up(tracer, _USER, name, _TWIN_ADDRESS, monkeypatch, **asked)
    assert result["verdict"] == "unreachable", result["summary"]
    assert result["request"]["hops"][-1]["node"] == prod and result["reply"]["hops"] == []
    assert (
        f"Traffic to {_TWIN_ADDRESS} reaches {_PLACES['prod']}, where the address is RDS instance db-prod, "
        f"not the server asked about: {name} is not one of its names"
    ) in result["summary"]
    assert result["ports"]["allowed"] == {}
    # From inside that VPC too.
    inside = _looked_up(tracer, "10.99.9.20", name, _TWIN_ADDRESS, monkeypatch, **asked)
    assert inside["verdict"] == "unreachable" and "not the server asked about" in inside["summary"]
    # No service at the address there: nothing says whose it is.
    empty = _cato_aws_tracer(kind, {"prod": [_SHARED_RANGE]}, prod=_PROD_ONLY, collected=("prod",))
    result = _looked_up(empty, _USER, name, _TWIN_ADDRESS, monkeypatch, **asked)
    assert result["verdict"] == "unknown", result["summary"]
    assert f"no collected service has the name {name}, though names of its kind are collected here" in result["summary"]
    # The name the prod database has, and a name of no collected zone, are traced as before.
    for other in (f"db-prod.{_ZONE}", "files.example.com"):
        result = _looked_up(tracer, _USER, other, _TWIN_ADDRESS, monkeypatch, **asked)
        assert result["verdict"] == "allowed", result["summary"]
        assert result["request"]["hops"][-1]["node"] == prod


def test_a_name_no_service_has_asks_which_of_the_networks_with_its_range(monkeypatch):
    """Both accounts are collected and have the range, but only the prod VPC
    has a subnet for the address the name gives: that does not make the
    server prod's."""
    address, asked = "10.99.2.50", {"protocol": "tcp", "port": 5432}
    tracer = _cato_aws_tracer("vsocket", {"prod": [_SHARED_RANGE]}, prod=_PROD_ONLY)
    result = _looked_up(tracer, _USER, "files.example.com", address, monkeypatch, **asked)
    assert result["verdict"] == "unknown" and result["request"]["hops"] == []
    assert (
        f"{address} is in the range of several networks ({_PLACES['dev']}, {_PLACES['prod']}), and no "
        "collected service has the name files.example.com"
    ) in result["summary"]
    assert "destination_app" not in result
    # The node the caller gives says which.
    prod = tracer.graph_of[(-1, "vpc:vpc-prod")]
    picked = _looked_up(tracer, _USER, "files.example.com", address, monkeypatch, destination_node=prod, **asked)
    assert picked["verdict"] == "allowed", picked["summary"]
    assert picked["destination"]["node"] == prod


# A Redshift cluster's name in the dev account, whose role may not read Redshift.
_DW_NAME = "dw-dev.c0example.us-east-1.redshift.example.com"
_DW_ASKED = {"protocol": "tcp", "port": 5439}


def _dw_interface(side: str) -> str:
    """How the network interface ``_cato_aws_tracer`` gives ``side`` is named."""
    return f"eni-{side}-dw1 (RedshiftNetworkInterface, requested by amazon-redshift)"


@pytest.mark.parametrize("name", [_DW_NAME, f"dw-dev.{_ZONE}"], ids=["other_zone", "zone_of_collected_names"])
@pytest.mark.parametrize("kind", ["vsocket", "ipsec"])
def test_a_name_no_service_has_is_placed_by_the_network_interface_at_its_address(kind, name, monkeypatch):
    """Both accounts are collected with the same range; the dev VPC alone
    has a network interface at the address the name gives, and Cato sends
    the range to prod: the server is dev's, which the flow does not reach."""
    tracer = _cato_aws_tracer(kind, {"prod": [_SHARED_RANGE]}, prod=_PROD_ONLY, interfaces={"dev": [_TWIN_ADDRESS]})
    dev, prod = (tracer.graph_of[(-1, f"vpc:vpc-{side}")] for side in ("dev", "prod"))
    result = _looked_up(tracer, _USER, name, _TWIN_ADDRESS, monkeypatch, **_DW_ASKED)
    assert result["destination"]["node"] == dev
    assert (
        f"{name} gives the private address {_TWIN_ADDRESS}, which network interface {_dw_interface('dev')} "
        f"has in {_PLACES['dev']}: traced there."
    ) in result["notes"]
    assert "destination_app" not in result
    assert result["verdict"] == "unreachable", result["summary"]
    visited = [hop["node"] for hop in result["request"]["hops"]]
    assert visited[-1] == prod and dev not in visited
    assert (
        f"traffic to {_TWIN_ADDRESS} reaches {_PLACES['prod']}, not the server asked about in {_PLACES['dev']}"
        in result["summary"]
    )
    assert result["ports"]["allowed"] == {} and result["reply"]["hops"] == []
    # The node the caller gives is kept, as before.
    picked = _looked_up(tracer, _USER, name, _TWIN_ADDRESS, monkeypatch, destination_node=prod, **_DW_ASKED)
    assert picked["destination"]["node"] == prod
    assert not any("network interface" in note for note in picked["notes"])


def test_a_name_no_service_has_asks_which_vpc_with_an_interface_at_its_address(monkeypatch):
    tracer = _cato_aws_tracer(
        "vsocket", {"prod": [_SHARED_RANGE]}, interfaces={side: [_TWIN_ADDRESS] for side in _SIDES}
    )
    result = _looked_up(tracer, _USER, _DW_NAME, _TWIN_ADDRESS, monkeypatch, **_DW_ASKED)
    assert result["verdict"] == "unknown" and result["request"]["hops"] == []
    assert result["summary"] == (
        f"{_DW_NAME} gives the private address {_TWIN_ADDRESS}, which a network interface has in each of several "
        f"networks: {_dw_interface('dev')} in {_PLACES['dev']}; {_dw_interface('prod')} in {_PLACES['prod']}. "
        f"No collected service has the name {_DW_NAME}, so which of them the server is in is not known. "
        "Pick the subnet of the one you mean."
    )
    assert "destination_app" not in result
    dev = tracer.graph_of[(-1, "vpc:vpc-dev")]
    picked = _looked_up(tracer, _USER, _DW_NAME, _TWIN_ADDRESS, monkeypatch, destination_node=dev, **_DW_ASKED)
    assert picked["destination"]["node"] == dev and "Pick the subnet" not in picked["summary"]


def test_a_name_no_interface_is_at_is_asked_about_as_before(monkeypatch):
    """Network interfaces collected, none at the looked-up address: the
    range alone still names no network."""
    address = "10.99.2.50"
    tracer = _cato_aws_tracer("vsocket", {"prod": [_SHARED_RANGE]}, prod=_PROD_ONLY, interfaces={"dev": ["10.99.1.99"]})
    result = _looked_up(tracer, _USER, "files.example.com", address, monkeypatch, **_DW_ASKED)
    assert result["verdict"] == "unknown" and result["request"]["hops"] == []
    assert (
        f"{address} is in the range of several networks ({_PLACES['dev']}, {_PLACES['prod']}), and no "
        "collected service has the name files.example.com"
    ) in result["summary"]
    assert not any("network interface" in note for note in result["notes"])


def test_only_aws_collects_network_interfaces_of_their_own():
    aws = _cato_aws_tracer("vsocket", {"prod": [_SHARED_RANGE]}, interfaces={"dev": [_TWIN_ADDRESS, "10.99.1.20"]})
    adapter = aws.clouds[-1]
    assert adapter.interfaces_at(_TWIN_ADDRESS) == [("vpc-dev", _dw_interface("dev"))]
    assert adapter.interfaces_at("10.99.1.20") == [("vpc-dev", _dw_interface("dev").replace("dw1", "dw2"))]
    assert adapter.interfaces_at("10.99.1.0/24") == [] and adapter.interfaces_at("10.99.7.7") == []
    for provider, org_ref in (("azure", -2), ("gcp", -3)):
        assert _tracer(provider).clouds[org_ref].interfaces_at("10.231.10.100") == []


def test_services_akin_to_a_name_share_its_zone():
    index = _tracer("aws", _twin_rows(f"db.{_ZONE}")).clouds[-1].services
    assert [s.name for s in index.akin(f"other.{_ZONE}.")] == ["db-a", "db-b"]
    assert index.akin("other.example.com") == [] and index.akin("") == []


def test_a_public_domain_is_still_an_internet_application(monkeypatch):
    tracer = _tracer("aws", _twin_rows())
    result = _looked_up(tracer, _TWIN_CLIENT["a"], "www.example.com", "93.184.216.34", monkeypatch)
    assert result["destination_app"]["domain"] == "www.example.com"
    assert result["destination_app"]["address"] == "93.184.216.34"
    assert "destination_name" not in result
    assert not any("private address" in note for note in result["notes"])


def test_a_server_names_looked_up_address_does_not_change_the_fingerprint():
    first, second = (
        {"destination_name": {"address": a}, "summary": f"Traced to {a}."} for a in ("10.1.0.1", "10.1.0.2")
    )
    assert trace_compare.fingerprint(first) == trace_compare.fingerprint(second)


# ── Public frontends ────────────────────────────────────────────────────────


def test_a_public_frontend_delivered_to_a_private_address_continues_there():
    result = _tracer("azure").trace("198.51.100.7", "203.0.113.75", protocol="tcp", port=443)
    assert result["verdict"] == "allowed"
    status, text = _find(result["request"], "nat", "Azure public address")
    assert status == "ok" and "public address of Application gateway agw-hub (10.230.4.10)" in text
    status, text = _find(result["request"], "policy", "Application gateway agw-hub")
    assert status == "ok" and "listener app-https: HTTPS 443 (app.example.com) takes tcp/443" in text
    # The replies leave from the public address again.
    assert "leave as 203.0.113.75" in _find(result["reply"], "nat", "Azure public address")[1]


def test_a_public_frontend_with_no_private_address_ends_at_the_service():
    tracer = _tracer("gcp")
    result = tracer.trace("198.51.100.7", "203.0.113.80", protocol="tcp", port=443)
    assert result["verdict"] == "allowed"
    status, text = _find(result["request"], "route", "GCP Global external Application Load Balancer")
    assert status == "ok" and "203.0.113.80 is the public frontend of" in text
    text = _find(result["request"], "route", "Global external Application Load Balancer web-https")[1]
    assert "backend service bs-web" in text and "not collected by address" in text
    assert "from its public frontend 203.0.113.80, to the internet" in _items(result["reply"])[0][3]
    refused = tracer.trace("198.51.100.7", "203.0.113.80", protocol="tcp", port=22)
    assert refused["verdict"] == "blocked"


# ── Azure Firewall DNAT ─────────────────────────────────────────────────────


def test_an_azure_firewall_dnat_rule_translates_to_the_load_balancer_behind():
    result = _tracer("azure").trace("198.51.100.7", "203.0.113.70", protocol="tcp", port=443)
    assert result["request"]["verdict"] == "allowed"
    status, text = _find(result["request"], "nat", "Azure Firewall azfw-hub, DNAT")
    assert status == "ok"
    assert "rule https-to-app of collection inbound-dnat translates 203.0.113.70 (tcp/443) to 10.231.10.100" in text
    assert "translates the source to its own address 10.230.1.4" in text
    assert (
        "rule https: Tcp 443 -> 443 takes tcp/443"
        in _find(result["request"], "policy", "Internal load balancer lb-app")[1]
    )
    refused = _tracer("azure").trace("198.51.100.7", "203.0.113.70", protocol="tcp", port=22)
    assert refused["verdict"] == "blocked"
    assert "No DNAT rule takes tcp/22 to 203.0.113.70" in refused["summary"]


def test_a_dnat_rule_that_translates_the_port_moves_the_flow_to_it():
    resources, connections = azure_sample()
    firewall = next(r for r in resources if r["resource_type"] == "azure_firewall" and r["name"] == "azfw-hub")
    rule = firewall["metadata"]["dnat_rules"][0]
    rule["destination_ports"], rule["translated_port"] = ["8443"], "443"
    result = _tracer("azure", (resources, connections)).trace("198.51.100.7", "203.0.113.70", protocol="tcp", port=8443)
    assert result["request"]["verdict"] == "allowed"
    assert (
        "rule https: Tcp 443 -> 443 takes tcp/443"
        in _find(result["request"], "policy", "Internal load balancer lb-app")[1]
    )


def test_dnat_match_reads_sources_and_policy_gaps():
    meta = {
        "dnat_rules": [
            {
                "name": "only-partners",
                "collection": "c",
                "protocols": ["TCP"],
                "source_addresses": ["198.51.100.0/24"],
                "destination_addresses": ["203.0.113.70"],
                "destination_ports": ["443"],
                "translated_address": "10.0.0.5",
                "translated_port": "8443",
            }
        ]
    }
    rule, status, _text = services.dnat_match(meta, "203.0.113.70", "198.51.100.9", "tcp", (443, 443))
    assert rule is not None and status == "ok"
    assert services.translated_ports(rule, (443, 443)) == (8443, 8443)
    assert services.dnat_match(meta, "203.0.113.70", "192.0.2.9", "tcp", (443, 443))[:2] == (None, "blocked")
    assert services.dnat_match({"firewall_policy": "fwpol"}, "203.0.113.70", "", "tcp", None)[1] == "unknown"
    assert services.dnat_covers(meta["dnat_rules"][0], "198.51.100.9")
    assert not services.dnat_covers(meta["dnat_rules"][0], "192.0.2.9")


@pytest.mark.parametrize("side", ["dev", "prod"])
def test_the_switch_port_line_names_the_resource_of_the_ends_own_account(side):
    """The newest holder of a reused address may be another account's."""
    tracer = _cato_aws_tracer("vsocket", _routed_to("dev"))
    node = tracer.graph_of[(-1, f"vpc:vpc-{side}")]
    newest = {"name": "db-other"}
    assert _cloud_holder_at(_TWIN_ADDRESS, node, tracer, newest) == {"name": f"db-{side}"}
    # An address no resource holds keeps what the stored data says.
    assert _cloud_holder_at("10.99.200.1", node, tracer, newest) is newest
    assert _cloud_holder_at(_TWIN_ADDRESS, None, tracer, newest) is newest
    split = _cato_aws_tracer("vsocket", _routed_to("dev"), prod=_PROD_ONLY)
    dev = split.graph_of[(-1, "vpc:vpc-dev")]
    # Held only in the other account's VPC: nothing is named.
    assert _cloud_holder_at(_PROD_ONLY, dev, split, newest) is None


def test_a_listeners_name_that_leads_elsewhere_is_not_called_the_gateways_name():
    tracer = _tracer("azure")
    elsewhere = tracer._looked_up_name("app.example.com", net("8.8.8.8"))
    assert elsewhere[0] is True
    assert "is a name set on Application gateway agw-hub, but DNS gives 8.8.8.8" in elsewhere[1]
    own = next(s for s in tracer.clouds[-2].services.holding("app.example.com"))
    assert "is the DNS name of" in tracer._looked_up_name("app.example.com", net(own.public[0]))[1]


@pytest.mark.parametrize("kind", ["vsocket", "ipsec"])
def test_a_site_vlan_picked_as_the_destination_is_not_reached_when_cato_routes_its_range_to_a_vpc(kind):
    # A branch VLAN has the range of the prod VPC's subnet; Cato knows the range at the AWS site only.
    branch = _mx({"Data": ("10.99.1.1", "10.99.1.0/24")}, wan_ip="198.51.100.2", gateway="198.51.100.1")
    meraki = _snapshot("Acme", [_node("d:BR", "appliance", "BR", "Branch 01 MX", branch)], [], {"BR": "Branch 01"})
    vlan = {"org_ref": 1, "provider": "meraki", "node_id": "d:BR", "cidr": "10.99.1.0/24", "kind": "vlan"}
    tracer = _cato_aws_tracer(kind, {"prod": [_SHARED_RANGE]}, extra={1: meraki}, extra_subnets=(vlan,))
    picked, prod = tracer.graph_of[(1, "d:BR")], tracer.graph_of[(-1, "vpc:vpc-prod")]
    result = tracer.trace(_USER, _TWIN_ADDRESS, destination_node=picked, protocol="tcp", port=5432)

    assert result["destination"]["label"] == "Branch 01 MX"
    visited = [hop["node"] for hop in result["request"]["hops"]]
    assert visited[-1] == prod and picked not in visited
    assert result["verdict"] == "unreachable", result["summary"]
    assert (
        f"Several networks use this address range: traffic to {_TWIN_ADDRESS} reaches {_PLACES['prod']}, not "
        "Branch 01 MX (Branch 01), the destination asked about."
    ) in result["summary"]
    assert result["ports"]["allowed"] == {} and result["reply"]["hops"] == []
    # The walk ends at the VPC's edge: none of its security groups, network ACLs or routes is listed.
    listed = [found for hop in result["request"]["hops"] if hop["node"] == prod for found in hop["items"]]
    assert [found["status"] for found in listed] == ["blocked"], listed
    assert [(found["stage"], found["where"]) for found in listed] == [("route", "Destination")], listed
    assert not [found for found in listed if "ecurity group" in found["where"] + found["text"]], listed
    # The VPC picked, the same way is allowed, and its security group is read.
    other = tracer.trace(_USER, _TWIN_ADDRESS, destination_node=prod, protocol="tcp", port=5432)
    assert other["verdict"] == "allowed", other["summary"]
    read = [found for hop in other["request"]["hops"] if hop["node"] == prod for found in hop["items"]]
    assert any("ecurity group" in found["where"] + found["text"] for found in read), read


@pytest.mark.parametrize("kind", ["vsocket", "ipsec"])
def test_a_picked_device_is_not_reached_in_a_vpc_with_its_range_but_no_subnet_for_the_address(kind):
    """The VPC the flow comes into has the address in its range and in no
    collected subnet. A device elsewhere was picked: the flow stays in the
    VPC whatever is at the address there, so the pick is not reached
    (unreachable), which says more than that no subnet is collected."""
    branch = _mx({"Data": ("10.99.1.1", "10.99.1.0/24")}, wan_ip="198.51.100.2", gateway="198.51.100.1")
    meraki = _snapshot("Acme", [_node("d:BR", "appliance", "BR", "Branch 01 MX", branch)], [], {"BR": "Branch 01"})
    vlan = {"org_ref": 1, "provider": "meraki", "node_id": "d:BR", "cidr": "10.99.1.0/24", "kind": "vlan"}
    tracer = _cato_aws_tracer(
        kind, {"prod": [_SHARED_RANGE]}, prod=_PROD_ONLY, extra={1: meraki}, extra_subnets=(vlan,)
    )
    picked, prod = tracer.graph_of[(1, "d:BR")], tracer.graph_of[(-1, "vpc:vpc-prod")]
    result = tracer.trace(_USER, _TWIN_ADDRESS, destination_node=picked, protocol="tcp", port=5432)

    visited = [hop["node"] for hop in result["request"]["hops"]]
    assert visited[-1] == prod and picked not in visited
    assert result["verdict"] == "unreachable", result["summary"]
    assert (
        f"Several networks use this address range: traffic to {_TWIN_ADDRESS} reaches {_PLACES['prod']}, not "
        "Branch 01 MX (Branch 01), the destination asked about."
    ) in result["summary"]
    assert "in no collected subnet" not in result["summary"]
    assert result["ports"]["allowed"] == {} and result["reply"]["hops"] == []
    listed = [found for hop in result["request"]["hops"] if hop["node"] == prod for found in hop["items"]]
    assert [(found["stage"], found["status"], found["where"]) for found in listed] == [
        ("route", "blocked", "Destination")
    ], listed
    # The VPC picked: whether the address is in use there is not known.
    other = tracer.trace(_USER, _TWIN_ADDRESS, destination_node=prod, protocol="tcp", port=5432)
    assert other["verdict"] == "unknown", other["summary"]
    assert "the address is in its range, but in no collected subnet" in other["summary"]


def _onward_tracer() -> Tracer:
    """The branch, vMX and VPC of ``_vmx_map``, with a firewall appliance in
    a subnet of its own: the VPC's route table sends a part of the VPC's
    range that no subnet has to the firewall, which carries it over AutoVPN
    to a data center that has that range on a VLAN."""
    graph, snapshots, rows = _vmx_map()
    firewall = _mx(
        {"LAN": ("10.50.3.10", "10.50.3.0/24")},
        routes=[
            route("10.50.9.0/24", "autovpn", peer={"site": "DC"}, source="AutoVPN from Data center"),
            route("10.1.10.0/24", "static", next_hop="10.50.3.1", interface="LAN", source="Static route branches"),
        ],
    )
    center = _mx(
        {"Servers": ("10.50.9.1", "10.50.9.0/24")},
        routes=[route("10.1.10.0/24", "autovpn", peer={"site": "FW"}, source="AutoVPN from Cloud firewall")],
    )
    snapshots[1]["nodes"] += [
        _node("d:FW", "appliance", "FW", "Cloud firewall", firewall),
        _node("d:DC", "appliance", "DC", "Data center MX", center),
    ]
    snapshots[1]["sites"] += [{"id": "FW", "name": "Cloud firewall"}, {"id": "DC", "name": "Data center"}]
    snapshots[-1]["nodes"].append(_node("i:i-fw", "appliance", "vpc-1", "fw"))
    for node_id, label, site in (
        ("d:FW", "Cloud firewall", "Cloud firewall"),
        ("d:DC", "Data center MX", "Data center"),
    ):
        ref = {"org_ref": 1, "node_id": node_id, "site_id": site, "site_name": site, "kind": "appliance"}
        graph["nodes"].append({"id": f"meraki:1:{node_id}", "label": label, "meraki": {**ref, "provider": "meraki"}})
    # The AWS instance collapsed into the firewall, as the vMX's is.
    graph["nodes"][-2]["also_refs"] = [{"org_ref": -1, "node_id": "i:i-fw", "provider": "aws"}]
    graph["edges"] += [
        {"id": "meraki:-1:e2", "from": "meraki:1:d:FW", "to": "meraki:-1:vpc:vpc-1", "protocol": "cloud"},
        {"id": "meraki:1:e3", "from": "meraki:1:d:FW", "to": "meraki:1:d:DC", "protocol": "vpn", "status": "reachable"},
    ]
    graph["edges"][-2]["status"] = "active"
    for row in rows:
        meta = row["metadata"]
        if row["resource_type"] == "route_table":
            meta["associated_subnet_ids"].append("subnet-c")
            meta["routes"].append({"destination": "10.50.9.0/24", "target": "eni-fw", "state": "active"})
        elif row["resource_type"] == "network_acl":
            meta["subnet_ids"].append("subnet-c")
    rows += [
        {
            "resource_uid": "aws:subnet:subnet-c",
            "resource_type": "subnet",
            "name": "fw-subnet",
            "cidr": "10.50.3.0/24",
            "metadata": {"vpc_id": "vpc-1"},
        },
        {
            "resource_uid": "aws:instance:i-fw",
            "resource_type": "instance",
            "name": "fw",
            "cidr": "",
            "metadata": {
                "vpc_id": "vpc-1",
                "private_ip": "10.50.3.10",
                "interfaces": [{"id": "eni-fw", "private_ips": ["10.50.3.10"]}],
            },
        },
    ]
    return Tracer(graph, snapshots, {-1: AwsReachability(rows, [])}, {}, [])


def test_a_cloud_network_whose_routes_send_its_range_on_to_an_appliance_is_walked_to_the_picked_device():
    """The VPC the flow comes into has the address in its range, and its
    own route table sends it on to a firewall appliance: the flow does not
    stay in the VPC, so the walk does not end at its edge."""
    tracer = _onward_tracer()
    asked = {"source_node": "meraki:1:d:BR", "protocol": "tcp", "port": 443}
    result = tracer.trace("10.1.10.5", "10.50.9.20", destination_node="meraki:1:d:DC", **asked)

    request = result["request"]
    labels = [tracer.label(hop["node"]) for hop in request["hops"]]
    assert labels == ["Branch 01 MX", "vMX", "cloud-vpc", "Cloud firewall", "Data center MX"], result["summary"]
    assert request["verdict"] == "allowed", result["summary"]
    assert "Several networks use this address range" not in result["summary"]
    sent = [found["text"] for found in request["hops"][2]["items"] if found["stage"] == "route"]
    assert any("hands it to instance fw, which is Cloud firewall" in text for text in sent), sent


def test_an_address_of_a_followed_appliance_in_the_cloud_network_is_handed_to_that_appliance():
    """The address is in the VPC's range and is the firewall appliance's
    own, a device the trace follows: the VPC hands the flow to it, though a
    device elsewhere was picked, and the two are compared where it is
    delivered."""
    tracer = _onward_tracer()
    asked = {"source_node": "meraki:1:d:BR", "protocol": "tcp", "port": 443}
    result = tracer.trace("10.1.10.5", "10.50.3.10", destination_node="meraki:1:d:DC", **asked)

    request = result["request"]
    labels = [tracer.label(hop["node"]) for hop in request["hops"]]
    assert labels == ["Branch 01 MX", "vMX", "cloud-vpc", "Cloud firewall"], result["summary"]
    assert "Several networks use this address range" not in result["summary"]
    handed = [found["text"] for found in request["hops"][2]["items"]]
    assert "10.50.3.10 is an address of Cloud firewall, which takes the flow from here." in handed, handed


def _azure_hub_tracer(*, through_firewall: bool) -> Tracer:
    """A branch reaching the hub VNet of the Azure sample through its vMX,
    and a second branch with the range of the hub's management subnet on a
    VLAN. ``through_firewall``: the route table of the vMX's subnet sends
    the management subnet to the Azure Firewall, a virtual appliance."""
    resources, connections = azure_sample()
    by_name = {r["name"]: r for r in resources}
    # Documentation addresses are not public; give the appliance a real one.
    by_name["vmx-hub-1"]["metadata"]["public_ip"] = "8.8.4.4"
    by_name["vmx-hub-1"]["metadata"]["interfaces"][0]["public_ips"] = ["8.8.4.4"]
    if through_firewall:
        table = json.loads(json.dumps(by_name["rt-prod"]))
        table["resource_uid"] = table["resource_uid"].replace("rt-prod", "rt-hub")
        table["name"] = "rt-hub"
        via = {"next_hop_type": "VirtualAppliance", "next_hop_ip": "10.230.1.4"}
        table["metadata"]["routes"] = [{"name": "mgmt-via-firewall", "prefix": "10.230.2.0/24", **via}]
        table["metadata"]["subnet_ids"] = []
        resources.append(table)
        by_name["hub-nva"]["metadata"]["route_table"] = table["resource_uid"]
    vmx = _mx(
        {"LAN": ("10.230.3.10", "10.230.3.0/24")},
        wan_ip="8.8.4.4",
        routes=[
            route("10.230.0.0/16", "static", next_hop="10.230.3.1", interface="LAN", source="Static route VNet"),
            route("10.1.10.0/24", "autovpn", peer={"site": "BR"}, source="AutoVPN from Branch 01"),
        ],
    )
    branch = _mx(
        {"VLAN 10": ("10.1.10.1", "10.1.10.0/24")},
        routes=[route("10.230.0.0/16", "autovpn", peer={"site": "CLOUD"}, source="AutoVPN from Cloud vMX")],
    )
    other = _mx({"Mgmt": ("10.230.2.1", "10.230.2.0/24")}, wan_ip="198.51.100.2", gateway="198.51.100.1")
    meraki = _snapshot(
        "Acme",
        [
            _node("d:BR", "appliance", "BR", "Branch 01 MX", branch),
            _node("d:VMX", "appliance", "CLOUD", "vMX", vmx, ip="8.8.4.4"),
            _node("d:BR2", "appliance", "BR2", "Branch 02 MX", other),
        ],
        [_edge("e1", "d:BR", "d:VMX")],
        {"BR": "Branch 01", "CLOUD": "Cloud vMX", "BR2": "Branch 02"},
    )
    snapshots = {1: meraki, -2: build_azure([ACCOUNT], resources, connections)}
    nodes: dict = {}
    edges: list = []
    merge_meraki_into_graph(
        nodes, edges, list(snapshots.items()), host_node=lambda _h: None, resolve_external=lambda _n, _i: None
    )
    graph = {"nodes": list(nodes.values()), "edges": edges}
    return Tracer(graph, snapshots, {-2: AzureReachability(resources, connections)}, {}, [])


def test_an_azure_route_to_a_virtual_appliance_for_the_vnets_own_range_is_walked_when_a_device_elsewhere_is_picked():
    """The VNet the flow comes into has the address in a subnet, and a
    branch with the same range was picked. A route of the subnet the flow
    comes into sends the address to a firewall appliance: what becomes of
    it there is not known, so the picked branch is not called unreachable.
    With no such route the flow stays in the VNet and the walk ends at its
    edge."""
    asked = {"protocol": "tcp", "port": 22}
    tracer = _azure_hub_tracer(through_firewall=True)
    source, picked = tracer.graph_of[(1, "d:BR")], tracer.graph_of[(1, "d:BR2")]
    result = tracer.trace("10.1.10.5", "10.230.2.5", source_node=source, destination_node=picked, **asked)

    assert result["verdict"] == "unknown", result["summary"]
    assert "Several networks use this address range" not in result["summary"]
    hub = result["request"]["hops"][-1]
    assert tracer.label(hub["node"]) == "hub-vnet"
    routed = [found for found in hub["items"] if found["stage"] == "route"]
    assert [found["status"] for found in routed] == ["unknown"], routed
    assert "mgmt-via-firewall (Virtual appliance 10.230.1.4) hands it to Azure Firewall azfw-hub." in routed[0]["text"]

    kept = _azure_hub_tracer(through_firewall=False)
    stays = kept.trace("10.1.10.5", "10.230.2.5", source_node=source, destination_node=picked, **asked)
    assert stays["verdict"] == "unreachable", stays["summary"]
    assert "Several networks use this address range: traffic to 10.230.2.5 reaches" in stays["summary"]
    assert "not Branch 02 MX (Branch 02), the destination asked about." in stays["summary"]
    listed = stays["request"]["hops"][-1]["items"]
    assert [(found["stage"], found["status"], found["where"]) for found in listed] == [
        ("route", "blocked", "Destination")
    ], listed
