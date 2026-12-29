"""Meraki advisories in the Cisco PSIRT sync: stored by advisory ID, matched
against Meraki firmware, unconfirmed matches shown but not sent, and the
whole part switched off by a setting.

No network: Cisco's product search and the CSAF documents are
``httpx.MockTransport`` handlers; names and IDs are invented.
"""

from __future__ import annotations

import asyncio
import importlib

import httpx
import netcontrol.routes.software as software_routes
import pytest
import routes.database as db_module
from netcontrol.integrations.software.psirt import PsirtClient

import test_software
from test_software import _wait

api = test_software.api  # the shared sign-in fixture

MX_ID = "cisco-sa-meraki-example-0001"
MR_ID = "cisco-sa-meraki-example-0002"
BOTH_ID = "cisco-sa-meraki-example-0003"
MS_ID = "cisco-sa-meraki-example-0004"
CW_ID = "cisco-sa-meraki-example-0005"


def _raw(advisory_id: str, products: list[str], sir: str = "High") -> dict:
    return {
        "advisoryId": advisory_id,
        "advisoryTitle": f"Example {advisory_id}",
        "sir": sir,
        "productNames": products,
        "publicationUrl": f"https://example.com/{advisory_id}",
    }


RAW = [
    _raw(MX_ID, ["Cisco Meraki MX Series"]),
    _raw(MR_ID, ["Cisco Meraki MR Series"]),
    _raw(BOTH_ID, ["Cisco Meraki MX Series", "Cisco Meraki MR Series"], "Medium"),
    _raw(MS_ID, ["Cisco Meraki MS Series"]),
    _raw(CW_ID, ["Cisco Meraki CW9166 Access Points"]),
]


def _csaf_mx() -> dict:
    """MX 18.1 through 18.107.1 affected, 18.107.2 the first fixed release."""
    products = [("a1", "18.1 through 18.107.1"), ("f1", "18.107.2")]
    branches = [
        {"category": "product_version", "name": v, "product": {"product_id": p, "name": f"Cisco Meraki MX Series {v}"}}
        for p, v in products
    ]
    return {
        "product_tree": {
            "branches": [
                {
                    "category": "vendor",
                    "name": "Cisco",
                    "branches": [{"category": "product_name", "name": "Cisco Meraki MX Series", "branches": branches}],
                }
            ]
        },
        "vulnerabilities": [{"product_status": {"known_affected": ["a1"], "fixed": ["f1"]}}],
    }


class _Fake:
    """Cisco's login and product search, and the CSAF document host."""

    def __init__(self) -> None:
        self.product_calls: list[str] = []
        self.refuse: set[str] = set()
        self.csaf_status = 0  # when set, the document host answers with this status

    def psirt(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "id.cisco.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3599})
        text = request.url.params.get("product", "")
        self.product_calls.append(text)
        if text in self.refuse:
            return httpx.Response(403, json={"errorCode": "FORBIDDEN"})
        rows = [r for r in RAW if any(text.lower() in name.lower() for name in r["productNames"])]
        if request.url.params.get("pageIndex") != "1" or not rows:
            return httpx.Response(404, json={"errorCode": "NOT_FOUND"})
        return httpx.Response(200, json={"advisories": rows})

    def csaf(self, request: httpx.Request) -> httpx.Response:
        if self.csaf_status:
            return httpx.Response(self.csaf_status)
        if MX_ID in request.url.path:
            return httpx.Response(200, json=_csaf_mx())
        return httpx.Response(404)


def _entry(key: str, platform: str, version: str) -> dict:
    return {
        "device_key": f"meraki:1:{key}",
        "source": "meraki",
        "org_ref": 1,
        "host_id": None,
        "name": key,
        "model": platform.upper(),
        "serial": key,
        "site": "Example Network",
        "org_name": "Example Org",
        "platform": platform,
        "version": version,
        "raw_version": version,
    }


def _setup(api, monkeypatch, *, enabled: bool = True) -> _Fake:
    fake = _Fake()
    asyncio.run(
        db_module.replace_software_versions(
            [
                _entry("mx-old", "meraki-mx", "18.107.1"),
                _entry("mx-fixed", "meraki-mx", "18.107.2"),
                _entry("mr-1", "meraki-mr", "30.5"),
            ]
        )
    )
    monkeypatch.setattr(software_routes, "_PSIRT_TRANSPORT", httpx.MockTransport(fake.psirt))
    monkeypatch.setattr(software_routes, "_CSAF_TRANSPORT", httpx.MockTransport(fake.csaf))
    original = software_routes._psirt_client

    def _fast(client_id: str, secret: str) -> PsirtClient:
        client = original(client_id, secret)
        client._min_interval = 0.0
        return client

    monkeypatch.setattr(software_routes, "_psirt_client", _fast)
    sent: list[dict] = []

    async def _record(event: dict) -> None:
        sent.append(event)

    monkeypatch.setattr(software_routes.notification_channels, "on_alert_created", _record)
    fake.sent = sent  # type: ignore[attr-defined]
    api.put(
        "/api/software/settings",
        json={
            "psirt_client_id": "client",
            "psirt_client_secret": "secret",
            "notify_min_severity": "info",
            "meraki_advisories_enabled": enabled,
        },
    )
    return fake


def _sync(api) -> dict:
    job = _wait(api, api.post("/api/software/psirt/sync").json()["job_id"])
    return job


def _alerts() -> dict[tuple[str, str], dict]:
    alerts = asyncio.run(db_module.list_software_alerts(include_resolved=False))
    return {(a["device_name"], a["advisory_id"]): a for a in alerts}


def test_meraki_match_fixed_release_and_unconfirmed_match(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    job = _sync(api)
    assert job["status"] == "completed", job
    # One search per tracked family; the MS-only advisory is never stored.
    assert sorted(fake.product_calls) == ["Meraki MR", "Meraki MX"]
    stored = {a["advisory_id"]: a for a in api.get("/api/software/advisories").json()["advisories"]}
    assert sorted(stored) == sorted([MX_ID, MR_ID, f"{BOTH_ID}:meraki-mx", f"{BOTH_ID}:meraki-mr"])
    assert stored[MX_ID]["source"] == "cisco-psirt-meraki" and stored[MX_ID]["platform"] == "meraki-mx"
    assert stored[MX_ID]["fixed_versions"] == ["18.107.2"]

    alerts = _alerts()
    # A match: below the fixed release of its train, alerted as high.
    assert alerts[("mx-old", MX_ID)]["severity"] == "high"
    assert alerts[("mx-old", MX_ID)]["match_confidence"] == "confirmed"
    # Already on the fixed release: no alert for that advisory.
    assert ("mx-fixed", MX_ID) not in alerts
    # No affected version stated: retain the advisory rating and flag the match.
    unconfirmed = alerts[("mr-1", MR_ID)]
    assert unconfirmed["severity"] == "high" and unconfirmed["match_confidence"] == "unconfirmed"
    assert unconfirmed["match_note"] == "Affected version not stated by Cisco"
    assert alerts[("mr-1", f"{BOTH_ID}:meraki-mr")]["severity"] == "medium"
    assert ("mx-old", f"{BOTH_ID}:meraki-mx") in alerts and ("mr-1", f"{BOTH_ID}:meraki-mr") in alerts
    assert ("mr-1", MX_ID) not in alerts and ("mx-old", MR_ID) not in alerts
    # Only the confirmed alert reaches the channels, though the floor is info.
    assert [e["dedup_key"] for e in fake.sent] == [f"software:meraki:1:mx-old:{MX_ID}"]


def test_only_unconfirmed_high_alerts_agree_across_the_software_page(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    device = _entry("mr-1", "meraki-mr", "30.5")

    async def _collect():
        return [device]

    monkeypatch.setattr(software_routes, "collect_software_entries", _collect)
    for advisory_id in (MR_ID, BOTH_ID):
        asyncio.run(
            db_module.upsert_software_advisory(
                {
                    "advisory_id": advisory_id,
                    "source": "cisco-psirt-meraki",
                    "platform": "meraki-mr",
                    "affected_versions": ["*"],
                    "severity": "high",
                    "cvss": 8.1,
                }
            )
        )
    assert api.post("/api/software/refresh").json()["alerts"]["new"] == 2
    overview = api.get("/api/software/overview").json()
    (row,) = overview["devices"]
    assert (row["alert_count"], row["worst_severity"]) == (2, "high")
    assert overview["summary"]["alerts_by_severity"] == {"high": 2}
    assert overview["summary"]["critical_alerts"] == 2
    dialog = api.get("/api/software/alerts", params={"device_key": device["device_key"]}).json()["alerts"]
    for alerts in (overview["alerts"], dialog):
        assert {a["advisory_id"] for a in alerts} == {MR_ID, BOTH_ID}
        assert all(a["severity"] == "high" and a["match_confidence"] == "unconfirmed" for a in alerts)
        assert all(a["match_note"] == "Affected version not stated by Cisco" for a in alerts)
    # Even a known-exploited re-notification and a reopen stay silent.
    asyncio.run(software_routes.evaluate_software_alerts(renotify_advisories={MR_ID}))
    asyncio.run(db_module.sync_software_alerts([]))
    assert api.post("/api/software/refresh").json()["alerts"]["reopened"] == 2
    assert fake.sent == []


async def _upgrade_legacy_alerts():
    db = await db_module.get_db()
    try:
        # Simulate old info rows with the new column's default, before backfill.
        await db.execute("UPDATE software_alerts SET severity = 'info', match_confidence = 'confirmed'")
        await importlib.import_module("routes.migrations.0260_software_alert_confidence").up(db)
    finally:
        await db.close()


@pytest.mark.parametrize("legacy", [False, True])
def test_meraki_confirmation_notifies_once(api, monkeypatch, legacy):
    fake = _setup(api, monkeypatch)
    fake.csaf_status = 503
    assert _sync(api)["status"] == "completed"
    before = _alerts()[("mx-old", MX_ID)]
    assert before["severity"] == "high" and before["match_confidence"] == "unconfirmed"
    assert fake.sent == []

    if legacy:
        # Version data can arrive immediately after upgrade, before a refresh.
        asyncio.run(_upgrade_legacy_alerts())
    fake.csaf_status = 0
    assert _sync(api)["status"] == "completed"
    assert _sync(api)["status"] == "completed"
    alerts = _alerts()
    after = alerts[("mx-old", MX_ID)]
    assert after["id"] == before["id"] and after["severity"] == "high" and after["match_confidence"] == "confirmed"
    assert ("mx-fixed", MX_ID) not in alerts
    assert [e["dedup_key"] for e in fake.sent] == [f"software:meraki:1:mx-old:{MX_ID}"]


def test_refresh_corrects_legacy_info_without_notifying_or_losing_acknowledgement(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    fake.csaf_status = 503
    assert _sync(api)["status"] == "completed"
    original = _alerts()[("mx-old", MX_ID)]
    assert asyncio.run(db_module.acknowledge_software_alert(original["id"], "operator"))

    asyncio.run(_upgrade_legacy_alerts())
    before = _alerts()[("mx-old", MX_ID)]
    assert before["severity"] == "info" and before["acknowledged_at"]
    monkeypatch.setattr(software_routes, "collect_software_entries", db_module.list_software_versions)
    result = api.post("/api/software/refresh").json()["alerts"]
    assert result["new"] == result["reopened"] == result["notified"] == 0
    corrected = _alerts()[("mx-old", MX_ID)]
    assert corrected["severity"] == "high" and corrected["match_confidence"] == "unconfirmed"
    assert corrected["acknowledged_by"] == "operator"
    for field in ("id", "first_seen", "acknowledged_at"):
        assert corrected[field] == before[field]
    assert fake.sent == []


def test_advisory_without_a_family_matches_devices_of_unknown_family(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    asyncio.run(
        db_module.replace_software_versions(
            [_entry("mx-old", "meraki-mx", "18.107.1"), _entry("cw-1", "meraki", "30.1")]
        )
    )
    assert _sync(api)["status"] == "completed"
    assert sorted(fake.product_calls) == ["Meraki", "Meraki MX"]
    stored = {a["advisory_id"]: a for a in api.get("/api/software/advisories").json()["advisories"]}
    # Only the advisory naming no family is kept for the unknown-family search.
    assert stored[CW_ID]["platform"] == "meraki" and MR_ID not in stored
    alert = _alerts()[("cw-1", CW_ID)]
    assert alert["match_confidence"] == "unconfirmed" and alert["severity"] == "high"
    assert ("mx-old", CW_ID) not in _alerts()


def test_meraki_rerun_after_an_interrupted_sync_does_not_duplicate(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    fake.refuse = {"Meraki MX"}
    job = _sync(api)
    # MR was stored, MX refused: the run says so.
    assert job["status"] == "partial" or job["result"]["errors"], job
    first = {a["advisory_id"] for a in api.get("/api/software/advisories").json()["advisories"]}
    assert MR_ID in first and MX_ID not in first

    fake.refuse = set()
    assert _sync(api)["status"] == "completed"
    after = [a["advisory_id"] for a in api.get("/api/software/advisories").json()["advisories"]]
    assert len(after) == len(set(after)) == 4 and MX_ID in after
    alerts_before = len(asyncio.run(db_module.list_software_alerts(include_resolved=True)))

    again = _sync(api)
    assert again["status"] == "completed" and again["result"]["alerts"]["new"] == 0
    assert sorted(a["advisory_id"] for a in api.get("/api/software/advisories").json()["advisories"]) == sorted(after)
    assert len(asyncio.run(db_module.list_software_alerts(include_resolved=True))) == alerts_before


def test_meraki_rerun_keeps_versions_when_the_document_cannot_be_fetched(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    assert _sync(api)["status"] == "completed"
    before = asyncio.run(db_module.get_software_advisory(MX_ID))
    assert before["affected_versions"] != ["*"]
    assert _alerts()[("mx-old", MX_ID)]["match_confidence"] == "confirmed"

    fake.csaf_status = 503
    assert _sync(api)["status"] == "completed"
    after = asyncio.run(db_module.get_software_advisory(MX_ID))
    assert after["affected_versions"] == before["affected_versions"]
    assert after["fixed_versions"] == before["fixed_versions"]
    alerts = _alerts()
    assert alerts[("mx-old", MX_ID)]["match_confidence"] == "confirmed"
    assert ("mx-fixed", MX_ID) not in alerts
    # An advisory never read before still has no versions to keep.
    assert asyncio.run(db_module.get_software_advisory(MR_ID))["affected_versions"] == ["*"]


def test_meraki_rerun_keeps_an_administrators_switch_off(api, monkeypatch):
    _setup(api, monkeypatch)
    _sync(api)
    asyncio.run(
        db_module.upsert_software_advisory(
            {**asyncio.run(db_module.get_software_advisory(MR_ID)), "enabled": False}, override_severity=True
        )
    )
    _sync(api)
    assert asyncio.run(db_module.get_software_advisory(MR_ID))["enabled"] is False


def test_meraki_part_is_off_by_default_and_when_switched_off(api, monkeypatch):
    fake = _setup(api, monkeypatch, enabled=False)
    assert api.get("/api/software/settings").json()["settings"]["meraki_advisories_enabled"] is False
    job = _sync(api)
    assert job["status"] == "completed"
    assert fake.product_calls == [] and api.get("/api/software/advisories").json()["advisories"] == []
    assert _alerts() == {}
    # The page cap is clamped on read and refused out of range on write.
    assert api.put("/api/software/settings", json={"meraki_max_pages": 99}).status_code == 400
    assert api.put("/api/software/settings", json={"meraki_max_pages": 3}).status_code == 200
    assert api.get("/api/software/settings").json()["settings"]["meraki_max_pages"] == 3
    # Firmware status reads are on by default and can be switched off.
    assert api.get("/api/software/settings").json()["settings"]["meraki_firmware_status_enabled"] is True
    assert api.put("/api/software/settings", json={"meraki_firmware_status_enabled": False}).status_code == 200
    assert api.get("/api/software/settings").json()["settings"]["meraki_firmware_status_enabled"] is False


def test_meraki_part_never_replaces_a_cisco_advisory_of_the_same_id(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    asyncio.run(
        db_module.upsert_software_advisory(
            {
                "advisory_id": MX_ID,
                "source": "cisco-psirt",
                "title": "Example IOS XE and Meraki",
                "severity": "high",
                "platform": "ios-xe",
                "affected_versions": ["17.9.4a"],
                "fixed_versions": ["17.12.1"],
            }
        )
    )
    assert _sync(api)["status"] == "completed"
    assert _sync(api)["status"] == "completed"
    cisco = asyncio.run(db_module.get_software_advisory(MX_ID))
    assert cisco["source"] == "cisco-psirt" and cisco["platform"] == "ios-xe"
    assert cisco["affected_versions"] == ["17.9.4a"]
    meraki = asyncio.run(db_module.get_software_advisory(f"{MX_ID}:meraki-mx"))
    assert meraki["source"] == "cisco-psirt-meraki" and meraki["fixed_versions"] == ["18.107.2"]
    assert ("mx-old", f"{MX_ID}:meraki-mx") in _alerts() and ("mx-fixed", f"{MX_ID}:meraki-mx") not in _alerts()
    assert len(fake.sent) >= 1


def test_ios_answer_for_a_meraki_stored_id_never_widens_the_meraki_record(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    assert _sync(api)["status"] == "completed"
    # Stored by the Meraki part under the plain IDs: a confirmed-version and an unconfirmed '*' case.
    assert asyncio.run(db_module.get_software_advisory(MX_ID))["source"] == "cisco-psirt-meraki"
    assert asyncio.run(db_module.get_software_advisory(MR_ID))["affected_versions"] == ["*"]

    ios_version = "17.9.4a"
    asyncio.run(
        db_module.replace_software_versions(
            [
                _entry("mx-old", "meraki-mx", "18.107.1"),
                _entry("mx-fixed", "meraki-mx", "18.107.2"),
                _entry("mr-1", "meraki-mr", "30.5"),
                _entry("xe-1", "ios-xe", ios_version),
                _entry("other-1", "junos", "23.4R1"),
            ]
        )
    )
    meraki_handler = fake.psirt

    def _with_ios(request: httpx.Request) -> httpx.Response:
        if "/OSType/iosxe" in request.url.path:
            return httpx.Response(200, json={"advisories": [_raw(MX_ID, ["Cisco IOS XE"]), _raw(MR_ID, ["Cisco IOS XE"])]})
        return meraki_handler(request)

    monkeypatch.setattr(software_routes, "_PSIRT_TRANSPORT", httpx.MockTransport(_with_ios))
    for _ in range(2):
        assert _sync(api)["status"] == "completed"

    records = asyncio.run(db_module.list_software_advisories())
    assert not [a for a in records if a["source"] == "cisco-psirt" and "*" in a["affected_versions"]]
    cisco = {a["advisory_id"]: a for a in records if a["source"] == "cisco-psirt"}
    assert sorted(cisco) == sorted([MX_ID, MR_ID])
    for record in cisco.values():
        assert record["platform"] == "ios-xe" and record["affected_versions"] == [ios_version]
    meraki = {a["advisory_id"]: a for a in records if a["source"] == "cisco-psirt-meraki"}
    assert f"{MX_ID}:meraki-mx" in meraki and f"{MR_ID}:meraki-mr" in meraki
    assert meraki[f"{MR_ID}:meraki-mr"]["affected_versions"] == ["*"]

    alerts = _alerts()
    by_device: dict[str, set[str]] = {}
    for device, advisory_id in alerts:
        by_device.setdefault(device, set()).add(advisory_id)
    assert by_device["xe-1"] == {MX_ID, MR_ID}
    assert by_device["mx-old"] == {f"{MX_ID}:meraki-mx", f"{BOTH_ID}:meraki-mx"}
    assert by_device["mr-1"] == {f"{MR_ID}:meraki-mr", f"{BOTH_ID}:meraki-mr"}
    assert by_device["mx-fixed"] == {f"{BOTH_ID}:meraki-mx"} and "other-1" not in by_device
    unconfirmed = alerts[("mr-1", f"{MR_ID}:meraki-mr")]
    assert unconfirmed["severity"] == "high" and unconfirmed["match_confidence"] == "unconfirmed"
    assert alerts[("mx-old", f"{MX_ID}:meraki-mx")]["match_confidence"] == "confirmed"
    assert not [e for e in fake.sent if "mr-1" in e["dedup_key"] or "other-1" in e["dedup_key"]]


def test_moving_a_meraki_record_keeps_its_exploited_fields_and_acknowledged_alerts(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    assert _sync(api)["status"] == "completed"
    before = _alerts()[("mx-old", MX_ID)]
    assert asyncio.run(db_module.acknowledge_software_alert(before["id"], "admin"))
    asyncio.run(db_module.apply_advisory_enrichment(MX_ID, {"known_exploited": True, "kev_date_added": "2024-01-02"}))
    sent_before = len(fake.sent)
    meraki_handler = fake.psirt

    def _with_ios(request: httpx.Request) -> httpx.Response:
        if "/OSType/iosxe" in request.url.path:
            return httpx.Response(200, json={"advisories": [_raw(MX_ID, ["Cisco IOS XE"])]})
        return meraki_handler(request)

    asyncio.run(
        db_module.replace_software_versions(
            [_entry("mx-old", "meraki-mx", "18.107.1"), _entry("xe-1", "ios-xe", "17.9.4a")]
        )
    )
    monkeypatch.setattr(software_routes, "_PSIRT_TRANSPORT", httpx.MockTransport(_with_ios))
    assert _sync(api)["status"] == "completed"
    moved = asyncio.run(db_module.get_software_advisory(f"{MX_ID}:meraki-mx"))
    assert moved["known_exploited"] and moved["kev_date_added"] == "2024-01-02"
    alert = _alerts()[("mx-old", f"{MX_ID}:meraki-mx")]
    assert alert["id"] == before["id"] and alert["acknowledged_at"]
    assert not [e for e in fake.sent[sent_before:] if "mx-old" in e["dedup_key"]]


def _one_scheduled_pass(monkeypatch) -> dict:
    """Run the refresh loop until it has synced once; the stored settings."""

    async def _no_refresh(*, notify: bool = True) -> dict:
        return {}

    monkeypatch.setattr(software_routes, "refresh_software", _no_refresh)
    monkeypatch.setattr(software_routes, "INITIAL_REFRESH_DELAY", 0)

    async def _one_pass() -> None:
        task = asyncio.create_task(software_routes._software_refresh_loop())
        try:
            for _ in range(200):
                raw = await db_module.get_software_settings()
                if raw.get("psirt_last_sync_status"):
                    break
                await asyncio.sleep(0.05)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_one_pass())
    return asyncio.run(db_module.get_software_settings())


def test_scheduled_pass_runs_meraki_searches_when_cisco_sync_is_off(api, monkeypatch):
    """Meraki advisories on, Cisco PSIRT sync off, credentials stored: one
    scheduled pass searches the Meraki families and asks no OS-type query."""
    fake = _setup(api, monkeypatch)
    ios_entry = {**_entry("sw-1", "ios-xe", "17.9.4"), "device_key": "inventory:1", "source": "inventory"}
    asyncio.run(
        db_module.replace_software_versions(
            [_entry("mx-old", "meraki-mx", "18.107.1"), _entry("mr-1", "meraki-mr", "30.5"), ios_entry]
        )
    )
    assert api.get("/api/software/settings").json()["settings"]["psirt_enabled"] is False

    raw = _one_scheduled_pass(monkeypatch)
    assert sorted(fake.product_calls) == ["Meraki MR", "Meraki MX"]  # no OSType query
    assert raw.get("psirt_last_sync_status") == "completed"
    message = raw["psirt_last_sync_message"]
    assert message.startswith("2 Meraki family search(es), ") and "version(s) checked" not in message


def test_scheduled_pass_with_cisco_sync_off_and_no_meraki_device_says_so(api, monkeypatch):
    fake = _setup(api, monkeypatch)
    asyncio.run(db_module.replace_software_versions([_entry("sw-1", "ios-xe", "17.9.4")]))

    raw = _one_scheduled_pass(monkeypatch)
    assert fake.product_calls == []
    assert raw.get("psirt_last_sync_status") == "completed"
    assert raw["psirt_last_sync_message"] == "No Meraki devices to check"
