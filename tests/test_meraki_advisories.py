"""Meraki advisories: affected-version specifications from invented CSAF documents.

No network: the fetch tests use ``httpx.MockTransport``.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from netcontrol.integrations.software.meraki_advisories import (
    CSAF_MAX_BYTES,
    CSAF_TIMEOUT_SECONDS,
    csaf_url,
    families_in_text,
    fetch_csaf,
    meraki_affected,
    version_specs_from_text,
)
from netcontrol.integrations.software.versions import version_affected


def _doc(products: list[tuple[str, str, str]], affected: list[str], fixed: list[str] | None = None) -> dict:
    """A CSAF document: products are (product_id, family branch name, version name)."""
    families: dict[str, list[dict]] = {}
    for pid, family, version in products:
        families.setdefault(family, []).append(
            {
                "category": "product_version",
                "name": version,
                "product": {"product_id": pid, "name": f"{family} {version}"},
            }
        )
    return {
        "product_tree": {
            "branches": [
                {
                    "category": "vendor",
                    "name": "Cisco",
                    "branches": [
                        {"category": "product_name", "name": family, "branches": branches}
                        for family, branches in families.items()
                    ],
                }
            ]
        },
        "vulnerabilities": [{"product_status": {"known_affected": affected, "fixed": fixed or []}}],
    }


ADVISORY = {"advisory_id": "cisco-sa-meraki-example-0001", "product_names": ["Cisco Meraki MX Series"]}


def test_one_family_with_fixed_release():
    doc = _doc(
        [("a1", "Cisco Meraki MX Series", "18.1"), ("f1", "Cisco Meraki MX Series", "18.107.2")],
        affected=["a1"],
        fixed=["f1"],
    )
    result = meraki_affected(ADVISORY, doc)
    mx = result["platforms"]["meraki-mx"]
    assert mx["fixed_versions"] == ["18.107.2"]
    assert mx["match_confidence"] == "confirmed"
    assert result["match_confidence"] == "confirmed"
    assert version_affected("wired-18-1", mx["affected_versions"])


def test_fix_only_gives_one_specification_per_train():
    doc = _doc(
        [("f1", "Cisco Meraki MX Series", "18.107.2"), ("f2", "Cisco Meraki MX Series", "19.1.5")],
        affected=["f1", "f2"],
        fixed=["f1", "f2"],
    )
    # the same ids are listed affected only to name the family; no range text is stated
    doc["product_tree"]["branches"][0]["branches"][0]["branches"][0]["name"] = "fixed release"
    doc["product_tree"]["branches"][0]["branches"][0]["branches"][0]["product"]["name"] = (
        "Cisco Meraki MX fixed 18.107.2"
    )
    doc["vulnerabilities"][0]["product_status"]["known_affected"] = []
    doc["vulnerabilities"][0]["remediations"] = [{"category": "vendor_fix", "product_ids": ["f1", "f2"]}]
    mx = meraki_affected(ADVISORY, doc)["platforms"]["meraki-mx"]
    assert mx["fixed_versions"] == ["18.107.2", "19.1.5"]
    assert mx["affected_versions"] == ["18.*,<18.107.2", "19.*,<19.1.5"]
    assert version_affected("wired-18-100-0", mx["affected_versions"])
    assert not version_affected("wired-18-107-2", mx["affected_versions"])
    assert version_affected("19.1.4", mx["affected_versions"])
    assert not version_affected("19.1.5", mx["affected_versions"])
    assert not version_affected("17.9.0", mx["affected_versions"])  # a train with no fix


def test_several_families():
    doc = _doc(
        [
            ("mx", "Cisco Meraki MX Series", "18.107.2 and earlier"),
            ("ms", "Cisco Meraki MS Series", "before 17.2.1"),
            ("mr", "Cisco Meraki MR Series", "30.x"),
        ],
        affected=["mx", "ms", "mr"],
    )
    advisory = {"advisory_id": "cisco-sa-meraki-example-0002", "product_names": ["Cisco Meraki MG Series"]}
    result = meraki_affected(advisory, doc)
    platforms = result["platforms"]
    assert platforms["meraki-mx"]["affected_versions"] == ["<=18.107.2"]
    assert platforms["meraki-ms"]["affected_versions"] == ["<17.2.1"]
    assert platforms["meraki-mr"]["affected_versions"] == ["30.*"]
    # named by the advisory only: unconfirmed
    assert platforms["meraki-mg"] == {
        "affected_versions": ["*"],
        "fixed_versions": [],
        "match_confidence": "unconfirmed",
    }
    assert result["match_confidence"] == "unconfirmed"


def test_range():
    doc = _doc(
        [("r1", "Cisco Meraki MX Series", "18.1 through 18.106.9")],
        affected=["r1"],
    )
    spec = meraki_affected(ADVISORY, doc)["platforms"]["meraki-mx"]["affected_versions"]
    assert spec == ["18.1..18.106.9"]
    assert version_affected("wired-18-106-9", spec)
    assert not version_affected("wired-18-107-0", spec)


def test_vers_string_range():
    assert version_specs_from_text("vers:generic/>=18.1|<18.107.2") == [">=18.1,<18.107.2"]
    assert version_specs_from_text("vers:generic/<19.1.5|>=20.1|<20.2.3") == ["<19.1.5", ">=20.1,<20.2.3"]


def test_no_version_data_is_unconfirmed():
    doc = _doc([("a1", "Cisco Meraki MX Series", "Firmware")], affected=["a1"])
    result = meraki_affected(ADVISORY, doc)
    assert result["platforms"]["meraki-mx"] == {
        "affected_versions": ["*"],
        "fixed_versions": [],
        "match_confidence": "unconfirmed",
    }
    assert result["match_confidence"] == "unconfirmed"
    # no document at all: the advisory's own product names still name the family
    assert meraki_affected(ADVISORY, None)["platforms"]["meraki-mx"]["match_confidence"] == "unconfirmed"
    # nothing names a Meraki family
    assert meraki_affected({"advisory_id": "x", "product_names": ["Cisco IOS XE"]}, None)["platforms"] == {}


@pytest.mark.parametrize(
    "document",
    [
        "not a document",
        [],
        {},
        {"product_tree": "x", "vulnerabilities": "y"},
        {
            "product_tree": {"branches": [None, 3, {"product": "p", "branches": "b"}]},
            "vulnerabilities": [None, {"product_status": []}],
        },
        {"vulnerabilities": [{"product_status": {"known_affected": [1, None, "missing"]}}]},
    ],
)
def test_malformed_document_does_not_raise(document):
    result = meraki_affected(ADVISORY, document)
    assert result["platforms"]["meraki-mx"]["affected_versions"] == ["*"]
    assert result["match_confidence"] == "unconfirmed"
    assert result["note"]


def test_firmware_names_and_families():
    assert version_specs_from_text("wired-18-107-2") == ["18.107.2"]
    assert version_specs_from_text("MX64") == []
    assert families_in_text("Cisco Meraki MX64 and MS120-8") == ["meraki-mx", "meraki-ms"]
    assert families_in_text("Latency 100 ms") == []


def test_advisory_naming_meraki_without_a_family_is_for_the_unknown_family_platform():
    from netcontrol.integrations.software.meraki_advisories import families_or_unknown

    assert families_or_unknown("Cisco Meraki CW9166 Access Points") == ["meraki"]
    assert families_or_unknown("Cisco Meraki MX64") == ["meraki-mx"]
    assert families_or_unknown("Latency 100 ms") == []
    result = meraki_affected({"product_names": ["Cisco Meraki CW9166 Access Points"]})
    assert result["platforms"]["meraki"]["affected_versions"] == ["*"]
    assert result["match_confidence"] == "unconfirmed"


def _fetch(handler, advisory=None):
    transport = httpx.MockTransport(handler)
    return asyncio.run(fetch_csaf(advisory or ADVISORY, transport=transport))


def test_fetch_csaf(monkeypatch):
    from netcontrol.routes import outbound_http

    sent: list[dict] = []

    async def fake_send(method, url, **kwargs):
        sent.append(kwargs)
        return await httpx.AsyncClient(transport=kwargs["transport"]).request(method, url)

    monkeypatch.setattr(outbound_http, "send_request", fake_send)
    seen: list[str] = []

    def ok(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"vulnerabilities": []})

    assert _fetch(ok) == {"vulnerabilities": []}
    assert seen[0].startswith("https://sec.cloudapps.cisco.com/") and "cisco-sa-meraki-example-0001" in seen[0]
    assert sent[0]["timeout_s"] == CSAF_TIMEOUT_SECONDS
    assert sent[0]["max_bytes"] == CSAF_MAX_BYTES
    assert _fetch(lambda r: httpx.Response(404)) is None
    assert _fetch(lambda r: httpx.Response(200, text="<html>")) is None
    assert _fetch(lambda r: httpx.Response(200, json=[1])) is None


def test_csaf_url_rules():
    assert csaf_url({"advisory_id": "../x"}) == ""
    assert csaf_url({"advisory_id": "a", "csaf_url": "https://evil.example.com/a.json"}) == ""
    assert csaf_url({"advisory_id": "a", "csaf_url": "http://sec.cisco.com/a.json"}) == ""
    assert csaf_url({"advisory_id": "a", "csaf_url": "https://sec.cisco.com/a.json"}) == "https://sec.cisco.com/a.json"


def test_prior_to_second_release_is_excluded_from_the_range():
    assert version_specs_from_text("18.1 releases prior to 18.107.2") == [">=18.1,<18.107.2"]
    specs = version_specs_from_text("18.1 releases prior to 18.107.2")
    from netcontrol.integrations.software.versions import version_affected

    assert all(version_affected(v, specs) for v in ("18.1", "18.1.5", "18.106.9"))
    assert not version_affected("18.107.2", specs)
    assert version_specs_from_text("18.1 to 18.5") == ["18.1..18.5"]
    assert version_specs_from_text("prior to 18.107.2") == ["<18.107.2"]
