"""NVD as the second source of Meraki version ranges.

No network: NVD is an invented ``httpx.MockTransport``; CVE ids, products
and models are made up.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import netcontrol.routes.software_cve as software_cve
import pytest
from netcontrol.integrations.software import cve_enrichment
from netcontrol.integrations.software.cve_enrichment import NvdClient
from netcontrol.integrations.software.meraki_advisories import (
    NvdVersionSource,
    fill_ranges_from_nvd,
    meraki_affected,
    meraki_cpe_versions,
)

import test_software_meraki_advisories as base

api = base.api  # the shared sign-in fixture

CVE = "CVE-2099-0001"


def _cpe(product: str, version: str = "*", **bounds: str) -> dict:
    return {
        "vulnerable": True,
        "criteria": f"cpe:2.3:o:cisco:{product}:{version}:*:*:*:*:*:*:*",
        **bounds,
    }


def _body(*matches: dict, cve: str = CVE) -> dict:
    return {
        "vulnerabilities": [
            {"cve": {"id": cve, "configurations": [{"nodes": [{"operator": "OR", "cpeMatch": list(matches)}]}]}}
        ]
    }


def _advisory(*product_names: str, cves: list[str] | None = None) -> dict:
    return {"advisory_id": "cisco-sa-meraki-example-0100", "product_names": list(product_names), "cves": cves or [CVE]}


def _client(handler: Any, retries: int = 0) -> NvdClient:
    return NvdClient(
        base_url="https://nvd.example.com/rest", max_retries=retries, requests_per_second=1000.0,
        transport=httpx.MockTransport(handler),
    )  # fmt: skip


def _source(body: Any, budget: int = 10) -> tuple[NvdVersionSource, list[str]]:
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["cveId"])
        return httpx.Response(200, json=body)

    client = _client(handler)
    return NvdVersionSource(client.fetch, budget), asked


def _fill(advisory: dict, csaf: Any, source: NvdVersionSource) -> dict:
    return asyncio.run(fill_ranges_from_nvd(meraki_affected(advisory, csaf), advisory, source))


def _mx_csaf_range() -> dict:
    return {
        "product_tree": {
            "branches": [
                {
                    "category": "product_name",
                    "name": "Cisco Meraki MX Series",
                    "branches": [
                        {
                            "category": "product_version",
                            "name": "18.1 through 18.107.1",
                            "product": {"product_id": "a1", "name": "Cisco Meraki MX Series 18.1 through 18.107.1"},
                        }
                    ],
                }
            ]
        },
        "vulnerabilities": [{"product_status": {"known_affected": ["a1"]}}],
    }


def test_range_filled_where_the_advisory_gave_none():
    source, asked = _source(_body(_cpe("meraki_mr_firmware", versionStartIncluding="28.0", versionEndExcluding="30.6")))
    found = _fill(_advisory("Cisco Meraki MR Series"), None, source)
    mr = found["platforms"]["meraki-mr"]
    assert mr["affected_versions"] == [">=28.0,<30.6"] and mr["match_confidence"] == "confirmed"
    assert found["match_confidence"] == "confirmed" and asked == [CVE]


def test_series_cpe_gives_the_series_and_a_date_gives_nothing():
    series = _body(_cpe("meraki_mx_13_firmware", "13.32"), _cpe("meraki_mx_firmware", "2021-05-04"))
    assert meraki_cpe_versions(series) == {"meraki-mx": {"affected_versions": ["13.32.*"], "models": []}}
    dated = _body(_cpe("meraki_mx_firmware", versionEndExcluding="2021-05-04"))
    found = _fill(_advisory("Cisco Meraki MX Series"), None, _source(dated)[0])
    assert found["platforms"]["meraki-mx"]["affected_versions"] == ["*"]
    assert found["platforms"]["meraki-mx"]["match_confidence"] == "unconfirmed"


def test_vendor_range_is_never_replaced():
    source, asked = _source(_body(_cpe("meraki_mx_firmware", versionEndExcluding="17.0")))
    found = _fill(_advisory("Cisco Meraki MX Series"), _mx_csaf_range(), source)
    mx = found["platforms"]["meraki-mx"]
    assert mx["affected_versions"] == ["18.1..18.107.1"] and mx["match_confidence"] == "confirmed"
    assert asked == []  # nothing was open: NVD is not even asked


def test_vendor_family_kept_while_another_family_is_filled():
    advisory = _advisory("Cisco Meraki MX Series", "Cisco Meraki MR Series")
    body = _body(_cpe("meraki_mx_firmware", versionEndExcluding="17.0"), _cpe("meraki_mr_firmware", "30.5.1"))
    found = _fill(advisory, _mx_csaf_range(), _source(body)[0])
    assert found["platforms"]["meraki-mx"]["affected_versions"] == ["18.1..18.107.1"]
    assert found["platforms"]["meraki-mr"]["affected_versions"] == ["30.5.1"]


def test_per_model_cpe_with_a_version_does_not_become_a_family_range():
    body = _body(_cpe("meraki_mx64_firmware", "16.1"), _cpe("meraki_mx64_firmware", versionEndExcluding="17.0"))
    assert meraki_cpe_versions(body) == {"meraki-mx": {"affected_versions": [], "models": ["mx64"]}}
    found = _fill(_advisory("Cisco Meraki MX Series"), None, _source(body)[0])
    mx = found["platforms"]["meraki-mx"]
    assert mx["affected_versions"] == ["*"] and mx["match_confidence"] == "unconfirmed"
    assert mx["product_match"] == "mx64"


def test_per_model_cpe_without_a_version_stays_unconfirmed_for_that_model():
    body = _body(_cpe("meraki_mx64_firmware", "-"))
    assert meraki_cpe_versions(body) == {"meraki-mx": {"affected_versions": [], "models": ["mx64"]}}
    found = _fill(_advisory("Cisco Meraki MX Series"), None, _source(body)[0])
    mx = found["platforms"]["meraki-mx"]
    assert mx["affected_versions"] == ["*"] and mx["match_confidence"] == "unconfirmed"
    assert mx["product_match"] == "mx64"
    # Two models cannot be one substring: the family stays as it was.
    two = _body(_cpe("meraki_mx64_firmware", "-"), _cpe("meraki_mx250_firmware", "-"))
    mx = _fill(_advisory("Cisco Meraki MX Series"), None, _source(two)[0])["platforms"]["meraki-mx"]
    assert "product_match" not in mx


@pytest.mark.parametrize(
    "match",
    [
        _cpe("meraki_zz_firmware", "1.2"),  # a family Plexus does not track
        _cpe("meraki_mx_thing", "1.2"),  # not firmware
        _cpe("ios_xe", "17.9.4"),  # not Meraki
        {"vulnerable": True, "criteria": "garbage"},
        {"vulnerable": False, "criteria": "cpe:2.3:o:cisco:meraki_mx_firmware:18.1:*:*:*:*:*:*:*"},
        _cpe("meraki_mx_firmware", "latest"),
    ],
)
def test_unknown_cpe_is_ignored(match):
    assert meraki_cpe_versions(_body(match)) == {}
    found = _fill(_advisory("Cisco Meraki MX Series"), None, _source(_body(match))[0])
    assert found["platforms"]["meraki-mx"]["match_confidence"] == "unconfirmed"
    assert meraki_cpe_versions("not json") == {} and meraki_cpe_versions(None) == {}


def test_nvd_unreachable_keeps_the_advisory_and_stops_after_repeated_failures():
    asked: list[str] = []

    def down(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["cveId"])
        raise httpx.ConnectError("no route", request=request)

    client = _client(down)
    source = NvdVersionSource(client.fetch, 10)
    cves = [f"CVE-2099-{n:04d}" for n in range(1, 7)]
    found = _fill(_advisory("Cisco Meraki MR Series", cves=cves), None, source)
    assert found["platforms"]["meraki-mr"]["affected_versions"] == ["*"]
    assert found["match_confidence"] == "unconfirmed"
    assert len(asked) == 3 and len(source.errors) == 3 and "unreachable" in source.errors[0]


def test_budget_and_repeat_answers():
    source, asked = _source(_body(_cpe("meraki_mr_firmware", "30.5.1")), budget=1)
    advisory = _advisory("Cisco Meraki MR Series", cves=[CVE, "CVE-2099-0002"])
    _fill(advisory, None, source)
    _fill(advisory, None, source)  # the first CVE is remembered, the second is over budget
    assert asked == [CVE]


# ── In the sync ──────────────────────────────────────────────────────────────


class _Nvd:
    def __init__(self, body: Any = None, down: bool = False) -> None:
        self.body, self.down, self.asked = body, down, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.params["cveId"])
        if self.down:
            raise httpx.ConnectError("no route", request=request)
        return httpx.Response(200, json=self.body)


async def _no_sleep(_seconds: float) -> None:
    return None


def _with_cve(monkeypatch, nvd: _Nvd) -> None:
    monkeypatch.setattr(cve_enrichment, "_sleep", _no_sleep)
    rows = [dict(r, cves=[CVE]) if r["advisoryId"] == base.MR_ID else r for r in base.RAW]
    monkeypatch.setattr(base, "RAW", rows)
    monkeypatch.setattr(software_cve, "_TRANSPORT", httpx.MockTransport(nvd.handler))
    monkeypatch.setattr(software_cve, "_REQUESTS_PER_SECOND", 1000.0)


def _mr_record(api) -> dict:
    return {a["advisory_id"]: a for a in api.get("/api/software/advisories").json()["advisories"]}[base.MR_ID]


def test_sync_fills_a_range_from_nvd_and_alerts_as_confirmed(api, monkeypatch):
    nvd = _Nvd(_body(_cpe("meraki_mr_30_firmware", "30.5")))
    _with_cve(monkeypatch, nvd)
    base._setup(api, monkeypatch)
    api.put("/api/software/settings", json={"cve_enrichment_enabled": True, "meraki_nvd_enabled": True})
    assert api.get("/api/software/settings").json()["settings"]["meraki_nvd_enabled"] is True
    assert base._sync(api)["status"] == "completed"
    record = _mr_record(api)
    assert record["affected_versions"] == ["30.5.*"] and record["source"] == "cisco-psirt-meraki"
    assert nvd.asked == [CVE]
    alert = base._alerts()[("mr-1", base.MR_ID)]
    assert alert["match_confidence"] == "confirmed"


@pytest.mark.parametrize("settings", [{"meraki_nvd_enabled": True}, {"cve_enrichment_enabled": True}, {}])
def test_sync_makes_no_nvd_request_unless_both_settings_are_on(api, monkeypatch, settings):
    nvd = _Nvd(_body(_cpe("meraki_mr_30_firmware", "30.5")))
    _with_cve(monkeypatch, nvd)
    base._setup(api, monkeypatch)
    api.put("/api/software/settings", json={"cve_enrichment_enabled": False, "meraki_nvd_enabled": False, **settings})
    assert base._sync(api)["status"] == "completed"
    assert nvd.asked == [] and _mr_record(api)["affected_versions"] == ["*"]


def test_sync_survives_nvd_being_unreachable(api, monkeypatch):
    nvd = _Nvd(down=True)
    _with_cve(monkeypatch, nvd)
    base._setup(api, monkeypatch)
    api.put("/api/software/settings", json={"cve_enrichment_enabled": True, "meraki_nvd_enabled": True})
    job = base._sync(api)
    assert job["status"] == "partial" and any("NVD" in e for e in job["result"]["errors"]), job
    assert _mr_record(api)["affected_versions"] == ["*"]
    assert base._alerts()[("mr-1", base.MR_ID)]["match_confidence"] == "unconfirmed"
