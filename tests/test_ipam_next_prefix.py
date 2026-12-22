"""The next free subnet (``GET``/``POST /api/ipam/next-prefix`` in
``netcontrol.routes.ipam_model``): the pure block finder
``netcontrol.prefix_index.free_prefixes``; which subnets take space (every
source IPAM knows, ``routes.db.ipam.list_ipam_known_subnets``; a parent's
VRF and namespace, an aggregate's every VRF); agreement with aggregate
usage; errors; defining a block through the Define Subnet path; the lock
that keeps two calls from defining the same block; access."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
from types import SimpleNamespace

import netcontrol.app as app_module
import netcontrol.routes.ipam as ipam_routes
import netcontrol.routes.ipam_model as ipam_model_routes
import pytest
import routes.database as db
from fastapi import HTTPException
from netcontrol.prefix_index import free_prefixes
from starlette.testclient import TestClient

from mcp_helpers import CsrfClient, admin_client, scope_rule_client, user_client

API = "/api/ipam"
NEXT = f"{API}/next-prefix"


def _n(text: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    return ipaddress.ip_network(text)


def _free(parent: str, occupied: list[str], length: int, count: int = 1) -> list[str]:
    return [str(b) for b in free_prefixes(_n(parent), [_n(o) for o in occupied], length, count)]


# ── The block finder ─────────────────────────────────────────────────────────


def test_blocks_are_aligned_to_their_length():
    # The gap after 198.51.100.0/29 starts at .8, but a /26 starts at a
    # multiple of 64 and a /28 at a multiple of 16.
    assert _free("198.51.100.0/24", ["198.51.100.0/29"], 26, 4) == [
        "198.51.100.64/26",
        "198.51.100.128/26",
        "198.51.100.192/26",
    ]
    assert _free("198.51.100.0/24", ["198.51.100.0/29"], 28, 2) == ["198.51.100.16/28", "198.51.100.32/28"]
    assert _free("198.51.100.0/24", ["198.51.100.0/29"], 29, 2) == ["198.51.100.8/29", "198.51.100.16/29"]
    # A block as long as the parent is the parent, when nothing is in it.
    assert _free("192.0.2.0/24", [], 24) == ["192.0.2.0/24"]
    assert _free("192.0.2.0/24", [], 32, 2) == ["192.0.2.0/32", "192.0.2.1/32"]


def test_ipv6_without_enumerating_the_blocks():
    parent = "2001:db8::/32"
    assert _free(parent, ["2001:db8::/64", "2001:db8:0:1::/64"], 64, 2) == ["2001:db8:0:2::/64", "2001:db8:0:3::/64"]
    assert _free(parent, ["2001:db8::/48"], 48) == ["2001:db8:1::/48"]
    # 2^32 /64s, all but the last taken by 2^16 /48s: the walk sees one gap.
    taken = [f"2001:db8:{i:x}::/48" for i in range(0xFFFF)] + ["2001:db8:ffff::/49"]
    assert _free(parent, taken, 64) == ["2001:db8:ffff:8000::/64"]
    # A /128 in an IPv6 parent.
    assert _free("2001:db8::/126", ["2001:db8::/127"], 128, 4) == ["2001:db8::2/128", "2001:db8::3/128"]


def test_full_parent_and_a_covering_block_leave_nothing():
    assert _free("192.0.2.0/24", ["192.0.2.0/25", "192.0.2.128/25"], 26, 4) == []
    assert _free("192.0.2.0/24", ["192.0.2.0/24"], 30) == []
    # A larger range that holds the whole parent.
    assert _free("192.0.2.0/25", ["192.0.2.0/24"], 28) == []
    # A free /27 is no free /26.
    assert _free("192.0.2.0/24", ["192.0.2.0/26", "192.0.2.64/27", "192.0.2.128/25"], 26) == []
    assert _free("192.0.2.0/24", ["192.0.2.0/26", "192.0.2.64/27", "192.0.2.128/25"], 27) == ["192.0.2.96/27"]


def test_overlapping_and_foreign_occupied_ranges():
    occupied = [
        "198.51.100.0/25",
        "198.51.100.0/26",  # inside the /25
        "198.51.100.0/25",  # listed twice
        "198.51.100.200/29",
        "203.0.113.0/24",  # outside the parent
        "2001:db8::/32",  # the other IP version
    ]
    assert _free("198.51.100.0/24", occupied, 26, 4) == ["198.51.100.128/26"]
    assert _free("198.51.100.0/24", occupied, 29, 32) == [
        *(f"198.51.100.{n}/29" for n in range(128, 200, 8)),
        *(f"198.51.100.{n}/29" for n in range(208, 256, 8)),
    ]


def test_count_larger_than_what_is_free():
    assert _free("192.0.2.0/24", ["192.0.2.0/25"], 26, 32) == ["192.0.2.128/26", "192.0.2.192/26"]
    assert _free("192.0.2.0/24", [], 25, 32) == ["192.0.2.0/25", "192.0.2.128/25"]
    assert _free("192.0.2.0/24", [], 26, 0) == []


def test_a_length_that_does_not_fit_is_refused():
    for length in (23, 33):
        with pytest.raises(ValueError):
            free_prefixes(_n("192.0.2.0/24"), [], length)
    with pytest.raises(ValueError):
        free_prefixes(_n("2001:db8::/32"), [], 129)


# ── The API ──────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


@pytest.fixture
def topology(monkeypatch) -> list[dict]:
    """The topology subnet rows IPAM reads (``ipam_subnets``), as a list the
    test fills."""
    rows: list[dict] = []

    async def fake() -> list[dict]:
        return list(rows)

    monkeypatch.setattr(ipam_model_routes, "topology_subnets", fake)
    # The subnet drill-down and the overview read them through the IPAM routes.
    monkeypatch.setattr(ipam_routes, "topology_subnets", fake)
    return rows


def _ok(resp, status: int = 200) -> dict:
    assert resp.status_code == status, resp.text
    return resp.json()


def _err(resp, status: int) -> str:
    assert resp.status_code == status, resp.text
    error = resp.json()["error"]
    return str(error.get("message") or error)


def _sql(*statements: tuple[str, tuple]) -> None:
    async def run() -> None:
        conn = await db.get_db()
        try:
            for sql, params in statements:
                await conn.execute(sql, params)
            await conn.commit()
        finally:
            await conn.close()

    asyncio.run(run())


def _interface(network: str, vrf: str = "", host_id: int = 501) -> None:
    """A device interface address in ``network`` (an on-prem subnet)."""
    first = str(next(ipaddress.ip_network(network).hosts()))
    _sql(
        ("INSERT INTO inventory_groups (name) VALUES (?) ON CONFLICT DO NOTHING", ("Next prefix core",)),
        (
            """INSERT INTO hosts (id, group_id, hostname, ip_address, status)
               SELECT ?, id, ?, ?, 'online' FROM inventory_groups WHERE name = ? ON CONFLICT DO NOTHING""",
            (host_id, f"core-sw-{host_id}", f"192.0.2.{host_id - 400}", "Next prefix core"),
        ),
        (
            """INSERT INTO interface_addresses
               (host_id, interface, interface_key, address, prefix_length, network, vrf_name, role, protocol, svi_vid)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'primary', 'ipv4', 0)""",
            (host_id, f"Vlan{host_id}", f"vlan{host_id}", first, _n(network).prefixlen, network, vrf),
        ),
    )


def _cloud(cidr: str, kind: str = "vpc", **metadata) -> None:
    """A cloud network or subnet on ``cidr``; ``metadata`` as discovery
    stores it (the other ranges it holds)."""
    _sql(
        (
            "INSERT INTO cloud_accounts (id, provider, name, account_identifier, enabled) "
            "VALUES (7, 'aws', 'Lab AWS', '000000000000', 1) ON CONFLICT DO NOTHING",
            (),
        ),
        (
            """INSERT INTO cloud_resources (account_id, provider, resource_uid, resource_type, name, region, cidr, metadata_json)
               VALUES (7, 'aws', ?, ?, ?, 'us-east-1', ?, ?)""",
            (f"{kind}-{cidr}", kind, f"lab-{kind}", cidr, json.dumps(metadata)),
        ),
    )


def _external(subnet: str, vrf: str = "") -> None:
    async def run() -> None:
        source = await db.create_ipam_source(
            provider="netbox", name="NetBox lab", base_url="https://netbox.example.com"
        )
        if source is None:
            source = next(s for s in await db.list_ipam_sources() if s["name"] == "NetBox lab")
        await db.create_ipam_prefix(source_id=source["id"], subnet=subnet, vrf=vrf)

    asyncio.run(run())


def _define(admin: CsrfClient, subnet: str, **extra) -> dict:
    return _ok(admin.post(f"{API}/prefixes", json={"subnet": subnet, **extra}), 201)["prefix"]


def _next(client: CsrfClient, **params) -> list[str]:
    return _ok(client.get(NEXT, params=params))["prefixes"]


def test_every_known_subnet_of_the_vrf_takes_space_in_a_parent(admin, topology):
    # The parent is itself a subnet: it is where the blocks come from.
    _define(admin, "198.51.100.0/24", description="Site block")
    _define(admin, "198.51.100.0/27")
    _interface("198.51.100.64/27")  # on-prem
    topology.append({"cidr": "198.51.100.96/28", "kind": "vlan", "provider": "meraki", "org_ref": "o1"})
    # The range a VLAN is advertised into the VPN as (VPN NAT) is in use too.
    topology.append({"cidr": "198.51.100.112/28", "kind": "vpn_nat", "provider": "meraki", "org_ref": "o1"})
    _external("198.51.100.128/27")  # NetBox
    _cloud("198.51.100.160/28", "subnet")  # a cloud subnet
    _define(admin, "198.51.100.192/26", vrf="RED")  # another VRF: no block
    _interface("198.51.100.224/27", vrf="RED", host_id=502)

    answer = _ok(admin.get(NEXT, params={"parent": "198.51.100.0/24", "length": 28, "count": 32}))
    assert answer == {
        "parent": "198.51.100.0/24",
        "aggregate_id": None,
        "length": 28,
        "vrf": "",
        "namespace_id": 1,
        "prefixes": ["198.51.100.32/28", "198.51.100.48/28", "198.51.100.176/28"]
        + [f"198.51.100.{n}/28" for n in range(192, 256, 16)],
    }
    assert _next(admin, parent="198.51.100.0/24", length=26) == ["198.51.100.192/26"]
    # In VRF RED only RED's subnets take space.
    assert _next(admin, parent="198.51.100.0/24", length=26, vrf="RED", count=4) == [
        "198.51.100.0/26",
        "198.51.100.64/26",
        "198.51.100.128/26",
    ]
    # A /32 interface address is no subnet; a bigger subnet holding the parent leaves it free.
    _interface("203.0.113.1/32", host_id=503)
    _cloud("203.0.113.0/24")
    assert _next(admin, parent="203.0.113.0/25", length=30) == ["203.0.113.0/30"]


def test_every_range_of_a_cloud_network_takes_space(admin, topology):
    """Not only the first range: the secondary ranges of a GCP subnet (the
    pod range of a GKE cluster), the secondary and IPv6 blocks of an AWS VPC
    and the IPv6 range of a subnet are in use too."""
    _cloud(
        "198.51.100.0/26",
        "subnet",
        secondary_ranges=[{"name": "pods", "cidr": "198.51.100.128/25"}],
        ipv6_cidr="2001:db8:0:10::/64",
    )
    _cloud("203.0.113.0/26", cidr_blocks=["203.0.113.0/26", "203.0.113.64/26"], ipv6_cidr_blocks=["2001:db8:1::/56"])
    assert _next(admin, parent="198.51.100.0/24", length=26, count=4) == ["198.51.100.64/26"]
    assert _next(admin, parent="203.0.113.0/24", length=26, count=4) == ["203.0.113.128/26", "203.0.113.192/26"]
    assert _next(admin, parent="2001:db8:0:10::/63", length=64, count=4) == ["2001:db8:0:11::/64"]
    assert _next(admin, parent="2001:db8:1::/55", length=56, count=4) == ["2001:db8:1:100::/56"]


def test_a_namespace_has_its_own_space(admin, topology):
    lab = _ok(admin.post(f"{API}/namespaces", json={"name": "Lab"}), 201)
    _define(admin, "192.0.2.0/25", namespace_id=lab["id"])
    _define(admin, "192.0.2.128/26")
    assert _next(admin, parent="192.0.2.0/24", length=26, count=4) == [
        "192.0.2.0/26",
        "192.0.2.64/26",
        "192.0.2.192/26",
    ]
    in_lab = _ok(
        admin.get(NEXT, params={"parent": "192.0.2.0/24", "length": 26, "count": 4, "namespace_id": lab["id"]})
    )
    assert (in_lab["namespace_id"], in_lab["prefixes"]) == (lab["id"], ["192.0.2.128/26", "192.0.2.192/26"])
    # A VRF's record decides the namespace of its subnets.
    _ok(admin.post(f"{API}/vrfs", json={"name": "LABNET", "namespace_id": lab["id"]}), 201)
    assert (
        _ok(admin.get(NEXT, params={"parent": "192.0.2.0/24", "length": 26, "vrf": "LABNET"}))["namespace_id"]
        == lab["id"]
    )
    clash = admin.get(NEXT, params={"parent": "192.0.2.0/24", "length": 26, "vrf": "LABNET", "namespace_id": 1})
    assert clash.status_code == 422 and "another namespace" in clash.text
    assert admin.get(NEXT, params={"parent": "192.0.2.0/24", "length": 26, "namespace_id": 999}).status_code == 400


def test_an_aggregate_agrees_with_its_usage(admin, topology):
    rir = _ok(admin.post(f"{API}/rirs", json={"name": "RFC 5737", "is_private": True}), 201)
    agg = _ok(admin.post(f"{API}/aggregates", json={"prefix": "198.51.100.0/24", "rir_id": rir["id"]}), 201)
    _define(admin, "198.51.100.0/26")
    _define(admin, "198.51.100.64/26", vrf="RED")  # any VRF takes space in an aggregate
    _interface("198.51.100.128/27")
    topology.append({"cidr": "198.51.100.192/28", "kind": "lan", "provider": "meraki", "org_ref": "o1"})

    row = next(a for a in _ok(admin.get(f"{API}/aggregates"))["aggregates"] if a["id"] == agg["id"])
    # Before, only the two Plexus prefixes counted (128 addresses, 50%).
    assert (row["prefix_count"], row["used_addresses"], row["utilization_pct"]) == (4, 176, 68.8)
    detail = _ok(admin.get(f"{API}/aggregates/{agg['id']}"))
    assert (detail["prefix_count"], detail["used_addresses"]) == (4, 176)
    assert {p["subnet"] for p in detail["prefixes"]} == {"198.51.100.0/26", "198.51.100.64/26"}
    drill = _ok(admin.get(f"{API}/subnets/198.51.100.0/26"))
    assert drill["aggregate"]["used_addresses"] == 176
    containing = _ok(admin.get(f"{API}/aggregates/containing", params={"subnet": "198.51.100.0/26"}))
    assert containing["aggregate"]["used_addresses"] == 176

    answer = _ok(admin.get(NEXT, params={"aggregate_id": agg["id"], "length": 28, "count": 32}))
    assert (answer["parent"], answer["aggregate_id"]) == ("198.51.100.0/24", agg["id"])
    free = answer["prefixes"]
    assert free == [
        "198.51.100.160/28",
        "198.51.100.176/28",
        "198.51.100.208/28",
        "198.51.100.224/28",
        "198.51.100.240/28",
    ]
    # The free blocks are exactly the addresses usage does not count.
    assert sum(_n(b).num_addresses for b in free) == row["total_addresses"] - row["used_addresses"]
    # No /26 is left: an empty list, not an error.
    assert _next(admin, aggregate_id=agg["id"], length=26) == []
    # A subnet as large as the aggregate uses all of it.
    _define(
        admin, "198.51.100.0/24", namespace_id=_ok(admin.post(f"{API}/namespaces", json={"name": "Lab"}), 201)["id"]
    )
    assert _next(admin, aggregate_id=agg["id"], length=28) == []
    row = next(a for a in _ok(admin.get(f"{API}/aggregates"))["aggregates"] if a["id"] == agg["id"])
    assert row["utilization_pct"] == 100.0


def test_bad_lookups(admin, topology):
    cases = [
        ({"parent": "not-a-prefix", "length": 26}, 400, "CIDR"),
        ({"parent": "192.0.2.7/24", "length": 26}, 400, "did you mean 192.0.2.0/24"),
        ({"parent": "192.0.2.0/24", "length": 24}, 400, "from 25 to 32"),
        ({"parent": "192.0.2.0/24", "length": 20}, 400, "from 25 to 32"),
        ({"parent": "192.0.2.0/24", "length": 64}, 400, "IPv4"),
        ({"parent": "2001:db8::/32", "length": 129}, 400, "from 33 to 128"),
        ({"parent": "192.0.2.1", "length": 32}, 400, "one address"),
        ({"length": 26}, 400, "Give a parent prefix or an aggregate_id."),
        ({"parent": "192.0.2.0/24", "aggregate_id": 1, "length": 26}, 400, "not both"),
        ({"aggregate_id": 999, "length": 26}, 404, "Aggregate not found"),
        ({"parent": "192.0.2.0/24", "length": 26, "count": 0}, 422, ""),
        ({"parent": "192.0.2.0/24", "length": 26, "count": 33}, 422, ""),
    ]
    for params, status, text in cases:
        resp = admin.get(NEXT, params=params)
        assert resp.status_code == status, (params, resp.text)
        assert text in resp.text, (params, resp.text)
    bad = admin.get(NEXT, params={"parent": "192.0.2.0/24", "length": 64}).json()
    assert "length" in bad["detail"]["fields"]
    # A full parent answers an empty list.
    _define(admin, "192.0.2.0/25")
    _define(admin, "192.0.2.128/25")
    assert _next(admin, parent="192.0.2.0/24", length=30) == []


def test_admin_defines_the_next_free_block(admin, topology):
    lab = _ok(admin.post(f"{API}/namespaces", json={"name": "Lab"}), 201)
    _define(admin, "198.51.100.0/26")
    body = {"parent": "198.51.100.0/24", "length": 26, "description": "App servers"}
    made = _ok(admin.post(NEXT, json=body), 201)
    assert (made["parent"], made["length"], made["vrf"], made["namespace_id"]) == ("198.51.100.0/24", 26, "", 1)
    prefix = made["prefix"]
    assert (prefix["subnet"], prefix["description"], prefix["vrf"]) == ("198.51.100.64/26", "App servers", "")
    # It is a Plexus subnet like one from + Define Subnet.
    assert (
        "Plexus"
        in next(s for s in _ok(admin.get(f"{API}/overview"))["subnets"] if s["subnet"] == "198.51.100.64/26")["used_by"]
    )
    assert _next(admin, parent="198.51.100.0/24", length=26) == ["198.51.100.128/26"]
    # A VRF and namespace go to the Define Subnet path; the namespace scopes the search.
    in_lab = _ok(admin.post(NEXT, json={**body, "vrf": " BLUE ", "namespace_id": lab["id"]}), 201)
    assert (in_lab["prefix"]["subnet"], in_lab["prefix"]["vrf"], in_lab["prefix"]["namespace_id"]) == (
        "198.51.100.0/26",
        "BLUE",
        lab["id"],
    )
    vrfs = {v["name"]: v for v in _ok(admin.get(f"{API}/vrfs"))["vrfs"]}
    assert vrfs["BLUE"]["namespace_id"] == lab["id"]
    # In an aggregate.
    rir = _ok(admin.post(f"{API}/rirs", json={"name": "RFC 5737"}), 201)
    agg = _ok(admin.post(f"{API}/aggregates", json={"prefix": "203.0.113.0/24", "rir_id": rir["id"]}), 201)
    by_agg = _ok(admin.post(NEXT, json={"aggregate_id": agg["id"], "length": 25, "tenant_id": None}), 201)
    assert (by_agg["aggregate_id"], by_agg["prefix"]["subnet"]) == (agg["id"], "203.0.113.0/25")
    _ok(admin.post(NEXT, json={"aggregate_id": agg["id"], "length": 25}), 201)
    assert _err(admin.post(NEXT, json={"aggregate_id": agg["id"], "length": 25}), 409) == (
        "No free /25 is left in 203.0.113.0/24."
    )
    # The lookup's errors, and the Define Subnet rules (an unknown tenant).
    assert admin.post(NEXT, json={"parent": "203.0.113.0/24", "length": 8}).status_code == 400
    assert admin.post(NEXT, json={"aggregate_id": 999, "length": 26}).status_code == 404
    assert admin.post(NEXT, json={"parent": "192.0.2.0/24", "length": 26, "tenant_id": 999}).status_code == 400
    assert admin.post(NEXT, json={"parent": "192.0.2.0/24", "length": 26, "extra": 1}).status_code == 422

    events = asyncio.run(db.get_audit_events(limit=50, category="ipam_model"))
    defined = [e for e in events if e["action"] == "next_prefix_define"]
    assert len(defined) == 4
    assert any("subnet=198.51.100.64/26 parent=198.51.100.0/24" in e["detail"] for e in defined)


def _call(body: dict):
    request = SimpleNamespace(state=SimpleNamespace(), cookies={})
    return ipam_model_routes.define_next_prefix(ipam_model_routes.NextPrefixBody(**body), request)


async def _two_at_once(body: dict) -> list:
    return await asyncio.gather(_call(body), _call(body), return_exceptions=True)


def test_two_calls_at_once_never_get_the_same_block(admin, topology, monkeypatch):
    body = {"parent": "192.0.2.0/24", "length": 26}

    monkeypatch.setattr(ipam_model_routes, "_next_prefix_lock", asyncio.Lock())
    results = asyncio.run(_two_at_once(body))
    assert sorted(r["prefix"]["subnet"] for r in results) == ["192.0.2.0/26", "192.0.2.64/26"]

    # Without the lock both find the same block and the second is refused.
    # Make both requests pass the duplicate check before either inserts.
    insert_barrier = asyncio.Barrier(2)
    create_prefix = db.create_ipam_prefix

    async def concurrent_insert(**kwargs):
        await asyncio.wait_for(insert_barrier.wait(), timeout=30)
        return await create_prefix(**kwargs)

    monkeypatch.setattr(db, "create_ipam_prefix", concurrent_insert)
    monkeypatch.setattr(ipam_model_routes, "_next_prefix_lock", contextlib.nullcontext())
    results = asyncio.run(_two_at_once(body))
    refused = [r for r in results if isinstance(r, HTTPException)]
    assert [r.status_code for r in refused] == [409]
    assert [r["prefix"]["subnet"] for r in results if isinstance(r, dict)] == ["192.0.2.128/26"]


def test_readers_see_the_suggestion_and_only_admins_define(admin, topology):
    rir = _ok(admin.post(f"{API}/rirs", json={"name": "RFC 5737"}), 201)
    t_a = _ok(admin.post("/api/organization/tenants", json={"name": "east-co"}), 201)["id"]
    t_b = _ok(admin.post("/api/organization/tenants", json={"name": "west-co"}), 201)["id"]
    agg_a = _ok(
        admin.post(f"{API}/aggregates", json={"prefix": "198.51.100.0/24", "rir_id": rir["id"], "tenant_id": t_a}), 201
    )
    agg_b = _ok(
        admin.post(f"{API}/aggregates", json={"prefix": "203.0.113.0/24", "rir_id": rir["id"], "tenant_id": t_b}), 201
    )
    # A prefix of the other tenant still takes space.
    _define(admin, "198.51.100.0/25", tenant_id=t_b)
    params = {"parent": "198.51.100.0/24", "length": 25}

    anon = TestClient(app_module.app, raise_server_exceptions=False)
    assert anon.get(NEXT, params=params).status_code == 401
    plain = user_client(admin, "plain-user")
    assert plain.get(NEXT, params=params).status_code == 403
    reader = user_client(admin, "ipam-user", features=["ipam"])
    assert _next(reader, **params) == ["198.51.100.128/25"]
    assert reader.post(NEXT, json=params).status_code == 403

    scoped = scope_rule_client(admin, "east-reader", [{"model": "aggregate", "attribute": "tenant", "value_id": t_a}])
    assert _next(scoped, aggregate_id=agg_a["id"], length=25) == ["198.51.100.128/25"]
    assert scoped.get(NEXT, params={"aggregate_id": agg_b["id"], "length": 25}).status_code == 404
    assert scoped.post(NEXT, json={"aggregate_id": agg_a["id"], "length": 25}).status_code == 403
