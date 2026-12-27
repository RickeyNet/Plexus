"""Tests for the monitoring mode of inventory groups and hosts
(``netcontrol.monitoring_mode``, ``netcontrol.monitored_hosts``, migration
0167).

Covers:
  * rules        - inheritance (host over group, sub-groups do not inherit),
                   validation, what monitors a host, the entity state of a
                   source host, the ping-only target
  * migration    - existing groups are full, hosts inherit; idempotent
  * scheduler    - source and off hosts are no poll targets (central and
                   remote), a ping host is polled ICMP only
  * reachability - a source host's state is its entity's on the dashboard
                   (any provider), an off host is not counted, neither is
                   reported down by old polls nor in availability / SLA
  * import       - the source import links the hosts it adds and finds and
                   sets their mode; the best-effort backfill
  * API          - group and host create / edit / bulk validate the mode,
                   the listings carry the effective mode and its source,
                   the Devices list lists every host with a monitored-by
                   filter
Invented data only.
"""

from __future__ import annotations

import importlib

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import monitored_hosts, monitoring_mode
from netcontrol.monitoring_mode import effective_mode, monitored_by, validate_mode

from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name

# ── Rules ────────────────────────────────────────────────────────────────────


def test_the_host_mode_wins_then_the_group_then_full():
    assert effective_mode("ping", "off") == ("ping", "host")
    assert effective_mode(None, "source") == ("source", "group")
    assert effective_mode(None, None) == ("full", "group")
    # An unknown stored value is unset, never off.
    assert effective_mode("bogus", "ping") == ("ping", "group")
    assert effective_mode(None, "bogus") == ("full", "group")


def test_validate_mode():
    assert validate_mode(None, allow_inherit=True) is None
    assert validate_mode("", allow_inherit=True) is None
    assert validate_mode(" Ping ", allow_inherit=False) == "ping"
    for bad in ("sometimes", 1, True):
        with pytest.raises(ValueError, match="must be one of"):
            validate_mode(bad, allow_inherit=True)
    with pytest.raises(ValueError):
        validate_mode(None, allow_inherit=False)


def test_what_monitors_a_host():
    assert monitored_by("full", remote=False) == "poll"
    assert monitored_by("full", remote=True) == "remote"
    assert monitored_by("ping", remote=False) == "ping"
    assert monitored_by("ping", remote=True) == "remote"
    assert monitored_by("source", remote=True) == "source"
    assert monitored_by("off", remote=True) == "off"
    assert monitoring_mode.is_polled("full") and monitoring_mode.is_polled("ping")
    assert not monitoring_mode.is_polled("source") and not monitoring_mode.is_polled("off")


def test_a_source_hosts_state_maps_degraded_to_up():
    assert monitoring_mode.entity_poll_status("up") == "ok"
    assert monitoring_mode.entity_poll_status("degraded") == "ok"
    assert monitoring_mode.entity_poll_status("down") == "error"
    assert monitoring_mode.entity_poll_status("unknown") == "unknown"
    assert monitoring_mode.entity_poll_status(None) == "unknown"


def test_the_ping_only_target_turns_snmp_and_ssh_off():
    host = {"id": 1, "device_type": "cisco_ios"}
    target, cfg = monitoring_mode.ping_only_target(host, {"enabled": True, "version": "2c"})
    assert target["device_type"] == "icmp_only" and target["inventory_device_type"] == "cisco_ios"
    assert cfg == {"enabled": False, "version": "2c"}
    assert host["device_type"] == "cisco_ios"  # the inventory row is not changed


def test_the_source_link_needs_all_three_parts():
    assert monitoring_mode.source_key({"source_provider": "cato", "source_org_ref": 2, "source_device_id": "d:7"}) == (
        "cato",
        2,
        "d:7",
    )
    assert (
        monitoring_mode.source_key({"source_provider": "cato", "source_org_ref": None, "source_device_id": "d:7"})
        is None
    )
    assert monitoring_mode.source_key({"source_provider": "", "source_org_ref": 2, "source_device_id": "d:7"}) is None


def test_the_best_effort_match():
    entities = [
        {
            "provider": "aws",
            "org_ref": 1,
            "entity_id": "i-a",
            "name": "web-1",
            "host_id": None,
            "meta": {"ip": "192.0.2.10"},
        },
        {
            "provider": "aws",
            "org_ref": 1,
            "entity_id": "i-b",
            "name": "web-2",
            "host_id": 9,
            "meta": {"ip": "192.0.2.11"},
        },
        {"provider": "azure", "org_ref": 2, "entity_id": "vm-c", "name": "db-1", "host_id": None, "meta": {}},
        {"provider": "azure", "org_ref": 2, "entity_id": "vm-d", "name": "dup", "host_id": None, "meta": {}},
        {"provider": "azure", "org_ref": 3, "entity_id": "vm-e", "name": "dup", "host_id": None, "meta": {}},
    ]
    match = monitored_hosts.match_source_entity
    # The collection's own match first, then the address, then the name.
    assert match({"host_id": 9, "ip_address": "192.0.2.10", "hostname": "x"}, entities)["entity_id"] == "i-b"
    assert match({"host_id": 1, "ip_address": "192.0.2.10", "hostname": "x"}, entities)["entity_id"] == "i-a"
    assert match({"host_id": 1, "ip_address": "198.51.100.1", "hostname": "DB-1"}, entities)["entity_id"] == "vm-c"
    # Ambiguous: no link.
    assert match({"host_id": 1, "ip_address": "198.51.100.1", "hostname": "dup"}, entities) is None


# ── Migration and storage ────────────────────────────────────────────────────


async def test_existing_groups_are_full_and_hosts_inherit():
    group = await db.create_group("Core")
    host = await db.add_host(group, "core-1", "192.0.2.21")
    assert (await db.get_group(group))["monitoring_mode"] == "full"
    stored = await db.get_host(host)
    assert stored["monitoring_mode"] is None
    assert (stored["source_provider"], stored["source_org_ref"], stored["source_device_id"]) == ("", None, "")
    # The migration runs again without harm and changes nothing.
    migration = importlib.import_module("routes.migrations.0167_monitoring_modes")
    conn = await db.get_db()
    try:
        await migration.up(conn)
    finally:
        await conn.close()
    assert (await db.get_group(group))["monitoring_mode"] == "full"


# ── Scheduler ────────────────────────────────────────────────────────────────


async def _fleet() -> dict[str, int]:
    """A group with one host per mode, and a sub-group of an off group."""
    group = await db.create_group("Branch")
    ids = {
        "full": await db.add_host(group, "br-full", "192.0.2.31", "cisco_ios", address_confirmed=True),
        "ping": await db.add_host(group, "br-ping", "192.0.2.32", "cisco_ios", address_confirmed=True),
        "source": await db.add_host(group, "br-source", "192.0.2.33", "cisco_ios", address_confirmed=True),
        "off": await db.add_host(group, "br-off", "192.0.2.34", "cisco_ios", address_confirmed=True),
    }
    for mode in ("ping", "source", "off"):
        await db.set_hosts_monitoring_mode([ids[mode]], mode)
    parent = await db.create_group("Archive")
    await db.set_group_monitoring_mode(parent, "off")
    child = await db.create_group("Archive child", parent_id=parent)
    ids["child"] = await db.add_host(child, "arch-1", "192.0.2.35", "cisco_ios", address_confirmed=True)
    ids["archived"] = await db.add_host(parent, "arch-0", "192.0.2.36", "cisco_ios", address_confirmed=True)
    ids["group"] = group
    return ids


async def test_source_and_off_hosts_are_no_poll_targets_and_ping_is_icmp_only(monkeypatch):
    monkeypatch.setattr(state, "SNMP_PROFILES", {})
    monkeypatch.setattr(state, "GROUP_SNMP_ASSIGNMENTS", {})
    ids = await _fleet()
    targets = {int(h["id"]): (h, cfg) for h, _cred, cfg in await monitoring._build_poll_targets()}
    assert ids["full"] in targets and ids["ping"] in targets
    assert ids["source"] not in targets and ids["off"] not in targets
    assert ids["archived"] not in targets
    # A sub-group does not inherit its parent's mode.
    assert ids["child"] in targets
    ping_host, ping_cfg = targets[ids["ping"]]
    assert ping_host["device_type"] == "icmp_only" and ping_cfg["enabled"] is False
    assert targets[ids["full"]][0]["device_type"] == "cisco_ios"

    # A manual poll says how many hosts it left out and why.
    summary = await monitored_hosts.not_polled_summary()
    assert (summary["source"], summary["off"]) == (1, 2)
    assert "topology source" in summary["message"] and "monitoring off" in summary["message"]


async def test_a_ping_host_is_polled_without_snmp_or_ssh(monkeypatch):
    """The poll of a ping target never opens SNMP or SSH, and a failed ping fails it."""
    host, cfg = monitoring_mode.ping_only_target(
        {"id": 5, "hostname": "edge", "ip_address": "192.0.2.50", "device_type": "cisco_ios"},
        {"enabled": True},
    )

    async def no_reply(*_args, **_kwargs):
        return {"alive": False, "rtt_ms": None, "packet_loss_pct": 100.0, "error": ""}

    monkeypatch.setattr(monitoring, "ICMP_AVAILABLE", True)
    monkeypatch.setattr(monitoring, "ping_host", no_reply)
    real_supports_cli = monitoring.supports_cli
    asked: list[str] = []

    def supports_cli(device_type):
        asked.append(device_type)
        return real_supports_cli(device_type)

    monkeypatch.setattr(monitoring, "supports_cli", supports_cli)
    result = await monitoring._poll_host_monitoring(host, {"username": "x"}, cfg)
    assert result["poll_status"] == "error" and result["cpu_percent"] is None
    # Asked as an ICMP-only device, which never gets an SSH session.
    assert asked == ["icmp_only"] and not real_supports_cli("icmp_only")


# ── Reachability, dashboard, availability ────────────────────────────────────


async def _collect(provider: str, org_ref: int, states: dict[str, str]) -> None:
    """One collection of the source: these devices in these states."""
    await db.apply_topology_entity_states(
        provider,
        org_ref,
        [{"entity_type": "device", "entity_id": d, "name": d, "state": s} for d, s in states.items()],
        org_name="Example source",
    )


@pytest.mark.parametrize("provider", ["meraki", "cato", "aws", "azure"])
async def test_a_source_hosts_state_is_its_entitys(provider):
    group = await db.create_group(f"Imported {provider}")
    await db.set_group_monitoring_mode(group, "source")
    down = await db.add_host(group, "site-a", "192.0.2.61")
    degraded = await db.add_host(group, "site-b", "192.0.2.62")
    unlinked = await db.add_host(group, "site-c", "192.0.2.63")
    await db.set_host_source_link(down, provider, 4, "d:a")
    await db.set_host_source_link(degraded, provider, 4, "d:b")
    await _collect(provider, 4, {"d:a": "up", "d:b": "up"})
    await _collect(provider, 4, {"d:a": "down", "d:b": "degraded"})
    # An old failed poll of a source host is not its state.
    await db.create_monitoring_poll(host_id=unlinked, poll_status="error")

    rows = {
        r["host_id"]: r
        for r in await monitored_hosts.apply_to_dashboard(await db.get_latest_monitoring_polls(limit=None))
    }
    assert rows[down]["poll_status"] == "error" and rows[down]["reachability"] == "down"
    assert rows[down]["down_since"] and rows[down]["monitored_by"] == "source"
    assert rows[degraded]["poll_status"] == "ok" and rows[degraded]["reachability"] == ""
    # No link: treated as off.
    assert unlinked not in rows


async def test_an_off_host_is_not_counted_or_reported_down():
    ids = await _fleet()
    for key in ("full", "off"):
        await db.create_monitoring_poll(host_id=ids[key], poll_status="error")
        await db.record_availability_transition(ids[key], "host", "", "up", "down")
    polls = await db.get_latest_monitoring_polls(limit=None)
    assert {p["host_id"] for p in polls} >= {ids["full"], ids["off"]}
    shown = {p["host_id"] for p in await monitored_hosts.apply_to_dashboard(polls)}
    assert ids["full"] in shown and ids["off"] not in shown
    summary = await db.get_monitoring_summary()
    assert summary["monitored_hosts"] == 1
    # The Off count is the Off list's, within the caller's groups.
    listed = await db.get_latest_monitoring_polls(limit=None, all_hosts=True, monitored_by="off")
    assert summary["off_hosts"] == len(listed) > 0
    assert (await db.get_monitoring_summary(group_ids=[]))["off_hosts"] == 0
    down = {r["host_id"] for r in await db.get_down_host_states(1)}
    assert down == {ids["full"]}
    availability = {h["host_id"] for h in (await db.get_availability_summary())["hosts"]}
    assert ids["full"] in availability and ids["off"] not in availability and ids["source"] not in availability
    targets = {h["host_id"] for h in await db.get_sla_target_hosts()}
    assert ids["full"] in targets and ids["ping"] in targets and ids["off"] not in targets


@pytest.mark.parametrize("by_group", [False, True])
@pytest.mark.parametrize("while_evaluating", [False, True])
async def test_a_poll_finishing_after_off_leaves_no_alert(monkeypatch, by_group, while_evaluating):
    group = await db.create_group("Late")
    host_id = await db.add_host(group, "late-1", "192.0.2.41", "cisco_ios", address_confirmed=True)
    host = await db.get_host(host_id)  # as the poll began

    async def _set_off():
        if by_group:
            await db.set_group_monitoring_mode(group, "off")
        else:
            await db.set_hosts_monitoring_mode([host_id], "off")

    if while_evaluating:
        evaluate = monitoring._evaluate_alerts_for_poll

        async def _evaluate(*args, **kwargs):
            await _set_off()
            return await evaluate(*args, **kwargs)

        monkeypatch.setattr(monitoring, "_evaluate_alerts_for_poll", _evaluate)
    else:
        await _set_off()

    result = monitoring._blank_poll_result(host_id)
    result["cpu_percent"] = 99.0
    await monitoring._process_poll_result(host, result, [])
    alerts = await db.get_monitoring_alerts(host_id=host_id)
    assert [a for a in alerts if a["state"] != "resolved"] == []


async def test_off_closes_polled_dhcp_pool_alerts_only():
    group = await db.create_group("Pools")
    host_id = await db.add_host(group, "dhcp-1", "192.0.2.42", "cisco_ios", address_confirmed=True)
    for key in (f"dhcp_pool:host:{host_id}:LAN:warning", "dhcp_pool:dhcp_server:1:LAN:warning"):
        await db.create_monitoring_alert(host_id, None, "dhcp_pool", "dhcp_pool", "Pool nearly full", dedup_key=key)
    await db.set_hosts_monitoring_mode([host_id], "off")
    assert await db.list_open_monitoring_alert_keys(host_id) == ["dhcp_pool:dhcp_server:1:LAN:warning"]


# ── Import and backfill ──────────────────────────────────────────────────────


@pytest.fixture
def _fresh_snmp_state(monkeypatch):
    monkeypatch.setattr(state, "SNMP_PROFILES", {})
    monkeypatch.setattr(state, "GROUP_SNMP_ASSIGNMENTS", {})


def test_import_links_the_hosts_and_monitors_them_from_the_source(api, _fresh_snmp_state):  # noqa: F811
    built = api.post("/api/sources/sample?provider=fmc")
    assert built.status_code == 201, built.text
    org_ref = built.json()["org_ref"]
    devices = api.get(f"/api/sources/{org_ref}/importable-devices").json()["devices"]
    assert len(devices) >= 3

    # One device is in the inventory already: linked, its mode kept.
    other = api.post("/api/inventory", json={"name": "On-prem"}).json()["id"]
    kept = api.post(
        f"/api/inventory/{other}/hosts",
        json={"hostname": "kept-fw", "ip_address": devices[0]["ip"], "device_type": "cisco_asa"},
    ).json()["id"]

    done = api.post(
        f"/api/sources/{org_ref}/import-devices",
        json={"device_keys": [d["key"] for d in devices[:3]], "new_group_name": "Firewalls"},
    )
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["monitoring_mode"] == {"mode": "source", "set_on": "group"}
    assert body["source_links"]["linked"] == 3
    group = api.get(f"/api/inventory/{body['group']['id']}").json()
    assert group["monitoring_mode"] == "source"
    for host in group["hosts"]:
        assert host["monitoring_mode"] is None and host["effective_monitoring_mode"] == "source"
        assert host["monitoring_mode_source"] == "group" and host["source_linked"] is True
    kept_row = api.get(f"/api/inventory/{other}").json()["hosts"][0]
    assert kept_row["id"] == kept and kept_row["effective_monitoring_mode"] == "full" and kept_row["source_linked"]

    # Into an existing group: the added hosts get their own mode, the group keeps its.
    if len(devices) > 3:
        more = api.post(
            f"/api/sources/{org_ref}/import-devices", json={"device_keys": [devices[3]["key"]], "group_id": other}
        )
        assert more.json()["monitoring_mode"]["set_on"] == "hosts"
        rows = {h["ip_address"]: h for h in api.get(f"/api/inventory/{other}").json()["hosts"]}
        assert rows[devices[3]["ip"]]["monitoring_mode"] == "source"
        assert api.get(f"/api/inventory/{other}").json()["monitoring_mode"] == "full"

    # The Devices list shows every host once with what monitors it.
    listed = api.get("/api/monitoring/polls?all_hosts=true&with_total=true&monitored_by=source").json()
    assert listed["total"] >= 3 and all(p["monitored_by"] == "source" for p in listed["polls"])
    row = listed["polls"][0]
    assert row["effective_monitoring_mode"] == "source" and "source" in row


async def test_the_backfill_links_hosts_imported_before_links():
    group = await db.create_group("Cloud")
    host = await db.add_host(group, "web-1", "192.0.2.71")
    named = await db.add_host(group, "db-1", "198.51.100.5")
    await db.apply_topology_entity_states(
        "aws",
        7,
        [
            {"entity_type": "device", "entity_id": "i-1", "name": "other", "state": "up", "meta": {"ip": "192.0.2.71"}},
            {"entity_type": "device", "entity_id": "i-2", "name": "db-1", "state": "up"},
        ],
    )
    result = await monitored_hosts.backfill_source_links()
    assert result["linked"] == 2
    stored = await db.get_host(host)
    assert (stored["source_provider"], stored["source_org_ref"], stored["source_device_id"]) == ("aws", 7, "i-1")
    assert (await db.get_host(named))["source_device_id"] == "i-2"
    # Never changes a mode, never replaces a link.
    assert stored["monitoring_mode"] is None
    assert (await monitored_hosts.backfill_source_links())["linked"] == 0


def test_the_backfill_admin_action(api):  # noqa: F811
    resp = api.post("/api/sources/link-inventory-hosts")
    assert resp.status_code == 200, resp.text
    assert set(resp.json()) >= {"ok", "checked", "linked"}


# ── API ──────────────────────────────────────────────────────────────────────


def _detail(resp) -> str:
    body = resp.json()
    detail = body.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("message") or "")
    return str((body.get("error") or {}).get("message") or detail or "")


def test_group_and_host_modes_through_the_api(api):  # noqa: F811
    bad = api.post("/api/inventory", json={"name": "Clinic", "monitoring_mode": "sometimes"})
    assert bad.status_code == 400 and "must be one of" in _detail(bad)
    made = api.post("/api/inventory", json={"name": "Clinic", "monitoring_mode": "ping"})
    assert made.status_code == 201 and made.json()["monitoring_mode"] == "ping"
    group = made.json()["id"]
    assert api.post("/api/inventory", json={"name": "Plain"}).json()["monitoring_mode"] == "full"
    # A group always has a mode.
    assert api.put(f"/api/inventory/{group}", json={"name": "Clinic", "monitoring_mode": None}).status_code == 400
    assert api.put(f"/api/inventory/{group}", json={"name": "Clinic", "monitoring_mode": "off"}).status_code == 200
    assert api.get(f"/api/inventory/{group}").json()["monitoring_mode"] == "off"
    # Left out: unchanged.
    assert api.put(f"/api/inventory/{group}", json={"name": "Clinic 2"}).status_code == 200
    assert api.get(f"/api/inventory/{group}").json()["monitoring_mode"] == "off"

    host = {"hostname": "pump-gw", "ip_address": "192.0.2.81", "device_type": "cisco_ios"}
    assert api.post(f"/api/inventory/{group}/hosts", json={**host, "monitoring_mode": "x"}).status_code == 400
    hid = api.post(f"/api/inventory/{group}/hosts", json={**host, "monitoring_mode": "full"}).json()["id"]

    def row() -> dict:
        return api.get(f"/api/inventory/{group}").json()["hosts"][0]

    assert (row()["effective_monitoring_mode"], row()["monitoring_mode_source"]) == ("full", "host")
    assert api.put(f"/api/hosts/{hid}", json={**host, "hostname": "pump-gw2"}).status_code == 200
    assert row()["monitoring_mode"] == "full"
    assert api.put(f"/api/hosts/{hid}", json={**host, "monitoring_mode": None}).status_code == 200
    assert (row()["monitoring_mode"], row()["effective_monitoring_mode"], row()["monitoring_mode_source"]) == (
        None,
        "off",
        "group",
    )
    listed = api.get("/api/inventory?include_hosts=true").json()
    entry = next(g for g in listed if g["id"] == group)
    assert entry["monitoring_mode"] == "off" and entry["hosts"][0]["effective_monitoring_mode"] == "off"

    # Bulk change of selected hosts.
    bulk = api.post("/api/hosts/monitoring-mode", json={"host_ids": [hid], "monitoring_mode": "source"})
    assert bulk.status_code == 200 and bulk.json()["updated"] == 1
    assert row()["effective_monitoring_mode"] == "source" and row()["source_linked"] is False
    assert api.post("/api/hosts/monitoring-mode", json={"host_ids": [], "monitoring_mode": "off"}).status_code == 400
    assert api.post("/api/hosts/monitoring-mode", json={"host_ids": [hid], "monitoring_mode": "y"}).status_code == 400

    # The Devices list: never polled, listed only with all_hosts.
    plain = api.get("/api/monitoring/polls?with_total=true").json()
    assert hid not in {p["host_id"] for p in plain["polls"]}
    every = api.get("/api/monitoring/polls?with_total=true&all_hosts=true").json()
    mine = next(p for p in every["polls"] if p["host_id"] == hid)
    assert mine["monitored_by"] == "source" and mine["source"] is None and mine["poll_status"] == "unknown"
    off = api.get("/api/monitoring/polls?all_hosts=true&monitored_by=off").json()
    assert all(p["monitored_by"] == "off" for p in off)
    assert api.get("/api/monitoring/polls?monitored_by=never").status_code in (400, 422)
