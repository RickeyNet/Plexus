"""Tests for F5 BIG-IP in the software tracker, built from the invented
sample with no network access.

Covers:
  * version    - the version of the local appliance and of its peer, a
                 four-part point release, text around the version, an
                 appliance with no version, release order
  * advisories - an advisory that names the appliance's version, one whose
                 range ends just below it, one of another platform, and an
                 engineering hotfix (same version, other build)
  * lifecycle  - no built-in end-of-support date, an administrator's entry
                 per release series, the generated lifecycle advisory
"""

from __future__ import annotations

from datetime import date

import pytest
from netcontrol.integrations.bigip import sample
from netcontrol.integrations.bigip.normalize import build_snapshot
from netcontrol.integrations.software.lifecycle import evaluate, lifecycle_advisories, lifecycle_advisory_id
from netcontrol.integrations.software.versions import (
    PLATFORMS,
    advisory_applies,
    compare_versions,
    find_advisory_matches,
    snapshot_device_key,
    snapshot_devices,
)

ORG = 7
PEER_VERSION = "17.1.1.3"
TODAY = date(2026, 6, 1)


def _raw(local: dict | None = None, peer: dict | None = None) -> dict:
    """The sample read with fields of the local appliance and of its peer
    replaced (the local appliance's software is read from ``source``)."""
    raw = sample.build_sample_raw()
    raw["source"] = {**raw["source"], **(local or {})}
    for device in raw["devices"]:
        if str(device.get("selfDevice")).lower() != "true":
            device.update(peer or {})
    return raw


def _tracked(raw: dict) -> list[dict]:
    devices = snapshot_devices(build_snapshot(raw), "bigip")
    return [{**d, "device_key": snapshot_device_key("bigip", ORG, d)} for d in devices]


def _pair() -> tuple[dict, dict]:
    """The local appliance on the sample version and its peer on a later
    point release."""
    by_version = {d["version"]: d for d in _tracked(_raw(peer={"version": PEER_VERSION}))}
    assert sorted(by_version) == [sample.SAMPLE_VERSION, PEER_VERSION]
    return by_version[sample.SAMPLE_VERSION], by_version[PEER_VERSION]


def _advisory(**fields) -> dict:
    return {
        "advisory_id": "EXAMPLE-0001",
        "source": "manual",
        "severity": "high",
        "platform": "bigip",
        "product_match": "",
        "affected_versions": ["17.1.0..17.1.1.2"],
        "fixed_versions": [PEER_VERSION],
        "device_keys": [],
        "enabled": True,
    } | fields


# ── Version ──────────────────────────────────────────────────────────────────


def test_both_appliances_of_the_sample_are_tracked_with_their_version():
    devices = _tracked(sample.build_sample_raw())
    assert [(d["platform"], d["version"], d["kind"]) for d in devices] == [
        ("bigip", sample.SAMPLE_VERSION, "appliance"),
        ("bigip", sample.SAMPLE_VERSION, "appliance"),
    ]
    assert len({d["device_key"] for d in devices}) == 2
    assert all(d["device_key"].startswith(f"bigip:{ORG}:") and d["serial"] for d in devices)
    assert PLATFORMS["bigip"]["label"] == "F5 BIG-IP"


def test_the_peer_keeps_its_own_version():
    local, peer = _pair()
    assert (local["version"], peer["version"]) == (sample.SAMPLE_VERSION, PEER_VERSION)


@pytest.mark.parametrize(
    ("reported", "version"),
    [
        ("17.1.1.3", "17.1.1.3"),
        (" 16.1.4.1 ", "16.1.4.1"),
        ("BIG-IP 15.1.10.2", "15.1.10.2"),
        ("13.1.5", "13.1.5"),
    ],
)
def test_reported_version_text_becomes_the_tracked_version(reported, version):
    local, peer = _tracked(_raw(local={"version": reported}, peer={"version": reported}))
    assert local["version"] == version and peer["version"] == version


def test_an_appliance_without_a_version_is_not_tracked():
    devices = _tracked(_raw(peer={"version": ""}))
    assert [d["version"] for d in devices] == [sample.SAMPLE_VERSION]
    assert _tracked(_raw(local={"version": "unknown"}, peer={"version": None})) == []


def test_releases_order_by_number_not_by_text():
    assert compare_versions("17.1.1.3", "17.1.1") > 0
    assert compare_versions("17.1.10", "17.1.9") > 0
    assert compare_versions("16.1.4.1", "17.1.0") < 0
    assert compare_versions("17.01.1", "17.1.1") == 0


# ── Advisories ───────────────────────────────────────────────────────────────


def test_advisory_matches_the_affected_appliance_only():
    local, peer = _pair()
    advisory = _advisory()
    assert advisory_applies(local, advisory)
    assert not advisory_applies(peer, advisory)  # the first fixed release
    assert find_advisory_matches([local, peer], [advisory]) == [
        {
            "device_key": local["device_key"],
            "advisory_id": "EXAMPLE-0001",
            "severity": "high",
            "match_confidence": "confirmed",
        }
    ]


@pytest.mark.parametrize(
    "fields",
    [
        {"affected_versions": ["17.1.0..17.1.0.3"]},  # ends just below 17.1.1
        {"affected_versions": ["16.1.*"]},  # another release series
        {"affected_versions": ["<17.1.1"]},
        {"platform": "pan-os"},  # the same numbers on another platform
        {"product_match": "VIPRION"},  # another model
        {"enabled": False},
    ],
)
def test_advisory_that_does_not_name_the_appliance_matches_nothing(fields):
    local, peer = _pair()
    assert find_advisory_matches([local, peer], [_advisory(**fields)]) == []


def test_advisory_limited_to_a_model_matches_that_model():
    local, _peer = _pair()
    assert local["model"] == "BIG-IP Virtual Edition"
    assert advisory_applies(local, _advisory(product_match="virtual edition"))


def test_engineering_hotfix_does_not_change_the_tracked_version():
    # A hotfix keeps the version and changes the build and the edition, so
    # an advisory it fixes still matches: the documented limit.
    devices = _tracked(_raw(local={"build": "0.50.6", "edition": "Engineering Hotfix"}))
    assert [d["version"] for d in devices] == [sample.SAMPLE_VERSION] * 2
    assert all(advisory_applies(device, _advisory()) for device in devices)


# ── Lifecycle ────────────────────────────────────────────────────────────────


def test_no_end_of_support_date_without_an_entry():
    status = evaluate("bigip", sample.SAMPLE_VERSION, TODAY)
    assert (status["status"], status["series"], status["date"], status["source"]) == ("unknown", "", None, "")
    assert status["basis"] == "No end-of-life entry covers this version."
    local, peer = _pair()
    assert lifecycle_advisories([local, peer], [], TODAY) == []


@pytest.mark.parametrize(
    ("eol_date", "status"),
    [("2027-03-31", "supported"), ("2026-06-30", "ending"), ("2026-06-01", "end_of_life")],
)
def test_entry_gives_the_release_series_its_end_of_support_date(eol_date, status):
    entries = [
        {"platform": "bigip", "series": "17.1", "eol_date": eol_date, "enabled": True},
        {"platform": "bigip", "series": "16.1", "eol_date": "2020-01-01", "enabled": True},
        {"platform": "pan-os", "series": "17", "eol_date": "2020-01-01", "enabled": True},
    ]
    for version in (sample.SAMPLE_VERSION, PEER_VERSION):
        found = evaluate("bigip", version, TODAY, entries)
        assert (found["series"], found["status"], found["date"], found["source"]) == ("17.1", status, eol_date, "entry")
    assert evaluate("bigip", "17.10.0", TODAY, entries)["status"] == "unknown"


def test_ended_series_becomes_one_advisory_for_both_appliances():
    local, peer = _pair()
    entries = [{"platform": "bigip", "series": "17.1", "eol_date": "2026-01-31", "enabled": True}]
    (advisory,) = lifecycle_advisories([local, peer], entries, TODAY)
    assert advisory["advisory_id"] == lifecycle_advisory_id("bigip", "17.1") == "lifecycle:bigip:17.1"
    assert (advisory["severity"], advisory["title"]) == ("high", "F5 BIG-IP 17.1 is end of life")
    assert [m["device_key"] for m in find_advisory_matches([local, peer], [advisory])] == sorted(
        [local["device_key"], peer["device_key"]]
    )
