"""Tests for the software version tracker and vulnerability alerts.

Covers, with no network access:
  * versions   - parsing, ordering, specification matching, classification,
                 reading versions out of topology snapshots, matching, spread
  * psirt      - token login, version query, not-found, relogin, retry
  * HTTP API   - the tracked set from inventory hosts and the sample
                 topologies, version history, advisories (CRUD, import,
                 validation), Cisco field notices and bug IDs, the overview
                 search, alerts (open, acknowledge, resolve), notifications,
                 settings (write-only secret), PSIRT sync job
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import netcontrol.app as app_module
import netcontrol.routes.software as software_routes
import pytest
import routes.database as db_module
from netcontrol.integrations.cisco_aci import normalize as aci, sample as aci_sample
from netcontrol.integrations.cisco_sdwan import normalize as sdwan, sample as sdwan_sample
from netcontrol.integrations.fmc.normalize import build_snapshot as build_fmc_snapshot
from netcontrol.integrations.fmc.sample import build_sample_raw as build_fmc_raw
from netcontrol.integrations.meraki.normalize import build_snapshot as build_meraki_snapshot
from netcontrol.integrations.meraki.sample import build_sample_raw as build_meraki_raw
from netcontrol.integrations.opnsense.normalize import build_snapshot as build_opnsense_snapshot
from netcontrol.integrations.opnsense.sample import build_sample_raw as build_opnsense_raw
from netcontrol.integrations.software.psirt import OS_TYPES, PsirtApiError, PsirtClient, normalize_advisory
from netcontrol.integrations.software.versions import (
    PLATFORMS,
    advisory_applies,
    advisory_matches_search,
    canonical_version,
    classify_host,
    compare_versions,
    extract_version,
    find_advisory_matches,
    newest_version,
    normalize_bug_id,
    normalize_bug_ids,
    normalize_field_notice_id,
    severity_at_least,
    snapshot_device_key,
    snapshot_devices,
    validate_version_spec,
    version_matches,
    version_spread,
    version_tokens,
)

import xlsx_reader
from mcp_helpers import user_client

# ── versions ─────────────────────────────────────────────────────────────────


def test_extract_and_canonical_version_cover_every_source_format():
    assert extract_version("Version 17.9.4a, RELEASE SOFTWARE (fc3)") == "17.9.4a"
    assert extract_version("15.2(7)E8") == "15.2(7)E8"
    assert extract_version("v7.2.5,build1517,230516 (GA.F)") == "7.2.5"
    assert extract_version("7.4.1 (build 172)") == "7.4.1"
    assert extract_version("JUNOS 21.4R3-S4.9") == "21.4R3-S4.9"
    assert extract_version("") == "" and extract_version(None) == ""
    assert canonical_version("wired-18-107-2") == "18.107.2"
    assert canonical_version("switch-17-1-4") == "17.1.4"
    assert canonical_version("MX 18.107.2") == "18.107.2"
    assert canonical_version("21.4R3-S4.9") == "21.4R3-S4.9"
    assert canonical_version("15.2(7)E8") == "15.2(7)E8"


def test_versions_compare_by_parts_not_as_text():
    assert compare_versions("17.9.4a", "17.9.4") == 1
    assert compare_versions("17.10.1", "17.9.4a") == 1
    assert compare_versions("15.2(7)E10", "15.2(7)E8") == 1
    assert compare_versions("17.09.4", "17.9.4") == 0
    assert compare_versions("21.4R3", "21.4R3-S4") == -1
    assert version_tokens("wired-18-107-2") == version_tokens("18.107.2")
    assert newest_version(["17.3.4", "17.12.1", "17.9.4a"]) == "17.12.1"
    assert newest_version([]) == ""


@pytest.mark.parametrize(
    ("version", "spec", "expected"),
    [
        ("17.9.4a", "17.9.4a", True),
        ("17.9.4a", "17.9.4", False),
        ("17.9.4a", "17.9.*", True),
        ("17.10.1", "17.9.*", False),
        ("17.3.4", "<17.6.5", True),
        ("17.6.5", "<17.6.5", False),
        ("17.6.5", "<=17.6.5", True),
        ("15.2(7)E8", ">=15.2(7)E8", True),
        ("17.4.1", "17.3..17.6.4", True),
        ("17.6.5", "17.3..17.6.4", False),
        ("16.12.5", "16.12..16.12.9, !=16.12.5", False),
        ("16.12.6", "16.12..16.12.9, !=16.12.5", True),
        ("17.3.4", "..17.3.4", True),
        ("18.107.2", "wired-18-107-2", True),
        ("", "17.9.4a", False),
        ("17.9.4a", "", False),
        # "*" alone: every version (a hardware field notice), but never a device without one.
        ("17.9.4a", "*", True),
        ("15.2(7)E8", " * ", True),
        ("", "*", False),
        ("17.9.4a", "*, !=17.9.4a", False),
    ],
)
def test_version_matches_the_specification_grammar(version, spec, expected):
    assert version_matches(version, spec) is expected


def test_validate_version_spec_reports_what_is_wrong():
    assert validate_version_spec("<17.6.5, 17.3.*") == ""
    assert validate_version_spec("17.3..17.6") == ""
    assert validate_version_spec("*") == "" and validate_version_spec("*, !=17.9.4a") == ""
    assert "empty" in validate_version_spec("  ")
    assert "not a version" in validate_version_spec("<abc")
    assert "not a version" in validate_version_spec(">=*")
    assert "no bounds" in validate_version_spec("..")


def test_bug_ids_and_field_notice_numbers_are_normalised():
    assert normalize_bug_id("CSCwf67316") == "CSCwf67316"
    assert normalize_bug_id(" cscWF67316 ") == "CSCwf67316"
    for bad in ("", None, "CSCwf6731", "CSCwf673160", "CSC1f67316", "XYZwf67316", "CSC wf67316", "CSCwf67316x"):
        assert normalize_bug_id(bad) == "", bad
    assert normalize_bug_ids(["CSCwf67316", "cscwf67316", " ", "CSCxx12345", "nope"]) == (
        ["CSCwf67316", "CSCxx12345"],
        ["nope"],
    )
    for text in ("FN74035", "fn-74035", "FN 74035", "FN - 74035", "74035", " fn74035 "):
        assert normalize_field_notice_id(text) == "FN74035", text
    assert normalize_field_notice_id("FN1234") == "FN1234" and normalize_field_notice_id("123456") == "FN123456"
    for bad in ("", None, "FN", "FN123", "FN1234567", "FN74035a", "FNX74035", "FN--74035", "cisco-sa-test"):
        assert normalize_field_notice_id(bad) == "", bad


def test_advisory_matches_search_names_the_id_title_cves_and_bug_ids():
    entry = {
        "advisory_id": "FN74035",
        "title": "Power supply may fail",
        "cves": ["CVE-2026-0001"],
        "bug_ids": ["CSCwf67316"],
    }
    for term in ("", "  ", "fn74035", "power SUPPLY", "cve-2026-0001", "cscwf67316", "CSCwf673"):
        assert advisory_matches_search(entry, term), term
    # A field notice number is found however it is spelled.
    for term in ("FN 74035", "fn-74035", "FN - 74035", "74035", "FN 7403"):
        assert advisory_matches_search(entry, term), term
    assert not advisory_matches_search(entry, "FN 74036")
    assert not advisory_matches_search(entry, "CSCxx00000")
    assert not advisory_matches_search({"advisory_id": "x"}, "y")


def test_classify_host_tells_ios_xe_from_ios_and_knows_the_drivers():
    assert classify_host("cisco_ios", "C9300-48T", "17.9.4a") == ("ios-xe", "17.9.4a")
    assert classify_host("cisco_ios", "C3750E", "15.2(4)E10") == ("ios", "15.2(4)E10")
    assert classify_host("cisco_xe", "", "Version 17.12.1") == ("ios-xe", "17.12.1")
    assert classify_host("cisco_nxos", "n9000", "10.3(2)") == ("nx-os", "10.3(2)")
    assert classify_host("cisco_ftd", "FPR2110", "7.2.5") == ("ftd", "7.2.5")
    assert classify_host("cisco_ftd", "Cisco Adaptive Security Appliance", "9.16(4)14") == ("asa", "9.16(4)14")
    assert classify_host("juniper_junos", "ex4300", "21.4R3-S4.9") == ("junos", "21.4R3-S4.9")
    assert classify_host("fortinet", "FGT60F", "v7.2.5,build1517") == ("fortios", "7.2.5")
    assert classify_host("unknown", "Arista DCS-7050", "4.28.3M") == ("eos", "4.28.3M")
    assert classify_host("unknown", "", "3.1.0") == ("other", "3.1.0")
    assert classify_host("cisco_ios", "", "") == ("ios", "")


def test_aci_versions_use_each_nodes_running_image_and_full_suffix():
    raw = aci_sample.build_sample_raw()
    raw["firmwareRunning"][0]["version"] = "n9000-16.1(2a)"
    raw["firmwareRunning"].pop()  # The spine falls back to topSystem.
    raw["fabricNode"][2].pop("version")
    snapshot = aci.build_snapshot(raw)
    controller, leaf, spine = snapshot_devices(snapshot, "cisco_aci")
    assert (controller["platform"], controller["version"]) == ("aci-apic", "6.1(2a)")
    assert (leaf["platform"], leaf["version"], leaf["raw_version"]) == ("aci-switch", "16.1(2a)", "n9000-16.1(2a)")
    assert (spine["platform"], spine["version"]) == ("aci-switch", "16.1(2a)")
    assert software_routes._psirt_targets([controller, leaf, spine]) == [("aci", "16.1(2a)")]
    notice = {"platform": "aci-switch", "affected_versions": [">=16.1(1a),<16.1(2b)"]}
    assert advisory_applies(leaf, notice)
    assert not advisory_applies({**leaf, "version": "16.1(2b)", "raw_version": "16.1(2b)"}, notice)
    assert not advisory_applies(leaf, {**notice, "platform": "nx-os"})
    assert advisory_applies(controller, {"platform": "aci-apic", "affected_versions": ["6.1(2a)"]})
    assert not advisory_applies(controller, {"platform": "aci-apic", "affected_versions": ["6.1(2b)"]})
    key = snapshot_device_key("cisco_aci", 7, leaf)
    assert key != snapshot_device_key("cisco_aci", 8, leaf)
    assert key != snapshot_device_key("cisco_aci", 7, {**leaf, "serial": "SAMPLE-NEW"})
    assert key != snapshot_device_key("cisco_aci", 7, {**leaf, "node_id": "topology/pod-2/node-101"})


def test_aci_conflicts_and_unfamiliar_builds_are_history_only_and_missing_is_a_gap():
    raw = aci_sample.build_sample_raw()
    raw["firmwareRunning"][0]["version"] = "16.1(2b)"
    raw["firmwareRunning"][1]["version"] = "16.1(2a) custom-8"
    raw["fabricNode"][2].pop("version")
    raw["topSystem"][2].pop("version")
    raw["firmwareCtrlrRunning"] = []
    raw["fabricNode"][0]["version"] = raw["topSystem"][0]["version"] = "unknown"
    snapshot = aci.build_snapshot(raw)
    assert snapshot["nodes"][1]["version_conflict"] and not snapshot["nodes"][2]["version_conflict"]
    devices = snapshot_devices(snapshot, "cisco_aci")
    assert [d["version"] for d in devices] == ["16.1(2b)", "16.1(2a) custom-8"]
    assert software_routes._psirt_targets(devices) == []
    assert version_spread(devices)[0]["behind_newest"] == 0
    assert all(not advisory_applies(d, {"affected_versions": ["*"]}) for d in devices)


def test_snapshot_devices_read_the_opnsense_firewall_version():
    assert PLATFORMS["opnsense"]["label"] == "OPNsense" and PLATFORMS["opnsense"]["psirt"] is None
    snapshot = build_opnsense_snapshot(build_opnsense_raw())
    devices = snapshot_devices(snapshot, "opnsense")
    # The firewall only: its gateways, VPN peers and OpenVPN servers carry no version.
    assert [(d["platform"], d["version"], d["name"]) for d in devices] == [
        ("opnsense", "25.7.6", "fw-edge-1.example.com")
    ]


def test_snapshot_devices_read_firmware_from_meraki_and_software_from_fmc():
    meraki = build_meraki_snapshot(build_meraki_raw())
    devices = snapshot_devices(meraki, "meraki")
    assert devices and all(d["serial"] and d["version"] for d in devices)
    by_platform = {d["platform"] for d in devices}
    assert by_platform == {"meraki-mx", "meraki-ms", "meraki-mr"}
    mx = next(d for d in devices if d["platform"] == "meraki-mx")
    assert mx["raw_version"] == "wired-18-2-11" and mx["version"] == "18.2.11" and mx["site"]

    fmc = build_fmc_snapshot(build_fmc_raw())
    devices = snapshot_devices(fmc, "fmc")
    platforms = sorted(d["platform"] for d in devices)
    # Every FTD (both HA members, both cluster units, the branch) and the FMC.
    assert platforms == ["fmc", "ftd", "ftd", "ftd", "ftd", "ftd"]
    assert {d["version"] for d in devices} == {"7.4.1"}
    assert sorted(d["name"] for d in devices if d["platform"] == "ftd") == [
        "ftd-branch-dc",
        "ftd-dc-unit-1",
        "ftd-dc-unit-2",
        "ftdv-ravpn-1",
        "ftdv-ravpn-2",
    ]
    # The provider key of earlier releases reads the same snapshot.
    assert snapshot_devices(fmc, "anyconnect") == devices
    # Users nodes, WAN stubs, VPN peers and the AWS snapshot carry no versions.
    assert snapshot_devices(fmc, "aws") == []


def test_advisory_matching_respects_platform_product_and_enabled():
    device = {"device_key": "host:1", "platform": "ios-xe", "model": "C9300-48T", "version": "17.9.4a"}
    base = {"advisory_id": "A", "severity": "High", "affected_versions": ["<17.12.1"], "enabled": True}
    assert advisory_applies(device, base)
    assert advisory_applies(device, {**base, "platform": "ios-xe"})
    assert not advisory_applies(device, {**base, "platform": "nx-os"})
    assert advisory_applies(device, {**base, "product_match": "c9300"})
    assert not advisory_applies(device, {**base, "product_match": "C9500"})
    assert not advisory_applies(device, {**base, "enabled": False})
    matches = find_advisory_matches(
        [device, {**device, "device_key": "host:2", "version": "17.12.3"}],
        [base, {**base, "advisory_id": "B", "severity": "critical", "affected_versions": ["17.12.*"]}],
    )
    assert [(m["device_key"], m["advisory_id"], m["severity"]) for m in matches] == [
        ("host:2", "B", "critical"),
        ("host:1", "A", "high"),
    ]
    assert severity_at_least("high", "high") and severity_at_least("critical", "medium")
    assert not severity_at_least("low", "medium")


def test_version_spread_finds_the_newest_and_most_common_versions():
    devices = [
        {"platform": "ios-xe", "version": "17.9.4a"},
        {"platform": "ios-xe", "version": "17.9.4a"},
        {"platform": "ios-xe", "version": "17.12.1"},
        {"platform": "ios-xe", "version": "16.12.4"},
        {"platform": "meraki-ms", "version": "17.1.4"},
        {"platform": "meraki-ms", "version": ""},
    ]
    spread = version_spread(devices)
    assert [p["platform"] for p in spread] == ["ios-xe", "meraki-ms"]
    xe = spread[0]
    assert xe["label"] == PLATFORMS["ios-xe"]["label"]
    assert xe["device_count"] == 4 and xe["version_count"] == 3
    assert xe["newest_version"] == "17.12.1" and xe["most_common_version"] == "17.9.4a"
    assert xe["behind_newest"] == 3
    assert [v["version"] for v in xe["versions"]] == ["17.12.1", "17.9.4a", "16.12.4"]
    assert spread[1]["device_count"] == 1


# ── Cisco PSIRT client ───────────────────────────────────────────────────────

_ADVISORY = {
    "advisoryId": "cisco-sa-iosxe-test-AbCd",
    "advisoryTitle": "Cisco IOS XE Software Test Vulnerability",
    "sir": "High",
    "cvssBaseScore": "8.6",
    "cves": ["CVE-2026-0001"],
    "firstFixed": ["17.12.1"],
    "publicationUrl": "https://sec.cloudapps.cisco.com/security/center/content/CiscoSecurityAdvisory/cisco-sa-test",
    "firstPublished": "2026-09-24T16:00:00",
    "lastUpdated": "2026-09-25T16:00:00",
    "summary": "<p>A vulnerability in <b>IOS XE</b> could allow&nbsp;an attacker to cause a reload.</p>",
    "productNames": ["Cisco IOS XE Software"],
    "bugIDs": ["CSCxx12345"],
}


class _FakePsirt:
    """Cisco's token and advisory endpoints, with knobs for failure cases."""

    def __init__(self) -> None:
        self.tokens = 0
        self.queries: list[tuple[str, str]] = []
        self.reject_login = False
        self.expire_first_token = False
        self.rate_limit_once = False
        # version -> the advisories Cisco answers for it (any OS type).
        self.answers: dict[str, list[dict]] = {"17.9.4a": [_ADVISORY]}

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "id.cisco.com":
            self.tokens += 1
            body = dict(httpx.QueryParams(request.content.decode()))
            if self.reject_login or body.get("client_secret") != "secret":
                return httpx.Response(401, json={"error": "invalid_client", "error_description": "bad secret"})
            assert body["grant_type"] == "client_credentials" and body["client_id"] == "client"
            return httpx.Response(200, json={"access_token": f"tok{self.tokens}", "expires_in": 3599})
        assert request.url.host == "apix.cisco.com"
        if self.expire_first_token and request.headers["Authorization"] == "Bearer tok1":
            return httpx.Response(401, json={"errorCode": "UNAUTHORIZED"})
        if self.rate_limit_once:
            self.rate_limit_once = False
            return httpx.Response(429, headers={"Retry-After": "0"})
        os_type = request.url.path.rsplit("/", 1)[-1]
        version = request.url.params.get("version", "")
        self.queries.append((os_type, version))
        if version in self.answers:
            return httpx.Response(200, json={"advisories": self.answers[version]})
        return httpx.Response(404, json={"errorCode": "NOT_FOUND", "errorMessage": "No data found"})


def _psirt(fake: _FakePsirt, **kwargs) -> PsirtClient:
    kwargs.setdefault("requests_per_second", 1000)
    return PsirtClient("client", kwargs.pop("secret", "secret"), transport=httpx.MockTransport(fake.handler), **kwargs)


@pytest.mark.asyncio
async def test_psirt_client_logs_in_once_and_normalises_advisories():
    fake = _FakePsirt()
    async with _psirt(fake) as client:
        found = await client.advisories_by_version("iosxe", "17.9.4a")
        assert await client.advisories_by_version("iosxe", "17.12.1") == []
    assert fake.tokens == 1 and fake.queries == [("iosxe", "17.9.4a"), ("iosxe", "17.12.1")]
    assert len(found) == 1
    advisory = found[0]
    assert advisory["advisory_id"] == "cisco-sa-iosxe-test-AbCd"
    assert advisory["severity"] == "high" and advisory["cvss"] == 8.6
    assert advisory["cves"] == ["CVE-2026-0001"] and advisory["fixed_versions"] == ["17.12.1"]
    assert advisory["summary"] == "A vulnerability in IOS XE could allow an attacker to cause a reload."
    assert advisory["url"].startswith("https://sec.cloudapps.cisco.com/")


def test_normalize_advisory_tolerates_missing_fields():
    assert normalize_advisory({}) is None
    advisory = normalize_advisory({"advisoryId": "x", "cvssBaseScore": "NA", "sir": "Informational"})
    assert advisory == {
        "advisory_id": "x",
        "title": "x",
        "severity": "info",
        "cvss": None,
        "cves": [],
        "fixed_versions": [],
        "url": "",
        "published": "",
        "updated": "",
        "summary": "",
        "product_names": [],
        "bug_ids": [],
    }


@pytest.mark.asyncio
async def test_psirt_client_refuses_bad_credentials_and_unknown_os_types():
    fake = _FakePsirt()
    async with _psirt(fake, secret="wrong") as client:
        with pytest.raises(PsirtApiError) as excinfo:
            await client.authenticate()
        assert excinfo.value.status_code == 401 and excinfo.value.detail == "bad secret"
    async with _psirt(fake) as client:
        with pytest.raises(PsirtApiError):
            await client.advisories_by_version("meraki", "18.107.2")
    assert "iosxe" in OS_TYPES and "ftd" in OS_TYPES


@pytest.mark.asyncio
async def test_psirt_client_renews_an_expired_token_and_retries_a_rate_limit(monkeypatch):
    import netcontrol.integrations.software.psirt as psirt_module

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(psirt_module.asyncio, "sleep", _no_sleep)
    fake = _FakePsirt()
    fake.expire_first_token = True
    fake.rate_limit_once = True
    async with _psirt(fake) as client:
        found = await client.advisories_by_version("iosxe", "17.9.4a")
    assert len(found) == 1
    assert fake.tokens == 2 and client.stats["rate_limited"] == 1 and client.stats["logins"] == 2


def _product_advisory(n: int) -> dict:
    return {"advisoryId": f"cisco-sa-example-{n:03d}", "sir": "High", "productNames": ["Example Cloud MX Series"]}


class _FakeProductSearch:
    """The product search endpoint with an invented advisory list."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.calls: list[dict[str, str]] = []
        self.expire_first_token = False
        self.tokens = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "id.cisco.com":
            self.tokens += 1
            return httpx.Response(200, json={"access_token": f"tok{self.tokens}", "expires_in": 3599})
        if self.expire_first_token and request.headers["Authorization"] == "Bearer tok1":
            return httpx.Response(401, json={"errorCode": "UNAUTHORIZED"})
        assert request.url.path.endswith("/advisories/v2/product")
        params = dict(request.url.params)
        self.calls.append(params)
        size, index = int(params["pageSize"]), int(params["pageIndex"])
        rows = [_product_advisory(n) for n in range(self.total)][(index - 1) * size : index * size]
        if not rows:
            return httpx.Response(404, json={"errorCode": "NOT_FOUND", "errorMessage": "No data found"})
        return httpx.Response(200, json={"advisories": rows})


def _product_client(fake: _FakeProductSearch) -> PsirtClient:
    return PsirtClient("client", "secret", transport=httpx.MockTransport(fake.handler), requests_per_second=1000)


@pytest.mark.asyncio
async def test_psirt_product_search_one_page():
    fake = _FakeProductSearch(3)
    async with _product_client(fake) as client:
        found = await client.advisories_by_product("Example  Cloud MX")
    assert [a["advisory_id"] for a in found] == ["cisco-sa-example-000", "cisco-sa-example-001", "cisco-sa-example-002"]
    assert found[0]["product_names"] == ["Example Cloud MX Series"]
    assert fake.calls == [{"product": "Example Cloud MX", "pageIndex": "1", "pageSize": "100"}]


@pytest.mark.asyncio
async def test_psirt_product_search_follows_pages_and_respects_the_cap():
    fake = _FakeProductSearch(150)
    async with _product_client(fake) as client:
        assert len(await client.advisories_by_product("Example Cloud MX")) == 150
    assert [c["pageIndex"] for c in fake.calls] == ["1", "2"]
    fake = _FakeProductSearch(350)
    async with _product_client(fake) as client:
        assert len(await client.advisories_by_product("Example Cloud MX", max_pages=2)) == 200
    assert len(fake.calls) == 2
    # An exact multiple of the page size ends on Cisco's not-found answer.
    fake = _FakeProductSearch(100)
    async with _product_client(fake) as client:
        assert len(await client.advisories_by_product("Example Cloud MX")) == 100
    assert len(fake.calls) == 2


@pytest.mark.asyncio
async def test_psirt_product_search_ignored_paging_does_not_repeat_advisories():
    rows = [_product_advisory(n) for n in range(100)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "id.cisco.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3599})
        calls.append(request.url.params["pageIndex"])
        return httpx.Response(200, json={"advisories": rows})  # same full page every time

    calls: list[str] = []
    client = PsirtClient("client", "secret", transport=httpx.MockTransport(handler), requests_per_second=1000)
    async with client:
        found = await client.advisories_by_product("Example Cloud MX")
    assert len(found) == 100 and len({a["advisory_id"] for a in found}) == 100
    assert calls == ["1", "2"]


@pytest.mark.asyncio
async def test_psirt_product_search_no_results_and_blank_text():
    fake = _FakeProductSearch(0)
    async with _product_client(fake) as client:
        assert await client.advisories_by_product("Example Cloud MX") == []
        assert await client.advisories_by_product("   ") == []
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_psirt_product_search_refuses_odd_product_text_without_a_request():
    fake = _FakeProductSearch(3)
    async with _product_client(fake) as client:
        for bad in ("MX&pageSize=1", "MX;drop", "../x", "MX\u00e9", "x" * 101):
            with pytest.raises(PsirtApiError):
                await client.advisories_by_product(bad)
    assert fake.calls == [] and fake.tokens == 0


@pytest.mark.asyncio
async def test_psirt_product_search_renews_an_expired_token():
    fake = _FakeProductSearch(2)
    fake.expire_first_token = True
    async with _product_client(fake) as client:
        assert len(await client.advisories_by_product("Example Cloud MX")) == 2
    assert fake.tokens == 2


# ── HTTP API ─────────────────────────────────────────────────────────────────


class _CsrfClient:
    def __init__(self, client, csrf):
        self._c, self._headers = client, {"X-CSRF-Token": csrf}

    def get(self, url, **kw):
        return self._c.get(url, **kw)

    def post(self, url, **kw):
        return self._c.post(url, headers=self._headers, **kw)

    def put(self, url, **kw):
        return self._c.put(url, headers=self._headers, **kw)

    def delete(self, url, **kw):
        return self._c.delete(url, headers=self._headers, **kw)


@pytest.fixture
def api(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-software")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    monkeypatch.setattr(software_routes, "_psirt_running", False)
    import netcontrol.routes.meraki_topology as routes_module

    routes_module._SNAPSHOT_CACHE.clear()

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    return _CsrfClient(client, resp.json().get("csrf_token", ""))


def _seed_hosts():
    async def _seed():
        db = await db_module.get_db()
        try:
            await db.execute("INSERT INTO inventory_groups (id, name) VALUES (907, 'Core')")
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, model, software_version, "
                "serial_number) VALUES (9001, 907, 'core-1', '10.9.0.1', 'cisco_ios', 'C9300-48T', "
                "'Version 17.9.4a, RELEASE SOFTWARE', 'FOC1')"
            )
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, model, software_version) "
                "VALUES (9002, 907, 'edge-1', '10.9.0.2', 'cisco_ios', 'C3750E', '15.2(4)E10')"
            )
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, model, software_version) "
                "VALUES (9003, 907, 'no-version', '10.9.0.3', 'cisco_ios', '', '')"
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_seed())


def _set_version(host_id: int, version: str) -> None:
    async def _update():
        db = await db_module.get_db()
        try:
            await db.execute("UPDATE hosts SET software_version = ? WHERE id = ?", (version, host_id))
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_update())


def _delete_host(host_id: int) -> None:
    async def _delete():
        db = await db_module.get_db()
        try:
            await db.execute("DELETE FROM hosts WHERE id = ?", (host_id,))
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_delete())


def _device(overview: dict, name: str) -> dict:
    return next(d for d in overview["devices"] if d["name"] == name)


def test_api_overview_tracks_inventory_hosts_and_topology_devices(api):
    _seed_hosts()
    assert api.post("/api/sources/sample?provider=meraki").status_code == 201
    assert api.post("/api/sources/sample?provider=fmc").status_code == 201

    overview = api.get("/api/software/overview").json()
    summary = overview["summary"]
    assert summary["sources"]["inventory"] == 2  # the host without a version is not tracked
    assert summary["sources"]["meraki"] > 0 and summary["sources"]["fmc"] == 6
    assert summary["devices"] == sum(summary["sources"].values())
    assert summary["advisories"] == summary["open_alerts"] > 0 and summary["last_refresh_at"]
    # The sample Meraki networks carry firmware findings (behind, beta, upgrade
    # scheduled), each an advisory with an open alert; no version advisory is loaded.
    assert {a["advisory_id"].split(":")[0] for a in overview["alerts"]} == {"firmware"}

    core = _device(overview, "core-1")
    assert core["device_key"] == "host:9001" and core["source"] == "inventory"
    assert core["platform"] == "ios-xe" and core["version"] == "17.9.4a"
    assert core["raw_version"] == "Version 17.9.4a, RELEASE SOFTWARE" and core["site"] == "Core"
    assert core["platform_label"] == "Cisco IOS XE" and core["serial"] == "FOC1"
    assert _device(overview, "edge-1")["platform"] == "ios"

    platforms = {p["platform"]: p for p in overview["platforms"]}
    assert platforms["meraki-mx"]["newest_version"] == "18.2.11"
    assert platforms["ftd"]["device_count"] == 5 and platforms["fmc"]["device_count"] == 1
    assert {p["key"] for p in overview["platform_catalog"]} == set(PLATFORMS)
    mx = next(d for d in overview["devices"] if d["platform"] == "meraki-mx")
    assert mx["device_key"].startswith("meraki:") and mx["raw_version"] == "wired-18-2-11"
    assert mx["org_name"] and mx["site"]

    # Filters narrow the device list; the spread stays fleet-wide.
    filtered = api.get("/api/software/overview?platform=ios-xe&search=core").json()
    assert [d["name"] for d in filtered["devices"]] == ["core-1"]
    assert filtered["summary"]["devices"] == summary["devices"]
    assert len(filtered["platforms"]) == len(overview["platforms"])
    by_source = api.get("/api/software/overview?source=fmc").json()
    assert {d["source"] for d in by_source["devices"]} == {"fmc"}
    assert all(d["device_key"].startswith("fmc:") for d in by_source["devices"])


def test_api_refresh_records_version_changes_and_history(api):
    _seed_hosts()
    first = api.get("/api/software/overview").json()
    assert _device(first, "core-1")["changed_at"] == "" and first["changes"] == []

    _set_version(9001, "17.12.3")
    time.sleep(1.1)  # history rows are timestamped to the second
    result = api.post("/api/software/refresh").json()
    assert result["devices"] == 2 and result["changed"] == 1 and result["added"] == 0
    assert result["changes"] == [
        {
            "device_key": "host:9001",
            "name": "core-1",
            "platform": "ios-xe",
            "from_version": "17.9.4a",
            "to_version": "17.12.3",
        }
    ]
    overview = api.get("/api/software/overview").json()
    core = _device(overview, "core-1")
    assert core["version"] == "17.12.3" and core["previous_version"] == "17.9.4a" and core["changed_at"]
    assert overview["changes"][0]["name"] == "core-1" and overview["changes"][0]["version"] == "17.12.3"

    history = api.get("/api/software/history?device_key=host:9001").json()["history"]
    assert [(h["version"], bool(h["seen_until"])) for h in history] == [("17.12.3", False), ("17.9.4a", True)]

    # A host that disappears is dropped and its history closed.
    _delete_host(9001)
    result = api.post("/api/software/refresh").json()
    assert result["removed"] == 1 and result["devices"] == 1
    history = api.get("/api/software/history?device_key=host:9001").json()["history"]
    assert all(h["seen_until"] for h in history)


@pytest.mark.parametrize("endpoint", ["discovery/sync", "discovery/sync/stream"])
def test_discovery_sync_updates_the_tracked_version_and_resolves_its_alert(api, monkeypatch, endpoint):
    """An upgraded switch: the discovery sync that reads its new version
    brings the tracker along, with no manual refresh, and the alert of the
    old version is resolved."""
    import netcontrol.routes.inventory as inventory_routes

    _seed_hosts()
    api.get("/api/software/overview")
    created = api.post(
        "/api/software/advisories",
        json={"advisory_id": "cisco-sa-xe-1", "platform": "ios-xe", "affected_versions": ["<17.12.1"]},
    )
    assert created.status_code == 201, created.text
    assert created.json()["alerts"]["open"] == 1

    upgraded = {
        "hostname": "core-1",
        "ip_address": "10.9.0.1",
        "device_type": "cisco_ios",
        "status": "online",
        "model": "C9300-48T",
        "software_version": "17.12.3",
        "serial_number": "FOC1",
        "discovery": {"protocol": "ssh"},
    }

    async def _discover(_body, group_id=None, *, credential=None, **_kw):
        return 1, [upgraded]

    async def _scan(_ip, _body, _snmp_cfg, _slots, _credential, **_kw):
        return upgraded

    monkeypatch.setattr(inventory_routes, "_discover_hosts", _discover)
    monkeypatch.setattr(inventory_routes, "_scan_target", _scan)
    resp = api.post(f"/api/inventory/907/{endpoint}", json={"cidrs": ["10.9.0.1/32"], "use_ssh": False})
    assert resp.status_code == 200, resp.text

    overview = api.get("/api/software/overview").json()
    core = _device(overview, "core-1")
    assert core["version"] == "17.12.3" and core["previous_version"] == "17.9.4a"
    assert overview["summary"]["open_alerts"] == 0


def test_verified_upgrade_updates_the_host_the_tracker_and_its_alert(api):
    """The upgrade tool verified a switch on its target: the inventory host,
    the tracker and the alert of the old version follow at once, with no
    discovery sync and no manual refresh."""
    import netcontrol.routes.upgrades as upgrades_routes

    _seed_hosts()
    api.get("/api/software/overview")
    created = api.post(
        "/api/software/advisories",
        json={"advisory_id": "cisco-sa-xe-1", "platform": "ios-xe", "affected_versions": ["<17.12.1"]},
    )
    assert created.status_code == 201, created.text
    assert created.json()["alerts"]["open"] == 1

    async def _upgrade() -> dict:
        campaign_id = await db_module.create_upgrade_campaign("core upgrade", "", {}, {}, "tester")
        device_id = await db_module.add_upgrade_device(campaign_id, 9001, "10.9.0.1", "core-1")
        await upgrades_routes._mark_device_on_target_version(campaign_id, device_id, "17.12.3")
        return await db_module.get_host(9001)

    host = asyncio.run(_upgrade())
    assert host["software_version"] == "17.12.3"
    assert host["model"] == "C9300-48T"

    overview = api.get("/api/software/overview").json()
    core = _device(overview, "core-1")
    assert core["version"] == "17.12.3" and core["previous_version"] == "17.9.4a"
    assert overview["summary"]["open_alerts"] == 0


def test_record_host_version_keeps_a_host_that_already_has_the_version(api):
    """The same release spelled another way is not a change: the richer text
    a discovery sync stored stays, and the tracker is not rebuilt."""
    _seed_hosts()

    async def _record() -> tuple[bool, bool, bool, dict]:
        same = await software_routes.record_host_version(9001, "17.09.4a")
        unknown_host = await software_routes.record_host_version(424242, "17.12.3")
        no_version = await software_routes.record_host_version(9001, "unknown")
        return same, unknown_host, no_version, await db_module.get_host(9001)

    same, unknown_host, no_version, host = asyncio.run(_record())
    assert (same, unknown_host, no_version) == (False, False, False)
    assert host["software_version"] == "Version 17.9.4a, RELEASE SOFTWARE"


def test_api_advisories_open_acknowledge_and_resolve_alerts(api, monkeypatch):
    _seed_hosts()
    sent: list[dict] = []

    async def _capture(event: dict) -> None:
        sent.append(event)

    monkeypatch.setattr(software_routes.notification_channels, "on_alert_created", _capture)
    api.get("/api/software/overview")

    bad = api.post("/api/software/advisories", json={"advisory_id": "x", "affected_versions": ["<abc"]})
    assert bad.status_code == 400 and "not a version" in bad.json()["error"]["message"]
    assert (
        api.post("/api/software/advisories", json={"advisory_id": "bad id!", "affected_versions": ["1"]}).status_code
        == 400
    )
    assert api.post("/api/software/advisories", json={"advisory_id": "x", "affected_versions": []}).status_code == 400
    assert (
        api.post(
            "/api/software/advisories", json={"advisory_id": "x", "platform": "mars", "affected_versions": ["1"]}
        ).status_code
        == 400
    )

    created = api.post(
        "/api/software/advisories",
        json={
            "advisory_id": "cisco-sa-xe-1",
            "title": "IOS XE web UI",
            "severity": "Critical",
            "cvss": 10,
            "platform": "ios-xe",
            "affected_versions": ["<17.12.1"],
            "fixed_versions": ["17.12.1"],
            "cves": ["cve-2026-0001"],
            "url": "https://example.com/sa",
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["advisory"]["severity"] == "critical" and body["advisory"]["cves"] == ["CVE-2026-0001"]
    assert body["alerts"] == {"open": 1, "new": 1, "reopened": 0, "resolved": 0, "notified": 1}
    assert (
        api.post(
            "/api/software/advisories", json={"advisory_id": "cisco-sa-xe-1", "affected_versions": ["1"]}
        ).status_code
        == 409
    )

    # The notification carries the device, version, advisory and fix.
    assert len(sent) == 1
    event = sent[0]
    assert event["alert_type"] == "software_vulnerability" and event["severity"] == "critical"
    assert event["hostname"] == "core-1" and event["host_id"] == 9001 and event["value"] == 10
    assert "core-1 (C9300-48T) runs Cisco IOS XE 17.9.4a, affected by cisco-sa-xe-1" in event["message"]
    assert "fixed in 17.12.1" in event["message"]
    assert event["dedup_key"] == "software:host:9001:cisco-sa-xe-1"

    overview = api.get("/api/software/overview").json()
    assert overview["summary"]["open_alerts"] == 1 and overview["summary"]["critical_alerts"] == 1
    assert overview["summary"]["unacknowledged_alerts"] == 1
    alert = overview["alerts"][0]
    assert alert["device_name"] == "core-1" and alert["advisory_id"] == "cisco-sa-xe-1"
    assert alert["title"] == "IOS XE web UI" and alert["fixed_versions"] == ["17.12.1"] and not alert["acknowledged"]
    core = _device(overview, "core-1")
    assert core["alert_count"] == 1 and core["worst_severity"] == "critical" and core["unacknowledged_alerts"] == 1
    assert core["alerts_by_severity"] == {"critical": 1}
    assert _device(overview, "edge-1")["alert_count"] == 0
    assert _device(overview, "edge-1")["alerts_by_severity"] == {}

    # A medium advisory on classic IOS is opened but, below the floor, not notified.
    api.post(
        "/api/software/advisories",
        json={
            "advisory_id": "cisco-sa-ios-1",
            "severity": "medium",
            "platform": "ios",
            "affected_versions": ["15.2(4)E10"],
        },
    )
    assert len(sent) == 1
    alerts = api.get("/api/software/alerts").json()["alerts"]
    assert [(a["advisory_id"], a["severity"]) for a in alerts] == [
        ("cisco-sa-xe-1", "critical"),
        ("cisco-sa-ios-1", "medium"),
    ]

    assert api.post(f"/api/software/alerts/{alert['id']}/acknowledge").status_code == 200
    assert api.post("/api/software/alerts/999999/acknowledge").status_code == 404
    acked = next(a for a in api.get("/api/software/alerts").json()["alerts"] if a["id"] == alert["id"])
    assert acked["acknowledged"] and acked["acknowledged_by"] == "admin"

    # Upgrading the host resolves the alert; downgrading reopens it unacknowledged.
    _set_version(9001, "17.12.1")
    result = api.post("/api/software/refresh").json()
    assert result["alerts"]["resolved"] == 1 and result["alerts"]["open"] == 1
    assert api.get("/api/software/alerts").json()["alerts"][0]["advisory_id"] == "cisco-sa-ios-1"
    resolved = api.get("/api/software/alerts?include_resolved=true").json()["alerts"]
    assert any(a["id"] == alert["id"] and a["resolved"] for a in resolved)
    assert _device(api.get("/api/software/overview").json(), "core-1")["alerts_by_severity"] == {}
    _set_version(9001, "17.9.4a")
    result = api.post("/api/software/refresh").json()
    assert result["alerts"]["reopened"] == 1 and len(sent) == 2
    reopened = next(a for a in api.get("/api/software/alerts").json()["alerts"] if a["id"] == alert["id"])
    assert not reopened["acknowledged"] and not reopened["resolved"]

    # Editing: disabling the advisory resolves its alert; deleting removes it.
    edited = api.put(
        "/api/software/advisories/cisco-sa-xe-1",
        json={
            "advisory_id": "cisco-sa-xe-1",
            "platform": "ios-xe",
            "affected_versions": ["<17.12.1"],
            "enabled": False,
        },
    )
    assert edited.status_code == 200 and edited.json()["alerts"]["resolved"] == 1
    assert (
        api.put(
            "/api/software/advisories/missing", json={"advisory_id": "missing", "affected_versions": ["1"]}
        ).status_code
        == 404
    )
    assert api.delete("/api/software/advisories/cisco-sa-ios-1").status_code == 200
    assert api.delete("/api/software/advisories/cisco-sa-ios-1").status_code == 404
    remaining = api.get("/api/software/alerts?include_resolved=true").json()["alerts"]
    assert {a["advisory_id"] for a in remaining} == {"cisco-sa-xe-1"}
    assert api.get("/api/software/overview").json()["summary"]["open_alerts"] == 0


def test_overview_counts_all_open_alerts_by_device_and_severity_during_search(api, monkeypatch):
    _seed_hosts()
    api.get("/api/software/overview")
    advisories = [
        {"advisory_id": f"core-notice-{i}", "severity": severity, "affected_versions": ["17.9.*"]}
        for i, severity in enumerate(("medium", "high", "medium", "critical"))
    ]
    advisories.append({"advisory_id": "edge-notice", "severity": "low", "affected_versions": ["15.2(4)E10"]})
    result = api.post("/api/software/advisories/import", json={"advisories": advisories})
    assert result.json()["alerts"]["open"] == 5
    overview = api.get("/api/software/overview").json()
    assert _device(overview, "edge-1")["alerts_by_severity"] == {"low": 1}
    alert = next(a for a in overview["alerts"] if a["advisory_id"] == "core-notice-0")
    assert api.post(f"/api/software/alerts/{alert['id']}/acknowledge").status_code == 200

    # The overview caps the alert list, but the device button still opens all four.
    monkeypatch.setattr(software_routes, "_OVERVIEW_ALERT_LIMIT", 1)
    found = api.get("/api/software/overview?search=core-1").json()
    assert len(found["alerts"]) == 1
    core = _device(found, "core-1")
    assert core["alerts_by_severity"] == {"critical": 1, "high": 1, "medium": 2}
    assert core["alert_count"] == 4 and core["worst_severity"] == "critical"
    assert core["unacknowledged_alerts"] == 3


def test_api_import_replaces_advisories_by_id(api):
    _seed_hosts()
    api.get("/api/software/overview")
    assert api.post("/api/software/advisories/import", json={"advisories": []}).status_code == 400
    res = api.post(
        "/api/software/advisories/import",
        json={
            "advisories": [
                {"advisory_id": "imp-1", "severity": "high", "affected_versions": ["17.9.*"], "title": "first"},
                {"advisory_id": "imp-2", "severity": "low", "affected_versions": ["1.0"]},
            ]
        },
    )
    assert res.status_code == 200 and res.json()["imported"] == 2 and res.json()["alerts"]["open"] == 1
    res = api.post(
        "/api/software/advisories/import",
        json={
            "advisories": [
                {"advisory_id": "imp-1", "severity": "low", "affected_versions": ["99.*"], "title": "second"}
            ]
        },
    )
    assert res.json()["alerts"] == {"open": 0, "new": 0, "reopened": 0, "resolved": 1, "notified": 0}
    advisories = {a["advisory_id"]: a for a in api.get("/api/software/advisories").json()["advisories"]}
    assert advisories["imp-1"]["title"] == "second" and advisories["imp-1"]["source"] == "import"
    assert advisories["imp-1"]["affected_versions"] == ["99.*"] and len(advisories) == 2


def test_api_field_notices_alert_on_the_model_they_name(api, monkeypatch):
    """A Cisco field notice is a catalogue entry like an advisory: its FN
    number is its ID, ``*`` covers every version of the model it names, and
    its alert is notified as a field notice with its bug IDs."""
    _seed_hosts()
    sent: list[dict] = []

    async def _capture(event: dict) -> None:
        sent.append(event)

    monkeypatch.setattr(software_routes.notification_channels, "on_alert_created", _capture)
    api.get("/api/software/overview")

    notice = {
        "advisory_id": "FN 74035",
        "kind": "field-notice",
        "title": "C9300 power supply may fail",
        "severity": "high",
        "product_match": "C9300",
        "affected_versions": ["*"],
        "bug_ids": ["cscWF67316", "CSCwf67316", " "],
        "url": "https://example.com/fn74035",
    }
    bad = api.post("/api/software/advisories", json={**notice, "advisory_id": "FN-12a"})
    assert bad.status_code == 400 and "field notice number such as FN74035" in bad.json()["error"]["message"]
    bad = api.post("/api/software/advisories", json={**notice, "bug_ids": ["CSCwf67316", "CSC123"]})
    assert bad.status_code == 400
    assert bad.json()["error"]["message"] == "Bug ID 'CSC123' is not a Cisco bug ID such as CSCwf67316"
    bad = api.post("/api/software/advisories", json={**notice, "product_match": " "})
    assert bad.status_code == 400 and "needs a platform or a model" in bad.json()["error"]["message"]

    created = api.post("/api/software/advisories", json=notice)
    assert created.status_code == 201, created.text
    stored = created.json()["advisory"]
    assert stored["advisory_id"] == "FN74035" and stored["kind"] == "field-notice"
    assert stored["bug_ids"] == ["CSCwf67316"] and stored["affected_versions"] == ["*"]
    # The C9300 matches whatever it runs; the C3750E does not.
    assert created.json()["alerts"]["open"] == 1
    assert api.post("/api/software/advisories", json={**notice, "advisory_id": "fn74035"}).status_code == 409

    (event,) = sent
    assert "core-1 (C9300-48T) runs Cisco IOS XE 17.9.4a, affected by field notice FN74035: " in event["message"]
    assert "C9300 power supply may fail [high]" in event["message"]
    assert "bug IDs CSCwf67316" in event["message"]
    assert event["alert_type"] == "software_vulnerability"
    assert event["dedup_key"] == "software:host:9001:FN74035"

    (alert,) = api.get("/api/software/alerts").json()["alerts"]
    assert alert["device_name"] == "core-1" and alert["kind"] == "field-notice"
    assert alert["bug_ids"] == ["CSCwf67316"]

    # An edit without kind or bug IDs (an older client) keeps them.
    edited = api.put(
        "/api/software/advisories/FN74035",
        json={"advisory_id": "74035", "title": "renamed", "product_match": "C9300", "affected_versions": ["*"]},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["advisory"]["kind"] == "field-notice"
    assert edited.json()["advisory"]["bug_ids"] == ["CSCwf67316"]

    imported = api.post(
        "/api/software/advisories/import",
        json={
            "advisories": [
                {
                    "advisory_id": "fn-74036",
                    "kind": "field-notice",
                    "product_match": "C3750",
                    "affected_versions": ["15.2(4)*"],
                    "bug_ids": ["CSCwh12345"],
                }
            ]
        },
    )
    assert imported.status_code == 200 and imported.json()["alerts"]["open"] == 2

    summary = api.get("/api/software/overview").json()["summary"]
    assert summary["advisories"] == 2 and summary["field_notices"] == 2
    listed = api.get("/api/software/advisories?kind=field-notice").json()["advisories"]
    assert sorted(a["advisory_id"] for a in listed) == ["FN74035", "FN74036"]
    assert api.get("/api/software/advisories?kind=advisory").json()["advisories"] == []
    assert api.get("/api/software/advisories?kind=bogus").status_code == 400
    searched = api.get("/api/software/advisories?search=cscwh12345").json()["advisories"]
    assert [a["advisory_id"] for a in searched] == ["FN74036"]
    # The search finds a notice, its device and its alert however the number is spelled.
    for term in ("FN 74035", "fn-74035", "74035"):
        found = api.get("/api/software/overview", params={"search": term}).json()
        assert [a["advisory_id"] for a in found["advisories"]] == ["FN74035"], term
        assert [d["name"] for d in found["devices"]] == ["core-1"], term
        assert [a["advisory_id"] for a in found["alerts"]] == ["FN74035"], term


def test_overview_search_finds_devices_alerts_and_advisories_by_bug_id(api):
    _seed_hosts()
    api.get("/api/software/overview")
    for body in (
        {
            "advisory_id": "cisco-sa-xe-2",
            "platform": "ios-xe",
            "affected_versions": ["<17.12.1"],
            "cves": ["CVE-2026-0002"],
            "bug_ids": ["CSCwf67316"],
        },
        {
            "advisory_id": "cisco-sa-ios-2",
            "platform": "ios",
            "affected_versions": ["15.2(4)E10"],
            "bug_ids": ["CSCwh11111"],
        },
        {"advisory_id": "unrelated-1", "title": "Nothing runs this", "affected_versions": ["99.*"]},
    ):
        assert api.post("/api/software/advisories", json=body).status_code == 201

    def names(payload: dict, key: str, field: str) -> list[str]:
        return sorted(row[field] for row in payload[key])

    # No search: every advisory and open alert, as before.
    full = api.get("/api/software/overview").json()
    assert full["advisories_total"] == 3 and len(full["advisories"]) == 3 and len(full["alerts"]) == 2
    assert full["summary"]["field_notices"] == 0
    assert names(api.get("/api/software/overview?platform=ios").json(), "alerts", "advisory_id") == [
        "cisco-sa-ios-2",
        "cisco-sa-xe-2",
    ]

    found = api.get("/api/software/overview?search=cscwf67316").json()
    assert names(found, "devices", "name") == ["core-1"]
    assert names(found, "alerts", "advisory_id") == ["cisco-sa-xe-2"]
    assert found["alerts"][0]["bug_ids"] == ["CSCwf67316"] and found["alerts"][0]["kind"] == "advisory"
    assert names(found, "advisories", "advisory_id") == ["cisco-sa-xe-2"]
    assert found["advisories_total"] == 3 and found["summary"]["advisories"] == 3

    assert names(api.get("/api/software/overview?search=CVE-2026-0002").json(), "devices", "name") == ["core-1"]
    by_id = api.get("/api/software/overview?search=cisco-sa-ios-2").json()
    assert names(by_id, "devices", "name") == ["edge-1"] and names(by_id, "alerts", "device_name") == ["edge-1"]
    # A device name still works; the advisories shown are the ones it has an alert for.
    by_name = api.get("/api/software/overview?search=edge").json()
    assert names(by_name, "devices", "name") == ["edge-1"]
    assert names(by_name, "advisories", "advisory_id") == ["cisco-sa-ios-2"]
    # An advisory no device has an alert for is found by its title alone.
    nothing = api.get("/api/software/overview?search=nothing runs").json()
    assert nothing["devices"] == [] and nothing["alerts"] == []
    assert names(nothing, "advisories", "advisory_id") == ["unrelated-1"]

    # The plain device list (the MCP tool's host filter) never matches advisories.
    async def _listed(**kwargs) -> list[str]:
        return [d["name"] for d in await db_module.list_software_versions(search="CSCwf67316", **kwargs)]

    assert asyncio.run(_listed()) == []
    assert asyncio.run(_listed(match_advisories=True)) == ["core-1"]


def test_overview_search_by_bug_id_shows_only_the_devices_of_the_caller_s_scope(api):
    _seed_hosts()

    async def _seed_branch() -> None:
        db = await db_module.get_db()
        try:
            await db.execute("INSERT INTO inventory_groups (id, name) VALUES (908, 'Branch')")
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, model, software_version) "
                "VALUES (9004, 908, 'branch-sw-01', '192.0.2.14', 'cisco_ios', 'C9300-24T', '17.9.4a')"
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_seed_branch())
    api.get("/api/software/overview")
    created = api.post(
        "/api/software/advisories",
        json={
            "advisory_id": "cisco-sa-xe-2",
            "platform": "ios-xe",
            "affected_versions": ["17.9.*"],
            "bug_ids": ["CSCwf67316"],
        },
    )
    assert created.status_code == 201 and created.json()["alerts"]["open"] == 2
    every = api.get("/api/software/overview?search=CSCwf67316").json()
    assert sorted(d["name"] for d in every["devices"]) == ["branch-sw-01", "core-1"]

    reader = user_client(api, "software-core-reader", features=["software"], read_groups=[907])
    found = reader.get("/api/software/overview?search=CSCwf67316")
    assert found.status_code == 200, found.text
    body = found.json()
    assert [d["name"] for d in body["devices"]] == ["core-1"]
    assert [a["device_name"] for a in body["alerts"]] == ["core-1"]
    assert [a["advisory_id"] for a in body["advisories"]] == ["cisco-sa-xe-2"]
    assert "branch-sw-01" not in found.text and "host:9004" not in found.text


@pytest.fixture
def alerted_fleet(api):
    _seed_hosts()
    snapshot_key = "meraki:7:Q2XX/0000:0001"  # a key holding ':' and '/'

    async def _seed_branch() -> None:
        db = await db_module.get_db()
        try:
            await db.execute("INSERT INTO inventory_groups (id, name) VALUES (908, 'Branch')")
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, model, software_version) "
                "VALUES (9004, 908, 'branch-sw-01', '192.0.2.14', 'cisco_ios', 'C9300-24T', '17.9.4a')"
            )
            await db.commit()
        finally:
            await db.close()

    async def _seed_snapshot_alert() -> None:
        # After the last refresh, which would resolve an alert no match backs.
        db = await db_module.get_db()
        try:
            await db.execute(
                "INSERT INTO software_versions (device_key, source, name, platform, version, eox_status, "
                "eox_end_of_support) VALUES (?, 'meraki', 'branch-ap', 'meraki-mr', '30.5', "
                "'end_of_support', '2024-01-01')",
                (snapshot_key,),
            )
            await db.execute(
                "INSERT INTO software_alerts (device_key, advisory_id, severity) VALUES (?, 'cisco-sa-xe-3', 'critical')",
                (snapshot_key,),
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_seed_branch())
    api.get("/api/software/overview")
    created = api.post(
        "/api/software/advisories",
        json={
            "advisory_id": "cisco-sa-xe-3",
            "title": "IOS XE web UI",
            "severity": "critical",
            "cvss": 9.8,
            "platform": "ios-xe",
            "affected_versions": ["17.9.*"],
            "fixed_versions": ["17.12.1"],
            "cves": ["CVE-2026-0003"],
            "url": "https://example.com/sa-3",
        },
    )
    assert created.status_code == 201 and created.json()["alerts"]["open"] == 2
    asyncio.run(_seed_snapshot_alert())

    async def _seed_unconfirmed_exploited_alert() -> None:
        # An advisory that states no affected version and is known exploited.
        await db_module.upsert_software_advisory(
            {
                "advisory_id": "meraki-mr-sa-1",
                "title": "MR access point advisory",
                "severity": "high",
                "platform": "meraki-mr",
                "source": "cisco-psirt-meraki",
                "affected_versions": ["*"],
            }
        )
        assert await db_module.apply_advisory_enrichment(
            "meraki-mr-sa-1",
            {"severity": "high", "known_exploited": True, "kev_date_added": "2026-01-02", "kev_due_date": "2026-01-23"},
        )
        db = await db_module.get_db()
        try:
            await db.execute(
                "INSERT INTO software_alerts (device_key, advisory_id, severity) VALUES (?, 'meraki-mr-sa-1', 'high')",
                (snapshot_key,),
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_seed_unconfirmed_exploited_alert())
    return snapshot_key


def test_software_export_filters_and_scope(api, alerted_fleet):
    def sheets(client, **filters):
        response = client.get("/api/software/export", params=filters)
        assert response.status_code == 200, response.text
        return xlsx_reader.sheets(response.content)

    overview = api.get("/api/software/overview?source=meraki").json()
    alert_id = overview["alerts"][0]["id"]
    assert api.post(f"/api/software/alerts/{alert_id}/acknowledge").status_code == 200
    book = sheets(api)
    assert list(book) == ["Devices", "Summary", "Inventory", "Meraki"]
    header, *rows = book["Devices"]
    assert book["Meraki"] == [header, *(r for r in rows if r[0] == "branch-ap")]
    assert book["Inventory"] == [header, *(r for r in rows if r[0] != "branch-ap")]
    summary = dict(book["Summary"][1:])
    assert summary["Devices"] == "4" and summary["Open alerts"] == "4"
    assert summary["Devices: Meraki"] == "1" and summary["Open alerts: Critical"] == "3"
    records = [dict(zip(header, row, strict=True)) for row in rows]
    assert len(records) == 5 and sum(r["Acknowledged"] == "Yes" for r in records) == 1
    assert [r["Device"] for r in records if r["Alert"] == "No open alerts"] == ["edge-1"]
    flagged, = [r for r in records if r["Unconfirmed"] == "Yes"]
    assert flagged["Known exploited"] == "Yes" and flagged["Hardware end of support"] == "2024-01-01"
    for filters, metric, value, names in [
        ({"search": "meraki-mr-sa-1"}, "Search", "meraki-mr-sa-1", ["branch-ap", "branch-ap"]),
        ({"platform": "ios"}, "Platform", "Cisco IOS", ["edge-1"]),
        ({"source": "meraki"}, "Source", "Meraki", ["branch-ap", "branch-ap"]),
        ({"eol_status": "end_of_life"}, "End-of-life status", "Ended", ["branch-ap", "branch-ap"]),
    ]:
        filtered = sheets(api, **filters)
        assert [r[0] for r in filtered["Devices"][1:]] == names
        assert dict(filtered["Summary"][1:])[metric] == value
    empty = sheets(api, platform="ios", source="meraki")
    assert list(empty) == ["Devices", "Summary"] and empty["Devices"] == [header]
    assert dict(empty["Summary"][1:])["Open alerts"] == "0"

    reader = user_client(api, "software-export-reader", features=["software"], read_groups=[907])
    limited = sheets(reader)
    assert list(limited) == ["Devices", "Summary", "Inventory"]
    assert limited["Inventory"] == limited["Devices"]
    assert [r[0] for r in limited["Devices"][1:]] == ["core-1", "edge-1"]
    assert dict(limited["Summary"][1:])["Open alerts"] == "1"


def test_software_export_includes_alerts_beyond_the_overview_limit(api):
    _seed_hosts()
    assert api.get("/api/software/export").status_code == 200
    ids = [(f"sample-notice-{i}",) for i in range(software_routes._OVERVIEW_ALERT_LIMIT + 1)]

    async def seed_alerts():
        db = await db_module.get_db()
        try:
            await db.executemany("INSERT INTO software_advisories (advisory_id) VALUES (?)", ids)
            await db.executemany("INSERT INTO software_alerts (device_key, advisory_id) VALUES ('host:9001', ?)", ids)
            await db.commit()
        finally:
            await db.close()

    asyncio.run(seed_alerts())
    book = xlsx_reader.sheets(api.get("/api/software/export?search=core-1").content)
    header, *rows = book["Devices"]
    assert {r[header.index("Advisory ID")] for r in rows} == {key for key, in ids}
    assert len(rows) == len(ids) and book["Inventory"] == book["Devices"]
    assert dict(book["Summary"][1:])["Open alerts"] == str(len(ids))


def test_alerts_of_one_device_carry_the_advisory_and_keep_the_caller_s_scope(api, alerted_fleet):
    snapshot_key = alerted_fleet

    def alerts(client, key: str, **params) -> list[dict]:
        res = client.get("/api/software/alerts", params={"device_key": key, **params})
        assert res.status_code == 200, res.text
        return res.json()["alerts"]

    # One device's alerts, with the advisory fields the alerts card shows.
    (alert,) = alerts(api, "host:9001")
    assert alert["device_key"] == "host:9001" and alert["device_name"] == "core-1"
    assert alert["advisory_id"] == "cisco-sa-xe-3" and alert["severity"] == "critical" and alert["cvss"] == 9.8
    assert alert["cves"] == ["CVE-2026-0003"] and alert["fixed_versions"] == ["17.12.1"]
    assert alert["url"] == "https://example.com/sa-3"
    assert alert["match_confidence"] == "confirmed" and alert["match_note"] == ""
    assert alert["known_exploited"] is False and alert["kev_date_added"] == ""
    assert [a["device_key"] for a in alerts(api, "host:9004")] == ["host:9004"]
    assert len(api.get("/api/software/alerts").json()["alerts"]) == 4  # without the parameter: every device

    # A tracked device with no alerts, and an unknown key, list nothing.
    assert alerts(api, "host:9002") == [] and alerts(api, "host:424242") == []
    assert api.get("/api/software/alerts", params={"device_key": "k" * 301}).status_code == 422

    # A key holding ':' and '/' selects its device.
    by_advisory = {a["advisory_id"]: a for a in alerts(api, snapshot_key)}
    assert sorted(by_advisory) == ["cisco-sa-xe-3", "meraki-mr-sa-1"]
    snapshot_alert = by_advisory["cisco-sa-xe-3"]
    assert snapshot_alert["device_key"] == snapshot_key and snapshot_alert["device_name"] == "branch-ap"
    assert snapshot_alert["cves"] == ["CVE-2026-0003"]
    assert snapshot_alert["match_confidence"] == "confirmed" and snapshot_alert["known_exploited"] is False

    # The unconfirmed and known-exploited markers come through the device filter.
    flagged = by_advisory["meraki-mr-sa-1"]
    assert flagged["device_key"] == snapshot_key and flagged["severity"] == "high"
    assert flagged["match_confidence"] == "unconfirmed" and flagged["match_note"]
    assert flagged["known_exploited"] is True
    assert (flagged["kev_date_added"], flagged["kev_due_date"]) == ("2026-01-02", "2026-01-23")

    # A caller limited to the Core group reads its own device, and nothing of
    # a device outside its groups or of an organization device.
    reader = user_client(api, "software-alerts-core-reader", features=["software"], read_groups=[907])
    assert [a["device_key"] for a in alerts(reader, "host:9001")] == ["host:9001"]
    for hidden in ("host:9004", snapshot_key):
        assert alerts(reader, hidden) == [] and alerts(reader, hidden, include_resolved="true") == []

    # include_resolved: a resolved alert is listed only when asked for.
    _set_version(9001, "17.12.1")
    assert api.post("/api/software/refresh").json()["alerts"]["resolved"] >= 1
    assert alerts(api, "host:9001") == []
    (resolved,) = alerts(api, "host:9001", include_resolved="true")
    assert resolved["resolved"] and resolved["advisory_id"] == "cisco-sa-xe-3"
    assert alerts(reader, "host:9004", include_resolved="true") == []


def test_api_settings_keep_the_psirt_secret_write_only(api):
    settings = api.get("/api/software/settings").json()["settings"]
    assert settings["refresh_interval_seconds"] == 6 * 3600 and settings["notify_min_severity"] == "high"
    assert settings["has_psirt_secret"] is False and settings["psirt_platforms"] == sorted(
        software_routes._PSIRT_PLATFORMS
    )

    assert api.put("/api/software/settings", json={"refresh_interval_seconds": 10}).status_code == 400
    assert api.put("/api/software/settings", json={"notify_min_severity": "severe"}).status_code == 400
    assert api.post("/api/software/psirt/sync").status_code == 400  # no credentials yet

    updated = api.put(
        "/api/software/settings",
        json={
            "refresh_interval_seconds": 3600,
            "notify_enabled": False,
            "notify_min_severity": "medium",
            "psirt_enabled": True,
            "psirt_client_id": " client ",
            "psirt_client_secret": "s3cr3t-value",
            "psirt_interval_seconds": 7200,
        },
    ).json()["settings"]
    assert updated["psirt_client_id"] == "client" and updated["has_psirt_secret"] is True
    assert updated["notify_enabled"] is False and updated["psirt_interval_seconds"] == 7200
    assert "s3cr3t-value" not in json.dumps(api.get("/api/software/settings").json())
    assert "s3cr3t-value" not in json.dumps(api.get("/api/software/overview").json()["settings"])

    # Omitting the secret keeps it; an empty one clears it.
    assert api.put("/api/software/settings", json={"psirt_client_id": "client2"}).json()["settings"]["has_psirt_secret"]
    assert not api.put("/api/software/settings", json={"psirt_client_secret": ""}).json()["settings"][
        "has_psirt_secret"
    ]


def _wait(api, job_id: str) -> dict:
    for _ in range(100):
        job = api.get(f"/api/software/psirt/jobs/{job_id}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("PSIRT sync did not finish")


def test_api_psirt_sync_ends_only_once_its_status_is_stored(api, monkeypatch):
    # The page reads the last-sync status as soon as the job ends.
    monkeypatch.setattr(software_routes, "_PSIRT_TRANSPORT", httpx.MockTransport(_FakePsirt().handler))
    api.put("/api/software/settings", json={"psirt_client_id": "client", "psirt_client_secret": "wrong"})
    store = software_routes.db.set_software_settings
    seen: list[str] = []

    async def slow_store(values):
        if "psirt_last_sync_status" in values:
            await asyncio.sleep(0.2)
            seen.extend(
                job["status"]
                for job in software_routes.background_jobs._jobs.values()
                if job["kind"] == software_routes._JOB_KIND
            )
        await store(values)

    monkeypatch.setattr(software_routes.db, "set_software_settings", slow_store)
    job = _wait(api, api.post("/api/software/psirt/sync").json()["job_id"])
    assert job["status"] == "failed" and seen[-1] == "running"
    assert api.get("/api/software/settings").json()["settings"]["psirt_last_sync_status"] == "failed"


def test_api_psirt_secret_that_cannot_be_decrypted_is_a_400(api):
    # A secret stored under another encryption key: the error names the
    # fix (enter it again) instead of an unhandled 500.
    api.put("/api/software/settings", json={"psirt_client_id": "client", "psirt_client_secret": "secret"})
    asyncio.run(db_module.set_software_settings({"psirt_client_secret_enc": "not-a-ciphertext"}))
    for path in ("/api/software/psirt/test", "/api/software/psirt/sync"):
        resp = api.post(path)
        assert resp.status_code == 400, (path, resp.text)
        assert "enter it again" in resp.json()["error"]["message"]


def _install_psirt(monkeypatch):
    fake = _FakePsirt()
    monkeypatch.setattr(software_routes, "_PSIRT_TRANSPORT", httpx.MockTransport(fake.handler))
    original = software_routes._psirt_client

    def _fast_client(client_id: str, secret: str) -> PsirtClient:
        client = original(client_id, secret)
        client._min_interval = 0.0
        return client

    monkeypatch.setattr(software_routes, "_psirt_client", _fast_client)
    return fake


def test_api_psirt_sync_stores_advisories_for_the_tracked_versions(api, monkeypatch):
    _seed_hosts()
    assert api.post("/api/sources/sample?provider=fmc").status_code == 201
    api.get("/api/software/overview")
    fake = _install_psirt(monkeypatch)

    api.put("/api/software/settings", json={"psirt_client_id": "client", "psirt_client_secret": "wrong"})
    assert api.post("/api/software/psirt/test").status_code == 400
    api.put("/api/software/settings", json={"psirt_client_secret": "secret"})
    assert api.post("/api/software/psirt/test").json()["ok"] is True

    started = api.post("/api/software/psirt/sync")
    assert started.status_code == 202
    job = _wait(api, started.json()["job_id"])
    assert job["status"] == "completed", job
    result = job["result"]
    # One query per distinct (os type, version): IOS XE 17.9.4a, IOS 15.2(4)E10, FTD 7.4.1, FMC 7.4.1.
    assert sorted(fake.queries) == [("fmc", "7.4.1"), ("ftd", "7.4.1"), ("ios", "15.2(4)E10"), ("iosxe", "17.9.4a")]
    assert result["versions_checked"] == 4 and result["advisories"] == 1 and result["errors"] == []
    assert result["alerts"]["open"] == 1 and result["alerts"]["new"] == 1
    assert api.get(f"/api/software/psirt/jobs/{job['job_id']}x").status_code == 404

    advisories = api.get("/api/software/advisories").json()["advisories"]
    assert len(advisories) == 1
    advisory = advisories[0]
    assert advisory["advisory_id"] == "cisco-sa-iosxe-test-AbCd" and advisory["source"] == "cisco-psirt"
    assert advisory["platform"] == "ios-xe" and advisory["affected_versions"] == ["17.9.4a"]
    assert advisory["severity"] == "high" and advisory["cvss"] == 8.6 and advisory["fixed_versions"] == ["17.12.1"]
    assert advisory["kind"] == "advisory" and advisory["bug_ids"] == ["CSCxx12345"]

    overview = api.get("/api/software/overview").json()
    assert overview["alerts"][0]["device_name"] == "core-1"
    assert overview["settings"]["psirt_last_sync_status"] == "completed"
    assert "4 version(s) checked, 1 advisory match(es)" == overview["settings"]["psirt_last_sync_message"]

    # A second sync for a version Cisco already answered keeps one advisory and one alert.
    job = _wait(api, api.post("/api/software/psirt/sync").json()["job_id"])
    assert job["status"] == "completed" and job["result"]["alerts"]["new"] == 0
    assert len(api.get("/api/software/advisories").json()["advisories"]) == 1

    # Cisco answers the same advisory for another platform's version: the
    # versions and bug IDs add up (Cisco's spelling, each once, invalid ones
    # dropped), with the platform of each answer retained separately.
    fake.answers["15.2(4)E10"] = [{**_ADVISORY, "bugIDs": ["cscyy67890", "not-a-bug", "CSCxx12345"]}]
    job = _wait(api, api.post("/api/software/psirt/sync").json()["job_id"])
    assert job["status"] == "completed" and job["result"]["alerts"]["new"] == 1
    (advisory,) = api.get("/api/software/advisories").json()["advisories"]
    assert advisory["bug_ids"] == ["CSCxx12345", "CSCyy67890"]
    assert advisory["affected_versions"] == ["17.9.4a", "15.2(4)E10"] and advisory["platform"] == ""
    assert advisory["kind"] == "advisory"
    found = api.get("/api/software/overview?search=cscyy67890").json()
    assert sorted(d["name"] for d in found["devices"]) == ["core-1", "edge-1"]

    # Bad credentials: the sync fails and says so.
    api.put("/api/software/settings", json={"psirt_client_secret": "wrong"})
    job = _wait(api, api.post("/api/software/psirt/sync").json()["job_id"])
    assert job["status"] == "failed" and "rejected the client ID or secret" in job["error"]
    assert api.get("/api/software/settings").json()["settings"]["psirt_last_sync_status"] == "failed"


def test_aci_psirt_scopes_shared_ids_and_keeps_acknowledgements_on_partial_sync(api, monkeypatch):
    raw = aci_sample.build_sample_raw()
    ref = api.post("/api/sources/sample?provider=cisco_aci").json()["org_ref"]

    async def snapshots():
        return [(ref, aci.build_snapshot(raw))]

    monkeypatch.setattr(software_routes, "latest_snapshots", snapshots)
    fake = _install_psirt(monkeypatch)
    product = "Cisco Application Policy Infrastructure Controller"
    release = "16.1(2a)"
    calls = []
    partial = False
    products = [
        {**_ADVISORY, "productNames": [product + " (APIC)"]},
        {**_ADVISORY, "advisoryId": "unrelated", "productNames": [product + " Enterprise Module"]},
    ]

    def handler(request):
        if request.url.host == "id.cisco.com":
            return fake.handler(request)
        path, params = request.url.path, request.url.params
        calls.append(path.rsplit("/", 1)[-1])
        if path.endswith("/OS_version/OS_data"):
            assert params["OSType"] == "aci"
            return httpx.Response(200, json=[{"nos_type": "ACI", "nos_version": release}])
        assert params["pageIndex"] == "1" and params["pageSize"] == "100"
        if path.endswith("/product"):
            assert params["product"] == product
            rows = products
        else:
            assert path.endswith("/OSType/aci") and params["version"] == release
            if partial:
                return httpx.Response(200, json={"errorCode": "NOT_FOUND"})
            rows = [_ADVISORY]
        return httpx.Response(200, json={"advisories": rows, "paging": {"next": "NA", "count": len(rows)}})

    monkeypatch.setattr(software_routes, "_PSIRT_TRANSPORT", httpx.MockTransport(handler))
    assert api.post("/api/software/refresh").status_code == 200
    api.put("/api/software/settings", json={"psirt_client_id": "client", "psirt_client_secret": "secret"})

    def sync():
        return _wait(api, api.post("/api/software/psirt/sync").json()["job_id"])

    assert sync()["status"] == "completed"
    assert calls == ["OS_data", "aci", "product"]
    overview = api.get("/api/software/overview").json()
    assert len(overview["devices"]) == 3
    alerts = overview["alerts"]
    assert len(alerts) == 3
    apic, = (a for a in alerts if a["advisory_id"].endswith(":aci-apic"))
    assert apic["match_confidence"] == "unconfirmed"
    switches = [a for a in alerts if a["advisory_id"].endswith(":aci-switch")]
    assert len(switches) == 2 and all(a["match_confidence"] == "confirmed" for a in switches)
    leaf = _device(overview, "border-leaf")
    item = next(a for a in overview["advisories"] if a["platform"] == "aci-switch")
    assert item["psirt_releases"] == ["aci-switch:16.1(2a)"]
    assert not advisory_applies(leaf, {**item, "platform": "", "psirt_releases": ["nx-os:16.1(2a)"]})
    alert_id = next(a["id"] for a in switches if a["device_key"] == leaf["device_key"])
    assert api.post(f"/api/software/alerts/{alert_id}/acknowledge").status_code == 200
    reviewed = {"advisory_id": apic["advisory_id"], "platform": "aci-apic", "affected_versions": ["6.1(2a)"]}
    assert api.put(f"/api/software/advisories/{apic['advisory_id']}", json=reviewed).status_code == 200
    previous = "2026-01-02 03:04:05"
    asyncio.run(db_module.set_software_settings({
        software_routes.ACI_SWITCH_LAST_SUCCESS + release: previous,
        software_routes.APIC_LAST_SUCCESS: previous,
    }))
    partial = True
    products[1].pop("productNames")  # One incomplete hit invalidates the whole page.
    job = sync()
    assert job["status"] == "partial" and job["result"]["versions_checked"] == 0
    overview = api.get("/api/software/overview").json()
    for row in overview["advisory_coverage"]:
        assert row["reason"] == "aci_check_failed"
        assert row["sources"][0]["last_sync_at"] == previous
    assert next(a for a in overview["alerts"] if a["id"] == alert_id)["acknowledged_at"]
    assert next(a for a in overview["alerts"] if a["id"] == apic["id"])["match_confidence"] == "confirmed"
    partial = False
    products = [{**_ADVISORY, "productNames": [product + " Enterprise Module"]}]
    assert sync()["status"] == "completed"  # A named, different product is a valid answer.
    for bad in ([], [" "], ["NA"], [None], product):
        products[0]["productNames"] = bad
        job = sync()
        assert job["status"] == "partial" and job["result"]["errors"][0].startswith("APIC:")
    products[0]["productNames"] = [product + " (APIC)"]
    for name, index in (("fabricNode", 1), ("topSystem", 1), ("firmwareRunning", 0)):
        raw[name][index]["version"] = "16.1(2b)"
    assert api.post("/api/software/refresh").json()["changed"] == 1
    history = api.get("/api/software/history", params={"device_key": leaf["device_key"]}).json()["history"]
    assert {h["version"] for h in history} == {"16.1(2a)", "16.1(2b)"}
    calls.clear()
    job = sync()
    assert job["status"] == "partial" and job["result"]["versions_checked"] == 1
    assert "1 version(s) checked" in job["result"]["message"]
    assert calls == ["OS_data", "aci", "product"]  # Unlisted 2b never reached the version endpoint.
    coverage = api.get("/api/software/overview").json()["advisory_coverage"]
    builds = {c["version"]: c for c in coverage if c["platform"] == "aci-switch"}
    valid, missing = builds[release], builds["16.1(2b)"]
    assert valid["devices"] == missing["devices"] == 1
    assert valid["reason"] == "" and valid["advisories"] == 1 and valid["sources"][0]["last_sync_at"]
    assert missing["reason"] == "aci_unlisted" and missing["advisories"] == 0
    assert missing["sources"][0]["last_sync_at"] == ""


def test_sdwan_psirt_shared_id_retains_the_confirmed_edge_alert(api, monkeypatch):
    _seed_hosts()
    _delete_host(9001)  # Only the Manager edge runs IOS XE.
    raw = sdwan_sample.build_sample_raw()
    raw["devices"][3]["version"] = "17.9.4a"
    raw["observations"] = sdwan.observations(raw)

    async def snapshots():
        return [(7, sdwan.build_snapshot(raw))]

    monkeypatch.setattr(software_routes, "latest_snapshots", snapshots)
    fake = _install_psirt(monkeypatch)
    api.post("/api/software/refresh")
    api.put("/api/software/settings", json={"psirt_client_id": "client", "psirt_client_secret": "secret"})
    advisory_id = _ADVISORY["advisoryId"]
    key = "cisco_sdwan:7:d:unit-4"

    def sync():
        job = _wait(api, api.post("/api/software/psirt/sync").json()["job_id"])
        assert job["status"] == "completed", job
        overview = api.get("/api/software/overview").json()
        alert, = (a for a in overview["alerts"] if a["device_key"] == key and a["advisory_id"] == advisory_id)
        assert not alert["resolved_at"]
        return alert["id"]

    first = sync()
    assert api.post(f"/api/software/alerts/{first}/acknowledge").status_code == 200
    # Only the other OS answers this time. The previous XE evidence must
    # survive the merge even before the next explicit XE confirmation.
    fake.answers = {"15.2(4)E10": [_ADVISORY]}
    assert sync() == first
    fake.answers["17.9.4a"] = [_ADVISORY]
    assert sync() == first
    overview = api.get("/api/software/overview").json()
    assert next(a for a in overview["alerts"] if a["id"] == first)["acknowledged_at"]
    advisory = next(a for a in overview["advisories"] if a["advisory_id"] == advisory_id)
    assert advisory["platform"] == ""
    assert sorted(advisory["psirt_releases"]) == ["ios-xe:17.9.4a", "ios:15.2(4)E10"]
    coverage = next(c for c in overview["advisory_coverage"] if c["platform"] == "ios-xe")
    assert coverage["advisories"] == 1
    edge = next(d for d in overview["devices"] if d["device_key"] == key)
    # Same flat version list, but no XE confirmation for this release.
    assert not advisory_applies(edge, {**advisory, "psirt_releases": ["ios:17.9.4a", "ios-xe:17.9.5"]})
    assert not advisory_applies(edge, {**advisory, "psirt_releases": []})
    raw["devices"][3]["version"] = "17.9.5"
    raw["observations"] = sdwan.observations(raw)
    assert api.post("/api/software/refresh").json()["alerts"]["resolved"] == 1


def _count_version_reads(monkeypatch) -> list[int]:
    calls: list[int] = []
    real = db_module.list_software_versions

    async def _counted(*args, **kwargs):
        calls.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(db_module, "list_software_versions", _counted)
    return calls


def test_overview_cache_serves_unscoped_callers_only_and_clears_on_writes(api, monkeypatch):
    _seed_hosts()
    first = api.get("/api/software/overview").json()
    assert first["summary"]["devices"] == 2
    reads = _count_version_reads(monkeypatch)
    assert api.get("/api/software/overview").json() == first
    assert reads == []  # served from the cache
    assert len(software_routes._overview_cache) == 1

    # A scoped caller is never served the cached unscoped payload, and its
    # own (filtered) payload is never stored.
    async def _scoped_scope(_request):
        return type("Scope", (), {"unrestricted": False, "restricted": True})()

    async def _no_groups(_request, **_kw):
        return {"group_ids": frozenset()}

    async def _nothing(_model, _rows, _request, **_kw):
        return []

    with monkeypatch.context() as scoped:
        scoped.setattr(software_routes, "request_scope", _scoped_scope)
        scoped.setattr(software_routes, "group_filter", _no_groups)
        scoped.setattr(software_routes, "filter_rows", _nothing)
        hidden = api.get("/api/software/overview").json()
    assert hidden["devices"] == [] and hidden["summary"]["devices"] == 0 and hidden["alerts"] == []
    assert reads == [1]
    assert len(software_routes._overview_cache) == 1
    assert api.get("/api/software/overview").json() == first

    # Writes made through this module clear it.
    _set_version(9002, "15.2(7)E8")
    assert api.post("/api/software/refresh").status_code == 200
    assert len(software_routes._overview_cache) == 0
    after = api.get("/api/software/overview").json()
    assert _device(after, "edge-1")["version"] == "15.2(7)E8"
    created = api.post(
        "/api/software/advisories",
        json={"advisory_id": "cache-1", "platform": "ios", "affected_versions": ["15.2(7)E8"]},
    )
    assert created.status_code == 201
    assert api.get("/api/software/overview").json()["summary"]["open_alerts"] == 1
    alert_id = api.get("/api/software/alerts").json()["alerts"][0]["id"]
    assert api.post(f"/api/software/alerts/{alert_id}/acknowledge").status_code == 200
    assert api.get("/api/software/overview").json()["summary"]["unacknowledged_alerts"] == 0
    assert api.delete("/api/software/advisories/cache-1").status_code == 200
    assert api.get("/api/software/overview").json()["summary"]["advisories"] == 0


def test_overview_build_overlapping_a_write_is_not_cached(api, monkeypatch):
    _seed_hosts()
    real = db_module.list_recent_version_changes

    async def _write_meanwhile(*args, **kwargs):
        software_routes._overview_changed()  # a write lands while the reads run
        return await real(*args, **kwargs)

    monkeypatch.setattr(db_module, "list_recent_version_changes", _write_meanwhile)
    assert api.get("/api/software/overview").status_code == 200
    assert len(software_routes._overview_cache) == 0
    monkeypatch.setattr(db_module, "list_recent_version_changes", real)
    assert api.get("/api/software/overview").status_code == 200
    assert len(software_routes._overview_cache) == 1


def test_api_requires_the_software_feature(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-software")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    assert client.get("/api/software/overview").status_code == 401
    assert "software" in app_module.FEATURE_FLAGS and "software.write" in app_module.FEATURE_FLAGS


def test_only_confirmation_escalates_an_open_software_alert(api):
    """A rating change, even from a genuine info rating, is not confirmation."""

    def _sync(severity, confidence="confirmed"):
        match = {
            "device_key": "host:1",
            "advisory_id": "example-sa-0002",
            "severity": severity,
            "match_confidence": confidence,
        }
        return asyncio.run(db_module.sync_software_alerts([match]))

    first = _sync("high", "unconfirmed")
    assert len(first["new"]) == 1 and first["escalated"] == []
    assert _sync("high", "unconfirmed")["escalated"] == []
    confirmed = _sync("high")
    assert confirmed["new"] == [] and confirmed["reopened"] == []
    assert [a["id"] for a in confirmed["escalated"]] == [first["new"][0]["id"]]
    assert _sync("high")["escalated"] == []
    assert _sync("info")["escalated"] == []
    assert _sync("high")["escalated"] == []
    assert _sync("critical")["escalated"] == []


def test_evaluate_notifies_an_escalated_alert(api, monkeypatch):
    sent: list[list[dict]] = []

    async def _sync(_matches):
        return {
            "new": [],
            "reopened": [],
            "escalated": [{"id": 7, "device_key": "host:1", "advisory_id": "a", "severity": "high"}],
            "resolved": 0,
            "open": 1,
        }

    async def _fake_notify(alerts, _settings):
        sent.append(alerts)
        return len(alerts)

    async def _no_settings():
        return {}

    monkeypatch.setattr(software_routes.db, "sync_software_alerts", _sync)
    monkeypatch.setattr(software_routes, "_notify", _fake_notify)
    monkeypatch.setattr(software_routes, "_settings", _no_settings)
    result = asyncio.run(software_routes.evaluate_software_alerts())
    assert result["notified"] == 1 and sent[0][0]["id"] == 7


# ── Advisory coverage of the overview ────────────────────────────────────────


def _coverage(client) -> dict[str, dict]:
    resp = client.get("/api/software/overview")
    assert resp.status_code == 200, resp.text
    return {row["platform"]: row for row in resp.json()["advisory_coverage"]}


def test_overview_advisory_coverage_says_why_a_meraki_platform_is_unchecked(api, monkeypatch):
    # The Meraki sync fakes live with the Meraki advisory tests (which import this module).
    import test_software_meraki_advisories as meraki

    api.get("/api/software/overview")  # the first visit rebuilds the tracked set
    meraki._setup(api, monkeypatch, enabled=False)
    feed = "cisco-psirt-meraki"

    # Setting off: nothing checks the Meraki platforms, and the row says why.
    mx = _coverage(api)["meraki-mx"]
    assert mx["label"] == "Meraki MX" and mx["devices"] == 2
    assert mx["advisories"] == 0 and mx["unconfirmed"] == 0 and mx["reason"] == "meraki_advisories_off"
    assert mx["sources"] == [{"source": feed, "advisories": 0, "status": "meraki_advisories_off", "last_sync_at": ""}]
    # A sync with the setting off asks nothing about Meraki: still unchecked.
    assert meraki._sync(api)["status"] == "completed"
    assert _coverage(api)["meraki-mx"]["reason"] == "meraki_advisories_off"

    # On, but the credentials are gone.
    api.put("/api/software/settings", json={"meraki_advisories_enabled": True, "psirt_client_secret": ""})
    assert _coverage(api)["meraki-mr"]["reason"] == "psirt_credentials_missing"

    # On with credentials, no Meraki sync yet.
    api.put("/api/software/settings", json={"psirt_client_secret": "s3cr3t-value"})
    waiting = _coverage(api)["meraki-mx"]
    assert waiting["reason"] == "no_sync_yet" and waiting["sources"][0]["status"] == "no_sync_yet"
    assert waiting["sources"][0]["last_sync_at"] == ""

    # Synced: the stored advisories are counted, the unconfirmed ones apart.
    assert meraki._sync(api)["status"] == "completed"
    resp = api.get("/api/software/overview")
    assert "s3cr3t-value" not in resp.text and "psirt_client_secret" not in resp.text
    rows = {row["platform"]: row for row in resp.json()["advisory_coverage"]}
    assert sorted(rows) == ["meraki-mr", "meraki-mx"]
    mx, mr = rows["meraki-mx"], rows["meraki-mr"]
    assert (mx["advisories"], mx["unconfirmed"], mx["reason"]) == (2, 1, "")
    assert (mr["advisories"], mr["unconfirmed"], mr["reason"]) == (2, 2, "")
    assert mr["devices"] == 1
    source = mx["sources"][0]
    assert (source["source"], source["advisories"], source["status"]) == (feed, 2, "ok")
    assert source["last_sync_at"] == resp.json()["settings"]["psirt_last_sync_at"] != ""

    # An entered advisory is its own source; a switched-off one is not counted.
    for advisory_id, enabled in (("example-sa-mx-1", True), ("example-sa-mx-2", False)):
        body = {"advisory_id": advisory_id, "platform": "meraki-mx", "affected_versions": ["18.*"], "enabled": enabled}
        assert api.post("/api/software/advisories", json=body).status_code == 201
    mx = _coverage(api)["meraki-mx"]
    assert mx["advisories"] == 3 and mx["unconfirmed"] == 1
    assert [(s["source"], s["advisories"], s["last_sync_at"]) for s in mx["sources"]][0] == ("manual", 1, "")

    # A failed sync keeps the time of the last successful one.
    api.put("/api/software/settings", json={"psirt_client_secret": "wrong"})
    monkeypatch.setattr(software_routes, "_PSIRT_TRANSPORT", httpx.MockTransport(_FakePsirt().handler))
    assert meraki._sync(api)["status"] == "failed"
    after = _coverage(api)["meraki-mx"]["sources"][1]
    assert after["last_sync_at"] == source["last_sync_at"] and after["status"] == "ok"


def test_overview_advisory_coverage_lists_only_the_platforms_of_the_caller_s_devices(api):
    _seed_hosts()

    async def _seed_branch() -> None:
        db = await db_module.get_db()
        try:
            await db.execute("INSERT INTO inventory_groups (id, name) VALUES (908, 'Branch')")
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, model, software_version) "
                "VALUES (9004, 908, 'branch-sw-01', '192.0.2.14', 'cisco_ios', 'C9300-24T', '17.9.4a')"
            )
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, model, software_version) "
                "VALUES (9005, 908, 'branch-fw-01', '192.0.2.15', 'cisco_asa', 'ASA5516', '9.16(4)')"
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_seed_branch())
    assert api.post("/api/sources/sample?provider=meraki").status_code == 201
    api.get("/api/software/overview")
    api.put("/api/software/settings", json={"psirt_client_id": "client", "psirt_client_secret": "s3cr3t-value"})
    for advisory_id, platform in (("example-sa-xe-1", "ios-xe"), ("example-sa-any-1", ""), ("example-sa-branch-1", "")):
        body = {"advisory_id": advisory_id, "platform": platform, "affected_versions": ["17.*"]}
        assert api.post("/api/software/advisories", json=body).status_code == 201, advisory_id
    # One found on a single device (the API does not set this; an audit does).
    found = asyncio.run(db_module.get_software_advisory("example-sa-branch-1"))
    asyncio.run(db_module.upsert_software_advisory({**found, "device_keys": ["host:9004"]}))
    software_routes._overview_changed()

    every = _coverage(api)
    assert {"ios", "ios-xe", "asa", "meraki-mx"} <= set(every)
    assert every["ios-xe"]["devices"] == 2 and every["ios-xe"]["advisories"] == 3
    # One found on a given device concerns that device's platform only.
    assert every["ios"]["advisories"] == 1 and every["asa"]["advisories"] == 1
    # The Cisco sync is off: named on its source, though an entered advisory checks the platform.
    psirt = next(s for s in every["ios-xe"]["sources"] if s["source"] == "cisco-psirt")
    assert psirt == {"source": "cisco-psirt", "advisories": 0, "status": "psirt_sync_off", "last_sync_at": ""}
    assert every["ios-xe"]["reason"] == ""

    reader = user_client(api, "software-coverage-reader", features=["software"], read_groups=[907])
    resp = reader.get("/api/software/overview")
    assert resp.status_code == 200, resp.text
    scoped = {row["platform"]: row for row in resp.json()["advisory_coverage"]}
    # Only the platforms of the Core group's hosts, counted over those hosts.
    assert sorted(scoped) == ["ios", "ios-xe"]
    assert scoped["ios-xe"]["devices"] == 1 and scoped["ios"]["devices"] == 1
    # The advisory found on a host of another group is not counted for this caller.
    assert scoped["ios-xe"]["advisories"] == 2
    assert "s3cr3t-value" not in resp.text and "psirt_client_secret" not in resp.text

    # Without the software feature the overview is refused whole.
    other = user_client(api, "software-coverage-other", features=["inventory"], read_groups=[907])
    assert other.get("/api/software/overview").status_code == 403


def test_advisory_coverage_reads_syncs_stored_before_success_times_were_kept():
    devices = [
        {"device_key": "host:1", "platform": "ios-xe"},
        {"device_key": "meraki:1:a", "platform": "meraki-mx"},
        {"device_key": "host:2", "platform": "fortios"},
    ]
    old = {
        "psirt_enabled": "true",
        "meraki_advisories_enabled": "true",
        "psirt_client_id": "client",
        "psirt_client_secret_enc": "stored",
        "psirt_last_sync_at": "2026-01-02 03:04:05",
        "psirt_last_sync_status": "partial",
    }
    stored = [
        {
            "advisory_id": "example-sa-old-1",
            "source": "cisco-psirt-meraki",
            "platform": "meraki-mx",
            "enabled": True,
            "affected_versions": ["*"],
        }
    ]
    rows = {row["platform"]: row for row in software_routes._advisory_coverage(devices, stored, old)}
    # The last sync did not fail and the Cisco sync is on: its time counts.
    assert rows["ios-xe"]["sources"] == [
        {"source": "cisco-psirt", "advisories": 0, "status": "ok", "last_sync_at": "2026-01-02 03:04:05"}
    ]
    assert rows["ios-xe"]["reason"] == ""
    # Meraki advisories stored by an earlier version's sync count as a run, with no time known.
    assert rows["meraki-mx"]["sources"] == [
        {"source": "cisco-psirt-meraki", "advisories": 1, "status": "ok", "last_sync_at": ""}
    ]
    assert (rows["meraki-mx"]["unconfirmed"], rows["meraki-mx"]["reason"]) == (1, "")
    # No feed covers the platform and nothing is entered for it.
    assert rows["fortios"]["sources"] == [] and rows["fortios"]["reason"] == "no_advisory_source"
    # A failed last sync is not a successful one.
    failed = {**old, "psirt_last_sync_status": "failed"}
    assert software_routes._advisory_coverage(devices[:1], [], failed)[0]["reason"] == "no_sync_yet"


def test_advisory_coverage_keeps_a_synced_advisory_without_a_platform_to_its_feed_s_platforms():
    devices = [
        {"device_key": "host:1", "platform": "ios-xe"},
        {"device_key": "meraki:1:a", "platform": "meraki-mx"},
        {"device_key": "host:2", "platform": "fortios"},
    ]
    raw = {
        "psirt_enabled": "true",
        "meraki_advisories_enabled": "false",
        "psirt_client_id": "client",
        "psirt_client_secret_enc": "stored",
        "psirt_last_success_at": "2026-01-02 03:04:05",
    }
    # Answered for IOS and IOS XE, so the Cisco sync stored it with no platform.
    shared = {
        "advisory_id": "example-sa-shared-1",
        "source": "cisco-psirt",
        "platform": "",
        "enabled": True,
        "affected_versions": ["17.9.4a"],
    }
    rows = {row["platform"]: row for row in software_routes._advisory_coverage(devices, [shared], raw)}
    assert rows["ios-xe"]["advisories"] == 1 and rows["ios-xe"]["reason"] == ""
    # Not a Cisco PSIRT platform: not counted, not a source, and the reason stays.
    mx = rows["meraki-mx"]
    assert mx["advisories"] == 0 and mx["reason"] == "meraki_advisories_off"
    assert [s["source"] for s in mx["sources"]] == ["cisco-psirt-meraki"]
    other = rows["fortios"]
    assert (other["advisories"], other["sources"], other["reason"]) == (0, [], "no_advisory_source")
    # An entered advisory naming no platform is the administrator's own choice: it counts everywhere.
    entered = {**shared, "advisory_id": "example-sa-entered-1", "source": "manual"}
    rows = {row["platform"]: row for row in software_routes._advisory_coverage(devices, [shared, entered], raw)}
    assert rows["fortios"]["advisories"] == 1 and rows["fortios"]["reason"] == ""
    assert [s["source"] for s in rows["meraki-mx"]["sources"]] == ["manual", "cisco-psirt-meraki"]


@pytest.mark.parametrize(
    ("source", "platform", "version"),
    [("cisco-psirt", "ios-xe", "17.9.4a"), ("cisco-psirt-meraki", "meraki-mx", "18.107.1")],
)
def test_overview_coverage_does_not_count_a_sync_with_nothing_to_ask(api, monkeypatch, source, platform, version):
    import test_software_meraki_advisories as meraki

    api.get("/api/software/overview")  # the first visit rebuilds the tracked set
    meraki._setup(api, monkeypatch)
    api.put("/api/software/settings", json={"psirt_enabled": True})
    key = software_routes.PSIRT_LAST_SUCCESS if source == "cisco-psirt" else software_routes.MERAKI_LAST_SUCCESS

    def run(tracked_version: str) -> dict:
        entry = meraki._entry("device-1", platform, tracked_version)
        asyncio.run(db_module.replace_software_versions([entry]))
        assert meraki._sync(api)["status"] == "completed"
        return next(s for s in _coverage(api)[platform]["sources"] if s["source"] == source)

    # Nothing to ask and no earlier sync: not synced, and not a failure.
    row = run("")
    assert (row["status"], row["last_sync_at"]) == ("no_sync_yet", "")
    # A real answer is a sync.
    row = run(version)
    assert row["status"] == "ok" and row["last_sync_at"] != ""
    # Nothing to ask after a real sync: its time stays.
    asyncio.run(db_module.set_software_settings({key: "2026-01-02 03:04:05"}))
    row = run("")
    assert (row["status"], row["last_sync_at"]) == ("ok", "2026-01-02 03:04:05")


@pytest.mark.parametrize("source", ["cisco-psirt", "cisco-psirt-meraki"])
def test_overview_coverage_does_not_count_a_sync_whose_first_query_is_refused(api, monkeypatch, source):
    import test_software_meraki_advisories as meraki

    api.get("/api/software/overview")  # the first visit rebuilds the tracked set
    meraki._setup(api, monkeypatch)
    api.put("/api/software/settings", json={"psirt_enabled": True})
    cisco = source == "cisco-psirt"
    entries = (
        [meraki._entry("device-1", "ios-xe", "17.9.4a"), meraki._entry("device-2", "ios", "15.2(4)E10")]
        if cisco
        else [meraki._entry("device-1", "meraki-mx", "18.107.1"), meraki._entry("device-2", "meraki-mr", "30.5")]
    )
    asyncio.run(db_module.replace_software_versions(entries))
    platform = entries[0]["platform"]
    key = software_routes.PSIRT_LAST_SUCCESS if cisco else software_routes.MERAKI_LAST_SUCCESS
    asked: list[str] = []
    refuse_from = 1  # the number of the first query Cisco refuses

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "id.cisco.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3599})
        asked.append(str(request.url))
        if len(asked) >= refuse_from:
            return httpx.Response(403, json={"errorCode": "FORBIDDEN"})
        return httpx.Response(404, json={"errorCode": "NOT_FOUND"})

    monkeypatch.setattr(software_routes, "_PSIRT_TRANSPORT", httpx.MockTransport(handler))

    def run() -> str:
        asked.clear()
        assert meraki._sync(api)["status"] == "partial"
        return next(s for s in _coverage(api)[platform]["sources"] if s["source"] == source)["last_sync_at"]

    # No earlier sync: still none.
    assert run() == ""
    assert len(asked) == 1
    # An earlier sync's time stays.
    asyncio.run(db_module.set_software_settings({key: "2026-01-02 03:04:05"}))
    assert run() == "2026-01-02 03:04:05"
    # Answered before the refusal: that is a sync.
    refuse_from = 2
    assert run() not in ("", "2026-01-02 03:04:05")
    assert len(asked) == 2


def test_psirt_sync_with_nothing_to_ask_keeps_a_time_stored_before_success_times(api, monkeypatch):
    import test_software_meraki_advisories as meraki

    api.get("/api/software/overview")
    meraki._setup(api, monkeypatch, enabled=False)
    api.put("/api/software/settings", json={"psirt_enabled": True})
    asyncio.run(db_module.replace_software_versions([meraki._entry("device-1", "ios-xe", "")]))
    asyncio.run(
        db_module.set_software_settings(
            {"psirt_last_sync_at": "2026-01-02 03:04:05", "psirt_last_sync_status": "completed"}
        )
    )
    assert meraki._sync(api)["status"] == "completed"
    row = next(s for s in _coverage(api)["ios-xe"]["sources"] if s["source"] == "cisco-psirt")
    assert (row["status"], row["last_sync_at"]) == ("ok", "2026-01-02 03:04:05")
