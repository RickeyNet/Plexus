"""Meraki's own alerts explaining a topology availability alert.

Covers, with invented data only (the Meraki sample snapshot, made-up
serials and networks):
  * matching (``netcontrol.integrations.meraki.incident_match``) - every
    product family, resource identity (device, multi-device scope, link
    end, network, site member), time (active, resolved, late), ambiguous
    and no matches, and the message summary;
  * raising (``netcontrol.routes.topology_availability``) - the degraded
    alert names what Meraki reports, keeps its dedup key, mutes and
    notification deduplication, and goes out unchanged when the Meraki
    alerts cannot be read;
  * reading (``netcontrol.routes.meraki_incident_evidence``) - the alert
    detail shows evidence that arrived after the alert and the resolution
    of a matched Meraki alert, scoped to the caller's hosts.
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime, timedelta

import netcontrol.routes.meraki_incident_evidence as evidence
import netcontrol.routes.state as state
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations.meraki import incident_match as im
from netcontrol.integrations.meraki.normalize import build_snapshot as build_meraki
from netcontrol.integrations.meraki.sample import build_sample_raw as meraki_raw

from mcp_helpers import admin_client

START = "2026-11-10 08:00:00"
FAMILIES = [
    ("appliance", "MX68"),
    ("switch", "MS120-8"),
    ("wireless", "MR46"),
    ("camera", "MV12"),
    ("cellularGateway", "MG41"),
    ("sensor", "MT10"),
]


def _row(key: str, **fields) -> dict:
    row = {
        "alert_key": key,
        "title": "Alert",
        "message": "",
        "severity": "warning",
        "status": "open",
        "started_at": "2026-11-10 07:50:00",
        "resolved_at": "",
        "first_seen": "2026-11-10 07:50:00",
        "last_seen": "2026-11-10 07:55:00",
        "device_serial": "",
        "device_name": "",
        "device_model": "",
        "product_type": "",
        "network_id": "N_1",
        "network_name": "Branch",
        "host_id": None,
        "seen_via": ["poll"],
        "detail": {},
    }
    row.update(fields)
    return row


def _device(serial: str, kind: str = "wireless", model: str = "MR46", site: str = "Branch") -> dict:
    return {
        "provider": "meraki",
        "org_ref": 1,
        "entity_type": "device",
        "entity_id": f"d:{serial}",
        "name": serial.lower(),
        "site": site,
        "model": model,
        "meta": {"kind": kind, "serial": serial},
    }


# ── Matching ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("family", "model"), FAMILIES)
def test_every_product_family_matches_by_serial_and_its_own_network_rows(family, model):
    entity = _device("Q2XX-0001", family, model)
    rows = [
        _row("k-own", device_serial="q2xx-0001", product_type=family, title="Own"),
        _row("k-net-same", product_type=family, title="Network same family"),
        _row("k-net-none", title="Network, no family"),
        _row("k-net-other", product_type="systemsManager", title="Network other family"),
        _row("k-other-device", device_serial="Q2XX-0002", product_type=family),
    ]
    result = im.explain(entity, rows, start=START)
    assert [(m["alert_key"], m["match"]) for m in result["matches"]] == [
        ("k-own", "resource"),
        ("k-net-none", "network"),
        ("k-net-same", "network"),
    ]
    assert result["ambiguous"] is False and result["total"] == 3
    assert im.summary_text(result) == ". Meraki reports: Own"


@pytest.mark.parametrize(("family", "model"), FAMILIES)
def test_product_family_from_type_or_model(family, model):
    assert im.product_family(family) == family
    assert im.product_family(family.upper()) == family
    assert im.product_family("", model) == family
    assert im.product_family("", "XYZ-1") == ""


def test_a_network_row_of_another_family_is_not_matched_by_model():
    # The device's family comes from its model when its kind is unknown.
    entity = _device("Q2MV-0001", kind="", model="MV12")
    rows = [_row("k-wireless", device_model="", product_type="wireless")]
    assert im.explain(entity, rows, start=START)["matches"] == []


def test_no_match_leaves_the_message_unchanged():
    entity = _device("Q2AP-0001")
    rows = [
        _row("k-other", device_serial="Q2AP-0999"),
        _row("k-other-net", network_id="N_2", network_name="Elsewhere"),
    ]
    result = im.explain(entity, rows, start=START)
    assert result == {"source": "meraki", "matches": [], "total": 0, "ambiguous": False}
    assert im.summary_text(result) == "" and im.summary_text(None) == ""


def test_several_rows_about_the_device_are_ambiguous():
    entity = _device("Q2AP-0001")
    rows = [
        _row("k-a", device_serial="Q2AP-0001", title="High packet loss", severity="warning"),
        _row("k-b", device_serial="Q2AP-0001", title="Unreachable", severity="critical"),
        _row("k-c", title="Network-wide DHCP failures"),
    ]
    result = im.explain(entity, rows, start=START)
    assert result["ambiguous"] is True
    # The worst severity first; the network row after both device rows.
    assert [m["alert_key"] for m in result["matches"]] == ["k-b", "k-a", "k-c"]
    assert im.summary_text(result) == (". Meraki reports 2 alerts that may explain it: Unreachable; High packet loss")


def test_more_than_three_ambiguous_rows_are_counted():
    rows = [_row(f"k-{n}", device_serial="Q2AP-0001", title=f"Alert {n}") for n in range(5)]
    text = im.summary_text(im.explain(_device("Q2AP-0001"), rows, start=START))
    assert text.startswith(". Meraki reports 5 alerts") and text.endswith("; and 2 more")


def test_a_scoped_multi_device_incident_matches_every_listed_device():
    resources = [{"serial": "Q2SW-0001", "name": "sw-1"}, {"serial": "Q2SW-0002"}, {"deviceSerial": "Q2SW-0003"}]
    rows = [_row("k-scope", device_serial="Q2SW-0001", title="Port errors", detail={"resources": resources})]
    primary = im.explain(_device("Q2SW-0001", "switch", "MS120"), rows, start=START)
    listed = im.explain(_device("Q2SW-0003", "switch", "MS120"), rows, start=START)
    unlisted = im.explain(_device("Q2SW-0004", "switch", "MS120"), rows, start=START)
    assert [m["match"] for m in primary["matches"]] == ["resource"]
    assert [m["match"] for m in listed["matches"]] == ["scope"]
    assert unlisted["matches"] == []
    # The listed device is named, the evidence is kept whole.
    assert im.summary_text(listed).startswith(". Meraki reports: Port errors on Q2SW-0001")
    assert listed["matches"][0]["detail"]["resources"] == resources


def test_a_size_marker_instead_of_resources_matches_only_the_primary():
    rows = [_row("k", device_serial="Q2SW-0001", detail={"resources": {"truncated": True, "size": 9000}})]
    assert im.explain(_device("Q2SW-0002", "switch", "MS120"), rows, start=START)["matches"] == []


def test_links_match_by_their_end_devices():
    uplink = {
        "entity_type": "uplink",
        "entity_id": "uplink:w:Q2MX-0001:wan1>d:Q2MX-0001:wan1",
        "name": "mx wan1",
        "site": "Branch",
        "meta": {"kind": "uplink", "a": "w:Q2MX-0001:wan1", "b": "d:Q2MX-0001"},
    }
    tunnel = {
        "entity_type": "tunnel",
        "entity_id": "vpn:d:Q2MX-0001>d:Q2MX-0002",
        "site": "Branch",
        "meta": {"a": "d:Q2MX-0001", "b": "d:Q2MX-0002"},
    }
    rows = [
        _row("k-wan", device_serial="Q2MX-0001", title="Uplink down"),
        _row("k-peer", device_serial="Q2MX-0002", title="VPN peer unreachable"),
        _row("k-net", title="Network-wide"),
    ]
    assert [m["alert_key"] for m in im.explain(uplink, rows, start=START)["matches"]] == ["k-wan"]
    result = im.explain(tunnel, rows, start=START)
    assert {m["alert_key"] for m in result["matches"]} == {"k-wan", "k-peer"} and result["ambiguous"] is True


def test_a_site_matches_its_network_rows_before_its_devices_rows():
    site = {"entity_type": "site", "entity_id": "N_1", "name": "Branch", "site": "Branch", "meta": {}}
    rows = [
        _row("k-dev", device_serial="Q2AP-0001", title="AP down"),
        _row("k-net", title="VPN connectivity changed"),
        _row("k-elsewhere", network_id="N_2", network_name="Branch"),  # same name, another network
    ]
    result = im.explain(site, rows, start=START)
    assert [(m["alert_key"], m["match"]) for m in result["matches"]] == [("k-net", "resource"), ("k-dev", "member")]
    assert result["ambiguous"] is False


def test_time_window_active_resolved_and_late():
    entity = _device("Q2AP-0001")
    rows = [
        # Resolved long before the alert: not an explanation.
        _row("k-old", device_serial="Q2AP-0001", status="resolved", resolved_at="2026-11-10 07:00:00"),
        # Resolved just before (within the grace): still an explanation.
        _row("k-grace", device_serial="Q2AP-0001", status="resolved", resolved_at="2026-11-10 07:50:00"),
        # Resolved while the alert was open.
        _row("k-later", device_serial="Q2AP-0001", status="resolved", resolved_at="2026-11-10 09:00:00"),
        # First heard of after the alert was raised.
        _row(
            "k-late",
            device_serial="Q2AP-0001",
            started_at="2026-11-10T08:10:00Z",
            first_seen="2026-11-10 08:12:00",
        ),
        # Began after the alert was closed.
        _row("k-after", device_serial="Q2AP-0001", started_at="2026-11-10 12:00:00", first_seen="2026-11-10 12:00:00"),
    ]
    result = im.explain(entity, rows, start=START, end="2026-11-10 10:00:00")
    by_key = {m["alert_key"]: m for m in result["matches"]}
    assert set(by_key) == {"k-grace", "k-later", "k-late"}
    assert by_key["k-late"]["late"] is True and by_key["k-later"]["late"] is False
    assert by_key["k-later"]["status"] == "resolved" and by_key["k-later"]["resolved_at"] == "2026-11-10 09:00:00"
    # Open before resolved.
    assert result["matches"][0]["alert_key"] == "k-late"
    # Still open (no end): the row that began later matches too.
    assert "k-after" in {m["alert_key"] for m in im.explain(entity, rows, start=START)["matches"]}


def test_a_row_listed_twice_counts_once_and_bad_times_are_tolerated():
    rows = [_row("k", device_serial="Q2AP-0001"), _row("k", device_serial="Q2AP-0001")]
    rows.append(_row("k-bad", device_serial="Q2AP-0001", started_at="soon", first_seen=""))
    result = im.explain(_device("Q2AP-0001"), rows, start="not a time")
    assert sorted(m["alert_key"] for m in result["matches"]) == ["k", "k-bad"]
    assert im.parse_when("2026-11-10T08:00:00+02:00") == datetime(2026, 11, 10, 6, 0, tzinfo=UTC)


def test_entity_of_key_reads_only_meraki_state_alert_keys():
    assert evidence.entity_of_key("topo:meraki:13:device:d:Q2MX-0000-0001") == {
        "provider": "meraki",
        "org_ref": 13,
        "entity_type": "device",
        "entity_id": "d:Q2MX-0000-0001",
    }
    assert evidence.entity_of_key("topo:meraki:13:uplink:uplink:w:X:wan1>d:X:wan1")["entity_id"] == (
        "uplink:w:X:wan1>d:X:wan1"
    )
    for key in (
        "topo:cato:13:site:s1",
        "topo:meraki:13:device:d:X:failover:master",
        "topo:meraki:13:certificate:c1:expiry:expired",
        "topo:meraki:x:device:d:X",
        "meraki:13:d:X:device_down",
        "",
    ):
        assert evidence.entity_of_key(key) is None


# ── Raising and reading (Postgres) ───────────────────────────────────────────


@pytest.fixture
def notifications(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    return events


_COLUMNS = (
    "alert_key",
    "org_ref",
    "network_id",
    "network_name",
    "device_serial",
    "device_name",
    "product_type",
    "alert_type",
    "condition",
    "title",
    "message",
    "severity",
    "status",
    "started_at",
    "resolved_at",
    "first_seen",
    "last_seen",
    "seen_via",
    "detail_json",
    "host_id",
)


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M:%S")


async def _store(key: str, org_ref: int, serial: str, *, at: str, **fields) -> None:
    values = {
        "alert_key": key,
        "org_ref": org_ref,
        "network_id": "N_HQ",
        "network_name": "HQ-DataCenter",
        "device_serial": serial,
        "device_name": serial.lower(),
        "product_type": "wireless",
        "alert_type": "high_packet_loss",
        "condition": "high_packet_loss",
        "title": "High packet loss",
        "message": "High packet loss on the wireless uplink",
        "severity": "warning",
        "status": "open",
        "started_at": at,
        "resolved_at": "",
        "first_seen": at,
        "last_seen": at,
        "seen_via": "poll",
        "detail_json": json.dumps({"resources": [{"serial": serial}], "alert_data": {"lossPercent": 12.5}}),
        "host_id": None,
    }
    values.update(fields)
    db = await db_module.get_db()
    try:
        await db.execute(
            f"INSERT INTO meraki_alerts ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' for _ in _COLUMNS)})",
            tuple(values[c] for c in _COLUMNS),
        )
        await db.commit()
    finally:
        await db.close()


def _with_status(snapshot: dict, node_id: str, status: str) -> dict:
    changed = copy.deepcopy(snapshot)
    next(n for n in changed["nodes"] if n["id"] == node_id)["status"] = status
    return changed


AP = "d:Q2AP-0000-0001"
T0 = "2026-11-10 07:00:00"
T1 = "2026-11-10 08:00:00"
T2 = "2026-11-10 09:00:00"


async def test_the_degraded_alert_names_what_meraki_reports(notifications):
    base = build_meraki(meraki_raw())
    await tracking.record_snapshot_states("meraki", 61, base, now=T0)
    await _store("meraki:61:d:Q2AP-0000-0001:high_packet_loss", 61, "Q2AP-0000-0001", at="2026-11-10 07:55:00")
    await _store("meraki:61:d:Q2AP-0000-0002:high_packet_loss", 61, "Q2AP-0000-0002", at="2026-11-10 07:55:00")
    await _store("meraki:62:d:Q2AP-0000-0001:x", 62, "Q2AP-0000-0001", at="2026-11-10 07:55:00", title="Other org")
    result = await tracking.record_snapshot_states("meraki", 61, _with_status(base, AP, "alerting"), now=T1)
    assert result["alerted"] == 1 and len(notifications) == 1
    event = notifications[0]
    # Same identity and severity as any degraded alert; the message says why.
    assert event["dedup_key"] == f"topo:meraki:61:device:{AP}" and event["severity"] == "warning"
    assert "is degraded (was up). Meraki reports: High packet loss on the wireless uplink" in event["message"]
    assert "Other org" not in event["message"]
    # Still degraded: no second notification.
    await tracking.record_snapshot_states("meraki", 61, _with_status(base, AP, "alerting"), now=T2)
    assert len(notifications) == 1


async def test_no_matching_meraki_alert_leaves_the_message_generic(notifications):
    base = build_meraki(meraki_raw())
    await tracking.record_snapshot_states("meraki", 63, base, now=T0)
    await _store("meraki:63:d:Q2AP-0000-0009:loss", 63, "Q2AP-0000-0009", at="2026-11-10 07:55:00")
    # Resolved long before the change: not an explanation.
    await _store(
        "meraki:63:d:Q2AP-0000-0001:old",
        63,
        "Q2AP-0000-0001",
        at="2026-11-09 07:55:00",
        status="resolved",
        resolved_at="2026-11-09 08:00:00",
    )
    await tracking.record_snapshot_states("meraki", 63, _with_status(base, AP, "alerting"), now=T1)
    assert [e["message"].endswith("is degraded (was up)") for e in notifications] == [True]


async def test_a_muted_entity_raises_nothing_whatever_meraki_reports(notifications):
    base = build_meraki(meraki_raw())
    await tracking.record_snapshot_states("meraki", 64, base, now=T0)
    await _store("meraki:64:d:Q2AP-0000-0001:loss", 64, "Q2AP-0000-0001", at="2026-11-10 07:55:00")
    await db_module.create_topology_mute(
        "meraki", 64, "entity", entity_type="device", entity_id=AP, reason="spare", created_by="admin"
    )
    result = await tracking.record_snapshot_states("meraki", 64, _with_status(base, AP, "alerting"), now=T1)
    assert result["alerted"] == 0 and result["muted_alerts"] == 1 and notifications == []


async def test_an_unreadable_meraki_store_still_raises_the_generic_alert(notifications, monkeypatch):
    async def _boom(*_a, **_k):
        raise RuntimeError("database gone")

    base = build_meraki(meraki_raw())
    await tracking.record_snapshot_states("meraki", 65, base, now=T0)
    monkeypatch.setattr(db_module, "list_meraki_alerts_active_since", _boom)
    await tracking.record_snapshot_states("meraki", 65, _with_status(base, AP, "alerting"), now=T1)
    assert len(notifications) == 1 and notifications[0]["message"].endswith("is degraded (was up)")
    assert notifications[0]["dedup_key"] == f"topo:meraki:65:device:{AP}"


async def _host(host_id: int, group_id: int) -> None:
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (?, ?)", (group_id, f"group-{group_id}"))
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) VALUES (?, ?, ?, ?, 'meraki')",
            (host_id, group_id, f"ap-{host_id}", "192.0.2.10"),
        )
        await db.commit()
    finally:
        await db.close()


async def test_the_alert_detail_shows_late_evidence_and_its_resolution(notifications):
    await _host(9661, 966)
    base = build_meraki(meraki_raw())
    next(n for n in base["nodes"] if n["id"] == AP)["inventory"] = {"host_id": 9661}
    await tracking.record_snapshot_states("meraki", 66, base, now=T0)
    await tracking.record_snapshot_states("meraki", 66, _with_status(base, AP, "alerting"), now=T1)
    (alert,) = await db_module.get_monitoring_alerts(host_id=9661)
    assert alert["dedup_key"] == f"topo:meraki:66:device:{AP}" and alert["message"].endswith("(was up)")
    # Nothing reported yet.
    assert (await evidence.alert_evidence(alert))["matches"] == []

    # Meraki reports after the alert was raised: a scoped incident listing the AP.
    later = _stamp(datetime.now(UTC) + timedelta(minutes=1))
    key = "meraki:66:d:Q2AP-0000-0002:high_packet_loss"
    await _store(
        key,
        66,
        "Q2AP-0000-0002",
        at=later,
        detail_json=json.dumps({"resources": [{"serial": "Q2AP-0000-0002"}, {"serial": "Q2AP-0000-0001"}]}),
        host_id=9661,
    )
    found = await evidence.alert_evidence(alert)
    assert [(m["alert_key"], m["match"], m["late"], m["status"]) for m in found["matches"]] == [
        (key, "scope", True, "open")
    ]
    # The caller's scope: a caller who cannot read host 9661 is not shown it.
    scoped_out = await evidence.alert_evidence(alert, frozenset({1}))
    assert scoped_out["matches"] == []
    assert scoped_out["hidden"] == 1  # the page says so instead of "no alert"
    assert "hidden" not in await evidence.alert_evidence(alert, frozenset({9661}))
    assert "hidden" not in found
    assert len((await evidence.alert_evidence(alert, frozenset({9661})))["matches"]) == 1

    # Meraki resolves it: still listed, as resolved.
    resolved = _stamp(datetime.now(UTC) + timedelta(minutes=2))
    db = await db_module.get_db()
    try:
        await db.execute(
            "UPDATE meraki_alerts SET status = 'resolved', resolved_at = ? WHERE alert_key = ?", (resolved, key)
        )
        await db.commit()
    finally:
        await db.close()
    (match,) = (await evidence.alert_evidence(alert))["matches"]
    assert match["status"] == "resolved" and match["resolved_at"] == resolved
    # The alert's identity is untouched: one alert, one notice path.
    assert [a["id"] for a in await db_module.get_monitoring_alerts(host_id=9661)] == [alert["id"]]


async def test_the_alert_detail_reads_past_the_transition_row_cap(monkeypatch):
    monkeypatch.setattr(evidence, "_TRANSITION_ROW_LIMIT", 2)
    now = datetime.now(UTC)
    created = _stamp(now - timedelta(hours=5))
    serial = "Q2AP-0000-0002"
    # An old resolved row about the device, under newer unrelated open rows.
    await _store(
        "meraki:67:d:old", 67, serial, at=created, status="resolved", resolved_at=_stamp(now - timedelta(hours=4))
    )
    for i in range(3):
        await _store(f"meraki:67:d:other{i}", 67, f"Q2XX-0000-000{i}", at=_stamp(now - timedelta(minutes=i)))
    assert "meraki:67:d:old" not in {r["alert_key"] for r in await evidence.load_rows(67, created)}
    alert = {
        "alert_type": "topology_availability",
        "dedup_key": f"topo:meraki:67:device:d:{serial}",
        "created_at": created,
    }
    found = await evidence.alert_evidence(alert)
    assert [m["alert_key"] for m in found["matches"]] == ["meraki:67:d:old"]


async def test_the_alert_detail_adds_access_point_diagnostics_to_a_wireless_link_alert(monkeypatch):
    from netcontrol.routes import meraki_wireless_diagnostics as wireless

    serial = "Q2AP-0000-0003"
    calls: list[int] = []

    async def ethernet_for(org_ref):
        calls.append(org_ref)
        return {"status": "ok", "data": {}, "observed_at": "", "stale": False}

    async def access_points(org_ref):
        return "2026-11-10 08:00:00", {serial: {"serial": serial, "status": "online"}}

    monkeypatch.setattr(wireless, "ethernet_for", ethernet_for)
    monkeypatch.setattr(wireless, "_access_points", access_points)
    await _host(9663, 968)
    created = _stamp(datetime.now(UTC) - timedelta(minutes=5))
    await _store(
        f"meraki:68:d:{serial}:link",
        68,
        serial,
        at=created,
        title="Uplink link speed reduced",
        message="The wired link negotiated a lower speed",
        host_id=9663,
    )
    alert = {
        "alert_type": "topology_availability",
        "dedup_key": f"topo:meraki:68:device:d:{serial}",
        "created_at": created,
    }
    (match,) = (await evidence.alert_evidence(alert))["matches"]
    assert match["wireless"]["serial"] == serial
    assert match["wireless"]["ethernet_status"] == "missing"  # the status read had no row for the AP
    assert match["wireless"]["telemetry"]["status"] == "online"
    assert calls == [68]
    # A caller who may read the host keeps the diagnostics; one who may not sees neither the match nor them.
    (shown,) = (await evidence.alert_evidence(alert, frozenset({9663})))["matches"]
    assert shown["wireless"]["serial"] == serial
    hidden = await evidence.alert_evidence(alert, frozenset({1}))
    assert hidden["matches"] == [] and hidden["hidden"] == 1


async def test_the_alert_detail_adds_port_diagnostics_to_a_switch_port_alert(monkeypatch):
    from netcontrol.routes import meraki_switch_diagnostics as switch

    serial = "Q2SW-0000-0004"
    columns = ["Port", "Name", "Link", "Errors"]
    node = {
        "id": f"d:{serial}",
        "kind": "switch",
        "sections": [
            {"title": "Switch ports", "columns": columns, "rows": [["3", "uplink-a", "Connected", "CRC align errors"]]}
        ],
    }
    loads: list[int] = []

    async def snapshots(org_ref, limit=100):
        return [{"id": 41, "created_at": "2026-11-10 08:00:00"}]

    async def body(snapshot_id):
        loads.append(snapshot_id)
        return {"snapshot": {"nodes": [node]}}

    switch.clear()
    monkeypatch.setattr(switch.db, "list_meraki_snapshots", snapshots, raising=False)
    monkeypatch.setattr(switch.db, "get_meraki_snapshot", body, raising=False)
    await _host(9664, 969)
    created = _stamp(datetime.now(UTC) - timedelta(minutes=5))
    await _store(
        f"meraki:69:d:{serial}:crc",
        69,
        serial,
        at=created,
        product_type="switch",
        alert_type="port_crc_errors",
        condition="port_crc_errors",
        title="CRC errors on port 3",
        message="Port 3 reports CRC errors",
        host_id=9664,
    )
    alert = {
        "alert_type": "topology_availability",
        "dedup_key": f"topo:meraki:69:device:d:{serial}",
        "created_at": created,
    }
    try:
        (match,) = (await evidence.alert_evidence(alert))["matches"]
        assert match["switch"]["serial"] == serial
        assert match["switch"]["port"] == "3" and match["switch"]["port_name"] == "uplink-a"
        assert match["switch"]["status"] == "ok"
        assert match["switch"]["readings"] == [{"label": "Errors", "value": "CRC align errors"}]
        assert loads == [41]
        # A caller who may read the host keeps the diagnostics; one who may not sees neither the match nor them.
        (shown,) = (await evidence.alert_evidence(alert, frozenset({9664})))["matches"]
        assert shown["switch"]["port"] == "3"
        hidden = await evidence.alert_evidence(alert, frozenset({1}))
        assert hidden["matches"] == [] and hidden["hidden"] == 1
    finally:
        switch.clear()


async def test_other_alerts_carry_no_vendor_evidence():
    assert await evidence.alert_evidence({"alert_type": "threshold", "dedup_key": "1:cpu:threshold"}) is None
    assert (
        await evidence.alert_evidence(
            {"alert_type": "topology_availability", "dedup_key": "topo:meraki:1:device:d:X:failover:backup"}
        )
        is None
    )
    assert (
        await evidence.alert_evidence({"alert_type": "topology_availability", "dedup_key": "topo:cato:1:site:s"})
        is None
    )


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


async def _alerts_with_evidence() -> tuple[int, int]:
    """A Meraki degraded alert on a host with an open Meraki alert about the
    AP, and a threshold alert on the same host."""
    await _host(9671, 967)
    base = build_meraki(meraki_raw())
    next(n for n in base["nodes"] if n["id"] == AP)["inventory"] = {"host_id": 9671}
    await tracking.record_snapshot_states("meraki", 67, base, now=T0)
    await _store("meraki:67:d:Q2AP-0000-0001:high_packet_loss", 67, "Q2AP-0000-0001", at="2026-11-10 07:55:00")
    await tracking.record_snapshot_states("meraki", 67, _with_status(base, AP, "alerting"), now=T1)
    (topo,) = await db_module.get_monitoring_alerts(host_id=9671)
    other = await db_module.create_monitoring_alert(
        host_id=9671, poll_id=None, alert_type="threshold", metric="cpu", message="CPU high", notify=False
    )
    return int(topo["id"]), int(other)


def test_the_alert_page_returns_what_meraki_reports(admin, monkeypatch):
    async def _quiet(*_a, **_k):
        return None

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _quiet)
    topo, other = asyncio.run(_alerts_with_evidence())
    body = admin.get(f"/api/monitoring/alerts/{topo}").json()
    assert "Meraki reports: High packet loss on the wireless uplink" in body["alert"]["message"]
    found = body["vendor_evidence"]
    assert found["source"] == "meraki" and found["ambiguous"] is False and found["total"] == 1
    (match,) = found["matches"]
    assert match["match"] == "resource" and match["device_serial"] == "Q2AP-0000-0001"
    assert match["detail"]["alert_data"] == {"lossPercent": 12.5}
    assert admin.get(f"/api/monitoring/alerts/{other}").json()["vendor_evidence"] is None
