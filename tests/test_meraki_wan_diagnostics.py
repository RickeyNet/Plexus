"""WAN diagnostics of Meraki MX, Z and MG alerts (invented data only).

An uplink alert gets its own uplink's readings and only those that bear on it
(status, failover, loss and latency, cellular signal); a tunnel alert its own
peer's; an alert that names no uplink or peer, or one the collection does not
hold, is said so and never gets another uplink's or peer's numbers; a missing
metric reads "not reported". DB-free (run with ``--noconftest``).
"""

from __future__ import annotations

import json

import netcontrol.routes.meraki_wan_diagnostics as diag
import pytest
from netcontrol.integrations.meraki import wan_diagnostics as wd

MX = "Q2MX-0001"
MG = "Q2MG-0001"
OBSERVED = "2026-11-10 08:00:00"
TABLE_COLS = ["Interface", "Status", "IP", "Public IP", "Gateway", "DNS", "Assigned by"]


def _sample(loss=None, latency=None, at="2026-11-10 07:55:00"):
    return {"start": "2026-11-10 07:50:00", "at": at, "loss_pct": loss, "latency_ms": latency}


def _snapshot() -> dict:
    def appliance(serial, rows):
        return {
            "id": f"d:{serial}",
            "sections": [{"title": "WAN uplinks", "kind": "table", "columns": TABLE_COLS, "rows": rows}],
        }

    def wan(serial, iface, rows):
        return {"id": f"w:{serial}:{iface}", "sections": [{"title": "WAN uplink", "kind": "kv", "rows": rows}]}

    return {
        "nodes": [
            appliance(
                MX,
                [["wan1", "active", "192.0.2.10", "", "", "", ""], ["wan2", "ready", "198.51.100.7", "", "", "", ""]],
            ),
            wan(MX, "wan1", [["Status", "active"], ["IP", "192.0.2.10"]]),
            wan(MX, "wan2", [["Status", "ready"], ["IP", "198.51.100.7"]]),
            appliance(MG, [["cellular", "active", "203.0.113.9", "", "", "", ""]]),
            wan(
                MG,
                "cellular",
                [
                    ["Status", "active"],
                    ["Signal type", "LTE"],
                    ["RSRP (dBm)", "-97"],
                    ["RSRQ (dB)", "-11"],
                    ["Provider", "ExampleNet"],
                ],
            ),
            {"id": "d:Q2MX-0002", "label": "branch-mx", "site": "N_2", "sections": []},
            {"id": "p:hq-peer", "label": "hq-peer", "site": "vpn_peers", "sections": []},
        ],
        "sites": [{"id": "N_2", "name": "Branch Two"}],
        "edges": [
            {
                "a": f"w:{MX}:wan1",
                "b": f"d:{MX}",
                "kind": "uplink",
                "b_port": "wan1",
                "metric_samples": [_sample(2.5, 40.0), _sample(9.0, 90.0, "2026-11-10 07:45:00")],
            },
            {"a": f"w:{MX}:wan2", "b": f"d:{MX}", "kind": "uplink", "b_port": "wan2"},
            {"a": f"w:{MG}:cellular", "b": f"d:{MG}", "kind": "uplink", "b_port": "cellular"},
            {
                "a": f"d:{MX}",
                "b": "d:Q2MX-0002",
                "kind": "vpn",
                "status": "unreachable",
                "metric_samples": [_sample(0.0, 31.0)],
            },
            {"a": f"d:{MX}", "b": "p:hq-peer", "kind": "vpn3p", "status": "reachable"},
        ],
    }


def _match(serial=MX, model="MX68", **fields) -> dict:
    match = {
        "alert_key": "a1",
        "alert_type": "uplink_down",
        "title": "WAN 1 is down",
        "message": "",
        "condition": "",
        "product_type": "appliance",
        "device_serial": serial,
        "device_model": model,
        "detail": {},
    }
    match.update(fields)
    return match


def _entity(serial=MX, model="MX68") -> dict:
    return {"entity_type": "device", "entity_id": f"d:{serial}", "model": model, "meta": {}}


@pytest.fixture(autouse=True)
def _fresh():
    diag.clear()
    yield
    diag.clear()


@pytest.fixture
def snapshot(monkeypatch):
    state = {"body": _snapshot(), "loads": []}

    async def snapshots(org_ref, limit=100):
        return [{"id": 7, "created_at": OBSERVED}]

    async def body(snapshot_id):
        state["loads"].append(snapshot_id)
        return {"snapshot": state["body"]}

    monkeypatch.setattr(diag.db, "list_meraki_snapshots", snapshots, raising=False)
    monkeypatch.setattr(diag.db, "get_meraki_snapshot", body, raising=False)
    return state


async def _attach(match: dict, entity: dict | None = None) -> dict:
    result = {"matches": [match]}
    await diag.attach(entity or _entity(match["device_serial"], match["device_model"]), result, 1)
    return result["matches"][0]


def _values(got: dict) -> dict:
    return {r["label"]: r["value"] for r in got["readings"]}


@pytest.mark.parametrize(
    ("fields", "iface"),
    [
        ({"detail": {"alert_data": {"uplink": "WAN 2"}}, "title": "x"}, "wan2"),
        ({"detail": {"scope": {"devices": [{"serial": MX, "interface": "wan3"}]}}, "title": "x"}, "wan3"),
        ({"detail": {}, "title": "Cellular uplink went down"}, "cellular"),
        ({"detail": {"alert_data": {"uplink": "wan2"}}, "title": "WAN 1 is down"}, "wan2"),
        ({"detail": {}, "title": "Appliance went down"}, ""),
    ],
)
def test_the_uplink_comes_from_the_alert_data_then_its_text(fields, iface):
    assert wd.interface_of(_match(**fields)) == iface


async def test_a_down_alert_gets_its_own_uplink_status_not_the_other_uplinks(snapshot):
    got = (await _attach(_match()))["wan"]
    assert got["status"] == "ok" and got["interface"] == "wan1"
    assert _values(got) == {"Status": "active", "IP": "192.0.2.10"}
    assert "198.51.100.7" not in got["text"]


async def test_a_loss_alert_gets_the_newest_bucket_of_its_uplink_only(snapshot):
    got = (await _attach(_match(alert_type="high_packet_loss", title="Packet loss on WAN 1")))["wan"]
    assert _values(got) == {"loss": "2.5 % (to 2026-11-10 07:55 UTC)", "latency": "40.0 ms (to 2026-11-10 07:55 UTC)"}
    assert "9.0" not in got["text"]


async def test_missing_loss_and_latency_read_not_reported_never_zero_or_the_other_uplink(snapshot):
    got = (await _attach(_match(title="High latency on WAN 2")))["wan"]
    assert _values(got) == {"loss": "not reported", "latency": "not reported"}
    assert "40.0" not in got["text"] and " 0" not in got["text"]


async def test_a_failover_alert_says_the_status_and_which_uplink_carries_traffic(snapshot):
    got = (await _attach(_match(alert_type="failover", title="Uplink failover from WAN 1 to WAN 2")))["wan"]
    assert got["interface"] == "wan1"
    assert _values(got)["Status"] == "active"


async def test_a_failed_over_uplink_names_the_one_now_active_as_its_own_labelled_reading(snapshot):
    state = snapshot["body"]
    state["nodes"][0]["sections"][0]["rows"] = [
        ["wan1", "failed", "", "", "", "", ""],
        ["wan2", "active", "198.51.100.7", "", "", "", ""],
    ]
    got = (await _attach(_match(alert_type="failover", title="WAN 1 failover")))["wan"]
    assert _values(got) == {"Status": "failed", "Carrying traffic now": "wan2"}


async def test_a_cellular_gateway_signal_alert_gets_its_signal(snapshot):
    match = _match(MG, "MG21", product_type="cellularGateway", alert_type="weak_signal", title="Weak cellular signal")
    got = (await _attach(match))["wan"]
    assert got["interface"] == "cellular"
    assert _values(got) == {"Signal type": "LTE", "RSRP (dBm)": "-97", "RSRQ (dB)": "-11", "Provider": "ExampleNet"}


async def test_a_signal_the_meraki_read_did_not_give_is_not_reported(snapshot):
    snapshot["body"]["nodes"][4]["sections"][0]["rows"] = [["Status", "active"]]
    match = _match(MG, "MG21", product_type="cellularGateway", title="Weak cellular signal")
    assert set(_values((await _attach(match))["wan"]).values()) == {"not reported"}


async def test_a_teleworker_gateway_is_read_like_an_appliance(snapshot):
    snapshot["body"] = json.loads(json.dumps(snapshot["body"]).replace(MX, "Q2Z3-0001"))
    got = (await _attach(_match("Q2Z3-0001", "Z3", title="WAN 1 is down")))["wan"]
    assert got["status"] == "ok" and _values(got) == {"Status": "active", "IP": "192.0.2.10"}


async def test_an_alert_that_names_no_uplink_shows_no_uplink_readings(snapshot):
    got = (await _attach(_match(title="Internet connectivity lost", alert_type="connectivity")))["wan"]
    assert got["status"] == "no_target" and got["readings"] == []


async def test_an_uplink_the_collection_does_not_hold_is_said_so_without_substitution(snapshot):
    got = (await _attach(_match(title="WAN 3 is down")))["wan"]
    assert got["status"] == "missing" and got["readings"] == [] and "192.0.2.10" not in got["text"]


async def test_a_device_with_no_wan_reading_is_said_so(snapshot):
    got = (await _attach(_match("Q2MX-9999", title="WAN 1 is down")))["wan"]
    assert got["status"] == "no_data"


async def test_a_tunnel_alert_gets_its_named_peer_only(snapshot):
    match = _match(
        alert_type="vpn_connectivity_change", title="VPN tunnel down", detail={"alert_data": {"peerNetworkId": "N_2"}}
    )
    got = (await _attach(match))["wan"]
    assert got["status"] == "ok" and got["peer"] == "N_2"
    assert _values(got)["Tunnel status"] == "unreachable"
    assert "hq-peer" not in got["text"]


async def test_a_peer_listed_in_the_alert_scope_is_found_by_network_id_or_name(snapshot):
    for peer in ({"networkId": "N_2"}, {"name": "Branch Two"}, {"networkName": "branch two"}):
        match = _match(title="VPN tunnel down", detail={"scope": {"peers": [peer]}})
        got = (await _attach(match))["wan"]
        assert got["status"] == "ok", peer
        assert _values(got)["Tunnel status"] == "unreachable"


async def test_the_alerts_own_network_id_is_not_taken_as_a_peer(snapshot):
    match = _match(title="VPN tunnel down", detail={"alert_data": {"networkId": "N_2"}})
    assert (await _attach(match))["wan"]["status"] == "no_target"


async def test_a_tunnel_alert_with_no_peer_named_picks_no_peer(snapshot):
    got = (await _attach(_match(alert_type="vpn_connectivity_change", title="VPN tunnel down")))["wan"]
    assert got["status"] == "no_target" and got["readings"] == []


async def test_a_non_meraki_peer_has_no_loss_and_latency_to_show(snapshot):
    match = _match(title="VPN tunnel down", detail={"alert_data": {"peerName": "hq-peer"}})
    got = (await _attach(match))["wan"]
    assert _values(got)["Loss and latency"].startswith("Meraki reports none")


async def test_an_unknown_peer_is_missing(snapshot):
    got = (await _attach(_match(title="VPN tunnel down", detail={"alert_data": {"peerName": "nowhere"}})))["wan"]
    assert got["status"] == "missing"


async def test_other_products_and_non_wan_alerts_get_nothing(snapshot):
    sw = _match(product_type="switch", device_model="MS225-48", title="WAN 1 is down")
    assert "wan" not in await _attach(sw, _entity(model="MS225-48"))
    assert "wan" not in await _attach(_match(title="Firmware out of date", alert_type="firmware"))


async def test_the_snapshot_is_read_once_per_snapshot_id(snapshot):
    await _attach(_match())
    await _attach(_match(title="WAN 2 is down"))
    assert snapshot["loads"] == [7]


async def test_an_unreadable_snapshot_leaves_the_evidence_without_diagnostics(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(diag.db, "list_meraki_snapshots", boom, raising=False)
    got = (await _attach(_match()))["wan"]
    assert got["status"] == "no_data"


async def test_an_old_snapshot_without_metric_samples_or_signal_rows_still_reads(snapshot):
    for edge in snapshot["body"]["edges"]:
        edge.pop("metric_samples", None)
    got = (await _attach(_match(title="Packet loss on WAN 1")))["wan"]
    assert _values(got) == {"loss": "not reported", "latency": "not reported"}


def test_a_collected_snapshot_carries_the_cellular_signal_and_loss_the_diagnosis_reads():
    from netcontrol.integrations.meraki.normalize import build_snapshot
    from netcontrol.integrations.meraki.sample import build_sample_raw

    raw = build_sample_raw()
    serial = raw["org"]["uplink_statuses"][0]["serial"]
    raw["org"]["uplink_statuses"][0]["uplinks"].append(
        {
            "interface": "cellular",
            "status": "ready",
            "ip": "192.0.2.50",
            "provider": "ExampleNet",
            "signalType": "4G",
            "connectionType": "lte",
            "signalStat": {"rsrp": "-101", "rsrq": "-12"},
        }
    )
    view = wd.parse_snapshot(build_snapshot(raw))[serial.upper()]
    rows = view["wan"]["cellular"]["rows"]
    assert rows["RSRP (dBm)"] == "-101" and rows["RSRQ (dB)"] == "-12" and rows["Connection type"] == "lte"
    got = wd.diagnosis(_match(title="Weak cellular signal"), view, OBSERVED)
    assert got["status"] == "ok" and _values(got)["RSRP (dBm)"] == "-101"
    # A wired uplink never shows the cellular signal.
    wired = wd.diagnosis(_match(title="Weak signal on WAN 1"), view, OBSERVED)
    assert "RSRP (dBm)" not in _values(wired)
    # The loss and latency come from the same collection: the sample's own uplink windows.
    loss = wd.diagnosis(_match(title="Packet loss on WAN 2"), view, OBSERVED)
    assert loss["status"] == "ok" and loss["interface"] == "wan2"
    assert _values(loss)["loss"].startswith("0.8 %") and _values(loss)["latency"].startswith("22.4 ms")
    latency = wd.diagnosis(_match(title="High latency on WAN 1"), view, OBSERVED)
    assert latency["status"] == "ok" and _values(latency)["latency"].startswith("13.4 ms")
    assert "not reported" not in _values(latency)["latency"]


@pytest.mark.parametrize("name", ["hq-wan2-mx", "store-LTE-mx", "edge-cellular-1", "MX WAN1 edge"])
async def test_a_device_name_in_the_message_never_names_the_uplink(snapshot, name):
    title = "Uplink status changed"
    got = (await _attach(_match(title=title, alert_type="uplink_status", message=f"{title} ({name})")))["wan"]
    assert got["status"] == "no_target" and got["interface"] == "" and got["readings"] == []


@pytest.mark.parametrize("name", ["hq-wan2-mx", "store-LTE-mx", "MX WAN1 edge"])
async def test_a_non_wan_alert_with_a_wan_word_in_the_device_name_gets_nothing(snapshot, name):
    title = "Settings changed"
    match = _match(title=title, alert_type="settings_changed", message=f"{title} ({name})")
    assert "wan" not in await _attach(match)


async def test_a_multi_device_alert_reads_the_viewed_devices_own_uplink(snapshot):
    scope = {"devices": [{"serial": MG, "interface": "wan2"}, {"serial": MX, "interface": "wan1"}]}
    match = _match(serial=MG, detail={"scope": scope}, title="Uplink down")
    got = (await _attach(match, _entity(MX, "MX68")))["wan"]
    assert got["serial"] == MX and got["interface"] == "wan1"
    first = (await _attach(match, _entity(MG, "MX68")))["wan"]
    assert first["serial"] == MG and first["interface"] == "wan2"
    assert got["text"].startswith(f"On {MX}: ") and "device" in got
    assert not first["text"].startswith("On ") and "device" not in first


async def test_a_multi_device_alert_names_the_viewed_device_by_its_name(snapshot):
    scope = {"devices": [{"serial": MG, "name": "edge-a"}, {"serial": MX, "name": "edge-b", "interface": "wan1"}]}
    got = (await _attach(_match(serial=MG, detail={"scope": scope}), _entity(MX, "MX68")))["wan"]
    assert got["text"].startswith(f"On edge-b ({MX}): Uplink wan1")


async def test_a_viewed_device_not_in_the_alerts_list_keeps_the_alerts_own_device(snapshot):
    scope = {"devices": [{"serial": MG, "interface": "wan2"}, {"serial": "Q2MX-0009", "interface": "wan1"}]}
    got = (await _attach(_match(serial=MG, detail={"scope": scope}), _entity(MX, "MX68")))["wan"]
    assert got["serial"] == MG
