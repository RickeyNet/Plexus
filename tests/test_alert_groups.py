"""The grouped view of the alert list (group by type, source, site, device
type, device).

* counts   - for every grouping, each group's total, severity split and oldest
             alert are those of the list kept to its key, and the groups add
             up to the list, under the list's filters
* scope    - a limited user's groups count only the alerts it may read, and
             an action on an opened group changes only that group
* speed    - 10,000 open alerts group within a second
"""

from __future__ import annotations

import asyncio
import csv
import io
import time

import netcontrol.routes.notification_channels as nc
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring

from mcp_helpers import admin_client, user_client

GROUPINGS = db.ALERT_GROUP_BYS


@pytest.fixture(autouse=True)
async def _quiet_hooks(monkeypatch):
    """No notification engine behind the alerts these tests store."""

    async def _none(alert: dict) -> None:
        return None

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _none)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _none)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", None)
    await nc.stop_dispatcher()
    yield
    await nc.stop_dispatcher()


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


async def _execute(sql: str, params: tuple = ()) -> None:
    conn = await db.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


async def _seed() -> dict:
    """Invented alerts on two groups of devices (one at a site) and without a
    device: every grouping has more than one group and a "none" one."""
    await db.init_db()
    mine = await db.create_group("grp-mine")
    other = await db.create_group("grp-other")
    edge = await db.add_host(mine, "edge-a", "192.0.2.51", "cisco_ios")
    core = await db.add_host(mine, "core-b", "192.0.2.52", "arista_eos")
    far = await db.add_host(other, "far-c", "192.0.2.53", "cisco_ios")
    await _execute("INSERT INTO geo_sites (id, name) VALUES (7001, 'Depot North'), (7002, 'Depot South')")
    await _execute("UPDATE hosts SET site_id = 7001 WHERE id = ?", (edge,))
    await _execute("UPDATE hosts SET site_id = 7002 WHERE id = ?", (far,))

    async def alert(host, alert_type, metric, severity="warning", **kwargs) -> int:
        count = alert.count = alert.count + 1
        kwargs.setdefault("dedup_key", f"grp:{count}")
        return await db.create_monitoring_alert(host, None, alert_type, metric, f"alert {count}", severity, **kwargs)

    alert.count = 0
    ids = {
        "cpu": await alert(edge, "threshold", "cpu", "critical"),
        "mem": await alert(edge, "threshold", "memory"),
        "meraki": await alert(edge, "topology", "meraki connectivity", "info"),
        "egress": await alert(edge, "cato_egress", "cato egress"),
        "cato": await alert(core, "topology", "cato connectivity"),
        "down": await alert(core, "host_down", "reachability", "critical"),
        "far": await alert(far, "threshold", "cpu"),
        "probe_on_device": await alert(
            far, "probe", "probe_down", subject_kind="probe", subject_ref="3", subject_name="Portal"
        ),
        "probe": await alert(
            None, "probe", "probe_down", subject_kind="probe", subject_ref="4", subject_name="Intranet"
        ),
        "service": await alert(
            None, "service", "service_down", subject_kind="service", subject_ref="9", subject_name="Payroll"
        ),
        "old": await alert(core, "threshold", "cpu"),
    }
    # A resolved one is in no count of the open alerts.
    await db.resolve_alerts_by_operator([ids["old"]], "tester")
    await _execute("UPDATE monitoring_alerts SET created_at = '2026-01-02 03:04:05' WHERE id = ?", (ids["mem"],))
    return {"ids": ids, "mine": mine, "other": other, "edge": edge, "core": core, "far": far}


def _groups(client, group_by: str, query: str = "state=open") -> dict:
    resp = client.get(f"/api/monitoring/alerts/groups?group_by={group_by}&{query}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _list(client, query: str) -> list[dict]:
    resp = client.get(f"/api/monitoring/alerts?with_total=true&limit=1000&{query}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == len(body["alerts"])
    return body["alerts"]


def _check_against_list(client, group_by: str, query: str) -> dict[str, set[int]]:
    """Every group's counts are those of its opened list; together the lists
    are the ungrouped one. Returns the alert ids by group key."""
    answer = _groups(client, group_by, query)
    everything = {a["id"] for a in _list(client, query)}
    by_key: dict[str, set[int]] = {}
    for group in answer["groups"]:
        rows = _list(client, f"{query}&group_by={group_by}&group_key={group['key']}")
        by_key[group["key"]] = {a["id"] for a in rows}
        assert group["total"] == len(rows) > 0
        for severity in ("critical", "warning", "info"):
            assert group[severity] == sum(a["severity"] == severity for a in rows)
        assert group["oldest"] == min(a["created_at"] for a in rows)
    totals = [g["total"] for g in answer["groups"]]
    assert totals == sorted(totals, reverse=True)
    assert answer["total"] == sum(totals) == len(everything)
    assert set().union(*by_key.values()) == everything
    return by_key


@pytest.mark.parametrize("group_by", GROUPINGS)
def test_group_counts_match_the_list_under_its_filters(admin, group_by):
    asyncio.run(_seed())
    for query in ("state=open", "state=", "state=open&severity=warning", "state=open&q=edge", "source=cato"):
        _check_against_list(admin, group_by, query)


def test_what_each_grouping_puts_together(admin):
    made = asyncio.run(_seed())
    ids, edge, core, far = made["ids"], made["edge"], made["core"], made["far"]

    def members(group_by: str) -> dict[str, set[str]]:
        names = {v: k for k, v in ids.items()}
        found = _check_against_list(admin, group_by, "state=open")
        return {key: {names[i] for i in rows} for key, rows in found.items()}

    assert members("type") == {
        "threshold": {"cpu", "mem", "far"},
        "topology": {"meraki", "cato"},
        "probe": {"probe", "probe_on_device"},
        "cato_egress": {"egress"},
        "host_down": {"down"},
        "service": {"service"},
    }
    assert members("source") == {
        "device": {"cpu", "mem", "down", "far"},
        "probe": {"probe", "probe_on_device"},
        "meraki": {"meraki"},
        "cato": {"cato"},
        "cato-egress": {"egress"},
        "service": {"service"},
    }
    assert members("site") == {
        "7001": {"cpu", "mem", "meraki", "egress"},
        "7002": {"far", "probe_on_device"},
        "none": {"cato", "down", "probe", "service"},
    }
    assert members("device_type") == {
        "cisco_ios": {"cpu", "mem", "meraki", "egress", "far", "probe_on_device"},
        "arista_eos": {"cato", "down"},
        "none": {"probe", "service"},
    }
    assert members("device") == {
        str(edge): {"cpu", "mem", "meraki", "egress"},
        str(core): {"cato", "down"},
        str(far): {"far", "probe_on_device"},
        "none": {"probe", "service"},
    }
    sites = _groups(admin, "site")["groups"]
    assert {g["key"]: g["name"] for g in sites} == {"7001": "Depot North", "7002": "Depot South", "none": ""}
    first = next(g for g in sites if g["key"] == "7001")
    assert (first["key"], first["critical"], first["warning"], first["info"]) == ("7001", 1, 2, 1)
    assert first["oldest"].startswith("2026-01-02 03:04:05")


def test_a_limited_user_groups_only_what_it_may_read(admin):
    made = asyncio.run(_seed())
    ids = made["ids"]
    user = user_client(
        admin,
        "grp-reader",
        features=["monitoring", "monitoring.write"],
        read_groups=[made["mine"]],
        write_groups=[made["mine"]],
    )
    hidden = {ids[k] for k in ("far", "probe_on_device", "probe", "service")}
    for group_by in GROUPINGS:
        found = _check_against_list(user, group_by, "state=open")
        assert not hidden & set().union(*found.values())
    assert [g["key"] for g in _groups(user, "site")["groups"]] == ["7001", "none"]
    assert str(made["far"]) not in {g["key"] for g in _groups(user, "device")["groups"]}
    # A hidden group, asked for by its key, is empty and cannot be acted on.
    assert _list(user, "group_by=site&group_key=7002") == []
    resp = user.post("/api/monitoring/alerts/acknowledge-matching", json={"group_by": "site", "group_key": "7002"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["acknowledged"] == 0
    assert ids["far"] in {a["id"] for a in _list(admin, "state=open")}


def test_actions_and_export_keep_to_the_opened_group(admin):
    made = asyncio.run(_seed())
    ids = made["ids"]
    export = admin.get("/api/monitoring/alerts/export?state=open&group_by=type&group_key=threshold")
    rows = list(csv.DictReader(io.StringIO(export.text.lstrip("\ufeff"))))
    assert {int(r["Alert ID"]) for r in rows} == {ids["cpu"], ids["mem"], ids["far"]}

    body = {"group_by": "site", "group_key": "7002"}
    resp = admin.post("/api/monitoring/alerts/acknowledge-matching", json=body)
    assert resp.status_code == 200, resp.text
    assert resp.json()["acknowledged"] == 2
    preview = admin.post("/api/monitoring/alerts/resolve-matching", json={**body, "preview": True}).json()
    assert preview["matching"] == 2
    resp = admin.post("/api/monitoring/alerts/resolve-matching", json={**body, "max_id": preview["max_id"]})
    assert resp.json()["resolved"] == 2
    assert {a["id"] for a in _list(admin, "state=open")} == {
        v for k, v in ids.items() if k not in ("far", "probe_on_device", "old")
    }


def test_half_a_group_or_an_unknown_grouping_is_refused(admin):
    asyncio.run(_seed())
    assert admin.get("/api/monitoring/alerts/groups").status_code == 422
    assert admin.get("/api/monitoring/alerts/groups?group_by=owner").status_code == 422
    assert admin.get("/api/monitoring/alerts?group_by=site").status_code == 400
    assert admin.get("/api/monitoring/alerts/export?group_key=7001").status_code == 400
    resp = admin.post("/api/monitoring/alerts/resolve-matching", json={"group_by": "site"})
    assert resp.status_code == 400
    assert len(_list(admin, "state=open")) == 10


async def _seed_many(count: int) -> None:
    await db.init_db()
    group = await db.create_group("grp-many")
    hosts = [await db.add_host(group, f"many-{n}", f"198.51.100.{n + 1}", "cisco_ios") for n in range(200)]
    await _execute(
        f"""INSERT INTO monitoring_alerts (host_id, alert_type, metric, message, severity, dedup_key)
            SELECT {hosts[0]} + (n % {len(hosts)}), 'threshold', 'cpu', 'busy',
                   CASE WHEN n % 3 = 0 THEN 'critical' ELSE 'warning' END, 'many:' || n
            FROM generate_series(1, {int(count)}) AS n"""
    )


def test_ten_thousand_open_alerts_group_within_a_second(admin):
    asyncio.run(_seed_many(10_000))
    for group_by in GROUPINGS:
        started = time.perf_counter()
        answer = _groups(admin, group_by)
        took = time.perf_counter() - started
        print(f"group_by={group_by}: {len(answer['groups'])} groups in {took * 1000:.0f} ms")
        assert answer["total"] == 10_000
        assert took < 1.0, (group_by, took)


def test_stop_targets_name_the_devices_and_collected_items_of_a_group(admin):
    made = asyncio.run(_seed())
    ids = made["ids"]

    async def collected() -> dict[str, int]:
        for entity_id, name in (("d:Q2XX-1", "ap-lobby"), ("d:Q2XX-2", "ap-dock"), ("d:Q2XX-3", "ap-yard")):
            await _execute(
                "INSERT INTO topology_entity_state (provider, org_ref, entity_type, entity_id, name, site,"
                " raw_status, state, state_since, first_seen, last_seen)"
                " VALUES ('meraki', 1, 'device', ?, ?, 'Depot North', 'dormant', 'down', '', '', '')",
                (entity_id, name),
            )
        await _execute("INSERT INTO meraki_alerts (org_ref, alert_key, device_serial) VALUES (1, 'k1', 'Q2XX-3')")

        async def alert(alert_type, dedup_key, **kwargs) -> int:
            kwargs.setdefault("subject_kind", "entity")
            # A ref that names no entity: the dedup key then decides.
            kwargs.setdefault("subject_ref", "unmatched")
            return await db.create_monitoring_alert(
                None, None, alert_type, "collected", alert_type, "warning", dedup_key=dedup_key, **kwargs
            )

        return {
            # By its dedup key (a suffix after an entity id that holds a colon).
            "state": await alert("collected_state", "topo:meraki:1:device:d:Q2XX-1:failover"),
            "sla": await alert("collected_sla", "sla:1", subject_kind="entity", subject_ref="meraki:1:device:d:Q2XX-2"),
            "feed": await alert("collected_feed", "feed:1", subject_kind="vendor_alert", subject_ref="meraki:k1"),
            # An entity no longer tracked is left out.
            "gone": await alert("collected_state", "topo:meraki:1:device:d:GONE"),
        }

    more = asyncio.run(collected())

    def targets(query: str, client=admin) -> dict:
        resp = client.get(f"/api/monitoring/alerts/stop-targets?{query}")
        assert resp.status_code == 200, resp.text
        return resp.json()

    # A group of devices, one of collected items, and a mixed one.
    assert targets("state=open&group_by=type&group_key=threshold") == {
        "host_ids": sorted([made["edge"], made["far"]]),
        "entities": [],
    }
    found = targets("state=open&group_by=type&group_key=collected_state")
    assert found["host_ids"] == []
    assert [e["name"] for e in found["entities"]] == ["ap-lobby"]
    mixed = targets("state=open&severity=warning")
    assert made["edge"] in mixed["host_ids"]
    assert [e["name"] for e in mixed["entities"]] == ["ap-lobby", "ap-dock", "ap-yard"]
    assert set(mixed["entities"][0]) == {"provider", "org_ref", "entity_type", "name", "site", "raw_status"}

    # One alert, of either kind.
    assert targets(f"alert_id={ids['cpu']}") == {"host_ids": [made["edge"]], "entities": []}
    assert [e["name"] for e in targets(f"alert_id={more['feed']}")["entities"]] == ["ap-yard"]
    assert targets(f"alert_id={ids['probe']}") == {"host_ids": [], "entities": []}

    # A limited user gets its own devices only, and no collected item.
    user = user_client(admin, "stop-reader", features=["monitoring"], read_groups=[made["mine"]])
    limited = targets("state=open", user)
    assert limited == {"host_ids": sorted([made["edge"], made["core"]]), "entities": []}
    assert user.get(f"/api/monitoring/alerts/stop-targets?alert_id={more['feed']}").status_code == 404
    assert admin.get("/api/monitoring/alerts/stop-targets?group_by=site").status_code == 400


def test_collected_items_with_no_device_group_by_the_site_and_type_reported(admin):
    """Down collected items at two sites and of two types, none of them
    inventory hosts: a group per site and per type, not "No site"."""

    async def _collected() -> dict[str, int]:
        await db.init_db()
        ids = {}
        for name, entity_type, site in (
            ("ap-1", "device", "Branch North"),
            ("ap-2", "device", "Branch North"),
            ("vpn-1", "tunnel", "Branch North"),
            ("vpn-2", "tunnel", "Branch South"),
            ("vpn-3", "tunnel", ""),
        ):
            await _execute(
                "INSERT INTO topology_entity_state (provider, org_ref, entity_type, entity_id, name, site, state)"
                " VALUES ('meraki', 7, ?, ?, ?, ?, 'down')",
                (entity_type, name, name, site),
            )
            ids[name] = await db.create_monitoring_alert(
                None,
                None,
                "topology_availability",
                f"topology {entity_type}",
                f"{name} is down",
                "critical",
                dedup_key=f"topo:meraki:7:{entity_type}:{name}",
                subject_kind="entity",
                subject_ref=f"meraki:7:{entity_type}:{name}",
                subject_name=name,
            )
        return ids

    ids = asyncio.run(_collected())
    names = {v: k for k, v in ids.items()}

    def members(group_by: str) -> dict[str, set[str]]:
        found = _check_against_list(admin, group_by, "state=open")
        return {key: {names[i] for i in rows} for key, rows in found.items()}

    assert members("site") == {
        "collected:Branch North": {"ap-1", "ap-2", "vpn-1"},
        "collected:Branch South": {"vpn-2"},
        "none": {"vpn-3"},
    }
    assert members("device_type") == {
        "collected:tunnel": {"vpn-1", "vpn-2", "vpn-3"},
        "collected:device": {"ap-1", "ap-2"},
    }
    assert _groups(admin, "site")["groups"][0]["name"] == "Branch North"
