"""State captures: on demand through the API, and before and after a
deployment, whose verification they pass or fail. SSH is a fake reader."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import netcontrol.routes.state_captures as captures
import pytest
import routes.database as db
from netcontrol.routes import deployments
from routes.crypto import encrypt

from mcp_helpers import admin_client, user_client
from pg_raw import execute as pg_execute

API = "/api/state-captures"

ROUTES = "S*    0.0.0.0/0 [1/0] via 192.0.2.1\nO     198.51.100.0/24 [110/20] via 192.0.2.9, 3d02h, Vlan10\n"
OSPF = "198.51.100.1  1  FULL/BDR  00:00:35  192.0.2.9  Vlan10\n"
PORTS = "Vl10   up   up\nGi0/1  up   up     core\nGi0/2  down down\n"


class FakeDevices:
    """Answers the show commands of a capture; ``answers`` by address and
    command, ``down`` the addresses that take no session."""

    def __init__(self):
        self.answers: dict[tuple[str, str], str] = {}
        self.down: set[str] = set()
        self.sent: list[tuple[str, tuple[str, ...]]] = []

    def read(self, host, _credential, commands, *, then=None, **_options):
        ip = host["ip_address"]
        if ip in self.down:
            raise TimeoutError(f"{ip} did not answer")
        standard = {
            "show ip route": ROUTES,
            "show ip ospf neighbor": OSPF,
            "show interfaces description": PORTS,
            "show ip arp": "Internet 192.0.2.1 5 0200.0000.0001 ARPA Vlan10\n",
        }
        outputs = {c: (self.answers.get((ip, c), standard.get(c, "")), "") for c in commands}
        more = then(outputs) if then else ()
        outputs.update({c: (self.answers.get((ip, c), standard.get(c, "")), "") for c in more})
        self.sent.append((ip, (*commands, *more)))
        return outputs


@pytest.fixture
def devices(monkeypatch) -> FakeDevices:
    fake = FakeDevices()
    monkeypatch.setattr(captures, "_read_show_commands", fake.read)
    return fake


@pytest.fixture
def admin(monkeypatch, request, devices):
    return admin_client(monkeypatch, request)


def _group(name: str, hosts: list[tuple[str, str, str]]) -> tuple[int, list[int]]:
    async def make():
        group = await db.create_group(name, "")
        return group, [await db.add_host(group, *host, address_confirmed=True) for host in hosts]

    return asyncio.run(make())


def _credential(owner: str = "admin") -> int:
    async def make():
        user = await db.get_user_by_username(owner)
        return await db.create_credential(f"{owner} login", "netops", encrypt("pw"), encrypt(""), owner_id=user["id"])

    return asyncio.run(make())


def _take(client, **body) -> dict:
    started = client.post(API, json=body)
    assert started.status_code == 202, started.text
    for _ in range(200):
        capture = client.get(f"{API}/{started.json()['id']}").json()
        if capture["status"] != "running":
            return capture
        time.sleep(0.05)
    raise AssertionError("the capture did not finish")


# ── On demand ────────────────────────────────────────────────────────────────


def test_a_capture_on_demand_is_stored_per_device_and_compared(admin, devices):
    group, (switch, ups, down) = _group(
        "lab",
        [
            ("sw-1", "192.0.2.11", "cisco_xe"),
            ("ups-1", "192.0.2.12", "apc_ups"),
            ("sw-2", "192.0.2.13", "cisco_xe"),
        ],
    )
    login = _credential()
    devices.down.add("192.0.2.13")
    before = _take(admin, name="before", group_id=group, credential_id=login)

    assert (before["status"], before["group_name"], before["name"]) == ("partial", "lab", "before")
    hosts = {h["host_id"]: h for h in before["hosts"]}
    assert hosts[switch]["status"] == "success"
    assert {a: r["count"] for a, r in hosts[switch]["areas"].items()} == {
        "routes": 2,
        "neighbors": 1,
        "interfaces": 3,
        "mac": 0,
        "arp": 1,
        "stp": 0,
        "trunks": 0,
        "port_channels": 0,
        "modules": 0,
        "stack": 0,
        "environment": 0,
        "cdp_lldp": 0,
        "fhrp": 0,
        "vlans": 0,
        "poe": 0,
        "err_disabled": 0,
    }
    assert "items" not in hosts[switch]["areas"]["routes"]
    assert (hosts[ups]["status"], hosts[ups]["error"]) == ("skipped", "This device type has no command line")
    assert (hosts[down]["status"], hosts[down]["error"]) == ("failed", "No answer over SSH")
    assert [ip for ip, _ in devices.sent] == ["192.0.2.11"]
    assert devices.sent[0][1][-2:] == ("show ip route", "show ip route vrf *")

    whole = admin.get(f"{API}/{before['id']}/hosts/{switch}").json()
    assert whole["state"]["neighbors"]["items"] == {"OSPF 198.51.100.1 / 192.0.2.9": "Full"}

    devices.answers[("192.0.2.11", "show ip ospf neighbor")] = "\n"
    after = _take(admin, host_ids=[switch], credential_id=login)
    compared = admin.get(f"{API}/{before['id']}/compare/{after['id']}").json()
    assert (compared["before"]["id"], compared["after"]["id"]) == (before["id"], after["id"])
    (host,) = compared["hosts"]
    results = {row["area"]: row["result"] for row in host["areas"]}
    assert results == {
        "routes": "same",
        "neighbors": "changed",
        "interfaces": "same",
        "mac": "same",
        "arp": "same",
        "stp": "same",
        "trunks": "same",
        "port_channels": "same",
        "modules": "same",
        "stack": "same",
        "environment": "same",
        "cdp_lldp": "same",
        "fhrp": "same",
        "vlans": "same",
        "poe": "same",
        "err_disabled": "same",
    }
    assert [c["id"] for c in admin.get(API).json()] == [after["id"], before["id"]]


def test_bad_requests_take_nothing(admin, devices, monkeypatch):
    group, (host, ping) = _group("lab", [("sw-1", "192.0.2.21", "cisco_xe"), ("printer", "192.0.2.22", "icmp_only")])
    good = {"host_ids": [host], "credential_id": _credential()}
    for body, expected in (
        ({**good, "host_ids": []}, 400),
        ({**good, "group_id": group}, 400),
        ({**good, "host_ids": [987654]}, 404),
        ({**good, "host_ids": [ping]}, 400),
        ({**good, "credential_id": 987654}, 404),
    ):
        answer = admin.post(API, json=body)
        assert answer.status_code == expected, (body, answer.text)
    monkeypatch.setattr(captures, "MAX_ACTIVE_CAPTURES", 0)
    assert admin.post(API, json=good).status_code == 429
    assert devices.sent == [] and admin.get(API).json() == []


def test_who_may_take_and_read_a_capture(admin, devices):
    mine, (my_host,) = _group("site-a", [("sw-a", "192.0.2.31", "cisco_xe")])
    other, (other_host,) = _group("site-b", [("sw-b", "192.0.2.32", "cisco_xe")])
    login = _credential()
    both = _take(admin, host_ids=[my_host, other_host], credential_id=login)
    theirs = _take(admin, group_id=other, credential_id=login)
    sent = len(devices.sent)

    assert user_client(admin, "no-feature", features=["inventory"]).get(API).status_code == 403
    viewer = user_client(admin, "viewer", features=["deployments"], read_groups=[mine])
    assert viewer.post(API, json={"host_ids": [my_host]}).status_code == 403
    assert [(c["id"], c["hosts_total"]) for c in viewer.get(API).json()] == [(both["id"], 1)]
    assert [h["host_id"] for h in viewer.get(f"{API}/{both['id']}").json()["hosts"]] == [my_host]
    # Out of scope answers as an unknown id does.
    unknown = viewer.get(f"{API}/987654")
    assert unknown.status_code == 404
    assert viewer.get(f"{API}/{theirs['id']}").json() == unknown.json()
    for path in (
        f"/{both['id']}/hosts/{other_host}",
        f"/{theirs['id']}/hosts/{other_host}",
        f"/{both['id']}/compare/{theirs['id']}",
    ):
        assert viewer.get(API + path).status_code == 404, path
    compared = viewer.get(f"{API}/{both['id']}/compare/{both['id']}").json()
    assert [h["host_id"] for h in compared["hosts"]] == [my_host]

    features = ["deployments", "deployments.write", "credentials", "credentials.write"]
    operator = user_client(admin, "operator", features=features, write_groups=[mine])
    own = _credential("operator")
    assert operator.post(API, json={"host_ids": [other_host], "credential_id": own}).status_code == 404
    assert operator.post(API, json={"host_ids": [my_host], "credential_id": login}).status_code == 403
    reader = user_client(admin, "reader", features=features, read_groups=[mine])
    body = {"host_ids": [my_host], "credential_id": _credential("reader")}
    assert reader.post(API, json=body).status_code == 403
    assert len(devices.sent) == sent


async def test_old_captures_go_but_those_of_a_deployment_stay():
    await db.init_db()
    group = await db.create_group("lab", "")
    host = {"id": await db.add_host(group, "sw-1", "192.0.2.41", "cisco_xe")}
    login = await db.create_credential("login", "netops", encrypt("pw"), encrypt(""), owner_id=None)
    deployment = await db.create_deployment("change", group, login)
    alone, _ = await db.create_state_capture(name="", group_id=None, created_by="admin", hosts=[host])
    kept, _ = await db.create_state_capture(
        name="", group_id=None, created_by="admin", hosts=[host], deployment_id=deployment, phase="before"
    )
    assert await db.count_active_state_captures() == 1
    await pg_execute("UPDATE state_captures SET created_at = '2026-01-01 00:00:00', updated_at = '2026-01-01 00:00:00'")
    # Its server stopped: told from one still running.
    interrupted = await db.get_state_capture(alone)
    assert interrupted["status"] == interrupted["hosts"][0]["status"] == "interrupted"
    assert await db.count_active_state_captures() == 0
    assert await db.delete_expired_state_captures(30) == 1
    assert [c["id"] for c in await db.list_state_captures()] == [kept]
    await db.delete_deployment(deployment)
    assert await db.list_state_captures() == []


# ── Around a deployment ──────────────────────────────────────────────────────


@pytest.fixture
def change(admin, devices, monkeypatch):
    """Run a deployment to the end of its verification; the push calls
    ``on_push`` so that a test changes what the devices answer after it."""
    group, hosts = _group("core", [("sw-1", "192.0.2.51", "cisco_xe"), ("sw-2", "192.0.2.52", "cisco_xe")])
    login = _credential()
    env = SimpleNamespace(admin=admin, devices=devices, hosts=hosts, on_push=lambda: None)

    async def config(*_a, **_k):
        return SimpleNamespace(config_text="hostname sw\n")

    async def push(*_a, **_k):
        env.on_push()
        return ""

    monkeypatch.setattr(deployments, "get_device_config", config)
    monkeypatch.setattr(deployments, "_push_config_to_device", push)
    monkeypatch.setattr(deployments, "VERIFICATION_DELAY_SECONDS", 0)

    def run(**body) -> dict:
        made = admin.post(
            "/api/deployments",
            json={
                "name": "change",
                "group_id": group,
                "credential_id": login,
                "proposed_commands": ["ntp server 192.0.2.123"],
                **body,
            },
        )
        assert made.status_code == 200, made.text
        deployment = made.json()["id"]
        started = admin.post(f"/api/deployments/{deployment}/execute")
        assert started.status_code == 200, started.text
        env.job_id = started.json()["job_id"]
        for _ in range(300):
            detail = admin.get(f"/api/deployments/{deployment}").json()
            if detail["status"] in ("verified", "verification_failed", "failed"):
                detail["state"] = admin.get(f"/api/deployments/{deployment}/state").json()
                return detail
            time.sleep(0.05)
        raise AssertionError(f"not verified: {detail['status']}")

    env.run = run
    return env


def _checks(detail: dict, check_type: str) -> dict[int, tuple[str, dict]]:
    return {
        c["host_id"]: (c["status"], json.loads(c["result"]))
        for c in detail["checkpoints"]
        if c["check_type"] == check_type
    }


def test_a_change_that_loses_nothing_is_verified(change):
    detail = change.run()
    assert detail["status"] == "verified"
    assert {s for s, _ in _checks(detail, "state_capture").values()} == {"passed"}
    assert _checks(detail, "state_compare") == {h: ("passed", {"reasons": []}) for h in change.hosts}
    state = detail["state"]
    assert (state["before"]["phase"], state["after"]["phase"]) == ("before", "after")
    assert [h["reasons"] for h in state["hosts"]] == [[], []]
    assert detail["state_checks"] == state["state_checks"] == deployments.StateRule().model_dump()


def test_a_neighbor_lost_by_the_change_fails_the_verification(change):
    change.on_push = lambda: change.devices.answers.update({("192.0.2.51", "show ip ospf neighbor"): "\n"})
    detail = change.run()
    assert detail["status"] == "verification_failed"
    reason = "Routing neighbors lost (1, limit 0): OSPF 198.51.100.1 / 192.0.2.9"
    one, two = change.hosts
    assert _checks(detail, "state_compare") == {
        one: ("failed", {"reasons": [reason]}),
        two: ("passed", {"reasons": []}),
    }
    shown = {h["host_id"]: h for h in detail["state"]["hosts"]}
    assert shown[one]["reasons"] == [reason] and shown[two]["reasons"] == []
    (row,) = [r for r in shown[one]["areas"] if r["area"] == "neighbors"]
    assert row["items"] == [{"item": "OSPF 198.51.100.1 / 192.0.2.9", "before": "Full", "after": None, "worse": True}]
    output = change.admin.get(f"/api/deployments/job/{change.job_id}/status").json()["output"]
    assert f"State of sw-1: {reason}" in output


def test_the_rule_of_the_deployment_decides(change):
    change.on_push = lambda: change.devices.answers.update({("192.0.2.51", "show ip ospf neighbor"): "\n"})
    detail = change.run(state_checks={"neighbors_lost": 1})
    assert detail["status"] == "verified" and detail["state_checks"]["neighbors_lost"] == 1
    # The difference is shown all the same.
    assert any(r["result"] == "changed" for h in detail["state"]["hosts"] for r in h["areas"])


def test_a_device_that_no_longer_answers_fails_the_verification(change):
    change.on_push = lambda: change.devices.down.add("192.0.2.51")
    detail = change.run()
    assert detail["status"] == "verification_failed"
    reasons = ["The device could not be read after the change (No answer over SSH)"]
    assert _checks(detail, "state_compare")[change.hosts[0]] == ("failed", {"reasons": reasons})
    assert {h["host_id"]: h["reasons"] for h in detail["state"]["hosts"]}[change.hosts[0]] == reasons


def test_a_device_not_read_before_the_change_is_not_judged(change):
    change.devices.down.add("192.0.2.51")
    change.on_push = lambda: change.devices.down.clear()
    detail = change.run()
    assert detail["status"] == "verified"
    one = change.hosts[0]
    assert _checks(detail, "state_capture")[one][0] == "failed"
    assert _checks(detail, "state_compare")[one] == ("skipped", {"reasons": [], "note": "No answer over SSH"})


def test_the_captures_can_be_turned_off(change):
    detail = change.run(state_checks={"enabled": False})
    assert detail["status"] == "verified" and change.devices.sent == []
    assert (detail["state"]["before"], detail["state"]["after"], detail["state"]["hosts"]) == (None, None, [])


def test_the_verification_ends_after_the_output_of_the_job_was_let_go(change):
    """Its output is kept for five minutes; reading many devices can take longer."""
    change.on_push = lambda: None
    real = deployments._run_post_deployment_verification

    async def later(job_id, *args, **kwargs):
        deployments._deployment_jobs.pop(job_id, None)
        await real(job_id, *args, **kwargs)

    deployments._run_post_deployment_verification = later
    try:
        assert change.run()["status"] == "verified"
    finally:
        deployments._run_post_deployment_verification = real


def test_a_bad_rule_is_refused(admin):
    for rule in ({"neighbors_lost": -1}, {"routes_lost_pct": 101}, {"unknown": 1}):
        body = {"name": "x", "group_id": 1, "credential_id": 1, "proposed_commands": ["a"], "state_checks": rule}
        assert admin.post("/api/deployments", json=body).status_code == 422, rule


def test_a_deployments_state_is_its_creators_and_the_admins(change):
    detail = change.run()
    someone = user_client(change.admin, "someone", features=["deployments"])
    assert someone.get(f"/api/deployments/{detail['id']}/state").status_code == 403
    before = detail["state"]["before"]["id"]
    assert someone.get(f"{API}/{before}").status_code == 404 and someone.get(API).json() == []
    assert len(change.admin.get(API).json()) == 2
    # A user limited to another group does not learn that it exists.
    other, _ = _group("elsewhere", [("sw-9", "192.0.2.59", "cisco_xe")])
    limited = user_client(change.admin, "limited", features=["deployments"], read_groups=[other])
    hidden = limited.get(f"/api/deployments/{detail['id']}/state")
    assert hidden.status_code == 404 and hidden.json() == limited.get("/api/deployments/987654/state").json()
