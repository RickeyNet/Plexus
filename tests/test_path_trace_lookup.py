"""What a looked-up name leads to: the addresses, the canonical name and the
collected cloud resource that owns the traced address."""

from __future__ import annotations

import asyncio
import json
import socket
from datetime import UTC, datetime

import pytest
from netcontrol import trace_compare
from netcontrol.integrations.azure.collect import dns_record_resource, dns_zone_resource
from netcontrol.integrations.azure.sample import build_sample as azure_sample
from netcontrol.integrations.gcp.collect import (
    external_vpn_gateway_resource,
    forwarding_rule_resource,
    ha_vpn_gateway_resource,
    network_resource,
    router_resource,
)
from netcontrol.routes import meraki_topology, past_paths

from test_path_trace_services import _INTERNET, _tracer

_NAME = "typed.example.com"
# The DNS name of the sample's application gateway.
_GATEWAY_NAME = "app.example.com"


def _azure():
    """The Azure sample as the database returns it: each row with its account."""
    resources, connections = azure_sample()
    account = {"account_name": "Production", "account_identifier": "sub-0001"}
    rows = [{**row, **account} for row in resources]
    # The sample's load balancer is internal: give it a public frontend.
    balancer = next(r for r in rows if r["resource_type"] == "load_balancer")
    meta = balancer.get("metadata") or json.loads(balancer["metadata_json"])
    balancer["metadata"] = {**meta, "public_ips": ["8.8.8.8"], "kind": "Load balancer"}
    return _tracer("azure", (rows, connections))


def _resolve(monkeypatch, addresses: list[str], canonical: str = "") -> None:
    """A resolver that answers ``addresses`` for any name, none: it fails."""

    async def getaddrinfo(self, host, port, **kwargs):
        assert kwargs["flags"] & socket.AI_CANONNAME
        if not addresses:
            raise socket.gaierror("not found")
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, canonical if i == 0 else "", (a, 0))
            for i, a in enumerate(addresses)
        ]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", getaddrinfo)


def _lookup(tracer, name: str = _NAME) -> dict:
    flow = meraki_topology.trace_flow(tracer, _INTERNET, None, destination_app=name)
    result, _address = asyncio.run(flow)
    return result["lookup"]


def _public_of(tracer, resource_type: str) -> tuple[str, dict]:
    """A public address of the Azure sample held by a ``resource_type``."""
    for row in tracer.clouds[-2].engine.resources():
        meta = row["meta"]
        if row["resource_type"] == resource_type:
            public = [a for a in [meta.get("public_ip"), *(meta.get("public_ips") or [])] if a]
            if public:
                return public[0], row
    raise AssertionError(f"the sample has no public {resource_type}")


@pytest.mark.parametrize(
    ("resource_type", "kind"),
    [("vm", "Virtual machine"), ("load_balancer", "Load balancer"), ("azure_firewall", "Azure Firewall")],
)
def test_the_resource_that_owns_the_address_is_named(monkeypatch, resource_type, kind):
    tracer = _azure()
    address, row = _public_of(tracer, resource_type)
    _resolve(monkeypatch, [address, "198.51.100.77"], "edge.example.net.")
    found = _lookup(tracer)
    assert found["addresses"] == [address, "198.51.100.77"] and found["address"] == address
    assert found["canonical_name"] == "edge.example.net" and found["note"] == ""
    [owner] = found["owners"]
    assert owner["name"] == row["name"] and owner["kind"].lower() == kind.lower()
    assert owner["network"] and owner["account_term"] == "subscription"
    assert (owner["account"], owner["account_id"]) == ("Production", "sub-0001")


def test_every_resource_holding_the_address_is_named(monkeypatch):
    """A GCP load balancer serving HTTP and HTTPS is two forwarding rules on one address."""
    rules = [
        forwarding_rule_resource(
            {
                "name": name,
                "IPAddress": "8.8.4.4",
                "IPProtocol": "TCP",
                "portRange": ports,
                "loadBalancingScheme": "EXTERNAL_MANAGED",
            },
            "sample-project",
        )
        for name, ports in (("web-https", "443-443"), ("web-http", "80-80"))
    ]
    _resolve(monkeypatch, ["8.8.4.4"])
    found = _lookup(_tracer("gcp", (rules, [])))
    assert sorted(o["name"] for o in found["owners"]) == ["web-http", "web-https"]
    assert found["note"] == ""


def test_the_far_end_of_a_vpn_does_not_own_its_address(monkeypatch):
    """GCP notes the address of an on-premises gateway, which is not a cloud resource."""
    peer = external_vpn_gateway_resource(
        {"name": "branch-edge", "interfaces": [{"id": 0, "ipAddress": "8.8.4.4"}]}, "sample-project"
    )
    _resolve(monkeypatch, ["8.8.4.4"])
    found = _lookup(_tracer("gcp", ([peer], [])))
    assert found["owners"] == []
    assert found["note"].startswith("No collected cloud resource owns 8.8.4.4.")


@pytest.mark.parametrize(
    ("holder", "kind"),
    [
        (
            ha_vpn_gateway_resource(
                {
                    "name": "edge",
                    "region": "us-east1",
                    "network": "projects/sample-project/global/networks/hub",
                    "vpnInterfaces": [{"id": 0, "ipAddress": "8.8.8.8"}],
                },
                "sample-project",
            ),
            "HA VPN gateway",
        ),
        (
            router_resource(
                {
                    "name": "edge",
                    "region": "us-east1",
                    "network": "projects/sample-project/global/networks/hub",
                    "nats": [{"name": "nat"}],
                },
                "sample-project",
                {"natStatus": [{"name": "nat", "autoAllocatedNatIps": ["8.8.8.8"]}]},
            ),
            "Cloud Router",
        ),
    ],
)
def test_a_gcp_gateway_is_named_with_its_network(monkeypatch, holder, kind):
    hub = network_resource({"name": "hub"}, "sample-project")
    _resolve(monkeypatch, ["8.8.8.8"])
    found = _lookup(_tracer("gcp", ([hub, holder], [])))
    [owner] = found["owners"]
    assert (owner["kind"], owner["name"], owner["network"]) == (kind, "edge", "hub")
    assert owner["account_term"] == "project" and found["note"] == ""


def test_a_public_address_nothing_owns_says_so_with_the_likely_reasons(monkeypatch):
    # 8.8.4.4 stands for any public address no collected resource has.
    _resolve(monkeypatch, ["8.8.4.4"], _NAME)
    found = _lookup(_azure())
    assert found["owners"] == [] and found["canonical_name"] is None
    assert found["note"].startswith("No collected cloud resource owns 8.8.4.4.")
    for reason in ("account that is not collected", "DNS record is old", "public IP was released"):
        assert reason in found["note"]


def test_a_service_with_the_name_owns_an_address_it_was_collected_without(monkeypatch):
    _resolve(monkeypatch, ["8.8.4.4"])
    found = _lookup(_azure(), _GATEWAY_NAME)
    assert [o["kind"] for o in found["owners"]] == ["Application gateway"] and found["note"] == ""


def test_rotating_addresses_are_the_same_run_of_a_saved_path(monkeypatch):
    tracer = _azure()
    prints = set()
    for addresses in (["8.8.4.4", "8.8.8.8"], ["1.1.1.1"], ["9.9.9.9", "8.8.4.4"]):
        _resolve(monkeypatch, addresses)
        result, _address = asyncio.run(meraki_topology.trace_flow(tracer, _INTERNET, None, destination_app=_NAME))
        assert result["lookup"]["addresses"] == addresses
        prints.add(trace_compare.fingerprint(result))
    assert len(prints) == 1


def test_a_trace_of_the_past_says_nothing_of_who_owns_the_address(monkeypatch):
    _resolve(monkeypatch, ["8.8.4.4"])
    flow = meraki_topology.trace_flow(_tracer("azure", ([], [])), _INTERNET, None, destination_app=_NAME)
    result, _address = asyncio.run(flow)
    past = past_paths.PastMap(as_of=datetime(2026, 1, 2, tzinfo=UTC), make_tracer=_azure)
    found = past.describe(result)["lookup"]
    assert (found["addresses"], found["owners"], found["note"], found["dns"]) == (["8.8.4.4"], [], "", None)


def test_a_failed_lookup_says_so(monkeypatch):
    _resolve(monkeypatch, [])
    found = _lookup(_azure())
    assert found == {
        "name": _NAME,
        "addresses": [],
        "canonical_name": None,
        "address": None,
        "owners": [],
        "note": f"{_NAME} could not be looked up.",
        "dns": {"records": [], "warnings": [], "notes": [_outside(_NAME)]},
    }


def _outside(name: str) -> str:
    return f"The DNS record for {name} is managed outside the collected Azure zones."


def _record(zone_name: str, name: str, record_type: str, value: str = "", *, private: bool = False, alias: str = ""):
    """A collected record set of an Azure DNS zone."""
    kind = "privateDnsZones" if private else "dnsZones"
    zone_id = f"/subscriptions/sub-0001/resourceGroups/net/providers/Microsoft.Network/{kind}/{zone_name}"
    zone = dns_zone_resource({"id": zone_id, "name": zone_name}, "sub-0001", private=private)
    record = {"name": name, "type": f"Microsoft.Network/{kind}/{record_type}"}
    if value and record_type == "CNAME":
        record["cname_record"] = {"cname": value}
    elif value:
        record["a_records"] = [{"ipv4_address": value}]
    if alias:
        record["target_resource"] = {"id": alias}
    return dns_record_resource(record, zone)


def _dns(monkeypatch, records: list, addresses: list[str], name: str = _NAME) -> dict:
    _resolve(monkeypatch, addresses)
    rows = [{**r, "account_name": "Production", "account_identifier": "sub-0001"} for r in records]
    return _lookup(_tracer("azure", (rows, [])), name)["dns"]


def test_the_azure_record_that_sets_the_name_is_named(monkeypatch):
    found = _dns(monkeypatch, [_record("example.com", "typed", "A", "8.8.4.4")], ["8.8.4.4"])
    assert found == {
        "records": [
            {
                "name": _NAME,
                "record": "typed",
                "type": "A",
                "values": ["8.8.4.4"],
                "alias": False,
                "zone": "example.com",
                "private": False,
                "subscription": "Production",
                "subscription_id": "sub-0001",
            }
        ],
        "warnings": [],
        "notes": [],
    }


def test_a_cname_is_followed_into_another_collected_zone(monkeypatch):
    records = [
        _record("example.com", "typed", "CNAME", "Edge.example.net."),
        _record("example.net", "edge", "A", "8.8.4.4", private=True),
    ]
    found = _dns(monkeypatch, records, ["8.8.4.4"])
    assert [(r["name"], r["type"], r["zone"]) for r in found["records"]] == [
        (_NAME, "CNAME", "example.com"),
        ("edge.example.net", "A", "example.net"),
    ]
    assert found["warnings"] == [] and found["notes"] == []


def test_a_cname_that_leaves_the_collected_zones_says_so(monkeypatch):
    found = _dns(monkeypatch, [_record("example.com", "typed", "CNAME", "edge.example.org")], ["8.8.4.4"])
    assert [r["values"] for r in found["records"]] == [["edge.example.org"]]
    assert found["notes"] == [_outside("edge.example.org")] and found["warnings"] == []


def test_cnames_that_point_at_each_other_stop(monkeypatch):
    records = [
        _record("example.com", "typed", "CNAME", "other.example.com"),
        _record("example.com", "other", "CNAME", _NAME),
    ]
    found = _dns(monkeypatch, records, ["8.8.4.4"])
    assert [r["record"] for r in found["records"]] == ["typed", "other"] and found["notes"] == []


def test_a_record_that_points_elsewhere_than_the_lookup_is_warned_about(monkeypatch):
    found = _dns(monkeypatch, [_record("example.com", "typed", "A", "8.8.8.8")], ["8.8.4.4"])
    assert found["warnings"] == [
        f"The A record typed in zone example.com points at 8.8.8.8, but the lookup of {_NAME} gave 8.8.4.4."
    ]


def test_a_failed_lookup_still_names_the_record(monkeypatch):
    found = _dns(monkeypatch, [_record("example.com", "typed", "A", "10.0.0.4", private=True)], [])
    assert [r["private"] for r in found["records"]] == [True] and found["warnings"] == []


def test_a_wildcard_record_sets_a_name_without_its_own(monkeypatch):
    records = [_record("example.com", "*", "A", "8.8.4.4"), _record("example.com", "www", "A", "8.8.8.8")]
    found = _dns(monkeypatch, records, ["8.8.4.4"])
    assert [r["record"] for r in found["records"]] == ["*"] and found["warnings"] == []


def test_an_alias_record_names_its_resource_and_is_not_compared(monkeypatch):
    alias = "/subscriptions/sub-0001/resourceGroups/net/providers/Microsoft.Network/publicIPAddresses/edge-ip"
    found = _dns(monkeypatch, [_record("example.com", "typed", "A", alias=alias)], ["8.8.4.4"])
    assert [(r["alias"], r["values"]) for r in found["records"]] == [(True, ["edge-ip"])]
    assert found["warnings"] == []


def test_a_name_no_collected_zone_holds_is_managed_outside_them(monkeypatch):
    found = _dns(monkeypatch, [_record("example.net", "typed", "A", "8.8.4.4")], ["8.8.4.4"])
    assert found == {"records": [], "warnings": [], "notes": [_outside(_NAME)]}


def test_without_an_azure_cloud_nothing_is_said_of_azure_zones(monkeypatch):
    _resolve(monkeypatch, ["8.8.4.4"])
    assert _lookup(_tracer("gcp", ([], [])))["dns"] is None
