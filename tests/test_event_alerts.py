"""Monitoring > Events: the alert a stored syslog message or trap raised, and
the event detail route (``netcontrol.event_alerts``,
``GET /api/metrics/events`` and ``GET /api/metrics/events/{id}``)."""

from __future__ import annotations

import routes.database as db
from netcontrol import event_alerts as ea, syslog_rules as sr

from mcp_helpers import user_client
from test_snmp_traps import (  # noqa: F401 - admin and engine are fixtures
    LINK_DOWN,
    _host,
    _open,
    _receive,
    admin,
    engine,
)
from test_trap_custom_rules import BGP_DOWN_TEXT, clog

BGP_DOWN = f"%BGP-5-ADJCHANGE: {BGP_DOWN_TEXT}"


async def _events(host_id: int, event_type: str) -> list[dict]:
    return await db.get_trap_syslog_events(event_type, host_id)


async def _store_syslog(host_id: int | None, source_ip: str, message: str, ago: int = 0) -> None:
    conn = await db.get_db()
    try:
        await conn.execute(
            "INSERT INTO trap_syslog_events (source_ip, host_id, event_type, facility, severity, message, raw_data, "
            "received_at) VALUES (?, ?, 'syslog', '23', 'notice', ?, ?, datetime('now', ?))",
            (source_ip, host_id, message, f"<189>{message}", f"-{int(ago)} seconds"),
        )
        await conn.commit()
    finally:
        await conn.close()


def test_facility_names():
    assert ea.facility_name("23") == "local7"
    assert ea.facility_name("0") == "kern"
    assert ea.facility_name("99") == "99"
    assert ea.facility_name("") == ""


async def test_a_trap_links_to_the_alert_it_raised(engine):  # noqa: F811
    host_id = await _host("ev-trap1", "192.0.2.140")
    await _receive("192.0.2.140", LINK_DOWN)
    alert = (await _open(host_id))[f"trap:link_down:{host_id}:ifIndex 12"]
    events = await ea.attach_alerts(await _events(host_id, "trap"))
    assert events[0]["in_inventory"] is True
    assert events[0]["alert"] == {
        "id": alert["id"],
        "rule_key": "link_down",
        "rule_name": "Interface down",
        "rule_source": "trap",
        "severity": "warning",
        "acknowledged": False,
    }


async def test_a_clog_trap_links_to_its_syslog_alert(engine):  # noqa: F811
    host_id = await _host("ev-trap2", "192.0.2.141")
    await _receive("192.0.2.141", clog("BGP", 6, "ADJCHANGE", BGP_DOWN_TEXT))
    alert = (await _open(host_id))[f"syslog:bgp_neighbor:{host_id}:203.0.113.2"]
    [event] = await ea.attach_alerts(await _events(host_id, "trap"))
    assert (event["alert"]["id"], event["alert"]["rule_source"]) == (alert["id"], "syslog")


async def test_a_syslog_message_links_to_its_alert_and_others_do_not(engine):  # noqa: F811
    host_id = await _host("ev-sys1", "192.0.2.142")
    await _store_syslog(host_id, "192.0.2.142", BGP_DOWN)
    await sr.process_syslog_batch([(host_id, BGP_DOWN)])
    alert = (await _open(host_id))[f"syslog:bgp_neighbor:{host_id}:203.0.113.2"]
    # A message no rule raised on, and the same message long before the alert.
    await _store_syslog(host_id, "192.0.2.142", "%SYS-5-RESTART: System restarted")
    await _store_syslog(host_id, "192.0.2.142", BGP_DOWN, ago=86400)
    events = await ea.attach_alerts(await _events(host_id, "syslog"))
    assert len(events) == 3
    linked = [e for e in events if e["alert"]]
    assert [e["alert"]["id"] for e in linked] == [alert["id"]]
    assert linked[0]["message"] == BGP_DOWN and linked[0]["received_at"] != min(e["received_at"] for e in events)
    rule = next(r for r in await sr.get_rules() if r.key == "bgp_neighbor")
    assert (linked[0]["alert"]["rule_name"], linked[0]["alert"]["rule_source"]) == (rule.name, "syslog")


async def test_an_unknown_sender_says_so_and_has_no_alert():
    await db.init_db()
    await _store_syslog(None, "198.51.100.143", BGP_DOWN)
    rows = [e for e in await db.get_trap_syslog_events("syslog") if e["source_ip"] == "198.51.100.143"]
    [event] = await ea.attach_alerts(rows)
    assert (event["in_inventory"], event["alert"]) == (False, None)


# ── API ──────────────────────────────────────────────────────────────────────


def _event(client, source_ip: str, event_type: str) -> dict:
    events = client.get("/api/metrics/events", params={"event_type": event_type, "limit": 500}).json()
    return next(e for e in events if e["source_ip"] == source_ip)


def test_the_event_list_and_detail_routes(admin):  # noqa: F811
    portal = admin.raw.portal
    group_id = portal.call(db.create_group, "grp-ev-api")
    host_id = portal.call(db.add_host, group_id, "ev-api1", "192.0.2.144", "cisco_ios")
    portal.call(
        db.create_trap_syslog_events_batch,
        [
            (
                "192.0.2.144",
                host_id,
                "trap",
                "",
                "warning",
                "1.3.6.1.6.3.1.1.5.3",
                "linkDown: ifIndex 12",
                LINK_DOWN.hex(),
                "udp",
            ),
            ("198.51.100.145", None, "syslog", "23", "notice", "", BGP_DOWN, f"<189>{BGP_DOWN}", "tcp"),
        ],
    )
    alert_id = portal.call(
        lambda: db.create_monitoring_alert(
            host_id=host_id,
            poll_id=None,
            alert_type="trap",
            metric="trap_link_down",
            message="Interface down on ifIndex 12",
            severity="warning",
            dedup_key=f"trap:link_down:{host_id}:ifIndex 12",
        )
    )
    trap = _event(admin, "192.0.2.144", "trap")
    assert trap["in_inventory"] is True and trap["alert"]["id"] == alert_id
    assert trap["alert"]["rule_name"] == "Interface down"
    unknown = _event(admin, "198.51.100.145", "syslog")
    assert (unknown["in_inventory"], unknown["alert"]) == (False, None)

    detail = admin.get(f"/api/metrics/events/{trap['id']}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert "raw_data" not in body and body["hostname"] == "ev-api1"
    assert body["decoded"]["name"] == "linkDown"
    assert [m["key"] for m in body["decoded"]["matches"]] == ["link_down"]
    assert any(v["name"] == "ifDescr" and v["label"] == "GigabitEthernet1/0/12" for v in body["decoded"]["varbinds"])
    assert body["alert"]["id"] == alert_id

    syslog = admin.get(f"/api/metrics/events/{unknown['id']}").json()
    assert (syslog["facility_name"], syslog["raw"], syslog["in_inventory"]) == ("local7", f"<189>{BGP_DOWN}", False)
    assert syslog["decoded"]["tag"] == "BGP-5-ADJCHANGE" and syslog["decoded"]["text"] == BGP_DOWN_TEXT
    assert [m["key"] for m in syslog["decoded"]["matches"]] == ["bgp_neighbor"]

    assert admin.get("/api/metrics/events/99999999").status_code == 404

    # A user limited to another group reads neither: not the host's, not an unknown sender's.
    other = portal.call(db.create_group, "grp-ev-other")
    scoped = user_client(admin, "ev-scoped", features=["monitoring"], read_groups=[other])
    assert scoped.get(f"/api/metrics/events/{trap['id']}").status_code == 404
    assert scoped.get(f"/api/metrics/events/{unknown['id']}").status_code == 404
    reader = user_client(admin, "ev-reader", features=["monitoring"], read_groups=[group_id])
    assert reader.get(f"/api/metrics/events/{trap['id']}").status_code == 200
    nobody = user_client(admin, "ev-nomon", features=["inventory"])
    assert nobody.get(f"/api/metrics/events/{trap['id']}").status_code == 403
