"""Outside outage sources (Cloudflare Radar, ThousandEyes, PowerOutage.us,
Downdetector) with invented answers: off, a match, no match, a refused key, a rate limit and a
timeout; for power outages also a site without coordinates."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
import routes.database as db_module
from netcontrol import outage_sources, site_wan_links, wan_facts
from netcontrol.routes import outbound_http

from mcp_helpers import admin_client, user_client
from test_site_wan_links import FIBRE, _add_hosts, _all_up, _at, _cause, _meraki, _read, _stored

ASN = 64500
TOKEN = "invented-radar-token"
OUTAGE = {
    "eventType": "OUTAGE",
    "asns": [ASN],
    "startDate": "2026-01-01T12:00:00Z",
    "endDate": None,
}


@pytest.fixture(autouse=True)
def radar(monkeypatch):
    """Invented answers in place of Radar: set ``reply`` to a status, an
    exception, or annotations; ``anomalies`` is what the traffic anomalies
    give; ``asked`` collects the requests."""
    state = {"reply": [], "anomalies": [], "asked": []}

    def answer(request: httpx.Request) -> httpx.Response:
        state["asked"].append(request)
        reply = state["reply"]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply, json={"success": False})
        key = "annotations" if "annotations" in request.url.path else "trafficAnomalies"
        found = reply if key == "annotations" else state["anomalies"]
        return httpx.Response(200, json={"success": True, "result": {key: found}})

    async def no_guard(url: str) -> list:
        return []

    async def lookup(ips):
        return {ip: {"asn": ASN, "asn_organization": FIBRE} for ip in ips if ip == "198.51.100.10"}

    monkeypatch.setattr(outbound_http, "guard_url", no_guard)
    monkeypatch.setattr(wan_facts, "lookup_flow_asns", lookup)
    monkeypatch.setattr(outage_sources, "_TRANSPORT", httpx.MockTransport(answer))
    outage_sources.clear_cache()
    yield state
    outage_sources.clear_cache()


async def _turn_on() -> None:
    await outage_sources.save_source("cloudflare_radar", enabled=None, api_token=TOKEN, country=None)
    await outage_sources.save_source("cloudflare_radar", enabled=True, api_token=None, country=None)


async def _two_sites_go_dark() -> None:
    await _add_hosts()
    await _all_up()
    await _read(41, _meraki({"alpha": "dark", "bravo": "dark"}), 5)


async def _add(minutes: int = 6) -> int:
    return await outage_sources.add_to_alerts(now=_at(minutes))


async def test_off_asks_nothing(radar):
    await _two_sites_go_dark()
    before = await _stored("alpha")
    await outage_sources.start(now=_at(6))
    assert await _add() == 0
    assert radar["asked"] == []
    assert (await _stored("alpha"))["outage_cause"] == before["outage_cause"]


async def test_a_match_is_added_once_and_the_isp_is_asked_about_once(radar):
    await _two_sites_go_dark()
    await _turn_on()
    radar["reply"] = [OUTAGE]
    assert await _add() >= 2
    for name in ("alpha", "bravo"):
        cause = await _cause(name)
        assert cause["cause"] == "isp_link_down"
        assert any("Cloudflare Radar reports a known outage" in line for line in cause["evidence"])
    # One network number, both endpoints, whatever the number of sites.
    assert len(radar["asked"]) == 2
    assert all(r.url.params["asn"] == str(ASN) for r in radar["asked"])
    assert radar["asked"][0].headers["authorization"] == f"Bearer {TOKEN}"
    assert await _add(7) == 0
    assert len(radar["asked"]) == 2


def _anomaly(asn: str) -> dict:
    """As Radar's API reference shapes it: the network number is text."""
    return {
        "type": "AS",
        "status": "VERIFIED",
        "asnDetails": {"asn": asn, "name": "Example"},
        "startDate": "2026-01-01T12:00:00Z",
        "endDate": None,
    }


@pytest.mark.parametrize(("asn", "matches"), [(str(ASN), True), ("64501", False)], ids=["this-network", "another"])
async def test_a_traffic_anomaly_of_the_network_is_added(radar, asn, matches):
    await _two_sites_go_dark()
    await _turn_on()
    radar["anomalies"] = [_anomaly(asn)]
    before = (await _stored("alpha"))["outage_cause"]
    changed = await _add()
    if not matches:
        assert changed == 0
        assert (await _stored("alpha"))["outage_cause"] == before
        return
    cause = await _cause("alpha")
    assert cause["cause"] == "isp_link_down"
    assert any("Cloudflare Radar reports a traffic anomaly" in line for line in cause["evidence"])


async def test_no_match_changes_nothing_and_is_cached(radar):
    await _two_sites_go_dark()
    await _turn_on()
    radar["reply"] = [{**OUTAGE, "startDate": "2025-12-28T00:00:00Z", "endDate": "2025-12-28T01:00:00Z"}]
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert await _add(7) == 0
    assert len(radar["asked"]) == 2
    assert (await _stored("alpha"))["outage_cause"] == before


@pytest.mark.parametrize(
    "reply",
    [401, 403, 429, httpx.ReadTimeout("invented timeout")],
    ids=["refused-key", "forbidden", "rate-limit", "timeout"],
)
async def test_a_source_that_does_not_answer_changes_nothing(radar, reply, caplog):
    await _two_sites_go_dark()
    await _turn_on()
    radar["reply"] = reply
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert await _add(7) == 0
    # Not asked again at once.
    assert len(radar["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before
    assert TOKEN not in caplog.text


async def test_the_regional_update_and_the_report_keep_each_other(radar):
    await _two_sites_go_dark()
    await _turn_on()
    radar["reply"] = [OUTAGE]
    await _add()
    await _read(42, _meraki({"charlie": "dark", "spared": "up"}), 10)
    await _add(11)
    cause = await _cause("alpha")
    assert cause["cause"] == "regional_isp_outage"
    assert any("Cloudflare Radar" in line for line in cause["evidence"])
    await site_wan_links.refresh_alerts("meraki", 41, now=_at(12))
    assert await _cause("alpha") == cause


async def test_an_answer_published_after_the_alert_was_raised_is_added(radar):
    await _two_sites_go_dark()
    await _turn_on()
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert (await _stored("alpha"))["outage_cause"] == before
    # The kept answer has run out; Radar has published the outage since.
    outage_sources._CACHE.clear()
    radar["reply"] = [OUTAGE]
    assert await _add(25) >= 2
    cause = await _cause("alpha")
    assert cause["cause"] == "isp_link_down"
    assert any("known outage since 2026-01-01 12:00 UTC" in line for line in cause["evidence"])


async def test_a_later_update_keeps_the_report_when_the_source_fails(radar):
    await _two_sites_go_dark()
    await _turn_on()
    radar["reply"] = [OUTAGE]
    await _add()
    outage_sources.clear_cache()
    radar["reply"] = 429
    await _read(42, _meraki({"charlie": "dark", "spared": "up"}), 10)
    await _add(11)
    cause = await _cause("alpha")
    assert cause["cause"] == "regional_isp_outage"
    assert any("Cloudflare Radar" in line for line in cause["evidence"])


@pytest.mark.parametrize(
    ("outage", "confidence"),
    [({"outageCause": "POWER_OUTAGE"}, "medium"), ({"outageCause": "CABLE_CUT"}, "low")],
    ids=["power-cut", "cable-cut"],
)
async def test_only_a_reported_power_cut_backs_a_power_cause(radar, outage, confidence):
    await _two_sites_go_dark()
    await _turn_on()
    alert = await _stored("alpha")
    power = {"cause": "power", "confidence": "low", "evidence": [], "regional": None}
    await db_module.set_alert_causes({alert["id"]: json.dumps(power)})
    radar["reply"] = [{**OUTAGE, "outage": outage}]
    await _add()
    cause = await _cause("alpha")
    assert (cause["cause"], cause["confidence"]) == ("power", confidence)


def test_the_token_is_stored_encrypted_and_never_returned(monkeypatch, request):
    client = admin_client(monkeypatch, request)
    saved = client.put("/api/admin/outage-sources/cloudflare_radar", json={"api_token": TOKEN})
    assert saved.status_code == 200, saved.text
    for response in (saved, client.get("/api/admin/outage-sources")):
        assert TOKEN not in response.text
        assert response.json()["sources"][0]["has_api_token"] is True
        assert response.json()["sources"][0]["enabled"] is False

    async def stored() -> str:
        db = await db_module.get_db()
        try:
            cursor = await db.execute("SELECT value FROM auth_settings WHERE key = 'outage_sources'")
            return (await cursor.fetchone())[0]
        finally:
            await db.close()

    value = asyncio.run(stored())
    assert TOKEN not in value
    assert json.loads(value)["cloudflare_radar"]["api_token"]


def test_only_administrators_reach_the_settings(monkeypatch, request):
    client = user_client(admin_client(monkeypatch, request))
    assert client.get("/api/admin/outage-sources").status_code == 403
    put = client.put("/api/admin/outage-sources/cloudflare_radar", json={"enabled": True})
    assert put.status_code == 403


# ThousandEyes: invented answers in the format of its API reference.
TE_TOKEN = "invented-thousandeyes-token"
TE_OUTAGE = {
    "id": "invented-outage",
    "providerName": "Example Fibre",
    "asn": ASN,
    "startDate": "2026-01-01T12:00:00Z",
    "affectedInterfacesCount": 3,
}


@pytest.fixture
def thousandeyes(radar, monkeypatch):
    """ThousandEyes on in place of Radar: set ``status``, ``outages`` and
    ``headers``; ``asked`` collects the requests."""
    state = {"status": 200, "outages": [], "headers": {}, "asked": []}

    def answer(request: httpx.Request) -> httpx.Response:
        state["asked"].append(request)
        body = {"outages": state["outages"]} if state["status"] == 200 else {"title": "invented"}
        return httpx.Response(state["status"], json=body, headers=state["headers"])

    monkeypatch.setattr(outage_sources, "_TRANSPORT", httpx.MockTransport(answer))
    return state


async def _turn_thousandeyes_on() -> None:
    await outage_sources.save_source("thousandeyes", enabled=None, api_token=TE_TOKEN, country=None)
    await outage_sources.save_source("thousandeyes", enabled=True, api_token=None, country=None)


async def test_thousandeyes_outage_of_the_isp_is_added(thousandeyes):
    await _two_sites_go_dark()
    await _turn_thousandeyes_on()
    thousandeyes["outages"] = [TE_OUTAGE]
    assert await _add() >= 2
    for name in ("alpha", "bravo"):
        cause = await _cause(name)
        assert cause["cause"] == "isp_link_down"
        assert (
            "ThousandEyes reports a known outage since 2026-01-01 12:00 UTC on this ISP's network "
            f"(AS{ASN}). The report covers the ISP's whole network and may be about another area."
        ) in cause["evidence"]
    assert await _add(7) == 0
    # One list for all sites, naming no ISP or country.
    [request] = thousandeyes["asked"]
    assert request.method == "POST"
    assert request.url.path == "/v7/internet-insights/outages/filter"
    assert json.loads(request.content) == {"window": "7d", "outageScope": "all"}
    assert request.headers["authorization"] == f"Bearer {TE_TOKEN}"


@pytest.mark.parametrize(
    "outage",
    [
        {**TE_OUTAGE, "asn": 64501},
        {**TE_OUTAGE, "startDate": "2025-12-28T00:00:00Z", "endDate": "2025-12-28T01:00:00Z"},
        {**TE_OUTAGE, "type": "app", "name": "Example App"},
    ],
    ids=["another-network", "ended-before", "application"],
)
async def test_thousandeyes_without_a_match_changes_nothing(thousandeyes, outage):
    await _two_sites_go_dark()
    await _turn_thousandeyes_on()
    thousandeyes["outages"] = [outage]
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert await _add(7) == 0
    assert len(thousandeyes["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before


async def test_thousandeyes_without_the_license_is_refused_and_left_alone(thousandeyes, caplog):
    await _two_sites_go_dark()
    await _turn_thousandeyes_on()
    thousandeyes["status"] = 403
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert await _add(30) == 0
    assert len(thousandeyes["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before
    ok, message = await outage_sources.check_source("thousandeyes", api_token=None, country=None)
    assert not ok
    assert "Internet Insights license" in message
    assert TE_TOKEN not in message + caplog.text


async def test_thousandeyes_rate_limit_is_waited_out(thousandeyes, monkeypatch):
    await _two_sites_go_dark()
    await _turn_thousandeyes_on()
    thousandeyes["status"] = 429
    reset = int(time.time()) + 1800
    thousandeyes["headers"] = {"x-organization-rate-limit-reset": str(reset)}
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert len(thousandeyes["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before
    [until] = outage_sources._PAUSED.values()
    # Until the reset time, past the 15 minutes an unanswered question is kept.
    assert 1700 < until - time.monotonic() <= 1800


# PowerOutage.us: invented answers. Which points have an outage is up to the test.
PO_TOKEN = "invented-poweroutage-token"


@pytest.fixture
def poweroutage(radar, monkeypatch):
    """PowerOutage.us on in place of Radar: ``out`` says whether a point has an
    outage, ``status`` and ``headers`` shape a refusal, ``body`` replaces the
    answer; ``asked`` collects the requests."""
    state = {"status": 200, "out": lambda lat, lon: True, "headers": {}, "body": None, "asked": []}

    def answer(request: httpx.Request) -> httpx.Response:
        state["asked"].append(request)
        if state["status"] != 200:
            return httpx.Response(state["status"], json={"title": "invented"}, headers=state["headers"])
        points = json.loads(request.content)["points"]
        results = [{"outageAtPoint": state["out"](p["lat"], p["lon"]), "outages": [], "utilities": []} for p in points]
        return httpx.Response(200, json=state["body"] or {"results": results})

    monkeypatch.setattr(outage_sources, "_TRANSPORT", httpx.MockTransport(answer))
    return state


async def _turn_poweroutage_on() -> None:
    await outage_sources.save_source("poweroutage_us", enabled=None, api_token=PO_TOKEN, country=None)
    await outage_sources.save_source("poweroutage_us", enabled=True, api_token=None, country=None)


async def test_a_power_outage_at_the_site_is_added_and_nearby_sites_share_a_request(poweroutage):
    await _two_sites_go_dark()
    await _turn_poweroutage_on()
    assert await _add() >= 2
    for name in ("alpha", "bravo"):
        cause = await _cause(name)
        assert (cause["cause"], cause["confidence"]) == ("power", "low")
        assert any("Powered by PowerOutage.us" in line for line in cause["evidence"])
    assert await _add(7) == 0
    [request] = poweroutage["asked"]
    assert request.method == "POST"
    assert request.url.path == "/api/v2/geojson/at-point"
    assert request.headers["authorization"] == f"Bearer {PO_TOKEN}"
    # Both sites are at one place: one point.
    assert len(json.loads(request.content)["points"]) == 1


@pytest.mark.parametrize("first", ["cloudflare_radar", "poweroutage_us"])
async def test_a_power_outage_explains_the_site_over_an_isp_outage(radar, monkeypatch, first):
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/at-point"):
            points = json.loads(request.content)["points"]
            results = [{"outageAtPoint": True, "outages": [], "utilities": []} for _ in points]
            return httpx.Response(200, json={"results": results})
        found = {"annotations": [OUTAGE]} if "annotations" in request.url.path else {"trafficAnomalies": []}
        return httpx.Response(200, json={"success": True, "result": found})

    monkeypatch.setattr(outage_sources, "_TRANSPORT", httpx.MockTransport(answer))
    await _two_sites_go_dark()
    await _turn_on()
    await _turn_poweroutage_on()
    assert (await _cause("alpha"))["cause"] == "unknown"
    settings = await outage_sources.load_settings()
    # The sources are asked in the order of the settings.
    ordered = {first: settings[first], **settings}
    assert await outage_sources.add_to_alerts(now=_at(6), settings=ordered) >= 2
    for name in ("alpha", "bravo"):
        cause = await _cause(name)
        assert (cause["cause"], cause["confidence"]) == ("power", "low")
        assert any("Cloudflare Radar reports a known outage" in line for line in cause["evidence"])
        assert any("Powered by PowerOutage.us" in line for line in cause["evidence"])
        assert not any("ISP link is now thought" in line for line in cause["evidence"])


async def test_a_power_outage_elsewhere_changes_nothing(poweroutage):
    await _two_sites_go_dark()
    await _turn_poweroutage_on()
    poweroutage["out"] = lambda lat, lon: False
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert await _add(7) == 0
    assert len(poweroutage["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before


async def test_a_site_without_coordinates_is_not_asked_about(poweroutage):
    await _two_sites_go_dark()
    await _turn_poweroutage_on()
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE site_wan_links SET lat = NULL, lng = NULL")
        await db.commit()
    finally:
        await db.close()
    assert await _add() == 0
    assert poweroutage["asked"] == []


async def test_a_drop_long_ago_is_not_asked_about(poweroutage):
    await _two_sites_go_dark()
    await _turn_poweroutage_on()
    assert await _add(180) == 0
    assert poweroutage["asked"] == []


async def test_a_refused_power_outage_key_is_left_alone(poweroutage, caplog):
    await _two_sites_go_dark()
    await _turn_poweroutage_on()
    poweroutage["status"] = 401
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert await _add(30) == 0
    assert len(poweroutage["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before
    ok, message = await outage_sources.check_source("poweroutage_us", api_token=None, country=None)
    assert not ok
    assert "Standard + Locations" in message
    assert PO_TOKEN not in message + caplog.text


async def test_a_power_outage_rate_limit_is_waited_out(poweroutage):
    await _two_sites_go_dark()
    await _turn_poweroutage_on()
    poweroutage["status"] = 429
    poweroutage["headers"] = {"retry-after": "1800"}
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert len(poweroutage["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before
    [until] = outage_sources._PAUSED.values()
    assert 1700 < until - time.monotonic() <= 1800


@pytest.mark.parametrize(
    "body",
    [{"title": "invented"}, {"results": []}, {"results": [{"inOutage": False}]}],
    ids=["no-list", "too-few", "no-answer-field"],
)
async def test_an_unknown_power_outage_answer_fails_the_test(poweroutage, body):
    await _turn_poweroutage_on()
    poweroutage["body"] = body
    ok, message = await outage_sources.check_source("poweroutage_us", api_token=None, country=None)
    assert not ok
    assert "no usable answer" in message


# Downdetector: invented answers.
DD_TOKEN = "invented-downdetector-token"
DD_COMPANY = {"id": 7, "name": "Example Fibre Inc.", "country_iso": "US"}


@pytest.fixture
def downdetector(radar, monkeypatch):
    """Downdetector on in place of Radar: set ``companies`` (the search's
    answer), ``level`` (the company's status), ``status`` and ``headers``;
    ``asked`` collects the requests."""
    state = {"status": 200, "companies": [DD_COMPANY], "level": "danger", "headers": {}, "asked": []}

    def answer(request: httpx.Request) -> httpx.Response:
        state["asked"].append(request)
        if state["status"] != 200:
            body = {"error": True, "message": "invented"}
        elif request.url.path == "/v2/companies/search":
            body = state["companies"]
        else:
            body = {"id": 7, "status": state["level"]}
        return httpx.Response(state["status"], json=body, headers=state["headers"])

    monkeypatch.setattr(outage_sources, "_TRANSPORT", httpx.MockTransport(answer))
    return state


async def _turn_downdetector_on() -> None:
    await outage_sources.save_source("downdetector", enabled=None, api_token=DD_TOKEN, country="US")
    await outage_sources.save_source("downdetector", enabled=True, api_token=None, country=None)


async def test_a_spike_in_reports_about_the_isp_is_added_as_weak_evidence(downdetector):
    await _two_sites_go_dark()
    await _turn_downdetector_on()
    assert await _add() >= 2
    for name in ("alpha", "bravo"):
        cause = await _cause(name)
        assert (cause["cause"], cause["confidence"]) == ("isp_link_down", "low")
        assert any("weak evidence for this one site" in line for line in cause["evidence"])
    assert await _add(7) == 0
    # One search and one status, whatever the number of sites.
    search, company = downdetector["asked"]
    assert search.url.params["name"] == FIBRE
    assert search.url.params["country"] == "US"
    assert company.url.path == "/v2/companies/7"
    assert search.headers["authorization"] == f"Bearer {DD_TOKEN}"


@pytest.mark.parametrize("level", ["success", "warning"])
async def test_normal_report_levels_change_nothing(downdetector, level):
    await _two_sites_go_dark()
    await _turn_downdetector_on()
    downdetector["level"] = level
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert await _add(7) == 0
    assert len(downdetector["asked"]) == 2
    assert (await _stored("alpha"))["outage_cause"] == before


@pytest.mark.parametrize(
    ("companies", "headers"),
    [
        ([], {}),
        ([{**DD_COMPANY, "name": "Example Fibre Mobile"}], {}),
        ([DD_COMPANY, {**DD_COMPANY, "id": 8, "name": "Example Fibre"}], {}),
        ([DD_COMPANY], {"x-page-next": "2"}),
    ],
    ids=["not-listed", "another-name", "two-fit", "more-pages"],
)
async def test_an_isp_downdetector_cannot_single_out_adds_nothing(downdetector, companies, headers):
    await _two_sites_go_dark()
    await _turn_downdetector_on()
    downdetector["companies"] = companies
    downdetector["headers"] = headers
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert len(downdetector["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before


async def test_a_refused_downdetector_key_is_left_alone(downdetector, caplog):
    await _two_sites_go_dark()
    await _turn_downdetector_on()
    downdetector["status"] = 401
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert await _add(30) == 0
    assert len(downdetector["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before
    ok, message = await outage_sources.check_source("downdetector", api_token=None, country=None)
    assert not ok
    assert "Enterprise API plan" in message
    assert DD_TOKEN not in message + caplog.text


async def test_a_downdetector_rate_limit_is_waited_out(downdetector):
    await _two_sites_go_dark()
    await _turn_downdetector_on()
    downdetector["status"] = 429
    downdetector["headers"] = {"retry-after": "1800"}
    before = (await _stored("alpha"))["outage_cause"]
    assert await _add() == 0
    assert len(downdetector["asked"]) == 1
    assert (await _stored("alpha"))["outage_cause"] == before
    [until] = outage_sources._PAUSED.values()
    assert 1700 < until - time.monotonic() <= 1800
