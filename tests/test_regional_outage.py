"""Whether several sites that lost the same ISP in one area make a regional
outage: the comparison alone, with no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from netcontrol.outage_cause import POWER, REGIONAL, likely_cause, regional_cause
from netcontrol.regional_outage import SiteLink, isp_keys, isp_name, regional_outages
from netcontrol.wan_facts import PowerSignal, RegionalOutage, SiteWan, WanUplink

DROP = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
CITY = (10.0, 20.0)
FAR = (40.0, 60.0)


def _link(site: str, state="up", *, isp="Example Fibre", org=1, provider="meraki", at=CITY, minutes=0, **more):
    """The one link of a site: "up", "link" (the link is down, its device
    reports) or "dark" (its device is offline), since ``minutes`` after the drop."""
    since = DROP + timedelta(minutes=minutes)
    known = {
        "provider": provider,
        "org_ref": org,
        "site_id": site,
        "entity_id": f"uplink:{site}",
        "device_id": f"d:{site}",
        "name": "wan1",
        "isp": isp,
        "isp_source": "vendor" if isp else "",
        "lat": at[0] if at else None,
        "lng": at[1] if at else None,
        "state": {"up": "up", "link": "down", "dark": ""}[state],
        "down_since": since if state == "link" else None,
        "device_state": "down" if state == "dark" else "up",
        "device_down_since": since if state == "dark" else None,
        "read_at": DROP + timedelta(minutes=30),
    }
    return SiteLink(**(known | more))


def _several(prefix: str, count: int, state="up", **more) -> list[SiteLink]:
    return [_link(f"{prefix}{i}", state, **more) for i in range(count)]


def _found(links) -> dict[str, tuple[int, int]]:
    """``{site: (affected, comparable)}`` of the sites in a regional outage."""
    site_of = {f"d:{link.site_id}": link.site_id for link in links}
    site_of |= {link.entity_id: link.site_id for link in links}
    out = regional_outages(links, since=DROP - timedelta(hours=1))
    return {site_of[key[3]]: (o.affected, o.comparable) for key, o in out.items() if key[3] in site_of}


def test_sites_that_lose_one_isp_are_counted_out_of_the_comparable_ones():
    links = [*_several("down", 3, "link"), *_several("up", 2), _link("other", isp="Example Cable"), _link("far", at=FAR)]
    assert _found(links) == {"down0": (3, 5), "down1": (3, 5), "down2": (3, 5)}


def test_sites_of_several_organizations_and_vendors_count_together():
    links = [
        _link("a", "link"),
        _link("b", "link", org=2),
        _link("c", "link", org=3, provider="cato", isp="EXAMPLE FIBRE, Inc."),
        _link("d", org=4, provider="opnsense"),
    ]
    assert _found(links) == dict.fromkeys("abc", (3, 4))


def test_two_sites_are_not_enough():
    assert _found([*_several("down", 2, "link"), *_several("up", 2)]) == {}


def test_a_small_part_of_many_sites_is_not_an_outage():
    assert _found([*_several("down", 3, "link"), *_several("up", 30)]) == {}


@pytest.mark.parametrize(("minutes", "expected"), [(50, 3), (70, 0)])
def test_sites_have_to_go_down_within_a_short_time(minutes, expected):
    links = [*_several("down", 2, "link"), _link("late", "link", minutes=minutes)]
    assert len(_found(links)) == expected


def test_a_site_down_long_before_is_not_compared():
    links = [*_several("down", 3, "link"), _link("old", "link", minutes=-600)]
    assert _found(links) == dict.fromkeys(("down0", "down1", "down2"), (3, 3))


@pytest.mark.parametrize("missing", [{"isp": ""}, {"at": None}])
def test_sites_of_an_unknown_isp_or_area_are_not_compared(missing):
    unknown = [*_several("u", 4, "link", **missing), *_several("v", 4, **missing)]
    assert _found(unknown) == {}
    assert _found([*unknown, *_several("down", 3, "link")]) == dict.fromkeys(("down0", "down1", "down2"), (3, 3))


def test_sites_with_only_a_city_are_compared_within_it():
    links = _several("a", 3, "link", at=None, place="springfield|example state|example land")
    links.append(_link("b", "link", at=None, place="springfield|other state|example land"))
    assert _found(links) == dict.fromkeys(("a0", "a1", "a2"), (3, 3))
    (outage, *_) = regional_outages(links, since=DROP).values()
    assert outage.radius_km is None


def test_the_area_reaches_over_the_date_line():
    links = [_link("a", "link", at=(10.0, 179.95)), _link("b", "link", at=(10.0, -179.95)), _link("c", "link", at=(10.0, 180.0))]
    assert len(_found(links)) == 3


# ── Lost contact ─────────────────────────────────────────────────────────────


def test_nothing_is_said_when_everything_of_a_vendor_goes_dark():
    links = [
        *_several("a", 4, "dark"),
        *_several("b", 4, "dark", org=2),
        *_several("c", 4, "dark", isp="Example Cable", at=FAR),
    ]
    assert _found(links) == {}


def test_nothing_is_said_when_contact_is_being_lost_bit_by_bit():
    links = [
        *_several("a", 3, "dark"),
        *_several("b", 6),
        *_several("c", 3, "dark", isp="Example Cable", at=FAR),
        *_several("d", 6, isp="Example Cable", at=FAR),
    ]
    assert _found(links) == {}


def test_dark_sites_count_while_their_source_is_in_contact():
    links = [*_several("a", 3, "dark"), _link("b"), *_several("far", 3, at=FAR)]
    assert _found(links) == dict.fromkeys(("a0", "a1", "a2"), (3, 4))


def test_an_organization_that_is_all_dark_is_judged_by_its_vendor():
    dark = _several("a", 3, "dark")
    assert _found(dark) == {}
    assert len(_found([*dark, *_several("b", 3, org=2, at=FAR)])) == 3
    # Read before the drop: it cannot tell.
    early = _several("b", 3, org=2, at=FAR, read_at=DROP - timedelta(minutes=5))
    assert _found([*dark, *early]) == {}


def test_a_source_that_lost_contact_does_not_hide_an_outage_others_see():
    links = [*_several("a", 3, "link", org=2), *_several("b", 5, "dark"), *_several("c", 5, "dark", at=FAR, isp="X")]
    assert _found(links) == dict.fromkeys(("a0", "a1", "a2"), (3, 3))


def test_a_power_cut_in_the_area_is_not_blamed_on_the_isp():
    contact = _several("far", 20, at=FAR, isp="Example Mobile")
    links = [*_several("a", 3, "dark"), *_several("b", 3, "dark", isp="Example Cable"), *contact]
    assert _found(links) == {}


def test_drops_found_after_a_long_time_without_a_read_are_not_compared():
    assert _found(_several("a", 3, "link", gap_at=DROP)) == {}
    assert len(_found(_several("a", 3, "link", gap_at=DROP - timedelta(hours=5)))) == 3


# ── What a site says about an ISP ────────────────────────────────────────────


def test_a_dark_site_with_two_isps_says_nothing_about_either():
    contact = _several("far", 3, at=FAR)
    second = {"entity_id": "uplink:c2", "name": "wan2", "isp": "Example Cable"}
    links = [*_several("a", 2, "dark"), _link("c", "dark"), *contact]
    assert len(_found(links)) == 3
    assert _found([*links, _link("c", "dark", **second)]) == {}


def test_a_link_that_works_on_the_standby_device_is_not_lost():
    spare = _link("c", entity_id="uplink:c-spare", device_id="d:c-spare")
    links = [*_several("a", 2, "link"), _link("c", "link")]
    assert len(_found(links)) == 3
    assert _found([*links, spare]) == {}


@pytest.mark.parametrize(
    ("one", "other"),
    [("Example Cable Communications, LLC", "EXAMPLE CABLE"), ("Example", "Example Business"), ("A&B Internet", "a b")],
)
def test_an_isp_is_the_same_under_its_usual_names(one, other):
    assert isp_name(one) == isp_name(other) != ""


def test_names_and_network_numbers_make_one_isp():
    links = [
        _link("a", isp="Example Fibre", asn=64500),
        _link("b", isp="Example Fibre"),
        _link("c", isp="", asn=64500),
        # A reseller's circuits over two networks do not make them one.
        _link("d", isp="Reseller", isp_source="circuit", asn=64500),
        _link("e", isp="Reseller", isp_source="circuit", asn=64501),
        _link("f", isp="unknown"),
    ]
    keys = isp_keys(links)
    a, b, c, d, e = (keys[id(link)] for link in links[:5])
    assert a == b == c == d != e
    assert id(links[5]) not in keys


def test_a_circuit_name_without_a_number_joins_its_only_network():
    def circuit(site: str, asn: int | None) -> SiteLink:
        return _link(site, isp="Example Fibre", isp_source="circuit", asn=asn)

    links = [circuit("a", 64500), circuit("b", 64500), circuit("c", None)]
    assert len(set(isp_keys(links).values())) == 1
    # On two networks: which one it is on is not known.
    links.append(circuit("d", 64501))
    assert len(set(isp_keys(links).values())) == 3


# ── The cause ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("affected", "comparable", "sure"), [(3, 10, "low"), (3, 4, "medium"), (8, 10, "high")])
def test_the_cause_counts_the_sites(affected, comparable, sure):
    found = regional_cause(RegionalOutage("Example Fibre", affected, comparable, 60, 50))
    assert (found.cause, found.confidence) == (REGIONAL, sure)
    assert f"{affected} of {comparable} comparable sites lost Example Fibre" in found.evidence[0]


def test_a_regional_outage_comes_before_the_site_alone_but_after_power():
    outage = RegionalOutage("Example Fibre", 3, 4, 60, 50)
    site = SiteWan("S1", "Branch", [WanUplink("edge", "wan1", "down")], [], edge_online=False, regional=outage)
    assert likely_cause(site, now=DROP, lost_at=DROP).cause == REGIONAL
    site.power = [PowerSignal("ups", "lost", DROP.isoformat())]
    found = likely_cause(site, now=DROP, lost_at=DROP)
    assert found.cause == POWER and "3 of 4 comparable sites" in " ".join(found.evidence)
