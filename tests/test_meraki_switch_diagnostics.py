"""Switch diagnostics of a Meraki MS port alert (invented data only).

A CRC alert gets its own port and only the error reading, never the other
port or unrelated readings (speed, PoE, link); other alert kinds get their
own readings; a port that is not named or not collected is said so; the last
collection is read once per snapshot. DB-free (run with ``--noconftest``).
"""

from __future__ import annotations

import netcontrol.routes.meraki_switch_diagnostics as diag
import pytest
from netcontrol.integrations.meraki import switch_diagnostics as sd

SERIAL = "Q2SW-0001"
OBSERVED = "2026-11-10 08:00:00"
LIVE_COLUMNS = [
    "Port", "Name", "Enabled", "Type", "VLAN", "Voice VLAN", "Allowed VLANs", "PoE", "RSTP", "STP guard",
    "Negotiation", "Tags", "Link", "Speed", "Duplex", "Clients", "Errors",
]  # fmt: skip


def _row(port: str, name: str, poe: str, link: str, speed: str, duplex: str, errors: str) -> list[str]:
    return [port, name, "Yes", "access", "10", "", "", poe, "Yes", "disabled", "Auto negotiate", "", link, speed,
            duplex, "1", errors]  # fmt: skip


def _node(columns=LIVE_COLUMNS, rows=None, serial: str = SERIAL) -> dict:
    rows = (
        rows
        if rows is not None
        else [
            _row("1", "uplink-a", "Yes", "Connected", "1 Gbps", "full", "CRC align errors"),
            _row("2", "printer", "No", "Connected", "100 Mbps", "half", ""),
        ]
    )
    return {
        "id": f"d:{serial}",
        "kind": "switch",
        "sections": [{"title": "Switch ports", "columns": columns, "rows": rows}],
    }


def _match(**fields) -> dict:
    match = {
        "alert_key": "a1",
        "alert_type": "port_crc_errors",
        "title": "CRC errors on port 1",
        "message": "",
        "condition": "",
        "product_type": "switch",
        "device_serial": SERIAL,
        "device_model": "MS225-48",
        "detail": {},
    }
    match.update(fields)
    return match


ENTITY = {"entity_type": "device", "entity_id": f"d:{SERIAL}", "model": "MS225-48", "meta": {"kind": "switch"}}


@pytest.fixture(autouse=True)
def _fresh():
    diag.clear()
    yield
    diag.clear()


@pytest.fixture
def snapshot(monkeypatch):
    state = {"nodes": [_node()], "loads": []}

    async def snapshots(org_ref, limit=100):
        return [{"id": 7, "created_at": OBSERVED}]

    async def body(snapshot_id):
        state["loads"].append(snapshot_id)
        return {"snapshot": {"nodes": state["nodes"]}}

    monkeypatch.setattr(diag.db, "list_meraki_snapshots", snapshots, raising=False)
    monkeypatch.setattr(diag.db, "get_meraki_snapshot", body, raising=False)
    return state


async def _attach(match: dict) -> dict:
    result = {"matches": [match]}
    await diag.attach(ENTITY, result, 1)
    return result["matches"][0]


# ── Port and kind ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("fields", "port"),
    [
        ({"detail": {"alert_data": {"portNum": 2}}, "title": "CRC errors"}, "2"),
        ({"detail": {"scope": {"devices": [{"serial": SERIAL, "ports": [{"portId": "7"}]}]}}, "title": "x"}, "7"),
        ({"detail": {}, "title": "Port 12 has CRC errors"}, "12"),
        ({"detail": {}, "title": "", "message": "Cable error on port 1/0/3"}, "1/0/3"),
        ({"detail": {"alert_data": {"portNum": 2}}, "title": "CRC errors on port 1"}, "2"),
        ({"detail": {"scope": {"ports": [4, 5]}}, "title": "x"}, "4"),
        ({"detail": {"alert_data": {"ports": ["1_MA-MOD-4X10G_1"]}}, "title": "x"}, "1_MA-MOD-4X10G_1"),
        ({"detail": {}, "title": "Link down on 1_MA-MOD-4X10G_1"}, "1_MA-MOD-4X10G_1"),
        ({"detail": {"alert_data": {"ports": [True]}}, "title": "Switch went down"}, ""),
        ({"detail": {"alert_data": {"tags": ["branch", "core"]}}, "title": "Switch went down"}, ""),
        ({"detail": {"scope": {"devices": [{"serial": "Q2XX", "tags": ["a"]}]}}, "title": "Switch went down"}, ""),
        ({"detail": {"resources": ["Q2XX-AAAA-BBBB"]}, "title": "Device offline"}, ""),
        ({"detail": {"alert_data": {"vlans": [10, 20]}}, "title": "DHCP failure"}, ""),
        ({"detail": {}, "title": "Switch went down"}, ""),
        ({"detail": {"alert_data": {"port": 443}}, "title": "Switch went down"}, ""),
        ({"detail": {"alert_data": {"flow": {"port": 22}}}, "title": "Switch went down"}, ""),
        ({"detail": {"alert_data": {"port": 443, "portNum": 3}}, "title": "x"}, "3"),
    ],
)
def test_the_port_comes_from_the_alert_data_then_its_text(fields, port):
    assert sd.port_of(_match(**fields)) == port


@pytest.mark.parametrize(
    ("fields", "kinds"),
    [
        ({"alert_type": "port_crc_errors", "title": "CRC errors on port 1"}, ["errors"]),
        ({"alert_type": "port_speed_changed", "title": "Port speed fell to 100 Mbps half duplex"}, ["negotiation"]),
        ({"alert_type": "poe_overload", "title": "PoE budget exceeded on port 3"}, ["poe"]),
        ({"alert_type": "port_down", "title": "Port 1 went down"}, ["link"]),
    ],
)
def test_the_alert_text_picks_the_kind_of_reading(fields, kinds):
    assert sd.kinds_of(_match(**fields)) == kinds


# ── The reading ──────────────────────────────────────────────────────────────


async def test_a_crc_alert_gets_its_own_port_and_only_the_error_reading(snapshot):
    got = (await _attach(_match()))["switch"]
    assert got["status"] == "ok" and got["port"] == "1" and got["port_name"] == "uplink-a"
    assert got["readings"] == [{"label": "Errors", "value": "CRC align errors"}]
    assert got["observed_at"] == OBSERVED
    # Nothing of the other port or of unrelated readings.
    text = got["text"] + str(got["readings"])
    for unrelated in ("printer", "100 Mbps", "half", "PoE", "Speed", "Duplex", "Link", "Port 2"):
        assert unrelated not in text


async def test_the_same_alert_on_the_other_port_gets_that_ports_errors(snapshot):
    got = (await _attach(_match(title="CRC errors on port 2")))["switch"]
    assert got["port"] == "2" and got["readings"] == [{"label": "Errors", "value": "none listed"}]
    assert "uplink-a" not in got["text"] and "CRC align" not in got["text"]


async def test_a_speed_alert_gets_speed_duplex_and_negotiation_not_errors_or_poe(snapshot):
    got = (await _attach(_match(alert_type="port_speed_changed", title="Port 2 speed dropped")))["switch"]
    assert [r["label"] for r in got["readings"]] == ["Speed", "Duplex", "Negotiation setting"]
    assert got["readings"][0]["value"] == "100 Mbps" and got["readings"][1]["value"] == "half"


async def test_a_poe_alert_gets_the_poe_setting_only(snapshot):
    got = (await _attach(_match(alert_type="poe_fault", title="PoE fault on port 1")))["switch"]
    assert got["readings"] == [{"label": "PoE enabled", "value": "Yes"}]


async def test_a_port_down_alert_gets_enabled_and_link(snapshot):
    got = (await _attach(_match(alert_type="port_down", title="Port 2 went down")))["switch"]
    assert got["readings"] == [{"label": "Port enabled", "value": "Yes"}, {"label": "Link", "value": "Connected"}]


async def test_without_live_status_only_the_settings_are_shown_and_it_says_so(snapshot):
    columns = LIVE_COLUMNS[:12]
    snapshot["nodes"] = [_node(columns, [_row("1", "uplink-a", "Yes", "", "", "", "")[:12]])]
    crc = (await _attach(_match()))["switch"]
    assert crc["status"] == "ok" and crc["readings"] == [] and crc["live"] is False
    assert "Live port status is not collected" in crc["text"]
    diag.clear()
    poe = (await _attach(_match(alert_type="poe_fault", title="PoE fault on port 1")))["switch"]
    assert poe["readings"] == [{"label": "PoE enabled", "value": "Yes"}]


# ── What is not known ────────────────────────────────────────────────────────


async def test_an_alert_that_names_no_port_gets_no_port_readings(snapshot):
    got = (await _attach(_match(title="CRC errors on a port")))["switch"]
    assert got["status"] == "no_port" and got["readings"] == []
    assert "uplink-a" not in got["text"] and "printer" not in got["text"]


async def test_a_port_missing_from_the_collection_and_a_switch_without_a_table(snapshot):
    assert (await _attach(_match(title="CRC errors on port 9")))["switch"]["status"] == "missing"
    snapshot["nodes"] = [_node(serial="Q2SW-0002")]
    diag.clear()
    assert (await _attach(_match()))["switch"]["status"] == "no_table"


async def test_a_non_switch_or_non_port_alert_is_untouched(snapshot):
    ap = await _attach(_match(product_type="wireless", device_model="MR46", title="Port 1 CRC errors"))
    assert "switch" not in ap
    power = await _attach(_match(alert_type="device_down", title="Switch went down"))
    assert "switch" not in power
    assert snapshot["loads"] == []


async def test_the_collection_is_read_once_per_snapshot(snapshot):
    for _ in range(3):
        await _attach(_match())
    assert snapshot["loads"] == [7]


async def test_unreadable_collections_never_raise(monkeypatch):
    async def boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(diag.db, "list_meraki_snapshots", boom, raising=False)
    got = (await _attach(_match()))["switch"]
    assert got["status"] == "no_table" and got["readings"] == []


def test_malformed_tables_are_skipped():
    assert sd.parse_ports(
        {"sections": [{"title": "Switch ports", "columns": ["Port"], "rows": [None, [], ["3"]]}]}
    ) == {
        "ports": {"3": {"Port": "3"}},
        "live": False,
    }
    assert sd.parse_ports({"sections": "x"}) is None and sd.parse_ports(None) is None
