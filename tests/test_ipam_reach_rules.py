"""IPAM reach rules (migration 0182, ``routes.db.ipam_reach``, the
``/api/ipam/reach-rules`` routes of ``netcontrol.routes.ipam_model``): the
CRUD round trip and audit, canonical subnets, validation, one rule per
subnet and site, the sites and cloud networks a rule may name (and what a
cloud network's rule does to an overlap), and access (the ``ipam``
feature to read, admin to write, object scope). How a rule matches a range
is ``tests/test_ipam_reach.py``."""

from __future__ import annotations

import asyncio

import netcontrol.app as app_module
import netcontrol.routes.ipam as ipam_routes
import netcontrol.routes.ipam_model as ipam_model_routes
import pytest
import routes.database as db
from netcontrol.ipam_reach import match_rule, resolve_reach
from starlette.testclient import TestClient

from mcp_helpers import CsrfClient, admin_client, user_client

API = "/api/ipam/reach-rules"
SITE_7 = "topology:1:N_7"
SITE_2 = "topology:1:N_2"


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


@pytest.fixture
def topology(monkeypatch) -> list[dict]:
    """The topology subnet rows (``ipam_subnets``) the sites come from, as a
    list the test fills."""
    rows: list[dict] = []

    async def fake() -> list[dict]:
        return list(rows)

    monkeypatch.setattr(ipam_model_routes, "topology_subnets", fake)
    return rows


def _row(site_id, site_name: str, subnet: str, *, org_ref: int = 1, org_name: str = "Example Org", provider="meraki"):
    return {
        "org_ref": org_ref,
        "org_name": org_name,
        "provider": provider,
        "site_id": site_id,
        "site_name": site_name,
        "subnet": subnet,
        "kind": "vlan",
    }


def _ok(resp, status: int = 200) -> dict:
    assert resp.status_code == status, resp.text
    return resp.json()


def _fields(resp) -> dict:
    assert resp.status_code == 422, resp.text
    return resp.json()["detail"]["fields"]


def _message(resp, status: int) -> str:
    assert resp.status_code == status, resp.text
    return resp.json()["error"]["message"]


# ── CRUD, canonical form, audit ──────────────────────────────────────────────


def test_round_trip_matches_the_rule_contract_and_is_audited(admin, topology):
    assert _ok(admin.get(API)) == {"rules": []}
    default = _ok(admin.post(API, json={"subnet": "192.0.2.5/24", "reach": "local", "note": " Branch LANs "}), 201)
    assert default["subnet"] == "192.0.2.0/24"
    assert (default["site_key"], default["site_label"], default["reach"]) == ("", "", "local")
    assert default["note"] == "Branch LANs"
    assert default["created_by"] == default["updated_by"] == "admin"
    assert default["created_at"] and default["updated_at"]
    exception = _ok(
        admin.post(
            API, json={"subnet": "192.0.2.64/26", "site_key": SITE_7, "site_label": "Branch 7", "reach": "Routed"}
        ),
        201,
    )
    assert (exception["site_key"], exception["site_label"], exception["reach"]) == (SITE_7, "Branch 7", "routed")
    assert exception["note"] == ""

    rules = _ok(admin.get(API))["rules"]
    assert [(r["subnet"], r["site_key"]) for r in rules] == [("192.0.2.0/24", ""), ("192.0.2.64/26", SITE_7)]
    # The stored rows are what the overview's matcher reads.
    assert match_rule(rules, "192.0.2.64/27", SITE_7)["id"] == exception["id"]
    assert match_rule(rules, "192.0.2.128/26", SITE_7)["id"] == default["id"]
    assert match_rule(rules, "192.0.2.64/27", SITE_2)["id"] == default["id"]
    assert resolve_reach("192.0.2.64/27", SITE_7, None, rules=rules)["reach"] == "routed"

    changed = _ok(
        admin.put(
            f"{API}/{exception['id']}",
            json={
                "subnet": "192.0.2.64/26",
                "site_key": SITE_7,
                "site_label": "Branch 7",
                "reach": "local",
                "note": "x",
            },
        )
    )
    assert (changed["id"], changed["reach"], changed["note"]) == (exception["id"], "local", "x")
    assert changed["created_at"] == exception["created_at"]

    assert _ok(admin.delete(f"{API}/{exception['id']}")) == {"ok": True}
    assert [r["id"] for r in _ok(admin.get(API))["rules"]] == [default["id"]]
    body = {"subnet": "192.0.2.0/24", "reach": "local"}
    assert _message(admin.delete(f"{API}/{exception['id']}"), 404) == "Reach rule not found"
    assert _message(admin.put(f"{API}/{exception['id']}", json=body), 404) == "Reach rule not found"

    events = asyncio.run(db.get_audit_events(limit=50, category="ipam_model"))
    actions = [e["action"] for e in events if e["action"].startswith("reach_rule_")]
    assert sorted(actions) == ["reach_rule_create", "reach_rule_create", "reach_rule_delete", "reach_rule_update"]
    assert any(f"subnet=192.0.2.64/26 site={SITE_7} reach=routed" in e["detail"] for e in events)
    assert any("subnet=192.0.2.0/24 site=* reach=local" in e["detail"] for e in events)

    # Each write is in the rule's change log too.
    history = _ok(admin.get(f"/api/changes/ipam_reach_rule/{exception['id']}"))["changes"]
    assert sorted(c["action"] for c in history) == ["create", "delete", "update"]


def test_ipv6_subnets_are_stored_in_canonical_form(admin, topology):
    rule = _ok(admin.post(API, json={"subnet": "2001:DB8:0:0:1::/48", "reach": "routed"}), 201)
    assert rule["subnet"] == "2001:db8::/48"


# ── Validation ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"subnet": "not-a-subnet", "reach": "local"}, "subnet"),
        ({"subnet": "", "reach": "local"}, "subnet"),
        ({"subnet": "192.0.2.0/33", "reach": "local"}, "subnet"),
        ({"subnet": "192.0.2.1/32", "reach": "local"}, "subnet"),
        ({"subnet": "192.0.2.1", "reach": "local"}, "subnet"),
        ({"subnet": "2001:db8::1/128", "reach": "local"}, "subnet"),
        ({"subnet": "192.0.2.0/24", "reach": "nat"}, "reach"),
        ({"subnet": "192.0.2.0/24", "reach": "unknown"}, "reach"),
        ({"subnet": "192.0.2.0/24", "reach": ""}, "reach"),
    ],
)
def test_refuses_a_bad_subnet_or_reach_naming_the_field(admin, topology, body, field):
    assert field in _fields(admin.post(API, json=body))
    rule = _ok(admin.post(API, json={"subnet": "203.0.113.0/24", "reach": "local"}), 201)
    assert field in _fields(admin.put(f"{API}/{rule['id']}", json=body))


@pytest.mark.parametrize(
    "extra",
    [
        {"site_key": "k" * 513},
        {"site_label": "n" * 201, "site_key": SITE_7},
        {"note": "x" * 501},
        {"subnet": "1" * 201},
        {"unexpected": 1},
    ],
)
def test_refuses_over_long_strings_and_unknown_fields(admin, topology, extra):
    assert admin.post(API, json={"subnet": "192.0.2.0/24", "reach": "local", **extra}).status_code == 422
    assert admin.post(API, json={"subnet": "192.0.2.0/24"}).status_code == 422
    assert _ok(admin.get(API)) == {"rules": []}


def test_takes_strings_at_their_limits(admin, topology):
    body = {"subnet": "192.0.2.0/24", "site_key": "k" * 512, "site_label": "n" * 200, "reach": "local"}
    rule = _ok(admin.post(API, json={**body, "note": "x" * 500}), 201)
    assert (len(rule["site_key"]), len(rule["site_label"]), len(rule["note"])) == (512, 200, 500)


def test_one_rule_per_subnet_and_site(admin, topology):
    _ok(admin.post(API, json={"subnet": "198.51.100.0/24", "reach": "local"}), 201)
    # The same network in another spelling is the same subnet.
    message = _message(admin.post(API, json={"subnet": "198.51.100.7/24", "reach": "routed"}), 409)
    assert message == "198.51.100.0/24 has a reach rule for every site already."
    site = _ok(
        admin.post(
            API, json={"subnet": "198.51.100.0/24", "site_key": SITE_7, "site_label": "Branch 7", "reach": "routed"}
        ),
        201,
    )
    again = {"subnet": "198.51.100.0/24", "site_key": SITE_7, "site_label": "Branch 7", "reach": "local"}
    assert _message(admin.post(API, json=again), 409) == "198.51.100.0/24 has a reach rule for Branch 7 already."
    # An update onto another rule's subnet and site is refused too, and changes nothing.
    assert admin.put(f"{API}/{site['id']}", json={"subnet": "198.51.100.0/24", "reach": "local"}).status_code == 409
    assert [r["site_key"] for r in _ok(admin.get(API))["rules"]] == ["", SITE_7]
    # Saving a rule with its own subnet and site is no conflict.
    assert _ok(admin.put(f"{API}/{site['id']}", json=again))["reach"] == "local"


def test_site_label_is_looked_up_when_left_out_and_dropped_for_every_site(admin, topology):
    topology.append(_row("N_7", "Branch 7", "192.0.2.0/24"))
    looked_up = _ok(admin.post(API, json={"subnet": "192.0.2.0/25", "site_key": SITE_7, "reach": "local"}), 201)
    assert looked_up["site_label"] == "Branch 7"
    every = _ok(admin.post(API, json={"subnet": "192.0.2.0/25", "site_label": "Branch 7", "reach": "local"}), 201)
    assert (every["site_key"], every["site_label"]) == ("", "")
    # A site no longer collected keeps its rule; its name is what was given (none here).
    gone = _ok(admin.post(API, json={"subnet": "192.0.2.0/25", "site_key": "topology:9:N_1", "reach": "routed"}), 201)
    assert gone["site_label"] == ""


# ── Sites ────────────────────────────────────────────────────────────────────


def test_sites_lists_each_topology_site_once_by_name(admin, topology):
    topology.extend(
        [
            _row("N_7", "Branch 7", "192.0.2.0/26"),
            _row("N_7", "Branch 7", "192.0.2.64/26"),
            _row("N_2", "branch 2", "192.0.2.0/26"),
            _row("N_7", "Branch 7", "192.0.2.0/26", org_ref=2, org_name="Another Org"),
            _row("S_40", "", "198.51.100.0/24", org_ref=3, org_name="Example SASE", provider="cato"),
            _row(None, "", "203.0.113.0/24", org_ref=4),
        ]
    )
    sites = _ok(admin.get(f"{API}/sites"))["sites"]
    assert sites == [
        {"site_key": SITE_2, "label": "branch 2", "provider": "meraki", "org_name": "Example Org"},
        {"site_key": "topology:2:N_7", "label": "Branch 7", "provider": "meraki", "org_name": "Another Org"},
        {"site_key": SITE_7, "label": "Branch 7", "provider": "meraki", "org_name": "Example Org"},
        {"site_key": "topology:3:S_40", "label": "S_40", "provider": "cato", "org_name": "Example SASE"},
    ]


# ── Access ───────────────────────────────────────────────────────────────────


def test_reads_need_ipam_and_writes_need_an_admin(admin, topology):
    topology.append(_row("N_7", "Branch 7", "192.0.2.0/24"))
    rule = _ok(admin.post(API, json={"subnet": "192.0.2.0/24", "reach": "local"}), 201)
    body = {"subnet": "198.51.100.0/24", "reach": "routed"}

    anonymous = TestClient(app_module.app, raise_server_exceptions=False)
    assert anonymous.get(API).status_code == 401

    plain = user_client(admin, "plain-user")
    assert [plain.get(p).status_code for p in (API, f"{API}/sites")] == [403, 403]

    for name, features in (("ipam-reader", ["ipam"]), ("ipam-writer", ["ipam", "ipam.write"])):
        user = user_client(admin, name, features=features)
        assert [r["id"] for r in _ok(user.get(API))["rules"]] == [rule["id"]]
        assert [s["site_key"] for s in _ok(user.get(f"{API}/sites"))["sites"]] == [SITE_7]
        writes = [
            user.post(API, json=body),
            user.put(f"{API}/{rule['id']}", json=body),
            user.delete(f"{API}/{rule['id']}"),
        ]
        assert [w.status_code for w in writes] == [403, 403, 403]
    assert [r["subnet"] for r in _ok(admin.get(API))["rules"]] == ["192.0.2.0/24"]


def test_a_scoped_user_reads_only_the_rules_for_every_site(admin, topology):
    topology.append(_row("N_7", "Branch 7", "192.0.2.0/24"))
    every = _ok(admin.post(API, json={"subnet": "192.0.2.0/24", "reach": "local"}), 201)
    _ok(admin.post(API, json={"subnet": "192.0.2.0/26", "site_key": SITE_7, "reach": "routed"}), 201)
    scoped = user_client(admin, "scoped-ipam", features=["ipam"], read_groups=[])
    assert [r["id"] for r in _ok(scoped.get(API))["rules"]] == [every["id"]]
    assert _ok(scoped.get(f"{API}/sites")) == {"sites": []}


# ── Cloud networks ───────────────────────────────────────────────────────────


def _cloud(provider: str, resources: list[dict]) -> None:
    async def _go():
        account = await db.create_cloud_account(provider, f"{provider} example")
        await db.replace_cloud_discovery_snapshot(account["id"], resources=resources)

    asyncio.run(_go())


def _resource(kind: str, uid: str, name: str, cidr: str, **metadata) -> dict:
    return {"resource_type": kind, "resource_uid": uid, "name": name, "cidr": cidr, "metadata": metadata}


def test_the_sites_hold_the_cloud_networks_and_a_long_key_is_accepted(admin, topology):
    topology.append(_row("N_7", "Branch 7", "192.0.2.0/24"))
    # An Azure VNet's key passes 200 characters.
    vnet = f"azure:vnet:{'0' * 36}:{'g' * 90}:{'n' * 80}"
    _cloud(
        "azure",
        [
            _resource("vnet", vnet, "hub", "198.51.100.0/24"),
            _resource("subnet", "azure:subnet:app", "app", "198.51.100.0/26", vnet_id=vnet[len("azure:vnet:") :]),
            _resource("route", "azure:route:r", "a route", "203.0.113.0/24"),
        ],
    )
    # A GCP network has no range of its own: its subnets name it.
    _cloud(
        "gcp",
        [
            _resource("subnet", f"gcp:subnet:{n}", n, f"203.0.113.{i}/26", network_id="core", network_name="core-net")
            for n, i in (("app", 0), ("db", 64))
        ],
    )

    sites = _ok(admin.get(f"{API}/sites"))["sites"]
    assert [(s["site_key"], s["label"], s["provider"], s["org_name"]) for s in sites] == [
        (SITE_7, "Branch 7", "meraki", "Example Org"),
        ("cloud:gcp:gcp:vpc:core", "core-net", "gcp", "gcp example"),
        (f"cloud:azure:{vnet}", "hub", "azure", "azure example"),
    ]
    key = sites[2]["site_key"]
    assert len(key) > 200
    rule = _ok(admin.post(API, json={"subnet": "198.51.100.0/24", "site_key": key, "reach": "local"}), 201)
    assert (rule["site_key"], rule["site_label"]) == (key, "hub")

    scoped = user_client(admin, "scoped-ipam", features=["ipam"], read_groups=[])
    assert _ok(scoped.get(f"{API}/sites")) == {"sites": []}
    assert _ok(scoped.get(API)) == {"rules": []}


def test_a_rule_naming_a_cloud_network_settles_its_overlap(admin, topology, monkeypatch):
    # A second LAN outside the VPC: the branch does not sit in that network.
    rows = [
        {**_row("N_7", "Branch 7", ""), "cidr": cidr, "name": name, "in_vpn": False}
        for cidr, name in (("192.0.2.0/26", "Data"), ("198.51.100.0/26", "Voice"))
    ]

    async def fake() -> list[dict]:
        return rows

    monkeypatch.setattr(ipam_routes, "topology_subnets", fake)
    topology.extend(rows)
    _cloud(
        "aws",
        [
            _resource("vpc", "aws:vpc:vpc-1", "shared", "192.0.2.0/24"),
            _resource("subnet", "aws:subnet:subnet-1", "app", "192.0.2.0/26", vpc_id="vpc-1"),
        ],
    )
    [vpc] = [s for s in _ok(admin.get(f"{API}/sites"))["sites"] if s["site_key"].startswith("cloud:")]

    def kinds() -> list[str]:
        body = _ok(admin.get("/api/ipam/overview"))
        return [found["kind"] for found in (*body["range_groups"], *body["overlaps"])]

    # Cloud Visibility reports no VPN participation: the VPC's reach is unknown.
    assert kinds() == ["overlap"]
    rule = _ok(admin.post(API, json={"subnet": "192.0.2.0/24", "site_key": vpc["site_key"], "reach": "routed"}), 201)
    # The VPC is reached across the network, the branch keeps its range local.
    assert kinds() == ["shadowed"]
    rows[0]["in_vpn"] = True
    assert kinds() == ["vpn_conflict"]
    rows[0]["in_vpn"] = False
    _ok(
        admin.put(f"{API}/{rule['id']}", json={"subnet": "192.0.2.0/24", "site_key": vpc["site_key"], "reach": "local"})
    )
    # Local on both sides: no finding.
    assert kinds() == []
