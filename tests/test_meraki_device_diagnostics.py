"""Camera and generic diagnostics of a Meraki alert (invented data only).

Only what the Meraki alert carries is shown; links and secrets are left out;
a missing value reads as not reported; an unknown product type gets the
generic fallback and is never taken for a known family. DB-free (run with
``--noconftest``).
"""

from __future__ import annotations

import asyncio

import netcontrol.routes.meraki_device_diagnostics as diag
from netcontrol.integrations.meraki import device_diagnostics as dd

SERIAL = "Q2MV-0001"
CAM = {"entity_type": "device", "entity_id": f"d:{SERIAL}", "model": "MV12", "meta": {"kind": "camera"}}


def _match(alert_data=None, resources=None, **fields) -> dict:
    match = {
        "alert_type": "camera_offline",
        "title": "Camera went offline",
        "product_type": "camera",
        "device_serial": SERIAL,
        "device_name": "lobby-cam",
        "device_model": "MV12",
        "status": "open",
        "detail": {"alert_data": alert_data, "resources": resources or []},
    }
    match.update(fields)
    return match


def test_a_camera_incident_shows_what_the_alert_carries():
    match = _match(
        {"zone": "Entrance", "motion": True, "snapshotUrl": "https://example.com/s?token=x", "apiKey": "abc"},
        [{"serial": SERIAL, "model": "MV12", "lanIp": "192.0.2.10", "mac": "00:11:22:33:44:55"}],
    )
    out = dd.diagnosis(match, SERIAL, dd.family_of(match, CAM))
    assert out["status"] == "ok" and out["family"] == "camera"
    labels = {r["label"]: r["value"] for r in out["readings"]}
    assert labels["Model"] == "MV12" and labels["LAN address"] == "192.0.2.10"
    assert labels["Zone"] == "Entrance" and labels["Motion"] == "yes"
    assert "snapshot" not in " ".join(labels).lower() and "api" not in " ".join(labels).lower()
    assert "example.com" not in out["text"] and "abc" not in out["text"]
    assert out["text"].startswith("lobby-cam (Q2MV-0001) (camera): ")


def test_a_webhook_device_row_shows_its_mac_and_model():
    row = {"deviceSerial": SERIAL.lower(), "deviceModel": "MV72", "deviceMac": "00:11:22:33:44:66"}
    out = dd.diagnosis(_match({"zone": "Dock"}, [row]), SERIAL, "camera")
    labels = {r["label"]: r["value"] for r in out["readings"]}
    assert labels["MAC address"] == "00:11:22:33:44:66" and labels["Model"] == "MV72"


def test_an_assurance_device_row_shows_its_mac():
    row = {"serial": SERIAL, "mac": "00:11:22:33:44:77"}
    out = dd.diagnosis(_match(None, [row]), SERIAL, "camera")
    assert {r["label"]: r["value"] for r in out["readings"]}["MAC address"] == "00:11:22:33:44:77"


def test_a_camera_alert_with_nothing_more_says_so_and_never_zero():
    out = dd.diagnosis(_match(None), SERIAL, "camera")
    assert out["status"] == "no_detail" and out["readings"][0]["value"] == "MV12"
    assert "nothing about what happened" in out["text"] and "0" not in [r["value"] for r in out["readings"]]


def test_generic_fallback_for_a_type_plexus_does_not_know():
    match = _match({"reason": "No heartbeat"}, product_type="spaceGateway", device_model="XG1", alert_type="x")
    entity = {"entity_type": "device", "entity_id": f"d:{SERIAL}", "model": "XG1"}
    assert dd.wants_device(match, entity) and dd.family_of(match, entity) == "other"
    out = dd.diagnosis(match, SERIAL, "other")
    assert out["status"] == "ok" and {"label": "Product type", "value": "spaceGateway"} in out["readings"]
    assert "Reason No heartbeat" in out["text"] and "device of type spaceGateway" in out["text"]


def test_families_with_their_own_diagnostics_are_left_alone():
    for product, model in (("switch", "MS120"), ("wireless", "MR46"), ("sensor", "MT10"), ("appliance", "MX68")):
        assert not dd.wants_device(_match(product_type=product, device_model=model), {"model": model})


def test_readings_are_bounded_to_the_cap():
    data = {f"k{i}": i for i in range(20)}
    out = dd.diagnosis(_match(data), SERIAL, "camera")
    assert len(out["readings"]) == dd.MAX_READINGS


def test_a_nested_value_is_flattened_and_one_too_deep_is_dropped():
    data = {"outer": {"inner": "v", "deep": {"leaf": "kept", "x": {"y": "z"}}}}
    out = dd.diagnosis(_match(data), SERIAL, "camera")
    labels = {r["label"]: r["value"] for r in out["readings"]}
    assert labels["Outer inner"] == "v" and labels["Outer deep leaf"] == "kept"
    assert "z" not in labels.values() and not any("x" == k.split()[-1] for k in labels)


def test_a_link_value_under_a_plain_key_is_left_out_on_its_own():
    data = {
        "zone": "Dock",
        "clipUrl": "https://example.com/clip/1",
        "page": "ftp://example.com/p",
        "message": "Motion, snapshot at https://example.com/snap?x=1",
    }
    out = dd.diagnosis(_match(data), SERIAL, "camera")
    labels = {r["label"]: r["value"] for r in out["readings"]}
    assert labels["Zone"] == "Dock"
    assert [v.count("example.com") for v in (*labels.values(), out["text"])] == [0] * (len(labels) + 1)


def test_attach_adds_device_only_to_camera_matches_and_never_raises():
    result = {"matches": [_match(), _match(product_type="switch", device_model="MS120")]}
    out = asyncio.run(diag.attach(CAM, result, 1))
    assert out["matches"][0]["device"]["family"] == "camera" and "device" not in out["matches"][1]
    assert asyncio.run(diag.attach(CAM, {"matches": [None]}, 1)) == {"matches": [None]}
