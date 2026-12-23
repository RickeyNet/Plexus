"""Path tracing from Cato to the public address of a cloud instance: the
network rule that routes the flow, the address it leaves Cato with, and the
security groups (AWS) or network security groups (Azure) checked against
that address, never against the private address it left the user with."""

from __future__ import annotations

import pytest
from netcontrol.integrations.aws.normalize import build_snapshot as build_aws_snapshot
from netcontrol.integrations.aws.reachability import Reachability as AwsReachability
from netcontrol.integrations.aws.sample import build_sample as build_aws_sample
from netcontrol.integrations.azure import sample as azure_sample
from netcontrol.integrations.azure.normalize import build_snapshot as build_azure_snapshot
from netcontrol.integrations.azure.reachability import Reachability as AzureReachability
from netcontrol.integrations.cato.normalize import build_snapshot as build_cato_snapshot
from netcontrol.integrations.cato.sample import _endpoint, _ref, build_sample_raw, network_rule
from netcontrol.integrations.meraki.forwarding import nat
from netcontrol.integrations.meraki.unified import merge_meraki_into_graph
from netcontrol.integrations.pathtrace.cloud import _merged_item
from netcontrol.integrations.pathtrace.engine import Tracer

_SQL = "203.0.113.60"  # sql-public-1, the AWS sample's public SQL server (10.210.0.40)
_AZURE_VM = "203.0.113.91"  # web-vm-1, the Azure sample's VM with a public IP (10.232.1.11)
_DANA = {"source_node": "meraki:3:cato:user:9001"}  # a remote user, full tunnel, on PoP New York
_MADISON = {"source_node": "meraki:3:d:5003"}  # Branch-Madison's Socket
_SQL_PORT = {"protocol": "tcp", "port": 1433}
_ACCOUNT = {"id": 1, "name": "Sample", "account_identifier": "sample"}


def _cato_raw() -> dict:
    """The sample account without its Internet firewall rule by category,
    which Plexus cannot evaluate: the network rules and the cloud decide."""
    raw = build_sample_raw()
    raw["internet_firewall"]["rules"] = [r for r in raw["internet_firewall"]["rules"] if r["name"] == "Allow all"]
    return raw


def _azure_rows() -> tuple[list[dict], list[dict]]:
    """The Azure sample with a network security group on web-vm-1's subnet
    that lets SQL in from the Cato sample's Ashburn allocated IP only."""
    resources, connections = azure_sample.build_sample()
    rule = azure_sample._rule("AllowSqlFromCato", 100, "inbound", "allow", "tcp", "1433", "192.0.2.101/32", "*")
    web = f"{azure_sample.WEST}/web"
    resources.append(azure_sample._nsg(f"{azure_sample.SUBSCRIPTION}:rg-west:nsg-web", [rule], [web], region="westus2"))
    return resources, connections


def _tracer(raw: dict | None = None, cato: dict | None = None, *, subnets=(), placements=None) -> Tracer:
    cato = cato or build_cato_snapshot(raw or _cato_raw())
    aws_resources, aws_connections = build_aws_sample()
    azure_resources, azure_connections = _azure_rows()
    snapshots = {
        3: cato,
        -1: build_aws_snapshot([_ACCOUNT], aws_resources, aws_connections, None),
        -2: build_azure_snapshot([_ACCOUNT], azure_resources, azure_connections),
    }
    nodes: dict = {}
    edges: list[dict] = []
    merge_meraki_into_graph(
        nodes, edges, list(snapshots.items()), host_node=lambda _id: None, resolve_external=lambda *_: None
    )
    clouds = {
        -1: AwsReachability(aws_resources, aws_connections),
        -2: AzureReachability(azure_resources, azure_connections),
    }
    graph = {"nodes": list(nodes.values()), "edges": edges}
    return Tracer(graph, snapshots, clouds, {}, list(subnets), placements=placements)


def _item(direction: dict, stage: str, where_starts: str) -> dict:
    return next(
        i for h in direction["hops"] for i in h["items"] if i["stage"] == stage and i["where"].startswith(where_starts)
    )


def _madison_rule(raw: dict) -> dict:
    return next(r for r in raw["wan_network"]["rules"] if r["index"] == 3)


def test_the_public_address_of_an_instance_is_its_vpc():
    tracer = _tracer()
    result = tracer.trace("10.60.20.5", _SQL, **_MADISON, **_SQL_PORT)
    assert result["destination"]["node"] == "meraki:-1:vpc:vpc-0ed9e00002"
    request = result["request"]
    crossing = _item(request, "route", "Internet")
    assert crossing["text"] == f"Crosses the internet to sql-public-1 ({_SQL}) in edge-security-vpc."
    public = _item(request, "nat", "AWS public address")
    assert (
        public["text"] == f"{_SQL} is the public address of instance sql-public-1 (10.210.0.40): AWS delivers it there."
    )


def test_an_address_rule_nats_to_an_allocated_ip_the_security_group_allows():
    result = _tracer().trace("10.60.20.5", _SQL, **_MADISON, **_SQL_PORT)
    request = result["request"]
    assert result["verdict"] == "allowed", result["summary"]
    rule = _item(request, "route", "Network rules")
    assert (rule["status"], rule["rule"]) == ("info", 2)  # by name only
    nat = _item(request, "nat", "Cato egress address")
    assert nat["text"] == "Source 10.60.20.5 becomes 192.0.2.101 (NAT IP Ashburn - 192.0.2.101, PoP Ashburn)."
    group = _item(request, "security_group", "Security groups of instance sql-public-1")
    assert (group["status"], group["text"]) == ("ok", "Allowed by sql-public: tcp 1433 from 192.0.2.101/32.")
    # The replies leave the instance's public address and come back through
    # the Cato Cloud, which translates them back to the Madison host.
    reply = result["reply"]
    assert [h["label"] for h in reply["hops"]][-4:] == ["Internet", "Cato Cloud", "PoP New York", "Branch-Madison"]
    assert _item(reply, "nat", "AWS public address")["text"] == (
        f"Replies from 10.210.0.40 leave as {_SQL}, its public address."
    )
    assert _item(reply, "nat", "Cato egress address")["text"] == (
        "Replies to 192.0.2.101 are translated back to 10.60.20.5 by the session."
    )


def test_a_bare_ip_from_a_remote_user_leaves_from_the_pops_shared_address_and_is_unknown():
    """The incident: the app connects to the bare IP, the rule that NATs to
    the allowed addresses matches only by name, so the flow takes the
    predefined rule out of the PoP's shared address, which the security
    group does not list."""
    result = _tracer().trace("10.88.0.11", _SQL, **_DANA, **_SQL_PORT)
    request = result["request"]
    caveat = next(i for h in request["hops"] for i in h["items"] if i["where"] == "Network rules" and i["rule"] == 2)
    assert caveat["status"] == "info" and "matches only if Cato identifies the traffic by name" in caveat["text"]
    assert f"the bare IP {_SQL} falls to Rule 4 Internet Traffic - Predefined" in caveat["text"]
    group = _item(request, "security_group", "Security groups of instance sql-public-1")
    assert group["status"] == "unknown"
    assert group["text"] == (
        "The flow leaves Cato from the shared address of its PoP, which Cato does not report, so whether this "
        "lets it in is not known. Only part of it is allowed: sql-public: tcp 1433 from 192.0.2.101/32. "
        "1 other rule matches all or part of this source and destination."
    )
    assert group["rules"] == [
        {"rule": "sql-public: tcp 1433 from 192.0.2.102/32", "action": "allow", "applies": "part"}
    ]
    # Never checked against the user's private address.
    assert not any("10.88.0.11" in i["text"] for h in request["hops"][3:] for i in h["items"])
    assert result["verdict"] == "unknown"
    assert result["reply"]["summary"].startswith("Not traced: the flow leaves Cato from the shared address")


def test_an_allocated_ip_the_security_group_does_not_list_is_blocked():
    raw = _cato_raw()
    _madison_rule(raw)["configuration"]["allocationIp"] = [_ref("aip-9", "NAT IP Denver - 192.0.2.109")]
    result = _tracer(raw).trace("10.60.20.5", _SQL, **_MADISON, **_SQL_PORT)
    assert result["verdict"] == "blocked"
    group = _item(result["request"], "security_group", "Security groups of instance sql-public-1")
    assert (group["status"], group["text"]) == ("blocked", "No rule of sql-public allows it.")
    assert result["summary"].startswith("Blocked at edge-security-vpc, Security groups of instance sql-public-1")


def test_several_allocated_ips_are_each_checked():
    raw = _cato_raw()
    _madison_rule(raw)["configuration"]["allocationIp"] = [
        _ref("aip-1", "NAT IP Ashburn - 192.0.2.101"),
        _ref("aip-9", "NAT IP Denver - 192.0.2.109"),
    ]
    result = _tracer(raw).trace("10.60.20.5", _SQL, **_MADISON, **_SQL_PORT)
    group = _item(result["request"], "security_group", "Security groups of instance sql-public-1")
    assert group["status"] == "partial"
    assert group["text"].startswith(
        "Allowed from 192.0.2.101 only, not from 192.0.2.109, so it depends on which address the flow leaves with."
    )
    assert result["verdict"] == "partial"
    nat = _item(result["request"], "nat", "Cato egress address")
    assert "becomes one of 192.0.2.101" in nat["text"] and "192.0.2.109" in nat["text"]


def test_merged_sources_keep_the_other_rules_of_the_sources_their_text_quotes():
    def step(status: str, *rules: str) -> dict:
        listed = [{"rule": r, "action": "allow", "applies": "part"} for r in rules]
        return {"stage": "security_group", "status": status, "where": "w", "text": "t.", "rule": None, "rules": listed}

    def merged(*each: dict) -> list[str]:
        found = _merged_item(each[0], list(each), ["192.0.2.101", "192.0.2.109"])
        return [r["rule"] for r in found.get("rules", [])]

    assert merged(step("ok", "a"), step("ok", "b")) == ["a"]
    assert merged(step("ok", "a"), step("blocked", "b")) == ["b"]
    assert merged(step("ok", "a"), step("blocked")) == []
    assert merged(step("blocked", "a"), step("blocked", "b")) == ["a"]
    assert merged(step("partial", "a", "b"), step("unknown", "b", "c")) == ["a", "b", "c"]


def test_the_user_asked_about_takes_the_egress_its_users_group_gets():
    """Cato picks a user's egress by identity: asked about a member of
    Engineering, a Madison host leaves from the Denver allocated IP, which
    the security group does not list; asked about no one, it leaves from
    Ashburn's, which it does."""
    raw = _cato_raw()
    engineering = _endpoint(usersGroup=[_ref("ug-3", "Engineering")])
    denver = [_ref("aip-9", "NAT IP Denver - 192.0.2.109")]
    rule = network_rule(1, "Engineering egress", "NAT", source=engineering, allocation=denver)
    raw["wan_network"]["rules"].insert(0, rule)
    tracer = _tracer(raw)

    plain = tracer.trace("10.60.20.5", _SQL, **_MADISON, **_SQL_PORT)
    assert plain["verdict"] == "allowed", plain["summary"]

    lee = tracer.trace("10.60.20.5", _SQL, **_MADISON, **_SQL_PORT, source_user="lee.park@example.com")
    assert lee["source_user"] == "lee.park@example.com"
    request = lee["request"]
    chosen = next(i for h in request["hops"] for i in h["items"] if i["where"] == "Network rules" and i["rule"] == 1)
    assert chosen["text"].startswith("Rule 1 Engineering egress routes it: NAT out of the allocated IP 192.0.2.109")
    nat = _item(request, "nat", "Cato egress address")
    assert nat["text"].startswith("Source 10.60.20.5 becomes 192.0.2.109 (NAT IP Denver - 192.0.2.109")
    group = _item(request, "security_group", "Security groups of instance sql-public-1")
    assert (group["status"], group["text"]) == ("blocked", "No rule of sql-public allows it.")
    assert lee["verdict"] == "blocked"


def test_network_rules_not_collected_leave_the_egress_address_unknown():
    raw = _cato_raw()
    raw["wan_network"] = None
    result = _tracer(raw).trace("10.60.20.5", _SQL, **_MADISON, **_SQL_PORT)
    request = result["request"]
    rule = _item(request, "route", "Network rules")
    assert rule["status"] == "unknown" and rule["text"].startswith("The network rules are not collected")
    group = _item(request, "security_group", "Security groups of instance sql-public-1")
    assert group["status"] == "unknown"
    assert group["text"].startswith("The address the flow leaves Cato with is not known")
    assert result["verdict"] == "unknown"


def test_azure_network_security_groups_are_checked_against_the_egress_address():
    raw = _cato_raw()
    _madison_rule(raw)["destination"]["ip"] = [_SQL, _AZURE_VM]
    tracer = _tracer(raw)
    allowed = tracer.trace("10.60.20.5", _AZURE_VM, **_MADISON, **_SQL_PORT)
    assert allowed["destination"]["node"].startswith("meraki:-2:vnet:")
    assert allowed["verdict"] == "allowed", allowed["summary"]
    request = allowed["request"]
    assert _item(request, "nat", "Azure public address")["text"].startswith(f"{_AZURE_VM} is the public address of")
    nsg = _item(request, "security_group", "Network security group nsg-web")
    assert (nsg["status"], nsg["text"]) == ("ok", "Allowed by rule AllowSqlFromCato (100).")

    # A remote user's bare-IP connection leaves from the PoP's shared address.
    unknown = tracer.trace("10.88.0.11", _AZURE_VM, **_DANA, **_SQL_PORT)
    nsg = _item(unknown["request"], "security_group", "Network security group nsg-web")
    assert nsg["status"] == "unknown"
    assert nsg["text"].startswith("The flow leaves Cato from the shared address of its PoP, which Cato does not report")

    # An allocated IP the group does not allow is denied by its default rule.
    _madison_rule(raw)["configuration"]["allocationIp"] = [_ref("aip-2", "NAT IP New York - 192.0.2.102")]
    blocked = _tracer(raw).trace("10.60.20.5", _AZURE_VM, **_MADISON, **_SQL_PORT)
    nsg = _item(blocked["request"], "security_group", "Network security group nsg-web")
    assert nsg["status"] == "blocked" and "DenyAllInBound" in nsg["text"]
    assert blocked["verdict"] == "blocked"


def test_a_gcp_external_ip_is_delivered_to_its_instance():
    from netcontrol.integrations.gcp.normalize import build_snapshot as build_gcp_snapshot
    from netcontrol.integrations.gcp.reachability import Reachability as GcpReachability
    from netcontrol.integrations.gcp.sample import build_sample as build_gcp_sample

    resources, connections = build_gcp_sample()
    snapshots = {3: build_cato_snapshot(_cato_raw()), -3: build_gcp_snapshot([_ACCOUNT], resources, connections)}
    nodes: dict = {}
    edges: list[dict] = []
    merge_meraki_into_graph(
        nodes, edges, list(snapshots.items()), host_node=lambda _id: None, resolve_external=lambda *_: None
    )
    graph = {"nodes": list(nodes.values()), "edges": edges}
    tracer = Tracer(graph, snapshots, {-3: GcpReachability(resources, connections)}, {}, [])
    result = tracer.trace("10.60.20.5", "203.0.113.21", **_MADISON, protocol="tcp", port=443)
    request = result["request"]
    assert _item(request, "route", "Internet")["text"] == "Crosses the internet to app-1 (203.0.113.21) in prod-vpc."
    assert _item(request, "nat", "GCP public address")["status"] == "ok"
    rules = _item(request, "security_group", "Firewall rules of VPC network prod-vpc")
    assert rules["status"] == "ok"
    assert result["verdict"] == "allowed", result["summary"]


def test_a_private_source_never_reaches_a_clouds_filters():
    """A snapshot from before the network rules (the Cloud's uplink NAT to an
    address that was not collected) leaves the private source untranslated:
    at the cloud it is an unknown public address, never the private one."""
    cato = build_cato_snapshot(_cato_raw())
    block = next(n for n in cato["nodes"] if n["id"] == "cato:cloud")["forwarding"]
    del block["egress_policy"]
    block["nat"] = [nat(1, "interface_pat", name="Cato public address", translated_src=["interface"])]
    result = _tracer(cato=cato).trace("10.88.0.11", _SQL, **_DANA, **_SQL_PORT)
    request = result["request"]
    crossing = _item(request, "nat", "Internet")
    assert crossing["status"] == "info" and "no NAT on the way translated 10.88.0.11" in crossing["text"]
    group = _item(request, "security_group", "Security groups of instance sql-public-1")
    assert group["status"] == "unknown" and "10.88.0.11, a private address, so whether" in group["text"]


def test_a_request_sent_out_of_the_device_directly_reaches_a_clouds_filters_with_an_unknown_source():
    """Lee's Split Tunnel rule sends the public SQL server's address out of
    his device, never into Cato: at the cloud the source is an unknown public
    address, never his VPN address, and the replies are not traced."""
    lee = {"source_node": "meraki:3:cato:user:9004"}
    result = _tracer().trace("10.88.0.14", _SQL, **lee, **_SQL_PORT)
    request = result["request"]
    assert request["hops"][0]["out"] == "Local network (direct)"
    assert [h["label"] for h in request["hops"]][:2] == ["Lee Park", "Internet"]
    crossing = _item(request, "nat", "Internet")
    assert crossing["status"] == "info" and "the device's local address" in crossing["text"]
    assert crossing["text"].endswith("From here on the source is an unknown public address.")
    group = _item(request, "security_group", "Security groups of instance sql-public-1")
    assert group["status"] == "unknown", group["text"]
    assert request["verdict"] == "unknown" and result["verdict"] == "unknown", request["summary"]
    assert result["reply"]["hops"] == [] and result["reply"]["summary"].startswith("Not traced: ")
    assert result["asymmetric"]["status"] == "unknown"
    past = [i["text"] for h in request["hops"][1:] for i in h["items"]]
    assert all("10.88.0.14" not in text for text in past), past


def test_a_device_placed_at_an_address_no_subnet_holds_reaches_a_clouds_filters_with_an_unknown_source():
    """Sam's Split Tunnel rule sends the public SQL server's address out of
    his device, which the client table places at a local address no collected
    subnet holds, behind Branch-Madison. No NAT on the way gives that address
    a public one the trace knows (a snapshot from before the network rules),
    so at the cloud the source is an unknown public address, never the local
    one, and the replies are not traced."""
    import json

    from netcontrol.integrations.meraki.subnets import subnet_index

    raw = _cato_raw()
    for key in ("users", "vpn_users", "vpn_user_details", "client_reports"):
        raw[key] = json.loads(json.dumps(raw[key]).replace('"198.51.100.12"', '"198.51.100.30"'))
    raw["global_ip_ranges"].append(
        {"id": "gr-8", "name": "Public-SQL", "description": "", "ipRange": None, "subnet": f"{_SQL}/32"}
    )
    raw["split_tunnel"]["rules"][0]["destination"] = {
        "application": [],
        "globalIpRange": [{"id": "gr-8", "name": "Public-SQL"}],
        "domain": [],
        "fqdn": [],
    }
    cato = build_cato_snapshot(raw)
    block = next(n for n in cato["nodes"] if n["id"] == "cato:cloud")["forwarding"]
    del block["egress_policy"]
    block["nat"] = [nat(1, "interface_pat", name="Cato public address", translated_src=["interface"])]
    sam = "meraki:3:cato:user:9002"
    placed = {"ip": "10.99.9.9", "vlan": None, "org_ref": 3, "network_id": "1002", "source": "Meraki"}
    tracer = _tracer(cato=cato, subnets=[{"org_ref": 3, **s} for s in subnet_index(cato)], placements={sam: placed})
    result = tracer.trace("10.88.0.12", _SQL, source_node=sam, **_SQL_PORT)
    request = result["request"]
    labels = [h["label"] for h in request["hops"]]
    assert request["hops"][0]["out"] == "Local network (direct)" and labels[:2] == ["Sam Okafor", "Branch-Madison"]
    assert "10.99.9.9 is in no collected subnet" in _item(request, "link", "Link to Branch-Madison")["text"]
    crossing = _item(request, "nat", "Internet")
    assert crossing["status"] == "info" and "no NAT on the way translated 10.99.9.9" in crossing["text"]
    assert crossing["text"].endswith("From here on the source is an unknown public address.")
    group = _item(request, "security_group", "Security groups of instance sql-public-1")
    assert group["status"] == "unknown" and "10.99.9.9, a private address, so whether" in group["text"]
    assert result["reply"]["hops"] == [] and result["reply"]["summary"].startswith("Not traced: ")
    assert result["asymmetric"]["status"] == "unknown"


_MANAGER = "203.0.113.95"  # fw-manager-1, an invented firewall manager (10.232.1.20)
_TYPED = "198.51.100.7"  # a public address typed as the source
_ASHBURN = "192.0.2.101"  # the Cato sample's Ashburn allocated IP
_OTHER = "198.51.100.200"  # an address no trace here comes from
_HTTPS = {"protocol": "tcp", "port": 443}
_SUBNET_GROUP = "Network security group nsg-subnet on subnet web"
_NIC_GROUP = "Network security group nsg-nic on interface fw-manager-1-nic0"
_MACHINE_LIST = "Access list on virtual machine fw-manager-1 itself"


def _manager_tracer(
    monkeypatch, subnet_source: str, nic_source: str, *, egress: tuple[tuple[str, str], ...] = ()
) -> Tracer:
    """A firewall manager with a public IP whose subnet and interface groups
    each let one source in on tcp/443. Madison's traffic to it leaves Cato
    from the Ashburn allocated IP, or from ``egress`` (id, name)."""
    west, prefix = azure_sample.WEST, f"{azure_sample.SUBSCRIPTION}:rg-west"

    def rows() -> tuple[list[dict], list[dict]]:
        resources, connections = azure_sample.build_sample()
        machine = f"{prefix}:fw-manager-1"
        resources.append(azure_sample._vm(machine, west, [("web", "10.232.1.20", _MANAGER)], region="westus2"))
        for name, source, subnets, nics in (
            ("nsg-subnet", subnet_source, [f"{west}/web"], []),
            ("nsg-nic", nic_source, [], [f"{machine}-nic0"]),
        ):
            rule = azure_sample._rule(f"Admins-{name}", 100, "inbound", "allow", "tcp", "443", source, "*")
            resources.append(azure_sample._nsg(f"{prefix}:{name}", [rule], subnets, nics, region="westus2"))
        return resources, connections

    monkeypatch.setitem(globals(), "_azure_rows", rows)
    raw = _cato_raw()
    _madison_rule(raw)["destination"]["ip"] = [_MANAGER]
    if egress:
        _madison_rule(raw)["configuration"]["allocationIp"] = [_ref(rid, name) for rid, name in egress]
    return _tracer(raw)


@pytest.mark.parametrize(
    ("source", "seen", "start"),
    [(_TYPED, _TYPED, {}), ("10.60.20.5", _ASHBURN, _MADISON)],
    ids=["typed public address", "cato user"],
)
@pytest.mark.parametrize("blocked_at", ["", "subnet", "nic"])
def test_an_azure_vm_by_its_public_address_names_what_decides(monkeypatch, source, seen, start, blocked_at):
    subnet_source = _OTHER if blocked_at == "subnet" else seen
    nic_source = _OTHER if blocked_at == "nic" else seen
    tracer = _manager_tracer(monkeypatch, subnet_source, nic_source)
    result = tracer.trace(source, _MANAGER, **start, **_HTTPS)
    request = result["request"]

    address = _item(request, "nat", "Source address Azure sees")
    assert address["text"].startswith(f"Azure sees the traffic come from {seen}:")
    assert "10.60.20.5" not in address["text"]

    for level, where, rule in (("subnet", _SUBNET_GROUP, "nsg-subnet"), ("nic", _NIC_GROUP, "nsg-nic")):
        group = _item(request, "security_group", where)
        expected = (
            ("blocked", "Denied by rule DenyAllInBound (65500).")
            if blocked_at == level
            else ("ok", f"Allowed by rule Admins-{rule} (100).")
        )
        assert (group["status"], group["text"]) == expected

    machine = _item(request, "note", _MACHINE_LIST)
    assert machine["status"] == "info" and machine["text"].startswith("Not collected")
    assert result["summary"].endswith(f"Not checked: {_MACHINE_LIST}.")
    assert result["verdict"] == ("blocked" if blocked_at else "allowed"), result["summary"]
    if blocked_at:
        where = _SUBNET_GROUP if blocked_at == "subnet" else _NIC_GROUP
        assert result["summary"].startswith(f"Blocked at apps-west-vnet, {where}")
        assert "DenyAllInBound" in result["summary"]


def test_an_unknown_egress_address_leaves_both_azure_groups_undecided(monkeypatch):
    result = _manager_tracer(monkeypatch, _ASHBURN, _ASHBURN).trace("10.88.0.11", _MANAGER, **_DANA, **_HTTPS)
    request = result["request"]
    address = _item(request, "nat", "Source address Azure sees")
    assert address["text"].endswith("so the public address Azure sees is not known.")
    assert "0.0.0.0" not in address["text"] and "10.88.0.11" not in address["text"]
    for where, rule in ((_SUBNET_GROUP, "Admins-nsg-subnet"), (_NIC_GROUP, "Admins-nsg-nic")):
        group = _item(request, "security_group", where)
        assert group["status"] == "unknown" and rule in group["text"]
    assert _item(request, "note", _MACHINE_LIST)
    assert result["verdict"] == "unknown"


def test_several_egress_addresses_are_all_named_as_the_source_azure_sees(monkeypatch):
    egress = (("aip-1", f"NAT IP Ashburn - {_ASHBURN}"), ("aip-2", "NAT IP New York - 192.0.2.102"))
    tracer = _manager_tracer(monkeypatch, "192.0.2.0/24", _ASHBURN, egress=egress)
    result = tracer.trace("10.60.20.5", _MANAGER, **_MADISON, **_HTTPS)
    address = _item(result["request"], "nat", "Source address Azure sees")
    assert address["text"].startswith(f"Azure sees the traffic come from one of {_ASHBURN}, 192.0.2.102:")
    assert _item(result["request"], "security_group", _SUBNET_GROUP)["status"] == "ok"
    assert _item(result["request"], "security_group", _NIC_GROUP)["status"] == "partial"


def test_an_azure_vm_by_its_private_address_says_nothing_of_a_public_source(monkeypatch):
    result = _manager_tracer(monkeypatch, _ASHBURN, _ASHBURN).trace("10.230.2.5", "10.232.1.20", **_HTTPS)
    wheres = [i["where"] for h in result["request"]["hops"] for i in h["items"]]
    assert "Source address Azure sees" not in wheres and _MACHINE_LIST not in wheres
