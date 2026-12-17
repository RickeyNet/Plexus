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
from netcontrol.integrations.aws.normalize import build_snapshot as build_aws
from netcontrol.integrations.aws.reachability import Reachability as AwsReachability
from netcontrol.integrations.aws.sample import build_sample as aws_sample
from netcontrol.integrations.azure.normalize import build_snapshot as build_azure
from netcontrol.integrations.azure.reachability import Reachability as AzureReachability
from netcontrol.integrations.azure.sample import build_sample as azure_sample
from netcontrol.integrations.gcp.normalize import build_snapshot as build_gcp
from netcontrol.integrations.gcp.reachability import Reachability as GcpReachability
from netcontrol.integrations.gcp.sample import build_sample as gcp_sample
from netcontrol.integrations.meraki.subnets import subnet_index
from netcontrol.integrations.meraki.unified import merge_meraki_into_graph
from netcontrol.integrations.pathtrace import offline, services
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.routes import meraki_topology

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


# ── Names that were looked up ───────────────────────────────────────────────


def _looked_up(tracer: Tracer, source: str, name: str, address: str, monkeypatch, **asked) -> dict:
    """``trace_flow`` of a typed name that the lookup finds at ``address``."""

    async def lookup(_domain: str, _version: int) -> str:
        return address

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
