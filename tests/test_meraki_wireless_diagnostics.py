"""Wireless diagnostics of a Meraki MR link or power alert (invented data only).

Covers the Ethernet reading (100 Mbps full duplex with its port and the time
it was observed, shown as context unless Meraki's own alert is about speed),
one paginated read per source however many matches (batching, caching),
denied, missing and stale reads that leave the evidence working, and the
reuse of the last collection for other wireless conditions. DB-free (run with
``--noconftest``) and no network: the Dashboard API is an ``httpx.MockTransport``.
"""

from __future__ import annotations

import asyncio

import httpx
import netcontrol.routes.meraki_wireless_diagnostics as diag
import pytest
from netcontrol.integrations.meraki import wireless_diagnostics as wd
from netcontrol.integrations.meraki.client import MerakiApiError, MerakiClient

SERIAL = "Q2XX-0001"
OBSERVED = "2026-11-10 08:05:00"


def _row(serial: str = SERIAL, speed: int = 100, duplex: str = "full", port: str = "Port 1", **power) -> dict:
    return {
        "serial": serial,
        "name": "ap-1",
        "network": {"id": "N_1"},
        "power": {"mode": "poe", "ac": {"isConnected": False}, "poe": {"isConnected": True}, **power},
        "ports": [
            {"name": port, "poe": {"standard": "802.3at"}, "linkNegotiation": {"duplex": duplex, "speed": speed}}
        ],
    }


def _match(**fields) -> dict:
    match = {
        "alert_key": "a1",
        "alert_type": "ap_uplink_down",
        "title": "Ethernet link lost",
        "message": "",
        "condition": "",
        "product_type": "wireless",
        "device_serial": SERIAL,
        "device_model": "MR46",
    }
    match.update(fields)
    return match


ENTITY = {"entity_type": "device", "entity_id": f"d:{SERIAL}", "model": "MR46", "meta": {"kind": "wireless"}}


@pytest.fixture(autouse=True)
def _fresh():
    diag.clear()
    yield
    diag.clear()


class Source:
    """A fake Dashboard API: pages of statuses, or an error, and a call log."""

    def __init__(self, pages: list[list[dict]] | int):
        self.pages = pages
        self.calls: list[httpx.URL] = []

    def client(self) -> MerakiClient:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append(request.url)
            if isinstance(self.pages, int):
                return httpx.Response(self.pages, json={"errors": ["no"]})
            index = int(request.url.params.get("startingAfter") or 0)
            headers = {}
            if index + 1 < len(self.pages):
                nxt = request.url.copy_with(params={"perPage": "1000", "startingAfter": str(index + 1)})
                headers["Link"] = f"<{nxt}>; rel=next"
            return httpx.Response(200, json={"items": self.pages[index], "meta": {}}, headers=headers)

        return MerakiClient("k", transport=httpx.MockTransport(handler), requests_per_second=100, max_retries=0)


@pytest.fixture
def api(monkeypatch):
    holder: dict[str, Source] = {}

    async def get_org(org_ref):
        return {"id": org_ref, "provider": "meraki", "org_id": "900001"}

    async def poll_client(org):
        return holder["source"].client(), "900001"

    from netcontrol.routes import meraki_alerts

    monkeypatch.setattr(diag.db, "get_meraki_org", get_org, raising=False)
    monkeypatch.setattr(meraki_alerts, "_poll_client", poll_client)

    async def snapshots(org_ref, limit=100):
        return []

    monkeypatch.setattr(diag.db, "list_meraki_snapshots", snapshots, raising=False)

    def use(source: Source) -> Source:
        holder["source"] = source
        return source

    return use


# ── The reading ──────────────────────────────────────────────────────────────


def test_a_100_mbps_full_duplex_port_is_context_with_its_port_and_time():
    entry = wd.parse_ethernet([_row()])[SERIAL]
    got = wd.ethernet_diagnosis(_match(), entry, OBSERVED, stale=False)
    (port,) = got["ports"]
    assert (port["name"], port["speed_mbps"], port["duplex"], port["reduced"]) == ("Port 1", 100, "full", True)
    assert got["observed_at"] == OBSERVED
    assert got["role"] == "context"
    assert "Port 1: 100 Mbps full duplex" in got["text"]
    assert "does not say this speed caused the problem" in got["text"]
    assert got["power_text"] == "Power: POE (PoE connected, AC not connected)"


def test_it_is_a_cause_only_when_meraki_says_speed_or_duplex():
    entry = wd.parse_ethernet([_row()])[SERIAL]
    blamed = _match(alert_type="ap_port_speed_degraded", title="Ethernet speed degraded")
    got = wd.ethernet_diagnosis(blamed, entry, OBSERVED, stale=False)
    assert got["role"] == "cause"
    assert "Meraki reports this link speed as a cause" in got["text"]


def test_a_gigabit_port_is_not_reduced_and_power_is_read():
    entry = wd.parse_ethernet([_row(speed=1000, mode="ac")])[SERIAL]
    got = wd.ethernet_diagnosis(_match(), entry, OBSERVED, stale=False)
    assert got["reduced"] is False and got["role"] == "context"
    assert got["power"]["mode"] == "ac" and got["power"]["poe_connected"] is True
    assert got["power_text"] == "Power: AC (PoE connected, AC not connected)"
    assert wd.power_text({}) == ""


def test_malformed_rows_are_skipped():
    assert wd.parse_ethernet(None) == {}
    got = wd.parse_ethernet([None, {"serial": ""}, {"serial": "q2xx-0002", "ports": [None, {"name": "P"}]}])
    assert list(got) == ["Q2XX-0002"] and got["Q2XX-0002"]["ports"][0]["speed_mbps"] is None


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, True),
        ({"alert_type": "ap_poe_power_low", "title": "PoE power low"}, True),
        ({"alert_type": "radio_down", "title": "5 GHz radio down"}, False),
        ({"alert_type": "radio_power", "title": "Transmit power changed on 5 GHz radio"}, False),
        ({"alert_type": "ssid", "title": "Wireless LAN settings changed", "message": "WLAN reconfigured"}, False),
        ({"title": "Transmit power low", "message": "PoE power low"}, True),
        ({"product_type": "switch"}, False),
    ],
)
def test_only_link_and_power_alerts_of_a_wireless_device_want_the_reading(fields, expected):
    assert wd.wants_ethernet(_match(**fields)) is expected


# ── Batching, pagination, caching ────────────────────────────────────────────


async def test_one_paginated_read_covers_every_match_and_is_cached(api):
    pages = [[_row("Q2XX-0001")], [_row("Q2XX-0002", speed=1000)]]
    source = api(Source(pages))
    result = {"matches": [_match(alert_key="a"), _match(alert_key="b", title="PoE power lost")]}
    await diag.attach(ENTITY, result, 1)
    assert len(source.calls) == 2  # two pages, once
    assert all(u.path.endswith("/organizations/900001/wireless/devices/ethernet/statuses") for u in source.calls)
    assert source.calls[0].params["perPage"] == "1000"
    assert [m["wireless"]["ethernet"]["ports"][0]["speed_mbps"] for m in result["matches"]] == [100, 100]
    await diag.attach(ENTITY, {"matches": [_match()]}, 1)
    assert len(source.calls) == 2  # fresh: no new call
    other = {**ENTITY, "entity_id": "d:Q2XX-0002"}
    got = await diag.attach(other, {"matches": [_match(device_serial="Q2XX-0002")]}, 1)
    assert got["matches"][0]["wireless"]["ethernet"]["ports"][0]["speed_mbps"] == 1000
    assert len(source.calls) == 2


async def test_a_non_link_alert_makes_no_call_and_a_non_wireless_one_is_untouched(api):
    source = api(Source([[_row()]]))
    radio = {"matches": [_match(alert_type="radio_down", title="5 GHz radio down")]}
    await diag.attach(ENTITY, radio, 1)
    assert source.calls == [] and radio["matches"][0]["wireless"]["ethernet_status"] == "not_needed"
    switch = {"matches": [_match(product_type="switch", device_model="MS120-8", device_serial="Q2SW-0001")]}
    await diag.attach({"entity_type": "device", "entity_id": "d:Q2SW-0001", "model": "MS120-8"}, switch, 1)
    assert source.calls == [] and "wireless" not in switch["matches"][0]


# ── Denied, missing and stale reads ──────────────────────────────────────────


async def test_a_denied_read_keeps_the_evidence_and_is_not_retried_at_once(api):
    source = api(Source(403))
    result = {"matches": [_match()]}
    await diag.attach(ENTITY, result, 1)
    info = result["matches"][0]["wireless"]
    assert info["ethernet"] is None and info["ethernet_status"] == "denied"
    assert result["matches"][0]["alert_key"] == "a1"
    calls = len(source.calls)
    await diag.attach(ENTITY, {"matches": [_match()]}, 1)
    assert len(source.calls) == calls


async def test_an_ap_missing_from_the_read_is_reported_missing(api):
    api(Source([[_row("Q2XX-0009")]]))
    result = {"matches": [_match()]}
    await diag.attach(ENTITY, result, 1)
    assert result["matches"][0]["wireless"]["ethernet_status"] == "missing"


async def test_a_failed_refresh_shows_the_last_reading_as_stale_then_drops_it(api):
    api(Source([[_row()]]))
    await diag.attach(ENTITY, {"matches": [_match()]}, 1)
    now = diag._clock()
    clock = [now + diag.FRESH_SECONDS + 1]
    diag._clock = lambda: clock[0]
    try:
        api(Source(500))
        result = {"matches": [_match()]}
        await diag.attach(ENTITY, result, 1)
        info = result["matches"][0]["wireless"]
        assert info["ethernet_status"] == "stale" and info["ethernet"]["stale"] is True
        assert info["ethernet"]["observed_at"]  # when it was really read
        clock[0] += diag.STALE_SECONDS + 1
        result = {"matches": [_match()]}
        await diag.attach(ENTITY, result, 1)
        assert result["matches"][0]["wireless"]["ethernet"] is None
        assert result["matches"][0]["wireless"]["ethernet_status"] == "unavailable"
    finally:
        diag._clock = __import__("time").monotonic


async def test_an_unexpected_error_never_raises(api, monkeypatch):
    async def boom(org_ref):
        raise RuntimeError("secret")

    monkeypatch.setattr(diag, "_fetch", boom)
    result = {"matches": [_match()]}
    assert await diag.attach(ENTITY, result, 1) is result
    assert result["matches"][0]["wireless"]["ethernet_status"] == "unavailable"


async def test_a_source_that_is_not_meraki_is_unavailable_not_an_error(api, monkeypatch):
    async def cato(org_ref):
        return {"id": org_ref, "provider": "cato"}

    monkeypatch.setattr(diag.db, "get_meraki_org", cato, raising=False)
    with pytest.raises(MerakiApiError):
        await diag._fetch(1)


# ── Other wireless conditions come from the last collection ──────────────────


async def test_other_wireless_conditions_reuse_the_last_collection(api, monkeypatch):
    source = api(Source([[_row()]]))
    ap = {
        "serial": SERIAL,
        "status": "alerting",
        "clients": 4,
        "bands": [
            {"band": "5", "label": "5 GHz", "enabled": False, "utilization": None},
            {"band": "2.4", "label": "2.4 GHz", "enabled": None, "utilization": 71.5},
        ],
    }
    loads: list[int] = []

    async def snapshots(org_ref, limit=100):
        return [{"id": 7, "created_at": "2026-11-10 08:00:00"}]

    async def snapshot(snapshot_id):
        loads.append(snapshot_id)
        return {"snapshot": {"wireless": [ap]}}

    monkeypatch.setattr(diag.db, "list_meraki_snapshots", snapshots, raising=False)
    monkeypatch.setattr(diag.db, "get_meraki_snapshot", snapshot, raising=False)
    for _ in range(2):
        result = {"matches": [_match(alert_type="radio_down", title="5 GHz radio down")]}
        await diag.attach(ENTITY, result, 1)
    telemetry = result["matches"][0]["wireless"]["telemetry"]
    assert source.calls == [] and loads == [7]  # no API call, the snapshot read once
    assert telemetry["status"] == "alerting" and telemetry["clients"] == 4
    assert telemetry["radios_off"] == ["5 GHz"] and telemetry["observed_at"] == "2026-11-10 08:00:00"


async def test_a_slow_read_does_not_hold_the_page_and_fills_in_for_the_next_open(api, monkeypatch):
    gate = asyncio.Event()
    parsed = wd.parse_ethernet([_row()])

    async def slow(org_ref):
        await gate.wait()
        return [_row()]

    monkeypatch.setattr(diag, "_fetch", slow)
    monkeypatch.setattr(diag, "PAGE_WAIT_SECONDS", 0.05)
    first = {"matches": [_match()]}
    await diag.attach(ENTITY, first, 1)
    assert first["matches"][0]["wireless"]["ethernet_status"] == "pending"
    again = {"matches": [_match()]}
    await diag.attach(ENTITY, again, 1)  # joins the same read, no second one
    assert again["matches"][0]["wireless"]["ethernet_status"] == "pending"
    gate.set()
    await asyncio.wait(list(diag._tasks.values()))
    done = {"matches": [_match()]}
    await diag.attach(ENTITY, done, 1)
    assert done["matches"][0]["wireless"]["ethernet_status"] == "ok"
    assert parsed and done["matches"][0]["wireless"]["ethernet"]["ports"]
