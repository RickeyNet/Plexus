"""Regression tests for lab-topology mgmt_subnet validation.

``mgmt_subnet`` was interpolated verbatim into a containerlab topology YAML
scalar and deployed with ``containerlab deploy``. A newline in the value could
break out of the scalar and inject arbitrary nodes/binds/exec directives — RCE
on the lab host. It is now constrained to a canonical CIDR at the model layer,
with a defensive re-check at YAML-emit time.
"""

from __future__ import annotations

import ipaddress
from unittest.mock import AsyncMock

import netcontrol.routes.lab_runtime as lab_runtime
import pytest
from netcontrol import lab_mgmt_subnet
from netcontrol.routes.lab_topology import (
    TopologyCreate,
    _normalize_mgmt_subnet,
    build_topology_yaml,
)
from pydantic import ValidationError

from test_lab_image_allowlist import _lab_user
from test_lab_runtime import _auth_client

_INJECTION = "172.20.20.0/24\n    binds:\n      - /:/host:rw\n    exec:\n      - rm -rf /"


def test_valid_cidr_normalizes():
    assert _normalize_mgmt_subnet("172.20.20.0/24") == "172.20.20.0/24"
    assert _normalize_mgmt_subnet(" 10.0.0.0/8 ") == "10.0.0.0/8"
    assert _normalize_mgmt_subnet("2001:db8::/64") == "2001:db8::/64"
    assert _normalize_mgmt_subnet("") == ""


def test_injection_payload_rejected_by_helper():
    with pytest.raises(ValueError):
        _normalize_mgmt_subnet(_INJECTION)
    for bad in ["not-a-subnet", "172.20.20.0/24; echo pwned", "10.0.0.0/8 extra"]:
        with pytest.raises(ValueError):
            _normalize_mgmt_subnet(bad)


def test_model_rejects_injection():
    TopologyCreate(name="ok", mgmt_subnet="172.20.20.0/24")  # valid
    with pytest.raises(ValidationError):
        TopologyCreate(name="bad", mgmt_subnet=_INJECTION)


def test_build_yaml_defends_against_stored_injection():
    """Even if a malicious row predates model validation, the YAML builder must
    not emit the injected content."""
    devices = [{"id": 1, "hostname": "r1", "runtime_node_kind": "linux", "runtime_image": "img"}]
    topo = {"id": 1, "environment_id": 1, "lab_name": "t", "mgmt_subnet": _INJECTION}
    with pytest.raises(ValueError):
        build_topology_yaml(topo, devices, [])


def test_build_yaml_valid_subnet_emitted():
    devices = [{"id": 1, "hostname": "r1", "runtime_node_kind": "linux", "runtime_image": "img"}]
    topo = {"id": 1, "environment_id": 1, "lab_name": "t", "mgmt_subnet": "172.20.20.0/24"}
    yaml_text = build_topology_yaml(topo, devices, [])
    assert "ipv4-subnet: 172.20.20.0/24" in yaml_text
    assert "binds:" not in yaml_text
    assert "exec:" not in yaml_text


def test_build_yaml_names_an_ipv6_subnet_as_one():
    devices = [{"id": 1, "hostname": "r1", "runtime_node_kind": "linux", "runtime_image": "img"}]
    topo = {"id": 1, "environment_id": 1, "lab_name": "t", "mgmt_subnet": "fd00:20::/64"}
    yaml_text = build_topology_yaml(topo, devices, [])
    assert "ipv6-subnet: fd00:20::/64" in yaml_text
    assert "ipv4-subnet" not in yaml_text


# ── Which subnet a caller who is not an admin may use ──────────────────────


@pytest.fixture
def host(monkeypatch):
    """The Plexus host routes 192.168.10.0/24 and fd00:10::/64; inventory
    holds 10.20.0.5 and a host known by name only."""
    routes = [ipaddress.ip_network("192.168.10.0/24"), ipaddress.ip_network("fd00:10::/64")]
    monkeypatch.setattr(lab_mgmt_subnet, "host_routes", lambda: routes)
    monkeypatch.setattr(
        lab_mgmt_subnet,
        "_inventory_addresses",
        AsyncMock(return_value=[ipaddress.ip_address("10.20.0.5")]),
    )


@pytest.mark.parametrize(
    ("subnet", "allowed"),
    [
        ("", True),
        ("172.20.30.0/24", True),
        ("10.30.0.0/16", True),
        ("fd00:20::/64", True),
        # Not a private range.
        ("198.51.100.0/24", False),
        ("203.0.113.0/24", False),
        ("2001:db8::/64", False),
        ("0.0.0.0/0", False),
        ("127.0.0.0/24", False),
        ("169.254.0.0/24", False),
        # Too wide, or no room for nodes.
        ("10.0.0.0/8", False),
        ("172.16.0.0/12", False),
        ("172.20.30.0/30", False),
        ("fd00::/16", False),
        # A network the host routes.
        ("192.168.10.128/25", False),
        ("192.168.0.0/16", False),
        ("fd00:10::/64", False),
        # Holds an inventory host's address.
        ("10.20.0.0/24", False),
        ("10.20.0.0/29", False),
    ],
)
async def test_non_admin_subnet_rules(host, subnet, allowed):
    refusal = await lab_mgmt_subnet.mgmt_subnet_refusal(subnet, is_admin=False)
    assert (refusal is None) is allowed, refusal
    assert await lab_mgmt_subnet.mgmt_subnet_refusal(subnet, is_admin=True) is None


async def test_refusal_does_not_say_what_the_subnet_meets(host):
    by_route = await lab_mgmt_subnet.mgmt_subnet_refusal("192.168.10.0/24", is_admin=False)
    by_inventory = await lab_mgmt_subnet.mgmt_subnet_refusal("10.20.0.0/24", is_admin=False)
    assert by_route.replace("192.168.10.0/24", "X") == by_inventory.replace("10.20.0.0/24", "X")
    assert "10.20.0.5" not in by_inventory


def test_host_routes_are_read_from_the_kernel_tables(monkeypatch, tmp_path):
    route = tmp_path / "route"
    route.write_text(
        "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
        # default route: skipped
        "eth0\t00000000\t0100A8C0\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
        # 192.168.0.0/24 on eth0
        "eth0\t0000A8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
        # 10.8.0.0/16 on a VPN
        "tun0\t0000080A\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
        # Docker bridges: skipped
        "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
        "br-0a1b2c\t001414AC\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
        "garbage line\n"
    )
    route6 = tmp_path / "ipv6_route"
    zero = "0" * 32
    route6.write_text(
        f"fd000010000000000000000000000000 40 {zero} 00 {zero} 00000100 00000001 00000000 00000001 eth0\n"
        f"{zero} 00 {zero} 00 {zero} 00000400 00000001 00000000 00000003 eth0\n"
        f"fd000020000000000000000000000000 40 {zero} 00 {zero} 00000100 00000001 00000000 00000001 br-0a1b2c\n"
    )
    monkeypatch.setattr(lab_mgmt_subnet, "PROC_ROUTE", route)
    monkeypatch.setattr(lab_mgmt_subnet, "PROC_ROUTE6", route6)
    assert [str(n) for n in lab_mgmt_subnet.host_routes()] == ["192.168.0.0/24", "10.8.0.0/16", "fd00:10::/64"]

    monkeypatch.setattr(lab_mgmt_subnet, "PROC_ROUTE", tmp_path / "missing")
    monkeypatch.setattr(lab_mgmt_subnet, "PROC_ROUTE6", tmp_path / "missing6")
    assert lab_mgmt_subnet.host_routes() == []


# ── HTTP ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def lab(monkeypatch, request, tmp_path, host):
    monkeypatch.setattr(lab_runtime.shutil, "which", lambda _n: "/usr/bin/containerlab")

    async def fake_run(args, cwd=None):
        if args[0] == "version":
            return 0, "containerlab version 0.50\n", ""
        return 1, "", "simulated failure"

    monkeypatch.setattr(lab_runtime, "_run_containerlab", AsyncMock(side_effect=fake_run))
    monkeypatch.setenv("PLEXUS_LAB_WORKDIR", str(tmp_path / "labwd"))
    admin = _auth_client(monkeypatch, request)
    return admin, _lab_user(admin, "subnetuser")


def _env(client, name: str) -> int:
    resp = client.post("/api/lab/environments", json={"name": name})
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


def test_create_topology_checks_the_subnet_of_a_non_admin(lab):
    admin, user = lab
    env_id = _env(user, "subnet-user-env")
    url = f"/api/lab/environments/{env_id}/topologies"
    resp = user.post(url, json={"name": "a", "mgmt_subnet": "192.168.10.0/24"})
    assert resp.status_code == 403, resp.text
    assert user.post(url, json={"name": "b", "mgmt_subnet": "198.51.100.0/24"}).status_code == 403
    assert user.post(url, json={"name": "c", "mgmt_subnet": "172.20.30.0/24"}).status_code in (200, 201)
    assert user.post(url, json={"name": "d"}).status_code in (200, 201)
    # An admin may use any CIDR.
    admin_env = _env(admin, "subnet-admin-env")
    resp = admin.post(
        f"/api/lab/environments/{admin_env}/topologies", json={"name": "e", "mgmt_subnet": "198.51.100.0/24"}
    )
    assert resp.status_code in (200, 201), resp.text


async def test_deploy_checks_the_stored_subnet_again(host, monkeypatch):
    """A topology stored with a subnet the caller may not use (created
    before the rule, or the host's routes changed) is refused at deploy."""
    from netcontrol.routes import lab_topology

    devices = [{"id": 1, "hostname": "r1", "runtime_node_kind": "frr", "runtime_image": "frrouting/frr:9"}]
    topo = {"id": 7, "environment_id": 1, "lab_name": "", "mgmt_subnet": "192.168.10.0/24"}
    monkeypatch.setattr(lab_topology.db, "list_topology_devices", AsyncMock(return_value=devices))
    with pytest.raises(lab_topology.HTTPException) as refused:
        await lab_topology.deploy_topology(topo, is_admin=False)
    assert refused.value.status_code == 403
    topo["mgmt_subnet"] = "172.20.20.0/24\n  binds: []"
    with pytest.raises(lab_topology.HTTPException) as bad:
        await lab_topology.deploy_topology(topo, is_admin=False)
    assert bad.value.status_code == 400
