"""Software tracking of what a vSphere collection reads
(``netcontrol.integrations.software.versions`` and ``lifecycle``).

Every inventory is the invented one of ``netcontrol.integrations.vsphere.sample``,
changed by the test where it says so; no server is asked.

  * version     - the version and build of an ESXi host or a vCenter as one
                  tracked version, and how two builds order
  * devices     - what the sample vCenter and ESXi host are tracked as, a
                  host whose version was not read, old and malformed data
  * advisories  - a manual advisory that names a fixed build: a host below
                  it matches, a host on it or on another release does not;
                  the platform is checked by no feed
  * end of life - the published end of general support per release, an
                  entry over it, a release with no published date
  * HTTP API    - the sample source on Software Versions with its status,
                  an alert for a matching advisory and none for the rest
"""

from __future__ import annotations

import copy
from datetime import date

import netcontrol.routes.software_eol as eol_routes
import pytest
from netcontrol.integrations.software.lifecycle import (
    VSPHERE_GENERAL_SUPPORT,
    evaluate,
    lifecycle_advisories,
    series_of,
    status_text,
)
from netcontrol.integrations.software.versions import (
    PLATFORMS,
    classify_host,
    compare_versions,
    find_advisory_matches,
    snapshot_device_key,
    snapshot_devices,
    version_matches,
    vsphere_devices,
    vsphere_version,
)
from netcontrol.integrations.vsphere import sample, source

from test_software import api  # noqa: F401 - the fixture is used by name

TODAY = date(2026, 11, 21)
HOST_A = "HostSystem:host-21"
HOST_B = "HostSystem:host-22"
HOST_LAB = "HostSystem:host-32"
# The builds of the sample: the two production hosts, and the older lab host.
BUILD = "8.0.3-24022510"
OLD_BUILD = "8.0.3-23305546"


def _snapshot(kind: str = "vcenter") -> dict:
    return source.build_snapshot(copy.deepcopy(sample.build_sample_raw(kind)))


def _by_node(snapshot: dict) -> dict[str, dict]:
    return {device["node_id"]: device for device in snapshot_devices(snapshot, "vsphere")}


def _keyed(snapshot: dict, org_ref: int = 7) -> list[dict]:
    return [
        {**device, "device_key": snapshot_device_key("vsphere", org_ref, device)}
        for device in snapshot_devices(snapshot, "vsphere")
    ]


def _advisory(**fields) -> dict:
    return {
        "advisory_id": "VMSA-TEST-0001",
        "source": "manual",
        "severity": "high",
        "platform": "esxi",
        "product_match": "",
        "affected_versions": ["8.0.3.*,<8.0.3-24022510"],
        "fixed_versions": [BUILD],
        "enabled": True,
        **fields,
    }


# ── version ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "build", "version"),
    [
        ("8.0.3", "24022510", "8.0.3-24022510"),
        ("VMware ESXi 8.0.3 build-24022510", "", "8.0.3-24022510"),
        ("VMware vCenter Server 8.0.3 build-24022515", "", "8.0.3-24022515"),
        ("8.0.3-24022510", "", "8.0.3-24022510"),  # already in the tracked form
        ("7.0.3", "", "7.0.3"),  # no build read: the version alone
        ("7.0.3", None, "7.0.3"),
        ("8.0.3", "not-a-build", "8.0.3"),  # a build that is not a number is left out
        ("8.0.3 build-1", "24022510", "8.0.3-24022510"),  # the build given apart wins
        ("", "24022510", ""),  # a build with no version is no version
        ("ESXi", "", ""),
        (None, None, ""),
    ],
)
def test_version_and_build_become_one_tracked_version(raw, build, version):
    assert vsphere_version(raw, build) == version


def test_builds_order_within_a_release_and_releases_order_first():
    assert compare_versions(OLD_BUILD, BUILD) == -1
    assert compare_versions(BUILD, BUILD) == 0
    # A newer release is newer whatever its build number.
    assert compare_versions("8.0.3-24022510", "8.0.2-99999999") == 1
    assert compare_versions("7.0.3-24585291", "8.0.0-20513097") == -1
    # A version read with no build is older than the same version with one.
    assert compare_versions("8.0.3", BUILD) == -1
    # The release prefix covers every build of it.
    assert version_matches(BUILD, "8.0.*") and not version_matches(BUILD, "7.0.*")


def test_an_inventory_host_that_names_esxi_is_the_same_platform_and_form():
    assert classify_host("", "", "VMware ESXi 8.0.3 build-24022510") == ("esxi", BUILD)
    assert classify_host(None, "VMware ESXi", "7.0.3") == ("esxi", "7.0.3")
    assert {"esxi", "vcenter"} <= set(PLATFORMS)


# ── devices ──────────────────────────────────────────────────────────────────


def test_the_sample_vcenter_is_tracked_as_its_hosts_and_itself():
    devices = _by_node(_snapshot())
    assert set(devices) == {"server", HOST_A, HOST_B, HOST_LAB}

    vcenter = devices["server"]
    assert vcenter["platform"] == "vcenter" and vcenter["version"] == "8.0.3-24022515"
    assert vcenter["raw_version"] == "8.0.3 build-24022515" and vcenter["host_id"] is None

    host = devices[HOST_A]
    assert host["platform"] == "esxi" and host["version"] == BUILD and host["raw_version"] == "8.0.3 build-24022510"
    assert host["name"] == "esx-prod-01.example.com" and host["site"] == "dc-east" and host["host_id"] is None
    assert devices[HOST_LAB]["version"] == OLD_BUILD
    # Virtual machines are not tracked devices.
    assert {device["platform"] for device in devices.values()} == {"esxi", "vcenter"}
    # One key per device of one source, kept from collection to collection.
    keys = [device["device_key"] for device in _keyed(_snapshot())]
    assert sorted(keys) == sorted({f"vsphere:7:{node}" for node in devices}) and keys == [
        device["device_key"] for device in _keyed(_snapshot())
    ]


def test_the_sample_esxi_host_is_tracked_once_not_also_as_a_vcenter():
    (host,) = snapshot_devices(_snapshot("esxi"), "vsphere")
    assert host["platform"] == "esxi" and host["version"] == BUILD
    assert host["name"] == "esx-solo.example.com" and host["node_id"] == "HostSystem:ha-host"


def test_a_host_whose_version_was_not_read_is_left_out_not_given_another_version():
    snapshot = _snapshot()
    hosts = {h["ref"]: h for h in snapshot["inventory"]["hosts"]}
    hosts[HOST_A]["product"] = {"name": "VMware ESXi", "version": None, "build": None}
    del hosts[HOST_B]["product"]
    devices = _by_node(snapshot)
    # Neither takes the vCenter's version or the other host's.
    assert set(devices) == {"server", HOST_LAB}

    # The one host of an ESXi source is the server that answered: its own
    # description stands in for a product that did not come back.
    alone = _snapshot("esxi")
    alone["inventory"]["hosts"][0]["product"] = {}
    (host,) = snapshot_devices(alone, "vsphere")
    assert host["version"] == BUILD and host["platform"] == "esxi"


def test_a_host_that_is_an_inventory_host_carries_it():
    snapshot = _snapshot()
    hosts = {h["ref"]: h for h in snapshot["inventory"]["hosts"]}
    hosts[HOST_A]["inventory_host_id"] = 41
    hosts[HOST_B]["inventory_host_id"] = True  # not a host id
    devices = _by_node(snapshot)
    assert devices[HOST_A]["host_id"] == 41 and devices[HOST_B]["host_id"] is None


@pytest.mark.parametrize(
    "snapshot",
    [
        {},
        {"provider": "vsphere"},  # stored before the inventory was kept
        {"inventory": None},
        {"inventory": {"source": "vcenter", "hosts": "none"}},
        {"inventory": {"source": {"kind": "vcenter"}, "hosts": [None, {"ref": ""}, {"ref": "HostSystem:host-1"}]}},
    ],
)
def test_old_or_malformed_snapshots_track_nothing(snapshot):
    assert vsphere_devices(snapshot) == []
    assert snapshot_devices(snapshot, "vsphere") == []


# ── advisories ───────────────────────────────────────────────────────────────


def test_an_advisory_matches_the_hosts_below_the_fixed_build_only():
    devices = _keyed(_snapshot())
    matches = find_advisory_matches(devices, [_advisory()])
    # The lab host runs an older build of the update; the others the fixed one.
    assert [(m["device_key"], m["advisory_id"], m["severity"]) for m in matches] == [
        (f"vsphere:7:{HOST_LAB}", "VMSA-TEST-0001", "high")
    ]


def test_an_advisory_does_not_match_another_platform_release_or_a_fixed_host():
    devices = _keyed(_snapshot())
    # ESXi advisories do not reach the vCenter, although its build number is lower-looking text.
    assert not [m for m in find_advisory_matches(devices, [_advisory()]) if m["device_key"].endswith(":server")]
    # Another release of the same product.
    assert find_advisory_matches(devices, [_advisory(affected_versions=["7.0.*"])]) == []
    # Every host is on or above the fixed build.
    assert find_advisory_matches(devices, [_advisory(affected_versions=["8.0.3.*,<8.0.3-23305546"])]) == []
    # A switched-off advisory matches nothing.
    assert find_advisory_matches(devices, [_advisory(enabled=False)]) == []
    # One written for the vCenter matches it alone.
    vcenter = _advisory(advisory_id="VMSA-TEST-0002", platform="vcenter", affected_versions=["<8.0.3-24022516"])
    assert [m["device_key"] for m in find_advisory_matches(devices, [vcenter])] == ["vsphere:7:server"]


# ── end of life ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("platform", "version", "series"),
    [
        ("esxi", BUILD, "8.0"),
        ("vcenter", "7.0.3-21930508", "7.0"),
        ("esxi", "6.7.0", "6.7"),
        ("esxi", "9.0.0-24755229", "9.0"),
        ("esxi", "", ""),
        ("ios-xe", "17.9.4a", ""),  # only the vSphere platforms take the release without an entry
    ],
)
def test_the_series_is_the_release(platform, version, series):
    assert series_of(platform, version) == series


def test_the_published_end_of_general_support_is_the_end_of_life():
    assert VSPHERE_GENERAL_SUPPORT == {
        "6.5": "2022-10-15",
        "6.7": "2022-10-15",
        "7.0": "2025-10-02",
        "8.0": "2027-10-11",
    }
    supported = evaluate("esxi", BUILD, TODAY)
    assert (supported["status"], supported["date"], supported["source"]) == ("supported", "2027-10-11", "published")
    assert supported["estimate"] is False and supported["url"] and "8.0" in supported["basis"]
    assert status_text(supported) == "Supported until 2027-10-11 (the vendor's published date)"

    ended = evaluate("vcenter", "7.0.3-21930508", TODAY)
    assert (ended["status"], ended["date"], ended["days"]) == ("end_of_life", "2025-10-02", -415)
    # On the day itself security patches have stopped; the day before is the warning window.
    assert evaluate("esxi", BUILD, date(2027, 10, 11))["status"] == "end_of_life"
    assert evaluate("esxi", BUILD, date(2027, 10, 10))["status"] == "ending"
    assert evaluate("esxi", BUILD, date(2027, 8, 12))["status"] == "ending"
    assert evaluate("esxi", BUILD, date(2027, 8, 11))["status"] == "supported"


def test_a_release_with_no_published_date_is_unknown_until_an_entry_names_it():
    unknown = evaluate("esxi", "9.0.0-24755229", TODAY)
    assert unknown["status"] == "unknown" and unknown["date"] is None and unknown["source"] == ""
    assert unknown["series"] == "9.0" and status_text(unknown).startswith("Unknown: ")

    entry = {"platform": "esxi", "series": "9.0", "eol_date": "2030-06-30", "enabled": True}
    known = evaluate("esxi", "9.0.0-24755229", TODAY, [entry])
    assert (known["status"], known["date"], known["source"]) == ("supported", "2030-06-30", "entry")
    # The entry is for ESXi: the vCenter of the same release stays unknown.
    assert evaluate("vcenter", "9.0.0-24755229", TODAY, [entry])["status"] == "unknown"


def test_an_entry_wins_over_the_published_date_and_a_disabled_one_does_not():
    entry = {"platform": "esxi", "series": "8.0", "eol_date": "2026-12-01", "enabled": True}
    moved = evaluate("esxi", BUILD, TODAY, [entry])
    assert (moved["status"], moved["date"], moved["source"]) == ("ending", "2026-12-01", "entry")
    assert evaluate("esxi", BUILD, TODAY, [{**entry, "enabled": False}])["source"] == "published"
    # A longer entry is its own series, with its own date.
    update = {"platform": "esxi", "series": "8.0.3", "eol_date": "2026-01-01", "enabled": True}
    assert evaluate("esxi", BUILD, TODAY, [update])["series"] == "8.0.3"
    assert evaluate("esxi", "8.0.2-23305546", TODAY, [update])["source"] == "published"


def test_an_ended_release_becomes_an_advisory_for_its_devices_only():
    devices = _keyed(_snapshot())
    assert lifecycle_advisories(devices, [], TODAY) == []  # 8.0 is supported

    old = [{**device, "version": "7.0.3-21930508"} if device["platform"] == "vcenter" else device for device in devices]
    (advisory,) = lifecycle_advisories(old, [], TODAY)
    assert advisory["advisory_id"] == "lifecycle:vcenter:7.0" and advisory["severity"] == "high"
    assert advisory["title"] == "VMware vCenter Server 7.0 is end of life" and advisory["affected_versions"] == [
        "7.0.*"
    ]
    assert "published" in advisory["summary"]
    assert [m["device_key"] for m in find_advisory_matches(old, [advisory])] == ["vsphere:7:server"]


# ── HTTP API ─────────────────────────────────────────────────────────────────


@pytest.fixture
def today(monkeypatch):
    monkeypatch.setattr(eol_routes, "_today", lambda: TODAY)
    return TODAY


def _alerts(client, advisory_id: str) -> list[dict]:
    return [a for a in client.get("/api/software/alerts").json()["alerts"] if a["advisory_id"] == advisory_id]


def test_api_a_vsphere_source_is_on_software_versions_with_its_status(api, today):  # noqa: F811
    built = api.post("/api/sources/sample?provider=vsphere")
    assert built.status_code == 201, built.text
    org_ref = built.json()["org_ref"]

    overview = api.get("/api/software/overview").json()
    devices = {d["device_key"]: d for d in overview["devices"] if d["source"] == "vsphere"}
    assert set(devices) == {f"vsphere:{org_ref}:{node}" for node in ("server", HOST_A, HOST_B, HOST_LAB)}
    assert overview["summary"]["sources"]["vsphere"] == 4

    host = devices[f"vsphere:{org_ref}:{HOST_A}"]
    assert host["platform"] == "esxi" and host["version"] == BUILD and host["site"] == "dc-east"
    assert host["lifecycle"]["status"] == "supported" and host["lifecycle"]["source"] == "published"
    assert host["lifecycle"]["date"] == "2027-10-11" and host["lifecycle"]["series"] == "8.0"
    vcenter = devices[f"vsphere:{org_ref}:server"]
    assert vcenter["platform"] == "vcenter" and vcenter["version"] == "8.0.3-24022515"
    assert vcenter["name"] == "Sample VMware vCenter (demo data)"

    # No feed checks either platform, and the page says so until an advisory is entered.
    coverage = {row["platform"]: row for row in overview["advisory_coverage"]}
    assert coverage["esxi"]["devices"] == 3 and coverage["esxi"]["reason"] == "no_advisory_source"
    assert coverage["vcenter"]["devices"] == 1 and coverage["vcenter"]["reason"] == "no_advisory_source"
    # A supported release raises no end-of-life alert.
    assert api.get("/api/software/alerts").json()["alerts"] == []

    # An advisory fixed in the newer build: only the host on the older build is alerted.
    body = {
        "advisory_id": "VMSA-TEST-0001",
        "title": "Invented ESXi advisory",
        "severity": "high",
        "platform": "esxi",
        "affected_versions": ["8.0.3.*,<8.0.3-24022510"],
        "fixed_versions": [BUILD],
    }
    assert api.post("/api/software/advisories", json=body).status_code == 201
    assert api.post("/api/software/refresh").status_code == 200
    assert [a["device_key"] for a in _alerts(api, "VMSA-TEST-0001")] == [f"vsphere:{org_ref}:{HOST_LAB}"]
    # One for a release nobody runs matches no device.
    other = {**body, "advisory_id": "VMSA-TEST-0002", "affected_versions": ["7.0.*"]}
    assert api.post("/api/software/advisories", json=other).status_code == 201
    assert api.post("/api/software/refresh").status_code == 200
    assert _alerts(api, "VMSA-TEST-0002") == []
    coverage = {row["platform"]: row for row in api.get("/api/software/overview").json()["advisory_coverage"]}
    assert coverage["esxi"]["advisories"] == 2 and coverage["esxi"]["reason"] == ""
    assert coverage["vcenter"]["reason"] == "no_advisory_source"

    # A date the administrator enters wins, and an ended series alerts its devices.
    entry = {"platform": "esxi", "series": "8.0", "eol_date": "2026-11-01", "enabled": True}
    assert api.post("/api/software/eol-entries", json=entry).status_code == 201
    ended = sorted(a["device_key"] for a in _alerts(api, "lifecycle:esxi:8.0"))
    assert ended == sorted(f"vsphere:{org_ref}:{node}" for node in (HOST_A, HOST_B, HOST_LAB))

    # Removing the source removes its devices from the tracked set.
    assert api.delete(f"/api/sources/{org_ref}").status_code == 200
    assert api.post("/api/software/refresh").status_code == 200
    remaining = api.get("/api/software/overview").json()["devices"]
    assert [d for d in remaining if d["source"] == "vsphere"] == []
