"""Alerts carry the exact link to what they are about (MP-02).

* subject  - GET /api/monitoring/alerts keeps the alerts about one probe,
             path test, service or feed entry by its id, never by name: a
             look-alike name or a rename changes nothing; the count and
             "acknowledge all matching" narrow alike
* entity   - an integration entity's alerts: its state, failover and expiry
             alerts, its SLA alerts and the vendor feed alerts about it
             (a feed entry naming the entity, a Meraki alert of the device)
* ap, cert - an access point's alerts by its keys, a certificate's by
             ``tlscert:<id>``; an unknown one matches nothing
* links    - a feed entry and a Cato check finding carry the key of the
             entity they are about; a certificate reason its key
"""

from __future__ import annotations

import asyncio

import netcontrol.routes.notification_channels as nc
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import host_health, wireless_health
from netcontrol.routes import cato_egress_check, meraki_alerts, vendor_alerts

from mcp_helpers import admin_client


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


ENTITY = "cato:3:site:s-9"
MERAKI_DEVICE = "meraki:4:device:d:Q2AA-BBBB-CCCC"


async def _execute(sql: str, params: tuple) -> None:
    conn = await db.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


async def _alerts() -> dict[str, int]:
    """Invented alerts: two probes with look-alike names, a service, an
    entity's own, SLA and feed alerts, an access point's and a
    certificate's."""
    await db.init_db()
    host = await db.add_host(await db.create_group("subj-site"), "edge-subj", "192.0.2.41")

    async def hostless(kind: str, ref: str, name: str, key: str, metric: str = "probe_down") -> int:
        return await db.create_monitoring_alert(
            None,
            None,
            "t",
            metric,
            f"{name} down",
            dedup_key=key,
            subject_kind=kind,
            subject_ref=ref,
            subject_name=name,
        )

    made = {
        "probe5": await hostless("probe", "5", "Portal", "probe:5:down"),
        # A look-alike: a name search for "Portal" finds both.
        "probe50": await hostless("probe", "50", "Portal 2", "probe:50:down"),
        "service": await hostless("service", "4", "Payroll", "service:4", "service_down"),
        "entity_state": await db.create_monitoring_alert(
            host, None, "topology", "topology site", "site down", dedup_key=f"topo:{ENTITY}"
        ),
        "entity_failover": await db.create_monitoring_alert(
            host, None, "topology", "topology site", "failover", dedup_key=f"topo:{ENTITY}:failover:backup"
        ),
        "entity_sla": await hostless("entity", ENTITY, "Branch One", "sla:7:entity"),
        # Another entity whose key starts like this one's: not about it.
        "other_entity": await db.create_monitoring_alert(
            host, None, "topology", "topology site", "down", dedup_key=f"topo:{ENTITY}0"
        ),
        "feed": await hostless(
            "vendor_alert", "cato:k-site-down", "Branch One", "vendor:cato:k-site-down", "cato alert"
        ),
        "feed_other": await hostless("vendor_alert", "cato:k-other", "Branch Two", "vendor:cato:k-other", "cato alert"),
        "meraki": await hostless("vendor_alert", "meraki:mk-1", "ap-lobby", "meraki:mk-1", "meraki connectivity"),
        "ap": await db.create_monitoring_alert(
            host, None, "threshold", "wireless_ap_down", "ap down", dedup_key=f"{host}:wireless_ap_down:aa:bb"
        ),
        "ap_other": await db.create_monitoring_alert(
            host, None, "threshold", "wireless_ap_down", "ap down", dedup_key=f"{host}:wireless_ap_down:aa:bc"
        ),
        "cert": await db.create_monitoring_alert(
            host, None, "tls_certificate", "cert_expiry", "expires", dedup_key="tlscert:12:expiry:critical"
        ),
        "cert_other": await db.create_monitoring_alert(
            host, None, "tls_certificate", "cert_expiry", "expires", dedup_key="tlscert:120:expiry:critical"
        ),
    }
    await _execute(
        """INSERT INTO vendor_alerts (provider, org_ref, alert_key, entity_type, entity_id, entity_name)
           VALUES ('cato', 3, 'k-site-down', 'site', 's-9', 'Branch One'),
                  ('cato', 3, 'k-other', 'site', 's-10', 'Branch Two')""",
        (),
    )
    await _execute(
        "INSERT INTO meraki_alerts (alert_key, org_ref, device_serial) VALUES ('mk-1', 4, 'Q2AA-BBBB-CCCC')", ()
    )
    made["host"] = host
    return made


async def _ids(**filters) -> set[int]:
    rows = await db.get_monitoring_alerts(**filters)
    assert await db.count_monitoring_alerts(**filters) == len(rows)
    return {int(r["id"]) for r in rows}


async def test_a_subject_is_kept_by_its_id_not_its_name():
    made = await _alerts()
    assert await _ids(subject_kind="probe", subject_ref="5") == {made["probe5"]}
    assert await _ids(subject_kind="probe", subject_ref="50") == {made["probe50"]}
    assert await _ids(subject_kind="service", subject_ref="4") == {made["service"]}
    # A probe id is not a service id.
    assert await _ids(subject_kind="service", subject_ref="5") == set()
    # The name search this replaces finds the look-alike too.
    assert await _ids(search="Portal") >= {made["probe5"], made["probe50"]}
    with pytest.raises(ValueError):
        await db.get_monitoring_alerts(subject_kind="host", subject_ref="1")


async def test_an_entity_has_its_own_sla_and_feed_alerts():
    made = await _alerts()
    assert await _ids(subject_kind="entity", subject_ref=ENTITY) == {
        made["entity_state"],
        made["entity_failover"],
        made["entity_sla"],
        made["feed"],
    }
    # A Meraki device: the Meraki alerts of its serial.
    assert await _ids(subject_kind="entity", subject_ref=MERAKI_DEVICE) == {made["meraki"]}
    # Not a key: nothing.
    assert await _ids(subject_kind="entity", subject_ref="cato:x:site") == set()


async def test_exact_keys_and_acknowledge_matching():
    made = await _alerts()
    assert await _ids(dedup_keys=[f"{made['host']}:wireless_ap_down:aa:bb"]) == {made["ap"]}
    assert await _ids(dedup_keys=[]) == set()
    assert await _ids(dedup_key="tlscert:12") == {made["cert"]}
    assert (await db.acknowledge_matching_alerts("tester", subject_kind="probe", subject_ref="5"))[0] == 1
    assert made["probe50"] in await _ids(acknowledged=False)
    assert made["probe5"] not in await _ids(acknowledged=False)


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


def _listed(admin, query: str) -> set[int]:
    resp = admin.get(f"/api/monitoring/alerts?with_total=true&{query}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == len(body["alerts"])
    return {int(a["id"]) for a in body["alerts"]}


def test_the_alert_list_takes_a_subject(admin, monkeypatch):
    made = asyncio.run(_alerts())
    host = made["host"]

    async def ap(ap_id: int) -> dict | None:
        return {"id": 3, "ap_key": "aa:bb", "source": "snmp", "host_id": host, "org_ref": None} if ap_id == 3 else None

    monkeypatch.setattr(db, "get_wireless_ap", ap)
    assert _listed(admin, "subject_kind=probe&subject_ref=5") == {made["probe5"]}
    assert _listed(admin, f"subject_kind=entity&subject_ref={ENTITY}") == {
        made["entity_state"],
        made["entity_failover"],
        made["entity_sla"],
        made["feed"],
    }
    assert _listed(admin, "subject_kind=ap&subject_ref=3") == {made["ap"]}
    assert _listed(admin, "subject_kind=ap&subject_ref=99") == set()
    for ref in ("scan:12", "manual:12", "12"):
        assert _listed(admin, f"subject_kind=certificate&subject_ref={ref}") == {made["cert"]}
    assert _listed(admin, "subject_kind=certificate&subject_ref=bogus") == set()
    assert admin.get("/api/monitoring/alerts?subject_kind=probe").status_code == 400
    assert admin.get("/api/monitoring/alerts?subject_kind=host&subject_ref=1").status_code == 422
    # Acknowledge all matching takes the same subject.
    resp = admin.post(
        "/api/monitoring/alerts/acknowledge-matching", json={"subject_kind": "certificate", "subject_ref": "scan:12"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["acknowledged"] == 1
    assert _listed(admin, "subject_kind=certificate&subject_ref=12&acknowledged=false") == set()


def test_an_access_point_has_the_keys_of_its_own_alerts():
    snmp = {"ap_key": "aa:bb", "source": "snmp", "host_id": 7, "org_ref": None}
    assert wireless_health.ap_alert_keys(snmp) == [
        "7:wireless_ap_down:aa:bb",
        "7:wireless_channel_util:aa:bb",
        "7:wireless_ap_clients:aa:bb",
    ]
    meraki = {"ap_key": "Q2AA", "source": "meraki", "host_id": None, "org_ref": 4}
    assert wireless_health.ap_alert_keys(meraki) == [
        "wireless:meraki:4:wireless_channel_util:Q2AA",
        "wireless:meraki:4:wireless_ap_clients:Q2AA",
    ]
    assert wireless_health.ap_alert_keys({"ap_key": "", "host_id": 7}) == []


def test_feed_entries_and_findings_carry_their_entity_key():
    assert (
        vendor_alerts.entity_key({"provider": "cato", "org_ref": 3, "entity_type": "site", "entity_id": "s-9"})
        == ENTITY
    )
    assert vendor_alerts.entity_key({"provider": "cato", "org_ref": 3, "entity_type": "", "entity_id": ""}) == ""
    assert meraki_alerts.entity_key({"org_ref": 4, "device_serial": "Q2AA-BBBB-CCCC"}) == MERAKI_DEVICE
    assert meraki_alerts.entity_key({"org_ref": 4, "device_serial": ""}) == ""
    rids = {"i-0abc", "vgw-1"}
    assert cato_egress_check._resource_of("i-0abc", rids) == "i-0abc"
    assert cato_egress_check._resource_of("vgw:vgw-1", rids) == "vgw-1"
    assert cato_egress_check._resource_of("x:cloud:vgw-1", rids) == "vgw-1"
    assert cato_egress_check._resource_of("i-0abcd", rids) == ""


async def test_a_finding_names_the_entity_of_its_resource(monkeypatch):
    async def states(provider: str, *args, **kwargs) -> list[dict]:
        rows = {
            "aws": [
                {"provider": "aws", "org_ref": 2, "entity_type": "device", "entity_id": "i:i-0abc"},
                # One resource in two accounts: no single entity to name.
                {"provider": "aws", "org_ref": 2, "entity_type": "device", "entity_id": "i:i-0dup"},
                {"provider": "aws", "org_ref": 5, "entity_type": "device", "entity_id": "i:i-0dup"},
            ]
        }
        return rows.get(provider, [])

    monkeypatch.setattr(db, "list_topology_entity_states", states)
    keys = await cato_egress_check._resource_entity_keys(
        [
            {"provider": "aws", "resource_id": "i-0abc"},
            {"provider": "aws", "resource_id": "i-0dup"},
            {"provider": "aws", "resource_id": "i-0none"},
            {"provider": "", "resource_id": ""},
        ]
    )
    assert keys == {("aws", "i-0abc"): "aws:2:device:i:i-0abc"}


def test_a_certificate_reason_names_its_key():
    reasons = [
        {"subject": {"type": "certificate", "id": 3, "name": ""}},
        {"subject": {"type": "certificate", "id": 9, "name": ""}},
        {"subject": {"type": "probe", "id": 3, "name": ""}},
    ]
    host_health._add_certificate_keys(reasons, [{"id": 3, "source": "manual"}])
    assert reasons[0]["subject"]["key"] == "manual:3"
    # Not one of the host's certificates (or not a certificate): no key.
    assert "key" not in reasons[1]["subject"]
    assert "key" not in reasons[2]["subject"]
    assert host_health.certificate_key({"id": 12, "source": "scan"}) == "scan:12"
