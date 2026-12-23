"""The Sync Scope of an external IPAM source: the parser
(``netcontrol.ipam_scope``), the shared client-side filter, and the query
parameters each provider adapter sends (``netcontrol.routes.ipam_adapters``)
through a recording fetch double, with no HTTP."""

from __future__ import annotations

import ipaddress

import httpx
import pytest
from netcontrol.ipam_scope import (
    SCOPE_MAX,
    filter_snapshot,
    holds,
    parse_sync_scope,
    range_index,
    scope_hint,
    scope_ranges,
)
from netcontrol.routes.ipam_adapters import IpamAdapterError, collect_ipam_snapshot, get_ipam_provider_catalog

# ── The parser ───────────────────────────────────────────────────────────────


def test_an_empty_scope_is_everything():
    for text in (None, "", "   ", " , ,"):
        scope = parse_sync_scope("netbox", text)
        assert scope.is_empty
        assert scope_ranges(scope, ["192.0.2.0/24"]) is None


def test_a_bare_value_keeps_its_old_meaning_per_provider():
    assert parse_sync_scope("netbox", "site-a").filters == {"site": "site-a"}
    assert parse_sync_scope("phpipam", "Branch Offices").filters == {"section": "Branch Offices"}
    assert parse_sync_scope("infoblox", "default").filters == {"network_view": "default"}


def test_keys_values_and_repeated_within_ranges():
    scope = parse_sync_scope(
        "netbox",
        " Site=site-a , tenant=tenant-b, vrf=Blue VRF, within=192.0.2.7/24, within=2001:db8::/48, within=192.0.2.0/24,",
    )
    assert scope.filters == {"site": "site-a", "tenant": "tenant-b", "vrf": "Blue VRF"}
    # Normalised (host bits cleared) and de-duplicated, in the order given.
    assert scope.within == (ipaddress.ip_network("192.0.2.0/24"), ipaddress.ip_network("2001:db8::/48"))
    assert parse_sync_scope("phpipam", "section=3, within=198.51.100.0/25").filters == {"section": "3"}
    assert parse_sync_scope("infoblox", "network_view=lab").filters == {"network_view": "lab"}


@pytest.mark.parametrize(
    ("provider", "text", "message"),
    [
        ("netbox", "section=core", "unknown key 'section'; this provider accepts site, tenant, vrf, within"),
        ("phpipam", "site=site-a", "unknown key 'site'; this provider accepts section, within"),
        ("infoblox", "tenant=tenant-b", "unknown key 'tenant'; this provider accepts network_view, within"),
        ("netbox", "within=192.0.2.0/33", "'192.0.2.0/33' is not a valid CIDR for 'within'"),
        ("infoblox", "within=lab", "'lab' is not a valid CIDR for 'within'"),
        ("netbox", "site=site-a, site-b", "'site' is given more than once"),
        ("phpipam", "section=", "'section' needs a value"),
        ("netbox", "site=Site A", "'site' takes a slug"),
        ("opnsense", "site-a", "this provider takes no scope"),
        ("netbox", "x" * (SCOPE_MAX + 1), f"longer than {SCOPE_MAX} characters"),
    ],
)
def test_a_bad_scope_names_the_key_or_cidr(provider, text, message):
    with pytest.raises(ValueError, match="Sync Scope") as info:
        parse_sync_scope(provider, text)
    assert message in str(info.value)


def test_the_catalogue_carries_each_providers_keys_and_hint():
    catalog = {entry["id"]: entry for entry in get_ipam_provider_catalog()}
    assert catalog["netbox"]["sync_scope_keys"] == ["site", "tenant", "vrf", "within"]
    assert catalog["phpipam"]["sync_scope_keys"] == ["section", "within"]
    assert catalog["infoblox"]["sync_scope_keys"] == ["network_view", "within"]
    assert "site=<slug>" in catalog["netbox"]["sync_scope_hint"]
    assert "A value with no key is a network view" in catalog["infoblox"]["sync_scope_hint"]
    assert scope_hint("opnsense") == ""


# ── The shared filter and the ranges a source covers ─────────────────────────

_PREFIXES = [
    {"external_id": "1", "subnet": "192.0.2.0/24"},
    {"external_id": "2", "subnet": "192.0.2.128/25"},
    {"external_id": "3", "subnet": "198.51.100.0/24"},
    {"external_id": "4", "subnet": "2001:db8:1::/64"},
]
_ALLOCATIONS = [
    {"address": "192.0.2.10"},
    {"address": "198.51.100.10"},
    {"address": "203.0.113.10"},
    {"address": "2001:db8:1::10"},
]


def test_within_keeps_prefixes_inside_and_allocations_follow_them():
    scope = parse_sync_scope("infoblox", "within=192.0.2.0/24, within=2001:db8::/32")
    prefixes, allocations = filter_snapshot(scope, list(_PREFIXES), list(_ALLOCATIONS))
    assert [p["subnet"] for p in prefixes] == ["192.0.2.0/24", "192.0.2.128/25", "2001:db8:1::/64"]
    assert [a["address"] for a in allocations] == ["192.0.2.10", "2001:db8:1::10"]


def test_a_filter_scope_drops_allocations_outside_every_prefix():
    prefixes, allocations = filter_snapshot(parse_sync_scope("netbox", "site-a"), list(_PREFIXES), list(_ALLOCATIONS))
    assert len(prefixes) == 4
    assert "203.0.113.10" not in [a["address"] for a in allocations]


def test_no_scope_keeps_everything():
    prefixes, allocations = filter_snapshot(parse_sync_scope("netbox", ""), list(_PREFIXES), list(_ALLOCATIONS))
    assert prefixes == _PREFIXES and allocations == _ALLOCATIONS


def test_scope_ranges_are_within_or_the_synced_prefixes():
    within = scope_ranges(parse_sync_scope("netbox", "within=192.0.2.0/24"), ["198.51.100.0/24"])
    assert holds(within, "192.0.2.9") and not holds(within, "198.51.100.9")
    by_site = scope_ranges(parse_sync_scope("netbox", "site=site-a, within=192.0.2.0/24"), ["198.51.100.0/24"])
    assert holds(by_site, "198.51.100.9") and not holds(by_site, "192.0.2.9")
    assert holds(None, "203.0.113.1")
    assert not holds(range_index(["not-a-subnet", "192.0.2.0/24"]), "not-an-address")


# ── The adapters: what each provider is asked ────────────────────────────────


class _Recorder:
    """A ``fetch_json`` double: records each call, answers by URL suffix."""

    def __init__(self, answers: dict[str, object]):
        self.answers = answers
        self.calls: list[tuple[str, dict]] = []

    async def __call__(self, url, *, headers=None, params=None, auth=None, verify=True):
        self.calls.append((url, dict(params or {})))
        for suffix, answer in self.answers.items():
            if url.endswith(suffix):
                if isinstance(answer, Exception):
                    raise answer
                if callable(answer):
                    return answer(params or {})
                return answer
        raise AssertionError(f"unexpected request {url}")

    def params_of(self, suffix: str) -> list[dict]:
        return [params for url, params in self.calls if url.endswith(suffix)]


def _source(provider: str, scope: str, base_url: str) -> dict:
    return {"id": 1, "provider": provider, "base_url": base_url, "auth_type": "token", "sync_scope": scope}


def _netbox_prefixes(params: dict) -> dict:
    rows = {
        "192.0.2.0/24": [{"id": 1, "prefix": "192.0.2.0/24"}, {"id": 2, "prefix": "192.0.2.0/25"}],
        # Overlaps the first range: read twice, kept once.
        "198.51.100.0/24": [{"id": 3, "prefix": "198.51.100.0/24"}, {"id": 2, "prefix": "192.0.2.0/25"}],
    }
    found = rows.get(params.get("within_include", ""), [])
    # A NetBox that ignored the filter would also return this one.
    return {"results": [*found, {"id": 9, "prefix": "203.0.113.0/24"}]}


@pytest.mark.asyncio
async def test_netbox_sends_site_tenant_vrf_and_within():
    fetch = _Recorder(
        {
            "/api/ipam/vrfs/": {"results": [{"id": 7, "name": "Blue"}, {"id": 8, "name": "Blue-2"}]},
            "/api/ipam/prefixes/": _netbox_prefixes,
            "/api/ipam/ip-addresses/": {
                "results": [
                    {"address": "192.0.2.10/24"},
                    {"address": "198.51.100.20/24"},
                    {"address": "203.0.113.30/24"},
                ]
            },
        }
    )
    source = _source(
        "netbox",
        "site=site-a, tenant=tenant-b, vrf=Blue, within=192.0.2.0/24, within=198.51.100.0/24",
        "https://netbox.example.com",
    )
    snapshot = await collect_ipam_snapshot(source, {"token": "t"}, fetch_json=fetch)

    assert fetch.params_of("/api/ipam/vrfs/") == [{"name": "Blue", "limit": 1000}]
    prefix_calls = fetch.params_of("/api/ipam/prefixes/")
    assert [p["within_include"] for p in prefix_calls] == ["192.0.2.0/24", "198.51.100.0/24"]
    for params in prefix_calls:
        assert params["site"] == "site-a" and params["tenant"] == "tenant-b" and params["vrf_id"] == [7]
    (address_params,) = fetch.params_of("/api/ipam/ip-addresses/")
    assert address_params == {"limit": 1000, "vrf_id": [7], "parent": ["192.0.2.0/24", "198.51.100.0/24"]}

    assert [p["subnet"] for p in snapshot["prefixes"]] == ["192.0.2.0/24", "192.0.2.0/25", "198.51.100.0/24"]
    assert [a["address"] for a in snapshot["allocations"]] == ["192.0.2.10", "198.51.100.20"]
    assert snapshot["summary"]["prefix_count"] == 3 and snapshot["summary"]["allocation_count"] == 2


@pytest.mark.asyncio
async def test_netbox_without_a_scope_asks_as_before():
    fetch = _Recorder(
        {
            "/api/ipam/prefixes/": {"results": [{"id": 1, "prefix": "192.0.2.0/24"}]},
            "/api/ipam/ip-addresses/": {"results": [{"address": "203.0.113.5/24"}]},
        }
    )
    snapshot = await collect_ipam_snapshot(
        _source("netbox", "", "https://netbox.example.com"), {"token": "t"}, fetch_json=fetch
    )
    assert fetch.calls == [
        ("https://netbox.example.com/api/ipam/prefixes/", {"limit": 1000}),
        ("https://netbox.example.com/api/ipam/ip-addresses/", {"limit": 1000}),
    ]
    # Unscoped: an address outside every prefix is still stored.
    assert [a["address"] for a in snapshot["allocations"]] == ["203.0.113.5"]


@pytest.mark.asyncio
async def test_netbox_names_an_unknown_vrf_and_a_refused_filter():
    fetch = _Recorder({"/api/ipam/vrfs/": {"results": []}})
    with pytest.raises(IpamAdapterError, match="NetBox has no VRF named 'Green'"):
        await collect_ipam_snapshot(
            _source("netbox", "vrf=Green", "https://netbox.example.com"), {"token": "t"}, fetch_json=fetch
        )

    request = httpx.Request("GET", "https://netbox.example.com/api/ipam/prefixes/")
    refused = httpx.HTTPStatusError("400", request=request, response=httpx.Response(400, request=request))
    fetch = _Recorder({"/api/ipam/prefixes/": refused})
    with pytest.raises(IpamAdapterError, match="NetBox refused the filter"):
        await collect_ipam_snapshot(
            _source("netbox", "site-unknown", "https://netbox.example.com"), {"token": "t"}, fetch_json=fetch
        )


@pytest.mark.asyncio
async def test_a_stored_scope_that_does_not_parse_fails_the_sync():
    with pytest.raises(IpamAdapterError, match="unknown key 'section'"):
        await collect_ipam_snapshot(
            _source("netbox", "section=core", "https://netbox.example.com"), {"token": "t"}, fetch_json=_Recorder({})
        )


@pytest.mark.asyncio
async def test_phpipam_reads_one_sections_subnets_and_applies_within():
    base = "https://ipam.example.com/api/app"
    fetch = _Recorder(
        {
            "/sections/": [{"id": "3", "name": "Branch Offices"}, {"id": "5", "name": "Lab"}],
            "/sections/3/subnets/": {
                "data": [
                    {"id": "11", "subnet": "192.0.2.0", "mask": "24", "sectionId": "3"},
                    {"id": "12", "subnet": "198.51.100.0", "mask": "24", "sectionId": "3"},
                ]
            },
            "/addresses/": {
                "data": [
                    {"ip": "192.0.2.10", "subnetId": "11"},
                    {"ip": "198.51.100.10", "subnetId": "12"},
                    {"ip": "203.0.113.10", "subnetId": "99"},
                ]
            },
        }
    )
    source = _source("phpipam", "branch offices, within=192.0.2.0/23", base)
    snapshot = await collect_ipam_snapshot(source, {"token": "t"}, fetch_json=fetch)
    assert [url for url, _ in fetch.calls] == [f"{base}/sections/", f"{base}/sections/3/subnets/", f"{base}/addresses/"]
    assert [p["subnet"] for p in snapshot["prefixes"]] == ["192.0.2.0/24"]
    assert [a["address"] for a in snapshot["allocations"]] == ["192.0.2.10"]

    with pytest.raises(IpamAdapterError, match="phpIPAM has no section 'Core'"):
        await collect_ipam_snapshot(_source("phpipam", "section=Core", base), {"token": "t"}, fetch_json=fetch)


@pytest.mark.asyncio
async def test_infoblox_sends_the_network_view_and_applies_within():
    base = "https://gm.example.com/wapi/v2.12"
    fetch = _Recorder(
        {
            "/network": [
                {"_ref": "network/1", "network": "192.0.2.0/24"},
                {"_ref": "network/2", "network": "198.51.100.0/24"},
            ],
            "/ipv4address": [
                {"ip_address": "192.0.2.10", "network": "192.0.2.0/24"},
                {"ip_address": "198.51.100.10", "network": "198.51.100.0/24"},
            ],
        }
    )
    source = _source("infoblox", "lab, within=198.51.100.0/24", base)
    snapshot = await collect_ipam_snapshot(source, {"token": "t"}, fetch_json=fetch)
    network_params, address_params = fetch.params_of("/network")[0], fetch.params_of("/ipv4address")[0]
    assert network_params["network_view"] == "lab" and address_params["network_view"] == "lab"
    # WAPI has no "inside this CIDR" search: within is applied after the read.
    assert "within" not in network_params
    assert [p["subnet"] for p in snapshot["prefixes"]] == ["198.51.100.0/24"]
    assert [a["address"] for a in snapshot["allocations"]] == ["198.51.100.10"]


@pytest.mark.asyncio
async def test_infoblox_leaves_out_addresses_whose_status_is_unused():
    base = "https://gm.example.com/wapi/v2.12"
    fetch = _Recorder(
        {
            "/network": [{"_ref": "network/1", "network": "192.0.2.0/24"}],
            "/ipv4address": [
                {"ip_address": "192.0.2.10", "status": "USED", "names": ["core-sw1.example.com"]},
                {"ip_address": "192.0.2.11", "status": "UNUSED", "names": []},
                {"ip_address": "192.0.2.12", "status": "unused"},
                {"ip_address": "192.0.2.13"},
            ],
        }
    )
    snapshot = await collect_ipam_snapshot(_source("infoblox", "", base), {"token": "t"}, fetch_json=fetch)
    # A free address is no allocation; a row with no status is kept, as before.
    assert [a["address"] for a in snapshot["allocations"]] == ["192.0.2.10", "192.0.2.13"]
    assert snapshot["allocations"][0]["status"] == "USED"
