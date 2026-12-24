"""Sensor diagnostics of a Meraki MT alert (invented data only).

The reading, unit, threshold and time come only from the Meraki alert; a
threshold is never inferred; an offline sensor shows no reading; a resolved
or old reading is marked stale. DB-free (run with ``--noconftest``).
"""

from __future__ import annotations

from datetime import UTC, datetime

import netcontrol.routes.meraki_sensor_diagnostics as diag
import pytest
from netcontrol.integrations.meraki import sensor_diagnostics as sd

SERIAL = "Q3MT-0001"
TS = 1_780_000_000  # 2026-05-28 20:26:40 UTC
TS_TEXT = "2026-05-28 20:26:40"
ENTITY = {"entity_type": "device", "entity_id": f"d:{SERIAL}", "model": "MT10", "meta": {"kind": "sensor"}}


def _match(alert_data=None, **fields) -> dict:
    match = {
        "alert_type": "sensor_alert",
        "title": "Sensor change detected",
        "message": "",
        "condition": "",
        "product_type": "sensor",
        "device_serial": SERIAL,
        "device_name": "cold-room-1",
        "device_model": "MT10",
        "status": "open",
        "started_at": "2026-05-28 20:27:00",
        "last_seen": "2026-05-28 20:28:00",
        "detail": {"alert_data": alert_data} if alert_data is not None else {},
    }
    match.update(fields)
    return match


def _temp_data(**trigger) -> dict:
    return {
        "trigger": {"ts": TS, "type": "temperature", "temperature": {"celsius": 31.5, "fahrenheit": 88.7}, **trigger},
        "conditions": [{"type": "temperature", "unit": "celsius", "direction": ">", "threshold": 30, "duration": 60}],
    }


def test_a_threshold_alert_names_sensor_reading_unit_threshold_and_time():
    out = sd.diagnosis(_match(_temp_data()), SERIAL)
    assert out["status"] == "ok" and out["metric"] == "temperature"
    assert out["reading"] == {"value": 31.5, "unit": "°C", "text": ""}
    assert out["threshold"] == {"value": 30.0, "unit": "°C", "direction": ">", "duration_seconds": 60}
    assert out["observed_at"] == TS_TEXT and out["stale"] is False
    assert out["sensor_name"] == "cold-room-1"
    assert out["text"].startswith("cold-room-1 (Q3MT-0001): temperature 31.5°C; observed 2026-05-28 20:26:40 UTC")
    assert "threshold > 30°C for 60 s" in out["text"]


def test_a_threshold_is_never_inferred():
    data = _temp_data()
    del data["conditions"]
    out = sd.diagnosis(_match(data), SERIAL)
    assert out["threshold"] is None and "threshold not reported" in out["text"]
    # A condition about another metric is not borrowed.
    data["conditions"] = [{"type": "humidity", "unit": "percent", "threshold": 80}]
    assert sd.diagnosis(_match(data), SERIAL)["threshold"] is None


def test_an_offline_sensor_shows_no_reading_even_if_the_alert_holds_one():
    match = _match(_temp_data(), alert_type="sensor_offline", title="Sensor went offline")
    out = sd.diagnosis(match, SERIAL)
    assert out["status"] == "offline" and out["reading"] is None and out["threshold"] is None
    assert "offline since 2026-05-28 20:27:00 UTC" in out["text"] and "31.5" not in out["text"]


def test_an_alert_without_a_reading_says_so_and_never_shows_zero():
    out = sd.diagnosis(_match({"trigger": {"ts": TS, "type": "humidity"}}), SERIAL)
    assert out["status"] == "no_reading" and out["reading"] is None
    out = sd.diagnosis(_match(), SERIAL)  # no alert data at all
    assert out["status"] == "no_reading" and "0" not in out["text"].replace("Q3MT-0001", "")


@pytest.fixture(autouse=True)
def _viewed_just_after_the_last_sighting(monkeypatch):
    monkeypatch.setattr(sd, "_now", lambda: datetime(2026, 5, 28, 20, 29, tzinfo=UTC))


def test_an_open_alert_viewed_hours_later_marks_its_reading_out_of_date(monkeypatch):
    monkeypatch.setattr(sd, "_now", lambda: datetime(2026, 5, 29, 4, 0, tzinfo=UTC))
    out = sd.diagnosis(_match(_temp_data()), SERIAL)
    assert out["stale"] is True and "may be out of date" in out["text"]


@pytest.mark.parametrize(
    ("fields", "stale"),
    [
        ({}, False),
        ({"status": "resolved"}, True),
        ({"last_seen": "2026-05-28 22:30:00"}, True),  # reading is over an hour older than the last sighting
    ],
)
def test_an_old_or_resolved_reading_is_marked_out_of_date(fields, stale):
    out = sd.diagnosis(_match(_temp_data(), **fields), SERIAL)
    assert out["stale"] is stale and ("may be out of date" in out["text"]) is stale


def test_a_reading_without_a_time_is_stale_and_says_the_time_is_not_reported():
    data = _temp_data()
    del data["trigger"]["ts"]
    out = sd.diagnosis(_match(data), SERIAL)
    assert out["observed_at"] == "" and out["stale"] is True and "observation time not reported" in out["text"]


def test_trigger_data_list_water_and_iso_time():
    data = {"triggerData": [{"trigger": {"ts": "2026-05-28T20:26:40Z", "type": "water", "water": {"present": True}}}]}
    out = sd.diagnosis(_match(data, title="Water detected"), SERIAL)
    assert out["status"] == "ok" and out["reading"]["text"] == "water detected" and out["observed_at"] == TS_TEXT


def test_humidity_in_percent_and_a_plain_sensor_value():
    data = {"trigger": {"ts": TS, "type": "humidity", "humidity": {"relativePercentage": 91}}}
    assert sd.diagnosis(_match(data), SERIAL)["reading"]["unit"] == "%"
    data = {
        "trigger": {"ts": TS, "type": "co2", "sensorValue": 1200},
        "conditions": [{"type": "co2", "threshold": 1000}],
    }
    out = sd.diagnosis(_match(data), SERIAL)
    assert out["reading"]["value"] == 1200.0 and out["threshold"]["value"] == 1000.0


@pytest.mark.asyncio
async def test_attach_adds_sensor_only_to_a_sensor_match():
    sensor, other = _match(_temp_data()), _match(_temp_data(), product_type="wireless", device_model="MR46")
    result = await diag.attach(ENTITY | {"model": ""}, {"matches": [sensor, other]}, 1)
    assert result["matches"][0]["sensor"]["status"] == "ok"
    assert "sensor" not in result["matches"][1]


@pytest.mark.asyncio
async def test_attach_never_raises_on_odd_data():
    result = await diag.attach(ENTITY, {"matches": [_match({"trigger": "x", "conditions": 5}), {"detail": 3}]}, 1)
    assert result["matches"][0]["sensor"]["status"] == "no_reading"


def test_a_nested_profile_threshold_is_read():
    data = _temp_data()
    data["conditions"] = [
        {"metric": "temperature", "threshold": {"temperature": {"celsius": 30}}, "direction": ">", "duration": 60}
    ]
    out = sd.diagnosis(_match(data), SERIAL)
    assert out["threshold"] == {"value": 30.0, "unit": "°C", "direction": ">", "duration_seconds": 60}
    assert "threshold > 30°C for 60 s" in out["text"]


def test_a_reading_with_no_unit_does_not_borrow_the_condition_unit():
    data = {
        "trigger": {"ts": TS, "type": "temperature", "sensorValue": 88},
        "conditions": [{"type": "temperature", "unit": "celsius", "threshold": 30}],
    }
    out = sd.diagnosis(_match(data), SERIAL)
    assert out["reading"]["unit"] == "" and out["threshold"]["unit"] == "°C"
    assert "temperature 88;" in out["text"] and "threshold 30°C" in out["text"]


def test_the_newest_trigger_with_a_reading_is_shown_not_the_first():
    older = {"ts": TS, "type": "temperature", "temperature": {"celsius": 25.0}}
    newer = {"ts": TS, "type": "humidity", "humidity": {"relativePercentage": 71}}
    data = {"triggerData": [{"trigger": older}, {"trigger": newer}]}
    out = sd.diagnosis(_match(data), SERIAL)
    assert out["metric"] == "humidity" and out["reading"]["value"] == 71 and out["reading"]["unit"] == "%"


def test_a_newest_trigger_without_a_reading_falls_back_to_the_one_before():
    older = {"ts": TS, "type": "temperature", "temperature": {"celsius": 25.0}}
    data = {"triggerData": [{"trigger": older}, {"trigger": {"ts": TS, "type": "temperature"}}]}
    out = sd.diagnosis(_match(data), SERIAL)
    assert out["status"] == "ok" and out["reading"]["value"] == 25.0
