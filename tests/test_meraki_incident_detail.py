"""Full incident detail of a Meraki alert on the Monitoring alert page.

Invented data only. Covers the pure projection
(``netcontrol.integrations.meraki.incident_detail``: link validation, many
resources, old rows) and its use for a Meraki vendor alert and a degraded
availability alert (``netcontrol.routes.meraki_incident_evidence``), including
a caller limited to some hosts, who never sees another device's details.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import netcontrol.routes.meraki_incident_evidence as evidence
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations.meraki import incident_detail as idt
from netcontrol.integrations.meraki.normalize import build_snapshot as build_meraki
from netcontrol.integrations.meraki.sample import build_sample_raw as meraki_raw

from test_meraki_incident_evidence import AP, T0, T1, _stamp, _store, _with_status, notifications  # noqa: F401

DASH = "https://n1.meraki.com/Branch/n/abc/manage/nodes/new_list/1"


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        (DASH, True),
        ("https://dashboard.meraki.com/o/x/manage", True),
        ("https://n2.meraki.cn/a", True),
        ("http://n1.meraki.com/a", False),
        ("javascript:alert(1)", False),
        ("https://meraki.com.evil.example/a", False),
        ("https://evilmeraki.com/a", False),
        ("https://user:pw@n1.meraki.com/a", False),
        ("https://n1.meraki.com:99999/a", False),
        ("https://n1.meraki.com/a b", False),
        ("//n1.meraki.com/a", False),
        ("", False),
        (None, False),
        (["https://n1.meraki.com/a"], False),
    ],
)
def test_only_a_meraki_dashboard_link_is_kept(url, ok):
    assert idt.dashboard_url(url) == (url if ok else "")


def test_an_old_row_with_no_detail_still_projects():
    for detail in ({}, None, {"resources": {"truncated": True, "size": 9000}}, {"resources": [{"truncated_items": 3}]}):
        out = idt.project({"alert_type": "x", "detail": detail, "started_at": "2026-01-01 00:00:00"})
        assert out["resources"] == [] and out["dashboard_url"] == "" and out["readings"] == []
        assert out["times"]["started_at"] == "2026-01-01 00:00:00"
    assert idt.scoped_detail(None) == {}


def test_a_big_incident_keeps_its_affected_devices():
    devices = [{"serial": f"Q2XX-0000-{i:04d}", "name": f"sw-{i}"} for i in range(30)]
    out = idt.project({"detail": {"resources": devices, "device_count": 40, "url": DASH}})
    assert len(out["resources"]) == idt.MAX_RESOURCES
    assert out["resource_count"] == 40 and out["unlisted_resources"] == 5 and out["dashboard_url"] == DASH


def test_a_merged_detail_past_the_device_limit_still_counts_the_cut_devices():
    from routes.db.alert_evidence import merge_detail

    merged: dict = {}
    for n in range(27):
        merged = merge_detail(merged, {"resources": [{"serial": f"Q2XX-0000-{n:04d}", "name": f"sw-{n}"}]})
    out = idt.project({"detail": merged})
    assert len(out["resources"]) == idt.MAX_RESOURCES
    assert out["unlisted_resources"] == 27 - idt.MAX_RESOURCES
    assert out["resource_count"] == 27


def test_a_hidden_resource_is_counted_and_free_form_evidence_withheld():
    detail = {
        "resources": [{"serial": "Q2OK-0000-0001", "name": "mine"}, {"serial": "Q2NO-0000-0002", "name": "secret-ap"}],
        "alert_data": {"peer": "secret-ap", "lossPercent": 4},
        "extra": {"x": "Q2NO-0000-0002"},
        "url": "http://evil.example/",
    }
    visible = lambda r: r["serial"] == "Q2OK-0000-0001"  # noqa: E731
    out = idt.project({"detail": detail}, visible)
    assert [r["serial"] for r in out["resources"]] == ["Q2OK-0000-0001"]
    assert out["hidden_resources"] == 1 and out["readings"] == [] and out["dashboard_url"] == ""
    scoped = idt.scoped_detail(detail, visible)
    assert "secret-ap" not in json.dumps(scoped) and "Q2NO" not in json.dumps(scoped)
    assert "alert_data" not in scoped and "url" not in scoped
    assert idt.project({"detail": detail})["readings"][0]["label"] == "Peer"


# ── Stored alerts (Postgres) ─────────────────────────────────────────────────


async def _host_with_serial(host_id: int, group_id: int, serial: str) -> None:
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (?, ?)", (group_id, f"group-{group_id}"))
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, serial_number)"
            " VALUES (?, ?, ?, ?, 'meraki', ?)",
            (host_id, group_id, f"dev-{host_id}", "192.0.2.20", serial),
        )
        await db.commit()
    finally:
        await db.close()


_RES = [
    {"serial": "Q2AA-0000-0001", "name": "ap-one", "model": "MR46", "url": DASH},
    {"serial": "Q2BB-0000-0002", "name": "ap-two", "model": "MR36", "url": "http://bad.example/x"},
    {"serial": "Q2CC-0000-0003", "name": "ap-three"},
]


async def _vendor_alert(key: str, org: int, host_id: int, detail: dict | None) -> dict:
    await _store(
        key,
        org,
        "Q2AA-0000-0001",
        at="2026-11-10 07:50:00",
        host_id=host_id,
        seen_via="poll,webhook",
        detail_json=json.dumps(detail) if detail is not None else "{}",
    )
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE meraki_alerts SET org_name = ? WHERE alert_key = ?", ("Example Org", key))
        await db.commit()
    finally:
        await db.close()
    alert_id = await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="meraki_alert",
        metric="meraki alert",
        message="Meraki: High packet loss",
        dedup_key=f"meraki_alert:{key}",
        notify=False,
    )
    return await db_module.get_monitoring_alert(alert_id)


async def test_a_vendor_alert_shows_every_resource_source_times_and_link():
    await _host_with_serial(9701, 970, "Q2AA-0000-0001")
    detail = {
        "resources": _RES,
        "device_count": 3,
        "url": DASH,
        "alert_data": {"lossPercent": 12.5},
        "timestamps": {"updatedAt": "2026-11-10 07:59:00"},
    }
    alert = await _vendor_alert("meraki:70:d:Q2AA-0000-0001:loss", 70, 9701, detail)
    found = await evidence.vendor_alert_evidence(alert)
    (match,) = found["matches"]
    inc = match["incident"]
    assert [r["serial"] for r in inc["resources"]] == [r["serial"] for r in _RES]
    assert inc["resources"][1]["url"] == "" and inc["resources"][0]["url"] == DASH  # an unsafe device link is dropped
    assert inc["dashboard_url"] == DASH and inc["hidden_resources"] == 0
    assert inc["source"]["organization"] == "Example Org" and inc["source"]["via"] == ["poll", "webhook"]
    assert inc["times"]["started_at"] == "2026-11-10 07:50:00"
    assert inc["times"]["sent"] == [{"label": "Updated at", "value": "2026-11-10 07:59:00"}]
    assert inc["readings"] == [{"label": "Loss percent", "value": "12.5%"}]
    # Another alert type has none.
    assert await evidence.vendor_alert_evidence({"alert_type": "threshold", "dedup_key": "1:cpu"}) is None


async def test_a_caller_limited_to_some_hosts_sees_only_their_devices():
    await _host_with_serial(9711, 971, "Q2AA-0000-0001")
    await _host_with_serial(9712, 972, "Q2BB-0000-0002")  # another group's device
    detail = {"resources": _RES, "device_count": 3, "url": DASH, "alert_data": {"peer": "ap-two"}}
    alert = await _vendor_alert("meraki:71:d:Q2AA-0000-0001:loss", 71, 9711, detail)
    found = await evidence.vendor_alert_evidence(alert, frozenset({9711}))
    (match,) = found["matches"]
    inc = match["incident"]
    # ap-two is in inventory but not readable; ap-three is not in inventory at all.
    assert [r["serial"] for r in inc["resources"]] == ["Q2AA-0000-0001"]
    assert inc["hidden_resources"] == 2 and inc["resource_count"] == 3 and inc["readings"] == []
    text = json.dumps(found)
    for secret in ("ap-two", "ap-three", "Q2BB", "Q2CC", "MR36"):
        assert secret not in text
    # A caller who cannot read the alert's own host gets nothing.
    assert await evidence.vendor_alert_evidence(alert, frozenset({9712})) is None


async def test_an_older_alert_with_a_thin_or_purged_row_still_answers():
    await _host_with_serial(9721, 973, "Q2AA-0000-0001")
    thin = await _vendor_alert("meraki:72:d:Q2AA-0000-0001:old", 72, 9721, None)
    (match,) = (await evidence.vendor_alert_evidence(thin))["matches"]
    assert match["incident"]["resources"] == [] and match["incident"]["dashboard_url"] == ""
    assert match["incident"]["times"]["started_at"] == "2026-11-10 07:50:00"
    purged = {**thin, "dedup_key": "meraki_alert:meraki:72:gone"}
    assert await evidence.vendor_alert_evidence(purged) is None


async def test_a_degraded_alert_hides_out_of_scope_devices_of_a_shared_incident(notifications):  # noqa: F811
    await _host_with_serial(9731, 974, "Q2AP-0000-0001")
    await _host_with_serial(9732, 975, "Q2AP-0000-0002")
    base = build_meraki(meraki_raw())
    next(n for n in base["nodes"] if n["id"] == AP)["inventory"] = {"host_id": 9731}
    await tracking.record_snapshot_states("meraki", 73, base, now=T0)
    await tracking.record_snapshot_states("meraki", 73, _with_status(base, AP, "alerting"), now=T1)
    (alert,) = await db_module.get_monitoring_alerts(host_id=9731)
    later = _stamp(datetime.now(UTC) + timedelta(minutes=1))
    detail = {
        "resources": [{"serial": "Q2AP-0000-0001", "name": "mine"}, {"serial": "Q2AP-0000-0002", "name": "theirs"}],
        "url": DASH,
        "alert_data": {"lossPercent": 3},
    }
    await _store(
        "meraki:73:d:Q2AP-0000-0001:loss", 73, "Q2AP-0000-0001", at=later, host_id=9731, detail_json=json.dumps(detail)
    )
    (full,) = (await evidence.alert_evidence(alert))["matches"]
    assert [r["serial"] for r in full["incident"]["resources"]] == ["Q2AP-0000-0001", "Q2AP-0000-0002"]
    assert full["incident"]["dashboard_url"] == DASH
    found = await evidence.alert_evidence(alert, frozenset({9731}))
    (match,) = found["matches"]
    assert [r["serial"] for r in match["incident"]["resources"]] == ["Q2AP-0000-0001"]
    assert match["incident"]["hidden_resources"] == 1
    assert "theirs" not in json.dumps(found) and "Q2AP-0000-0002" not in json.dumps(found)


async def test_a_resource_with_only_a_name_is_matched_within_the_alerts_own_organization(monkeypatch):
    """A name-only resource is shown only when the alert's organization has a
    device of that name and the caller may read that device's host: an equal
    host name elsewhere is another device."""
    await _host_with_serial(9761, 978, "Q2AA-0000-0001")
    await _host_with_serial(9762, 979, "Q2BB-0000-0002")  # another organization's host, named dev-9762
    await _host_with_serial(9763, 980, "Q2CC-0000-0003")
    detail = {"resources": [{"name": "dev-9762"}, {"name": "ap-in-org"}, {"name": "ap-unreadable"}]}
    alert = await _vendor_alert("meraki:76:d:Q2AA-0000-0001:names", 76, 9761, detail)
    org_devices = [
        {"name": "ap-in-org", "entity_id": "d:Q2CC-0000-0003"},
        {"name": "ap-unreadable", "entity_id": "d:Q2ZZ-0000-0009"},
    ]
    seen: list[tuple] = []

    async def states(*args, **kwargs):
        seen.append(args)
        return org_devices

    monkeypatch.setattr(evidence.db, "list_topology_entity_states", states)
    found = await evidence.vendor_alert_evidence(alert, frozenset({9761, 9762, 9763}))
    (match,) = found["matches"]
    assert [r["name"] for r in match["incident"]["resources"]] == ["ap-in-org"]
    assert match["incident"]["hidden_resources"] == 2
    assert ("meraki", 76, "device") in seen
    assert "dev-9762" not in json.dumps(found) and "ap-unreadable" not in json.dumps(found)


_CAMERA = {
    "resources": [{"serial": "Q2AA-0000-0001", "name": "mine"}, {"serial": "Q2NO-0000-0002", "name": "secret-ap"}],
    "alert_data": {"peer": "secret-ap", "neighborSerial": "Q2NO-0000-0002", "reason": "motion"},
    "extra": {"zone": "secret-ap"},
}


def _clean(found: dict) -> None:
    text = json.dumps(found)
    assert "secret-ap" not in text and "Q2NO" not in text


async def test_a_vendor_alert_diagnostics_never_carry_a_hidden_device():
    await _host_with_serial(9741, 976, "Q2AA-0000-0001")
    alert = await _vendor_alert("meraki:74:d:Q2AA-0000-0001:cam", 74, 9741, _CAMERA)
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE meraki_alerts SET product_type = 'camera' WHERE org_ref = 74")
        await db.commit()
    finally:
        await db.close()
    full = await evidence.vendor_alert_evidence(alert)
    assert "secret-ap" in json.dumps(full["matches"][0].get("device"))  # an unrestricted caller keeps it
    scoped = await evidence.vendor_alert_evidence(alert, frozenset({9741}))
    assert scoped["matches"][0].get("device") is not None
    _clean(scoped)


async def test_a_degraded_alert_diagnostics_never_carry_a_hidden_device(notifications):  # noqa: F811
    await _host_with_serial(9751, 977, "Q2AP-0000-0001")
    base = build_meraki(meraki_raw())
    next(n for n in base["nodes"] if n["id"] == AP)["inventory"] = {"host_id": 9751}
    await tracking.record_snapshot_states("meraki", 75, base, now=T0)
    await tracking.record_snapshot_states("meraki", 75, _with_status(base, AP, "alerting"), now=T1)
    (alert,) = await db_module.get_monitoring_alerts(host_id=9751)
    later = _stamp(datetime.now(UTC) + timedelta(minutes=1))
    await _store(
        "meraki:75:d:Q2AP-0000-0001:cam",
        75,
        "Q2AP-0000-0001",
        at=later,
        host_id=9751,
        product_type="camera",
        detail_json=json.dumps(_CAMERA | {"resources": [{"serial": "Q2AP-0000-0001"}, _CAMERA["resources"][1]]}),
    )
    full = await evidence.alert_evidence(alert)
    assert "secret-ap" in json.dumps(full["matches"][0].get("device"))
    scoped = await evidence.alert_evidence(alert, frozenset({9751}))
    assert scoped["matches"][0].get("device") is not None
    _clean(scoped)


def test_the_alert_page_route_hides_another_groups_devices_from_a_scoped_user(monkeypatch, request):
    """Through the HTTP route, with a real second user limited to one group by
    scope: they read their device's alert but nothing of the other devices."""
    import asyncio

    import netcontrol.routes.state as state

    from mcp_helpers import admin_client, user_client

    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)

    async def setup() -> int:
        await _host_with_serial(9761, 981, "Q2AA-0000-0001")
        await _host_with_serial(9762, 982, "Q2BB-0000-0002")  # another group's device
        detail = {"resources": _RES, "device_count": 3, "url": DASH, "alert_data": {"peer": "ap-two"}}
        alert = await _vendor_alert("meraki:76:d:Q2AA-0000-0001:loss", 76, 9761, detail)
        return int(alert["id"])

    alert_id = asyncio.run(setup())
    full = admin.get(f"/api/monitoring/alerts/{alert_id}")
    assert full.status_code == 200, full.text
    assert "ap-two" in json.dumps(full.json()["vendor_evidence"])  # an unrestricted caller keeps it

    scoped = user_client(admin, "group-981-reader", features=["monitoring"], read_groups=[981])
    got = scoped.get(f"/api/monitoring/alerts/{alert_id}")
    assert got.status_code == 200, got.text
    (match,) = got.json()["vendor_evidence"]["matches"]
    assert [r["serial"] for r in match["incident"]["resources"]] == ["Q2AA-0000-0001"]
    assert match["incident"]["hidden_resources"] == 2
    text = json.dumps(got.json())
    for secret in ("ap-two", "ap-three", "Q2BB", "Q2CC", "MR36"):
        assert secret not in text

    other = user_client(admin, "group-982-reader", features=["monitoring"], read_groups=[982])
    assert other.get(f"/api/monitoring/alerts/{alert_id}").status_code == 404
