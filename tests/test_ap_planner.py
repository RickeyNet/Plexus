"""AP planner: floor geometry, Meraki floor plan parsing and the image
download guard, the import (from the bundled demo organization, no network),
and every /api/geo/floors/{id}/aps and /api/geo/meraki route."""

from __future__ import annotations

import asyncio
import importlib
import math
import ssl
import time

import httpx
import netcontrol.app as app_module
import pytest
import routes.database as db_module
from netcontrol import ap_planner
from netcontrol.floor_geometry import (
    apply_similarity,
    fit_similarity,
    latlng_to_pct,
    parse_corners,
    pct_to_latlng,
    valid_latlng,
)
from netcontrol.integrations.meraki import floor_plans, sample
from netcontrol.integrations.meraki.client import MerakiApiError
from netcontrol.routes import geo_aps as geo_aps_routes, notification_channels
from routes.db import geo_aps as geo_aps_db

import pg_raw
from mcp_helpers import admin_client, scope_rule_client, user_client
from query_counter import statements_counted

# An invented building at an invented spot: 60 m by 30 m, its top edge
# turned 30 degrees counter-clockwise from east.
_CENTER = (40.0, -100.0)


def _corners(width_m=60.0, height_m=30.0, rotation=30.0, center=_CENTER):
    lat0, lng0 = center
    theta = math.radians(rotation)
    across = (math.cos(theta), math.sin(theta))
    down = (math.sin(theta), -math.cos(theta))
    r = 6_371_008.8

    def at(fx, fy):
        east = fx * width_m * across[0] + fy * height_m * down[0]
        north = fx * width_m * across[1] + fy * height_m * down[1]
        return {
            "lat": lat0 + math.degrees(north / r),
            "lng": lng0 + math.degrees(east / (r * math.cos(math.radians(lat0)))),
        }

    return {
        "top_left": at(-0.5, -0.5),
        "top_right": at(0.5, -0.5),
        "bottom_left": at(-0.5, 0.5),
        "bottom_right": at(0.5, 0.5),
    }


# ── Geometry ──────────────────────────────────────────────────────────────────


def test_valid_latlng_refuses_missing_and_zero_positions():
    assert valid_latlng(40.0, -100.0) == (40.0, -100.0)
    assert valid_latlng("40.5", "-100") == (40.5, -100.0)
    assert valid_latlng(None, -100) is None
    assert valid_latlng(0, 0) is None
    assert valid_latlng("north", 1) is None
    assert valid_latlng(91, 0) is None
    assert valid_latlng(float("nan"), 1) is None


def test_parse_corners_takes_a_dict_or_json_text():
    corners = _corners()
    assert parse_corners(corners) is not None
    import json

    assert parse_corners(json.dumps(corners)) == parse_corners(corners)
    assert parse_corners({**corners, "top_left": {"lat": 0, "lng": 0}}) is None
    assert parse_corners("not json") is None
    assert parse_corners(None) is None


@pytest.mark.parametrize("rotation", [0.0, 30.0, -75.0, 180.0])
def test_latlng_to_pct_round_trips_through_rotated_corners(rotation):
    corners = _corners(rotation=rotation)
    for x, y in [(0.0, 0.0), (1.0, 1.0), (0.25, 0.75), (0.5, 0.5), (0.9, 0.1)]:
        lat, lng = pct_to_latlng(x, y, corners)
        got = latlng_to_pct(lat, lng, corners)
        assert got is not None
        assert got[0] == pytest.approx(x, abs=1e-6)
        assert got[1] == pytest.approx(y, abs=1e-6)


def test_latlng_to_pct_clamps_near_the_edge_and_refuses_far_outside():
    corners = _corners()
    near = pct_to_latlng(1.03, -0.02, corners)
    assert latlng_to_pct(*near, corners) == pytest.approx((1.0, 0.0))
    far = pct_to_latlng(1.2, 0.5, corners)
    assert latlng_to_pct(*far, corners) is None
    assert latlng_to_pct(None, None, corners) is None
    assert latlng_to_pct(40.0, -100.0, None) is None


def test_fit_similarity_recovers_the_corners_mapping_from_two_anchors():
    corners = _corners(rotation=30.0)
    # A 1200 x 600 px drawing of the 60 m x 30 m floor: 20 px a meter.
    anchors = []
    for x, y in [(0.1, 0.2), (0.8, 0.9)]:
        lat, lng = pct_to_latlng(x, y, corners)
        anchors.append((lat, lng, x, y))
    fit = fit_similarity(anchors, 1200, 600)
    assert fit is not None and fit.anchors == 2
    assert fit.meters_per_pixel == pytest.approx(0.05, rel=1e-3)
    for x, y in [(0.5, 0.5), (0.95, 0.05), (0.0, 1.0)]:
        lat, lng = pct_to_latlng(x, y, corners)
        got = apply_similarity(fit, lat, lng)
        assert got == pytest.approx((x, y), abs=1e-4)


def test_fit_similarity_least_squares_with_noisy_anchors():
    corners = _corners(rotation=-10.0)
    anchors = []
    for i, (x, y) in enumerate([(0.1, 0.1), (0.9, 0.15), (0.5, 0.9), (0.2, 0.7)]):
        lat, lng = pct_to_latlng(x, y, corners)
        jitter = 0.003 if i % 2 else -0.003
        anchors.append((lat, lng, x + jitter, y - jitter))
    fit = fit_similarity(anchors, 1200, 600)
    assert fit is not None and fit.anchors == 4
    lat, lng = pct_to_latlng(0.5, 0.5, corners)
    assert apply_similarity(fit, lat, lng) == pytest.approx((0.5, 0.5), abs=0.01)


def test_fit_similarity_needs_the_image_aspect():
    """The pixel size, not only the percentages, decides the scale per axis."""
    corners = _corners(rotation=0.0)
    anchors = [(*pct_to_latlng(x, y, corners), x, y) for x, y in [(0.1, 0.5), (0.9, 0.5)]]
    right = fit_similarity(anchors, 1200, 600)
    wrong = fit_similarity(anchors, 1200, 1200)
    lat, lng = pct_to_latlng(0.5, 0.1, corners)
    assert apply_similarity(right, lat, lng) == pytest.approx((0.5, 0.1), abs=1e-4)
    assert apply_similarity(wrong, lat, lng)[1] != pytest.approx(0.1, abs=1e-2)


def test_fit_similarity_refuses_too_few_or_degenerate_anchors():
    corners = _corners()
    lat, lng = pct_to_latlng(0.5, 0.5, corners)
    assert fit_similarity([], 100, 100) is None
    assert fit_similarity([(lat, lng, 0.5, 0.5)], 100, 100) is None
    # Two anchors at one GPS position, or at one image point.
    assert fit_similarity([(lat, lng, 0.1, 0.1), (lat, lng, 0.9, 0.9)], 100, 100) is None
    other = pct_to_latlng(0.9, 0.9, corners)
    assert fit_similarity([(lat, lng, 0.5, 0.5), (*other, 0.5, 0.5)], 100, 100) is None
    # No image size.
    assert fit_similarity([(lat, lng, 0.5, 0.5), (*other, 0.9, 0.9)], 0, 100) is None
    # Invalid positions do not count.
    assert fit_similarity([(lat, lng, 0.5, 0.5), (0, 0, 0.9, 0.9)], 100, 100) is None


# ── Meraki parsing ────────────────────────────────────────────────────────────


def test_band_key_and_number_parse_vendor_forms():
    assert floor_plans.band_key("2.4 GHz") == "2.4"
    assert floor_plans.band_key(5) == "5"
    assert floor_plans.band_key("6") == "6"
    assert floor_plans.band_key("60 GHz") is None
    assert floor_plans.band_key(None) is None
    assert floor_plans.number("18 dBm") == 18.0
    assert floor_plans.number("80 MHz") == 80.0
    assert floor_plans.number(True) is None
    assert floor_plans.number("auto") is None


def test_parse_wireless_status_groups_ssids_per_band():
    body = {
        "basicServiceSets": [
            {
                "ssidName": "Guest",
                "band": "2.4 GHz",
                "enabled": True,
                "broadcasting": True,
                "channel": 6,
                "channelWidth": "20 MHz",
                "power": "18 dBm",
            },
            {
                "ssidName": "Corp",
                "band": "2.4 GHz",
                "enabled": True,
                "broadcasting": True,
                "channel": 6,
                "channelWidth": "20 MHz",
                "power": "18 dBm",
            },
            {
                "ssidName": "Corp",
                "band": "5 GHz",
                "enabled": True,
                "broadcasting": True,
                "channel": "149",
                "channelWidth": "80 MHz",
                "power": "21 dBm",
            },
            {"ssidName": "Corp", "band": "6 GHz", "enabled": False, "broadcasting": False, "channel": None},
            {"ssidName": "Bad", "band": "60 GHz", "channel": 2},
            "junk",
        ]
    }
    radios = floor_plans.parse_wireless_status(body)
    assert radios == [
        {"band": "2.4", "enabled": True, "channel": 6, "width_mhz": 20, "power_dbm": 18.0},
        {"band": "5", "enabled": True, "channel": 149, "width_mhz": 80, "power_dbm": 21.0},
        {"band": "6", "enabled": False, "channel": None, "width_mhz": None, "power_dbm": None},
    ]
    assert floor_plans.parse_wireless_status(None) == []
    assert floor_plans.parse_wireless_status({"basicServiceSets": "x"}) == []


def test_parse_radio_statuses_reads_pages_and_rows():
    pages = [
        {
            "items": [
                {
                    "serial": "q2xx-aaaa-0001",
                    "radios": [
                        {
                            "band": "5",
                            "channel": {"value": 36, "width": 40},
                            "power": {"transmit": None, "eirp": {"transmit": 20}},
                            "status": "UP",
                        },
                        {
                            "band": "2.4",
                            "channel": {"value": 11, "width": 20},
                            "power": {"transmit": 12},
                            "status": "DOWN_ADMIN",
                        },
                        {"band": "x"},
                        "junk",
                    ],
                },
                {"serial": "", "radios": []},
            ]
        }
    ]
    assert floor_plans.parse_radio_statuses(pages) == {
        "Q2XX-AAAA-0001": [
            {"band": "2.4", "enabled": False, "channel": 11, "width_mhz": 20, "power_dbm": 12.0},
            {"band": "5", "enabled": True, "channel": 36, "width_mhz": 40, "power_dbm": 20.0},
        ]
    }
    assert floor_plans.parse_radio_statuses(None) == {}


def test_parse_radio_overrides_names_the_bands_turned_off():
    pages = [
        {
            "items": [
                {
                    "serial": "q2xx-aaaa-0001",
                    "radios": [
                        {"enabled": False, "index": "0", "band": "2.4", "targetPower": -1},
                        {"enabled": True, "index": "1", "band": "5", "channel": 149},
                        "junk",
                    ],
                },
                # Two 5 GHz radios, one of them off: the band is on.
                {
                    "serial": "Q2XX-AAAA-0002",
                    "radios": [{"enabled": False, "band": "5"}, {"enabled": True, "band": "5"}],
                },
                # No word on whether the radio is on: not off.
                {"serial": "Q2XX-AAAA-0003", "radios": [{"band": "2.4", "channel": 1}]},
                {"serial": "", "radios": [{"enabled": False, "band": "5"}]},
            ]
        }
    ]
    assert floor_plans.parse_radio_overrides(pages) == {"Q2XX-AAAA-0001": frozenset({"2.4"})}
    assert floor_plans.parse_radio_overrides(None) == {}


_RADIO_24 = {"band": "2.4", "enabled": True, "channel": 6, "width_mhz": 20, "power_dbm": 16.0}
_RADIO_24_OFF = {**_RADIO_24, "enabled": False}
# As a reading has it when an override of the AP turned the radio off.
_RADIO_24_SET_OFF = {**_RADIO_24_OFF, "set_off": True}
_RADIO_5 = {"band": "5", "enabled": True, "channel": 36, "width_mhz": 40, "power_dbm": 18.0}
_RADIO_6_UNSET = {"band": "6", "enabled": False, "channel": None, "width_mhz": None, "power_dbm": None}


def test_apply_radio_overrides_turns_the_band_off_in_the_reading():
    radios = {"AP-1": [_RADIO_24, _RADIO_5], "AP-2": [_RADIO_5], "AP-3": [_RADIO_24]}
    off = {"AP-1": frozenset({"2.4"}), "AP-2": frozenset({"2.4"}), "AP-9": frozenset({"5"})}
    assert floor_plans.apply_radio_overrides(radios, off) == {
        # It keeps the channel and power Meraki still reports for it.
        "AP-1": [_RADIO_24_SET_OFF, _RADIO_5],
        "AP-2": [{**_RADIO_24_SET_OFF, "channel": None, "width_mhz": None, "power_dbm": None}, _RADIO_5],
        "AP-3": [_RADIO_24],
    }
    assert radios["AP-1"][0]["enabled"] is True  # the reading given is not changed


def test_keep_set_off_holds_a_radio_turned_off_until_the_overrides_are_read():
    read = [_RADIO_24, _RADIO_5]
    assert floor_plans.keep_set_off(read, [_RADIO_24_SET_OFF, _RADIO_5]) == [_RADIO_24_SET_OFF, _RADIO_5]
    # Off by the status read alone (an AP that was offline): the new status counts.
    assert floor_plans.keep_set_off(read, [_RADIO_24_OFF, _RADIO_5]) == read
    assert floor_plans.keep_set_off(read, None) == read
    # Off by the RF profile: only a run that could not read the profiles keeps it so.
    by_profile = {**_RADIO_24_OFF, "profile_off": True}
    assert floor_plans.keep_set_off(read, [by_profile]) == read
    assert floor_plans.keep_set_off(read, [by_profile], ("profile_off",)) == [by_profile, _RADIO_5]
    assert floor_plans.keep_set_off(read, [_RADIO_24_SET_OFF], ("profile_off",)) == read


def test_a_band_the_rf_profile_turns_off_is_off_in_the_reading():
    radios = {"AP-1": [_RADIO_24, _RADIO_5], "AP-2": [_RADIO_24, _RADIO_5]}
    profile_off = {"AP-1": frozenset({"2.4", "6"})}
    by_profile = {**_RADIO_24_OFF, "profile_off": True}
    # No 6 GHz row: a profile leaves out the bands the AP has no radio for too.
    assert floor_plans.apply_radio_overrides(radios, {}, profile_off) == {
        "AP-1": [by_profile, _RADIO_5],
        "AP-2": [_RADIO_24, _RADIO_5],
    }
    assert floor_plans.apply_radio_overrides(radios, {"AP-1": frozenset({"2.4"})}, profile_off)["AP-1"] == [
        {**by_profile, "set_off": True},
        _RADIO_5,
    ]


@pytest.mark.parametrize(
    ("planned", "previous", "observed", "expected"),
    [
        # Never changed in Plexus: off in Meraki, off in the plan.
        ([_RADIO_24, _RADIO_5], [_RADIO_24, _RADIO_5], [_RADIO_24_OFF, _RADIO_5], [_RADIO_24_OFF, _RADIO_5]),
        # Saved unchanged from the editor: a whole number, a row per band.
        (
            [{**_RADIO_24, "power_dbm": 16}, _RADIO_5, _RADIO_6_UNSET],
            [_RADIO_24, _RADIO_5],
            [_RADIO_24_OFF, _RADIO_5],
            [_RADIO_24_OFF, _RADIO_5, _RADIO_6_UNSET],
        ),
        # Planned otherwise by a person: it stays.
        ([{**_RADIO_24, "channel": 11}, _RADIO_5], [_RADIO_24, _RADIO_5], [_RADIO_24_OFF, _RADIO_5], None),
        ([{**_RADIO_24, "power_dbm": 0}], [_RADIO_24], [_RADIO_24_OFF], None),
        # Nothing new in the reading.
        ([_RADIO_24], [_RADIO_24], [_RADIO_24], None),
        # The first reading of an AP imported without its radios.
        ([], [], [_RADIO_24], [_RADIO_24]),
        (None, None, [_RADIO_24], [_RADIO_24]),
        # Planned by hand before any reading: it stays.
        ([{**_RADIO_24, "channel": 1}], [], [_RADIO_24], None),
        # Off on both sides, whatever channel each carries; turned on in Meraki.
        ([{**_RADIO_24_OFF, "channel": 1}], [_RADIO_24_OFF], [_RADIO_24], [_RADIO_24]),
        # A band the new reading lacks stays as planned.
        (
            [_RADIO_24, _RADIO_5],
            [_RADIO_24, _RADIO_5],
            [{**_RADIO_5, "channel": 44}],
            [_RADIO_24, {**_RADIO_5, "channel": 44}],
        ),
    ],
)
def test_follow_observed(planned, previous, observed, expected):
    assert ap_planner.follow_observed(planned, previous, observed) == expected


def test_parse_radio_settings_and_rf_assignments():
    settings = floor_plans.parse_radio_settings(
        {
            "serial": "Q2XX-AAAA-0001",
            "rfProfileId": "1234",
            "twoFourGhzSettings": {"channel": 11, "targetPower": 21},
            "fiveGhzSettings": {"channel": None, "channelWidth": 0, "targetPower": None},
        }
    )
    assert settings["rf_profile_id"] == "1234"
    assert settings["radios"][0]["channel"] == 11 and settings["radios"][0]["power_dbm"] == 21.0
    assert settings["radios"][1]["auto_channel"] and settings["radios"][1]["width_mhz"] is None
    assert floor_plans.parse_radio_settings("x") == {"rf_profile_id": "", "radios": []}
    assignments = [
        {
            "items": [
                {"serial": "q2xx-aaaa-0001", "rfProfile": {"id": "7", "name": "Office"}},
                {"serial": "Q2XX-AAAA-0002", "rfProfile": {"id": "8"}},
                {"serial": "Q2XX-AAAA-0003"},
            ]
        }
    ]
    assert floor_plans.parse_rf_profile_assignments(assignments) == {
        "Q2XX-AAAA-0001": "Office",
        "Q2XX-AAAA-0002": "8",
    }


def test_network_data_keeps_this_networks_access_points():
    corners = _corners()
    raw = {
        "network": {"id": "N_1", "name": "Example Office"},
        "floor_plans": [
            {
                "floorPlanId": "fp2",
                "name": "Second",
                "floorNumber": "2",
                "width": "50",
                "height": 0,
                "topLeftCorner": corners["top_left"],
                "topRightCorner": corners["top_right"],
                "bottomLeftCorner": corners["bottom_left"],
                "bottomRightCorner": {"lat": "x"},
                "devices": [
                    {"serial": "Q2XX-AAAA-0003", "name": "Only on plan", "model": "CW9166", "lat": 40.0, "lng": -100.0}
                ],
            },
            {
                "floorPlanId": "fp1",
                "name": "First",
                "floorNumber": 1,
                "devices": [
                    {"serial": "Q2XX-AAAA-0001", "lat": 40.0001, "lng": -100.0001},
                    {"serial": "Q2XX-AAAA-0009", "model": "MS120-8"},
                ],
            },
            {"name": "no id"},
        ],
        "devices": [
            {
                "serial": "Q2XX-AAAA-0001",
                "name": "AP one",
                "model": "MR46",
                "productType": "wireless",
                "networkId": "N_1",
                "lat": 0,
                "lng": 0,
                "mac": "E0:55:3D:00:00:01",
            },
            {
                "serial": "Q2XX-AAAA-0002",
                "name": "AP two",
                "model": "MR36",
                "productType": "wireless",
                "networkId": "N_1",
            },
            {
                "serial": "Q2XX-AAAA-0004",
                "name": "Elsewhere",
                "model": "MR36",
                "productType": "wireless",
                "networkId": "N_2",
            },
            {
                "serial": "Q2XX-AAAA-0005",
                "name": "Switch",
                "model": "MS120-8",
                "productType": "switch",
                "networkId": "N_1",
            },
        ],
    }
    data = floor_plans.network_data(raw, "N_1")
    assert data["name"] == "Example Office"
    assert [p["id"] for p in data["floor_plans"]] == ["fp1", "fp2"]
    second = data["floor_plans"][1]
    assert second["corners"] is None  # one corner unreadable
    assert second["width_m"] == 50.0 and second["height_m"] is None and second["floor_number"] == 2
    assert [a["serial"] for a in data["aps"]] == ["Q2XX-AAAA-0001", "Q2XX-AAAA-0002", "Q2XX-AAAA-0003"]
    ap1 = data["aps"][0]
    # 0,0 in the device list is no position: the floor plan's is used.
    assert (ap1["lat"], ap1["lng"]) == (40.0001, -100.0001)
    assert ap1["mac"] == "e0:55:3d:00:00:01"
    assert data["floor_of"] == {"Q2XX-AAAA-0001": "fp1", "Q2XX-AAAA-0003": "fp2"}
    assert data["radios"] == {} and data["rf_profiles"] == {}


class _FakeMeraki:
    """A MerakiClient stand-in: answers GETs from a table, refuses what is not in it."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.calls: list[str] = []

    async def _answer(self, path: str):
        self.calls.append(path)
        value = self.answers.get(path)
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise MerakiApiError("refused", status_code=404)
        return value

    async def get(self, path, params=None):
        return await self._answer(path)

    async def get_all(self, path, params=None, per_page=None, **_kw):
        return await self._answer(path)


def test_read_network_falls_back_to_per_ap_reads_and_warns_on_failures():
    raw = sample.build_sample_floor_plan_raw("N_1000")
    answers = {
        "networks/N_1000": raw["network"],
        "networks/N_1000/floorPlans": raw["floor_plans"],
        "organizations/O_1/devices": raw["devices"][:3],
        # The beta organization endpoints are refused: one read per AP.
        "organizations/O_1/wireless/radio/statuses/byDevice": MerakiApiError("beta", status_code=403),
        "organizations/O_1/wireless/rfProfiles/assignments/byDevice": MerakiApiError("x", status_code=403),
        "devices/Q2AP-0000-0001/wireless/status": {
            "basicServiceSets": [
                {
                    "band": "5 GHz",
                    "enabled": True,
                    "broadcasting": True,
                    "channel": 44,
                    "channelWidth": "40 MHz",
                    "power": "17 dBm",
                }
            ]
        },
        "devices/Q2AP-0000-0001/wireless/radio/settings": {"rfProfileId": "99"},
        "devices/Q2AP-0000-0002/wireless/status": MerakiApiError("x", status_code=500),
        "devices/Q2AP-0000-0002/wireless/radio/settings": {"rfProfileId": ""},
        "devices/Q2AP-0000-0003/wireless/status": {"basicServiceSets": []},
        # The radio overrides are refused too, for the network and per AP.
    }
    client = _FakeMeraki(answers)
    seen: list[dict] = []
    data = asyncio.run(floor_plans.read_network(client, "O_1", "N_1000", progress=seen.append))
    # Three from the device list, three more only on the floor plans.
    assert len(data["aps"]) == 6
    assert data["radios"]["Q2AP-0000-0001"][0]["channel"] == 44
    assert "Q2AP-0000-0002" not in data["radios"]
    assert data["rf_profiles"] == {"Q2AP-0000-0001": "99"}
    assert data["radios_read"] == 2
    assert any(w.startswith("Radio status not read for") and "HTTP 500" in w for w in data["warnings"])
    assert any(w.startswith("RF profile not read for 4 APs (HTTP 404)") for w in data["warnings"])
    # Asked of the two APs with a reading only.
    assert [w for w in data["warnings"] if w.startswith("Radios set to Off")] == [
        "Radios set to Off not read for 2 APs (HTTP 404): HQ-DataCenter-AP1, HQ-DataCenter-AP3; "
        "a radio set to Off in Meraki may show as on there"
    ]
    assert data["overrides_unread"] == {"Q2AP-0000-0001", "Q2AP-0000-0003"}
    assert seen[-1]["phase"] == "reading radios" and seen[-1]["done"] == seen[-1]["total"] == 6
    # Read-only: every call is a GET through the client.
    assert all(not c.startswith("http") for c in client.calls)


def test_read_network_reads_a_radio_set_to_off_on_the_access_point():
    """A radio set to Off on the dashboard's Radio settings page is an
    override of the AP. The per-AP status lists the band's SSIDs with a
    channel and power all the same, so only the overrides say it is off."""
    raw = sample.build_sample_floor_plan_raw("N_1000")
    bss = {"enabled": True, "broadcasting": True}
    answers = {
        "networks/N_1000": raw["network"],
        "networks/N_1000/floorPlans": [],
        "organizations/O_1/devices": raw["devices"][:2],
        "organizations/O_1/wireless/radio/statuses/byDevice": MerakiApiError("beta", status_code=403),
        "organizations/O_1/wireless/rfProfiles/assignments/byDevice": raw["rf_profile_assignments"],
        "organizations/O_1/wireless/radio/overrides/byDevice": [
            {
                "serial": "Q2AP-0000-0001",
                "radios": [
                    {"enabled": False, "index": "0", "band": "2.4", "targetPower": -1},
                    {"enabled": True, "index": "1", "band": "5"},
                ],
            },
            # No override of its radios: both stay as read.
            {"serial": "Q2AP-0000-0002", "radios": []},
        ],
        # Their RF profile is a built-in one, which Meraki does not list.
        "networks/N_1000/wireless/rfProfiles": [],
    }
    for serial in ("Q2AP-0000-0001", "Q2AP-0000-0002"):
        answers[f"devices/{serial}/wireless/status"] = {
            "basicServiceSets": [
                {**bss, "band": "2.4 GHz", "channel": 6, "channelWidth": "20 MHz", "power": "16 dBm"},
                {**bss, "band": "5 GHz", "channel": 44, "channelWidth": "40 MHz", "power": "17 dBm"},
            ]
        }
    client = _FakeMeraki(answers)
    data = asyncio.run(floor_plans.read_network(client, "O_1", "N_1000"))
    assert data["warnings"] == [] and data["radios_read"] == 2
    five = {"band": "5", "enabled": True, "channel": 44, "width_mhz": 40, "power_dbm": 17.0}
    assert data["radios"] == {
        "Q2AP-0000-0001": [_RADIO_24_SET_OFF, five],
        "Q2AP-0000-0002": [_RADIO_24, five],
    }
    assert client.calls.count("organizations/O_1/wireless/radio/overrides/byDevice") == 1
    assert not any(c.endswith("/wireless/radio/overrides") for c in client.calls)

    # The organization read refused: the overrides of each AP, one call each.
    answers["organizations/O_1/wireless/radio/overrides/byDevice"] = MerakiApiError("x", status_code=403)
    for serial, radios in (("Q2AP-0000-0001", [{"enabled": False, "band": "2.4"}]), ("Q2AP-0000-0002", [])):
        answers[f"devices/{serial}/wireless/radio/overrides"] = {"serial": serial, "radios": radios}
    client = _FakeMeraki(answers)
    per_ap = asyncio.run(floor_plans.read_network(client, "O_1", "N_1000"))
    assert per_ap["radios"] == data["radios"]
    assert per_ap["warnings"] == [] and per_ap["overrides_unread"] == set()
    assert sum(c.endswith("/wireless/radio/overrides") for c in client.calls) == 2


_RF_PROFILES = "networks/N_1000/wireless/rfProfiles"
_SSIDS = "networks/N_1000/wireless/ssids"


def _profile_answers(**more) -> dict:
    """Two APs, both bands up by their status: AP1 on RF profile 7, AP2 on 8 (a built-in one)."""
    raw = sample.build_sample_floor_plan_raw("N_1000")
    bands = [
        {"band": "2.4", "channel": {"value": 6, "width": 20}, "power": {"transmit": 16}, "status": "UP"},
        {"band": "5", "channel": {"value": 36, "width": 40}, "power": {"transmit": 18}, "status": "UP"},
    ]
    serials = ("Q2AP-0000-0001", "Q2AP-0000-0002")
    return {
        "networks/N_1000": raw["network"],
        "networks/N_1000/floorPlans": [],
        "organizations/O_1/devices": raw["devices"][:2],
        "organizations/O_1/wireless/radio/statuses/byDevice": [{"serial": s, "radios": bands} for s in serials],
        "organizations/O_1/wireless/radio/overrides/byDevice": [],
        "organizations/O_1/wireless/rfProfiles/assignments/byDevice": [
            {"serial": s, "rfProfile": {"id": i, "name": f"Profile {i}"}} for s, i in zip(serials, "78", strict=True)
        ],
        _RF_PROFILES: [{"id": "7", "bandSelectionType": "ap", "apBandSettings": {"bands": {"enabled": ["5"]}}}],
        **more,
    }


def test_read_network_reads_the_bands_an_rf_profile_turns_off():
    """The status of a radio its RF profile turns off may read UP; the
    profile says the band is off."""
    by_profile = {**_RADIO_24_OFF, "profile_off": True}
    client = _FakeMeraki(_profile_answers())
    data = asyncio.run(floor_plans.read_network(client, "O_1", "N_1000", per_ap_fallback=False))
    assert data["radios"] == {
        "Q2AP-0000-0001": [by_profile, _RADIO_5],
        "Q2AP-0000-0002": [_RADIO_24, _RADIO_5],
    }
    assert data["warnings"] == [] and data["profiles_unread"] == set()
    # The SSIDs matter only to a profile that picks the bands per SSID.
    assert client.calls.count(_RF_PROFILES) == 1 and _SSIDS not in client.calls

    per_ssid = {"bandSelectionType": "ssid", "perSsidSettings": {"0": {"bands": {"enabled": ["5"]}}}}
    client = _FakeMeraki(
        _profile_answers(**{_RF_PROFILES: [{"id": "7", **per_ssid}], _SSIDS: [{"number": 0, "enabled": True}]})
    )
    data = asyncio.run(floor_plans.read_network(client, "O_1", "N_1000", per_ap_fallback=False))
    assert data["radios"]["Q2AP-0000-0001"] == [by_profile, _RADIO_5]
    assert client.calls.count(_SSIDS) == 1

    # No AP on a profile: neither is read.
    assignments = "organizations/O_1/wireless/rfProfiles/assignments/byDevice"
    client = _FakeMeraki(_profile_answers(**{assignments: []}))
    data = asyncio.run(floor_plans.read_network(client, "O_1", "N_1000", per_ap_fallback=False))
    assert data["radios"]["Q2AP-0000-0001"] == [_RADIO_24, _RADIO_5]
    assert _RF_PROFILES not in client.calls and _SSIDS not in client.calls


def test_read_network_warns_when_the_rf_profiles_are_refused():
    both = {"Q2AP-0000-0001", "Q2AP-0000-0002"}
    client = _FakeMeraki(_profile_answers(**{_RF_PROFILES: MerakiApiError("x", status_code=403)}))
    data = asyncio.run(floor_plans.read_network(client, "O_1", "N_1000", per_ap_fallback=False))
    [warning] = data["warnings"]
    assert warning.startswith("The bands the RF profiles turn off were not read (HTTP 403)")
    assert data["profiles_unread"] == both
    assert data["radios"]["Q2AP-0000-0001"] == [_RADIO_24, _RADIO_5]

    # The assignments refused: a run with no per-AP call knows of no profile...
    assignments = "organizations/O_1/wireless/rfProfiles/assignments/byDevice"
    answers = _profile_answers(**{assignments: MerakiApiError("x", status_code=403)})
    data = asyncio.run(floor_plans.read_network(_FakeMeraki(answers), "O_1", "N_1000", per_ap_fallback=False))
    assert data["profiles_unread"] == both
    # ... and one with them asks each AP.
    answers["devices/Q2AP-0000-0001/wireless/radio/settings"] = {"rfProfileId": "7"}
    data = asyncio.run(floor_plans.read_network(_FakeMeraki(answers), "O_1", "N_1000"))
    assert data["radios"]["Q2AP-0000-0001"] == [{**_RADIO_24_OFF, "profile_off": True}, _RADIO_5]
    assert data["profiles_unread"] == {"Q2AP-0000-0002"}


def test_read_network_needs_the_floor_plans():
    client = _FakeMeraki({"networks/N_1": {"name": "x"}})
    with pytest.raises(MerakiApiError):
        asyncio.run(floor_plans.read_network(client, "O_1", "N_1"))


def test_grouped_warnings_lists_a_few_names():
    failures = [(f"AP-{n}", "HTTP 403") for n in range(7)] + [("AP-x", "no answer")]
    assert floor_plans.grouped_warnings("Radio status", failures) == [
        "Radio status not read for 7 APs (HTTP 403): AP-0, AP-1, AP-2, AP-3, AP-4 and 2 more",
        "Radio status not read for 1 AP (no answer): AP-x",
    ]


# ── Radio rules ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "radio, ok",
    [
        ({"band": "2.4", "channel": 1, "width_mhz": 20, "power_dbm": 0}, True),
        ({"band": "2.4", "channel": 14, "width_mhz": 40, "power_dbm": 36}, True),
        ({"band": "2.4", "channel": 15}, False),
        ({"band": "2.4", "width_mhz": 80}, False),
        ({"band": "5", "channel": 36, "width_mhz": 160}, True),
        ({"band": "5", "channel": 144}, True),
        ({"band": "5", "channel": 177}, True),
        ({"band": "5", "channel": 38}, False),
        ({"band": "5", "channel": 14}, False),
        ({"band": "6", "channel": 1, "width_mhz": 160}, True),
        ({"band": "6", "channel": 233}, True),
        ({"band": "6", "channel": 3}, False),
        ({"band": "6", "width_mhz": 320}, False),
        ({"band": "5", "power_dbm": 36.5}, False),
        ({"band": "5", "power_dbm": -1}, False),
        ({"band": "7"}, False),
    ],
)
def test_radio_problem(radio, ok):
    assert (ap_planner.radio_problem(radio) is None) is ok


def test_radios_problem_allows_one_radio_per_band():
    assert ap_planner.radios_problem([{"band": "5"}, {"band": "2.4"}]) is None
    assert "more than one 5 GHz" in ap_planner.radios_problem([{"band": "5"}, {"band": "5"}])


def test_sanitize_radios_drops_values_the_rules_refuse():
    radios = ap_planner.sanitize_radios(
        [
            {"band": "6", "enabled": True, "channel": 37, "width_mhz": 320, "power_dbm": 23},
            {"band": "2.4", "enabled": False, "channel": 13, "width_mhz": 20, "power_dbm": 40},
            {"band": "2.4", "channel": 1},
            {"band": "60"},
        ]
    )
    assert radios == [
        {"band": "2.4", "enabled": False, "channel": 13, "width_mhz": 20, "power_dbm": None},
        {"band": "6", "enabled": True, "channel": 37, "width_mhz": None, "power_dbm": 23},
    ]
    assert ap_planner.sanitize_radios(None) == []


# ── Floor plan image download ─────────────────────────────────────────────────

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _fetch(handler, url="https://floorplans.example.com/fp.png?sig=x", **kw):
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    result = asyncio.run(floor_plans.fetch_floor_image(url, transport=httpx.MockTransport(record), **kw))
    return result, seen


def test_fetch_floor_image_sends_no_credentials():
    (data, content_type), seen = _fetch(
        lambda r: httpx.Response(200, content=_PNG, headers={"content-type": "image/png"})
    )
    assert data == _PNG and content_type == "image/png"
    assert len(seen) == 1 and seen[0].method == "GET"
    assert "authorization" not in seen[0].headers
    assert "x-cisco-meraki-api-key" not in seen[0].headers
    assert seen[0].url.params["sig"] == "x"


def test_fetch_floor_image_sniffs_a_generic_content_type():
    (data, content_type), _ = _fetch(
        lambda r: httpx.Response(200, content=_PNG, headers={"content-type": "application/octet-stream"})
    )
    assert content_type == "image/png"


@pytest.mark.parametrize(
    "url",
    ["http://floorplans.example.com/fp.png", "ftp://floorplans.example.com/fp.png", "", "https:///fp.png"],
)
def test_fetch_floor_image_refuses_anything_but_https(url):
    with pytest.raises(floor_plans.FloorImageFetchError, match="https"):
        _fetch(lambda r: httpx.Response(200, content=_PNG), url=url)


def test_fetch_floor_image_refuses_what_the_address_guard_refuses():
    with pytest.raises(floor_plans.FloorImageFetchError, match="guard"):
        _fetch(lambda r: httpx.Response(200, content=_PNG), url="https://169.254.169.254/fp.png")


def test_fetch_floor_image_caps_the_size():
    with pytest.raises(floor_plans.FloorImageFetchError, match="larger than"):
        _fetch(
            lambda r: httpx.Response(200, content=_PNG + b"\x00" * 4096, headers={"content-type": "image/png"}),
            max_bytes=1024,
        )


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"<html>login</html>", headers={"content-type": "text/html"}),
        httpx.Response(200, content=b"not an image", headers={"content-type": "application/octet-stream"}),
        httpx.Response(200, content=b"", headers={"content-type": "image/png"}),
        httpx.Response(403, content=b"expired"),
        httpx.Response(302, headers={"location": "https://elsewhere.example.com/fp.png"}),
    ],
)
def test_fetch_floor_image_refuses_non_images_and_errors(response):
    with pytest.raises(floor_plans.FloorImageFetchError):
        _fetch(lambda r: response)


def test_fetch_floor_image_reports_a_transport_failure():
    def fail(request):
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(floor_plans.FloorImageFetchError, match="ConnectError"):
        _fetch(fail)


def test_fetch_floor_image_names_the_host_it_could_not_reach():
    """A refused or dropped connection says which host to allow: the image
    is not on the Dashboard API host, so the API working proves nothing."""

    def fail(request):
        raise httpx.ConnectError("All connection attempts failed", request=request)

    with pytest.raises(floor_plans.FloorImageFetchError) as caught:
        _fetch(fail, url="https://floorplans.example.com/fp.png?sig=secret-signature")
    text = str(caught.value)
    assert "could not connect to the image host floorplans.example.com on port 443" in text
    assert "ConnectError" in text
    # Neither the signed link nor the exception's own text is shown.
    assert "secret-signature" not in text and "All connection attempts" not in text


def test_fetch_floor_image_says_when_the_certificate_is_not_trusted():
    """An inspecting firewall or proxy re-signs the image host's traffic."""

    def fail(request):
        cause = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        raise httpx.ConnectError(str(cause), request=request) from cause

    with pytest.raises(floor_plans.FloorImageFetchError) as caught:
        _fetch(fail)
    text = str(caught.value)
    assert "does not trust the certificate of the image host floorplans.example.com: " in text
    assert "CERTIFICATE_VERIFY_FAILED" not in text
    # What to do names the host to exempt and where the firewall's CA goes.
    assert "exempt floorplans.example.com from inspection" in text
    assert "certs/trusted-ca/ and restart Plexus" in text


def test_fetch_floor_image_gives_the_reason_the_certificate_was_refused():
    """The check's own reason tells an unknown CA from a certificate that no
    added CA makes this server accept."""

    def fail(request):
        cause = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        cause.verify_message = "unable to get local issuer certificate"
        raise httpx.ConnectError(str(cause), request=request) from cause

    with pytest.raises(floor_plans.FloorImageFetchError) as caught:
        _fetch(fail)
    text = str(caught.value)
    assert "the image host floorplans.example.com (unable to get local issuer certificate): a firewall or proxy" in text
    assert "CERTIFICATE_VERIFY_FAILED" not in text


def test_fetch_floor_image_names_the_host_that_did_not_answer():
    def fail(request):
        raise httpx.ConnectTimeout("timed out", request=request)

    with pytest.raises(floor_plans.FloorImageFetchError, match="floorplans.example.com did not answer in time"):
        _fetch(fail)


# ── Sample organization ───────────────────────────────────────────────────────


def test_sample_floor_plans_are_consistent():
    raw = sample.build_sample_floor_plan_raw(sample.SAMPLE_FLOOR_NETWORK_ID)
    data = floor_plans.network_data(raw, sample.SAMPLE_FLOOR_NETWORK_ID)
    assert data["name"] == "HQ-DataCenter"
    assert [p["name"] for p in data["floor_plans"]] == ["Ground Floor", "First Floor"]
    assert len(data["aps"]) == 9 and len(data["floor_of"]) == 6
    for ap in data["aps"]:
        assert ap["serial"].startswith("Q2AP-0000-") and ap["lat"] is not None
    assert all(len(data["radios"][ap["serial"]]) >= 2 for ap in data["aps"])
    image, content_type = sample.sample_floor_image("fp_sample_0001")
    assert content_type == "image/svg+xml" and image.startswith(b"<svg")
    assert sample.sample_floor_image("unknown") is None
    other = sample.build_sample_floor_plan_raw("N_1001")
    assert other["network"]["name"] == "DR-DataCenter" and other["floor_plans"] == []


def test_sample_networks_without_floor_plans_have_their_aps():
    """Every network but the HQ gives the APs of the sample collection (the
    ones the network picker counts), with radios, a map position each and
    on no floor plan; the HQ's floor plan APs are the collection's too.
    The map position is the one on the collection's device, as the live
    organization device list carries it; no other device has one."""
    collected: dict[str, dict[str, tuple[float, float]]] = {}
    for device in sample.build_sample_raw(16)["devices"]:
        if device["productType"] == "wireless":
            collected.setdefault(device["networkId"], {})[device["serial"]] = (device["lat"], device["lng"])
        else:
            assert "lat" not in device and "lng" not in device
    assert len(collected) == 18
    sites: set[tuple[float, float]] = set()
    for network_id, serials in collected.items():
        data = floor_plans.network_data(sample.build_sample_floor_plan_raw(network_id), network_id)
        assert {ap["serial"]: (ap["lat"], ap["lng"]) for ap in data["aps"]} == serials, network_id
        assert set(data["radios"]) == set(data["rf_profiles"]) == set(serials)
        if network_id == sample.SAMPLE_FLOOR_NETWORK_ID:
            continue
        assert data["floor_plans"] == [] and data["floor_of"] == {}
        assert all(ap["name"].startswith(data["name"]) for ap in data["aps"])
        # Each AP at its own spot of the network's building, each network elsewhere.
        spots = {(ap["lat"], ap["lng"]) for ap in data["aps"]}
        assert len(spots) == len(serials) and all(lat is not None for lat, _lng in spots)
        sites.add((round(data["aps"][0]["lat"], 1), round(data["aps"][0]["lng"], 1)))
    assert len(sites) == 17
    # A network the sample does not have: no APs.
    assert floor_plans.network_data(sample.build_sample_floor_plan_raw("N_9999"), "N_9999")["aps"] == []


# ── API: helpers ──────────────────────────────────────────────────────────────


@pytest.fixture
def api(monkeypatch, request):
    geo_aps_routes._running_imports.clear()
    return admin_client(monkeypatch, request)


def _site_floor(api, site="Example Campus", floor="Level 1", **floor_fields):
    site_row = api.post("/api/geo/sites", json={"name": site})
    assert site_row.status_code == 201, site_row.text
    floor_row = api.post(f"/api/geo/sites/{site_row.json()['id']}/floors", json={"name": floor})
    assert floor_row.status_code == 201, floor_row.text
    if floor_fields:
        updated = api.put(f"/api/geo/floors/{floor_row.json()['id']}", json=floor_fields)
        assert updated.status_code == 200, updated.text
    return site_row.json()["id"], floor_row.json()["id"]


def _sample_org(api) -> int:
    resp = api.post("/api/sources/sample")
    assert resp.status_code == 201, resp.text
    return int(resp.json()["org_ref"])


def _wait_for_import(client, job_id: str, timeout_s: float = 60.0) -> dict:
    """The import job once it ended. Limited by time, not by a number of
    reads: on a busy CI runner many quick reads pass before the job does."""
    deadline = time.monotonic() + timeout_s
    while True:
        got = client.get(f"/api/geo/meraki/import/{job_id}")
        assert got.status_code == 200, got.text
        job = got.json()
        if job["status"] != "running":
            return job
        assert time.monotonic() < deadline, job
        time.sleep(0.02)


def _import(api, org_ref: int, **body) -> dict:
    resp = api.post("/api/geo/meraki/import", json={"org_ref": org_ref, "network_id": "N_1000", **body})
    assert resp.status_code == 202, resp.text
    job = _wait_for_import(api, resp.json()["job_id"])
    assert job["status"] in ("completed", "partial"), job
    return job


def _aps(api, floor_id: int) -> dict[str, dict]:
    resp = api.get(f"/api/geo/floors/{floor_id}/aps")
    assert resp.status_code == 200, resp.text
    return {ap["name"]: ap for ap in resp.json()}


def _run(coro):
    return asyncio.run(coro)


# ── API: Meraki import ────────────────────────────────────────────────────────


def test_meraki_networks_lists_the_demo_organization(api):
    org_ref = _sample_org(api)
    resp = api.get("/api/geo/meraki/networks")
    assert resp.status_code == 200, resp.text
    entry = next(o for o in resp.json() if o["org_ref"] == org_ref)
    assert entry["demo"] is True and entry["snapshot_at"]
    hq = next(n for n in entry["networks"] if n["id"] == "N_1000")
    # The count is the number of APs the import brings.
    assert hq == {"id": "N_1000", "name": "HQ-DataCenter", "ap_count": 9}
    assert not any(n["id"].startswith("__") for n in entry["networks"])


def test_meraki_import_of_a_demo_branch_matches_the_picker(api):
    org_ref = _sample_org(api)
    entry = next(o for o in api.get("/api/geo/meraki/networks").json() if o["org_ref"] == org_ref)
    branch = next(n for n in entry["networks"] if n["name"] == "Branch-Atlanta")
    assert branch["ap_count"] == 4
    # No floor plan and a new site (no floor): every AP is unassigned.
    job = _import(api, org_ref, network_id=branch["id"])
    result = job["result"]
    assert job["status"] == "partial" and result["site_name"] == "Branch-Atlanta" and result["floors"] == []
    assert result["aps_unassigned"] == [f"Branch-Atlanta-AP{n}" for n in range(1, 5)]
    assert result["warnings"] == ["The Meraki network 'Branch-Atlanta' has no floor plans"]
    assert result["radios_read"] == branch["ap_count"]
    # Into a site with a floor they go to it, unplaced: the floor has no
    # corners and no anchors yet. The branch drawing: 30 m by 15 m.
    site, floor = _site_floor(api, "Example Branch", "Level 1", image_width=300, image_height=150)
    result = _import(api, org_ref, network_id=branch["id"], site_id=site)["result"]
    assert result["aps_unassigned"] == [] and result["aps_unplaced"] == branch["ap_count"]
    aps = _aps(api, floor)
    assert len(aps) == branch["ap_count"] and all(ap["x_pct"] is None for ap in aps.values())
    # The RF profile of the first one turns its 2.4 GHz radio off: read and planned so.
    ap1, ap2 = aps["Branch-Atlanta-AP1"], aps["Branch-Atlanta-AP2"]
    assert ap1["rf_profile"] == "5 GHz only" and ap2["rf_profile"] == "Branch standard"
    for key in ("observed", "radios"):
        assert [(r["band"], r["enabled"]) for r in ap1[key]] == [("2.4", False), ("5", True)]
        assert [(r["band"], r["enabled"]) for r in ap2[key]] == [("2.4", True), ("5", True)]
    # Each has a map position: two dragged to their place calibrate the rest.
    for name, x, y in (("Branch-Atlanta-AP1", 0.15, 0.3), ("Branch-Atlanta-AP2", 0.85, 0.7)):
        resp = api.put(f"/api/geo/floors/{floor}/aps/{aps[name]['id']}", json={"x_pct": x, "y_pct": y})
        assert resp.status_code == 200 and resp.json()["locked"] is True
    auto = api.post(f"/api/geo/floors/{floor}/aps/auto-place").json()
    assert auto["method"] == "anchors" and auto["placed"] == 2 and auto["skipped_no_location"] == 0
    aps = _aps(api, floor)
    for name, spot in (("Branch-Atlanta-AP3", (0.5, 0.25)), ("Branch-Atlanta-AP4", (0.5, 0.8))):
        assert (aps[name]["x_pct"], aps[name]["y_pct"]) == pytest.approx(spot, abs=0.01)
        assert aps[name]["position_source"] == "gps" and aps[name]["locked"] is False


def test_meraki_import_of_the_demo_network(api):
    org_ref = _sample_org(api)
    job = _import(api, org_ref)
    assert job["status"] == "completed"
    assert job["progress"]["phase"] == "access points"
    result = job["result"]
    assert [f["name"] for f in result["floors"]] == ["Ground Floor", "First Floor"]
    assert all(f["created"] and f["image"] for f in result["floors"])
    # The three annex APs are on no floor plan: the site's first floor takes
    # them, unplaced (90 m east of it, outside its corners).
    assert result["aps_placed"] == 6 and result["aps_unplaced"] == 3 and result["aps_kept"] == 0
    assert result["aps_unassigned"] == []
    assert result["radios_read"] == 9 and result["warnings"] == []

    floors = api.get(f"/api/geo/sites/{result['site_id']}").json()["floors"]
    ground = next(f for f in floors if f["name"] == "Ground Floor")
    assert ground["width_m"] == 60.0 and ground["height_m"] == 30.0
    assert ground["georeferenced"] is True and ground["vendor"] == "meraki" and ground["ap_count"] == 6
    assert ground["image_filename"]
    image = api.get(f"/api/geo/floors/{ground['id']}/image")
    assert image.status_code == 200 and image.headers["content-type"].startswith("image/svg+xml")
    site = api.get(f"/api/geo/sites/{result['site_id']}").json()
    assert site["name"] == "HQ-DataCenter"

    aps = _aps(api, ground["id"])
    assert sorted(aps) == [f"HQ-DataCenter-AP{n}" for n in (1, 2, 3, 7, 8, 9)]
    annex = aps["HQ-DataCenter-AP7"]
    assert annex["x_pct"] is None and annex["locked"] is False and annex["lat"] is not None
    # The first import of a network marks nothing for review.
    assert not any(ap["needs_review"] for ap in aps.values())
    ap1 = aps["HQ-DataCenter-AP1"]
    assert (ap1["x_pct"], ap1["y_pct"]) == pytest.approx((0.15, 0.30), abs=1e-4)
    assert ap1["position_source"] == "vendor" and ap1["locked"] is False
    assert ap1["org_ref"] == org_ref and ap1["serial"] == "Q2AP-0000-0001" and ap1["model"] == "MR46"
    assert ap1["mac"] == "e0:55:3d:00:33:01" and ap1["lat"] is not None
    assert ap1["radios"] == ap1["observed"] and ap1["observed_at"]
    assert ap1["observed"][0] == {"band": "2.4", "enabled": True, "channel": 6, "width_mhz": 20, "power_dbm": 15.0}
    assert ap1["rf_profile"] == "Office high density"
    # The 5 GHz radio of AP3 is turned off.
    assert next(r for r in aps["HQ-DataCenter-AP3"]["observed"] if r["band"] == "5")["enabled"] is False
    # Live state from the newest topology snapshot of the source.
    assert ap1["status"] == "online" and ap1["clients"] == 4
    assert [(u["band"], u["utilization"]) for u in ap1["utilization"]] == [("2.4", 21), ("5", 9)]

    first = next(f for f in floors if f["name"] == "First Floor")
    ap6 = _aps(api, first["id"])["HQ-DataCenter-AP6"]
    assert [r["band"] for r in ap6["radios"]] == ["2.4", "5", "6"]
    # Every AP of the import is in the topology snapshot: live state too.
    assert ap6["status"] == "online" and [u["band"] for u in ap6["utilization"]] == ["2.4", "5"]


def test_meraki_reimport_is_idempotent_and_keeps_locked_aps(api):
    org_ref = _sample_org(api)
    first = _import(api, org_ref)["result"]
    ground_id = first["floors"][0]["floor_id"]
    ap1 = _aps(api, ground_id)["HQ-DataCenter-AP1"]
    moved = api.put(f"/api/geo/floors/{ground_id}/aps/{ap1['id']}", json={"x_pct": 0.9, "y_pct": 0.1})
    assert moved.status_code == 200, moved.text
    renamed = api.put(f"/api/geo/floors/{ground_id}", json={"name": "Lobby level"})
    assert renamed.status_code == 200, renamed.text

    second = _import(api, org_ref)["result"]
    assert second["site_id"] == first["site_id"]
    assert [f["floor_id"] for f in second["floors"]] == [f["floor_id"] for f in first["floors"]]
    assert not any(f["created"] for f in second["floors"])
    assert second["aps_kept"] == 1 and second["aps_placed"] == 5 and second["aps_unplaced"] == 3
    aps = _aps(api, ground_id)
    assert len(aps) == 6
    assert not any(ap["needs_review"] for ap in aps.values())
    kept = aps["HQ-DataCenter-AP1"]
    assert (kept["x_pct"], kept["y_pct"], kept["position_source"], kept["locked"]) == (0.9, 0.1, "manual", True)
    assert kept["observed_at"]
    # The floor takes the Meraki floor plan's name again.
    floors = api.get(f"/api/geo/sites/{first['site_id']}").json()["floors"]
    assert sorted(f["name"] for f in floors) == ["First Floor", "Ground Floor"]


def test_reimport_plans_a_radio_as_meraki_reports_it_unless_it_was_changed(api, monkeypatch):
    org_ref = _sample_org(api)
    first = _import(api, org_ref)["result"]
    ground_id = first["floors"][0]["floor_id"]
    aps = _aps(api, ground_id)

    def radio(ap: dict, key: str, band: str = "2.4") -> dict:
        return next(r for r in ap[key] if r["band"] == band)

    # The demo AP whose 2.4 GHz radio is set to Off in Meraki, its status UP.
    off = aps["HQ-DataCenter-AP2"]
    assert radio(off, "observed") == {
        "band": "2.4",
        "enabled": False,
        "channel": 11,
        "width_mhz": 20,
        "power_dbm": 16.0,
        "set_off": True,
    }
    assert off["radios"] == ap_planner.sanitize_radios(off["observed"])
    ap1, ap3 = aps["HQ-DataCenter-AP1"], aps["HQ-DataCenter-AP3"]
    assert radio(ap1, "radios")["enabled"] and radio(ap3, "radios")["enabled"]
    # AP3's 2.4 GHz radio is planned on another channel in Plexus.
    planned = [{**r, "channel": 11} if r["band"] == "2.4" else r for r in ap3["radios"]]
    saved = api.put(f"/api/geo/floors/{ground_id}/aps/{ap3['id']}", json={"radios": planned})
    assert saved.status_code == 200, saved.text

    # Then both radios are set to Off in Meraki.
    original = sample.build_sample_floor_plan_raw

    def build(network_id):
        raw = original(network_id)
        for serial in ("Q2AP-0000-0001", "Q2AP-0000-0003"):
            raw["radio_overrides"].append({"serial": serial, "radios": [{"enabled": False, "band": "2.4"}]})
        return raw

    monkeypatch.setattr(sample, "build_sample_floor_plan_raw", build)
    _import(api, org_ref)
    aps = _aps(api, ground_id)
    ap1, ap3 = aps["HQ-DataCenter-AP1"], aps["HQ-DataCenter-AP3"]
    # Never changed in Plexus: the plan follows the reading, so the map drops it.
    assert radio(ap1, "observed")["enabled"] is False
    assert ap1["radios"] == ap_planner.sanitize_radios(ap1["observed"])
    # Changed in Plexus: the reading says off, the plan stays.
    assert radio(ap3, "observed")["enabled"] is False
    assert radio(ap3, "radios")["enabled"] is True and radio(ap3, "radios")["channel"] == 11
    assert radio(ap3, "radios", "5") == radio(ap3, "observed", "5")

    # A run that cannot read the overrides (an auto-sync Meraki refuses them
    # to) does not turn the radio on again.
    read_sample = ap_planner._read_sample

    def without_overrides(network_id, read_radios):
        def bare(network):
            return {**original(network), "radio_overrides": []}

        monkeypatch.setattr(sample, "build_sample_floor_plan_raw", bare)
        data = read_sample(network_id, read_radios)
        return {**data, "overrides_unread": {ap["serial"] for ap in data["aps"]}}

    monkeypatch.setattr(ap_planner, "_read_sample", without_overrides)
    _import(api, org_ref)
    ap1 = _aps(api, ground_id)["HQ-DataCenter-AP1"]
    assert radio(ap1, "observed")["enabled"] is False and radio(ap1, "radios")["enabled"] is False
    # Read, and not off any more: on.
    monkeypatch.setattr(ap_planner, "_read_sample", read_sample)
    _import(api, org_ref)
    ap1 = _aps(api, ground_id)["HQ-DataCenter-AP1"]
    assert radio(ap1, "observed")["enabled"] is True and radio(ap1, "radios")["enabled"] is True


def test_reimport_follows_the_rf_profile_of_an_ap(api, monkeypatch):
    org_ref = _sample_org(api)
    ground_id = _import(api, org_ref)["result"]["floors"][0]["floor_id"]
    original = sample.build_sample_floor_plan_raw
    profile = {"id": "sample-rf-1", "bandSelectionType": "ap", "apBandSettings": {"bands": {"enabled": ["5", "6"]}}}

    def reimport(profiles: list[dict], **more) -> tuple[bool, bool]:
        """Whether AP1's 2.4 GHz radio is on after it, in the reading and in the plan."""

        def read(network_id, read_radios):
            return {
                **floor_plans.network_data({**original(network_id), "rf_profiles": profiles}, network_id),
                "warnings": [],
                "radios_read": 9,
                **more,
            }

        monkeypatch.setattr(ap_planner, "_read_sample", read)
        _import(api, org_ref)
        ap = _aps(api, ground_id)["HQ-DataCenter-AP1"]
        return tuple(next(r for r in ap[key] if r["band"] == "2.4")["enabled"] for key in ("observed", "radios"))

    assert reimport([]) == (True, True)
    assert reimport([profile]) == (False, False)
    # A run that could not read the profiles does not turn it on again; one that could does.
    assert reimport([], profiles_unread={"Q2AP-0000-0001"}) == (False, False)
    assert reimport([]) == (True, True)


def _rename_in_meraki(monkeypatch, names: dict[str, str]) -> None:
    """The demo network with other names of its access points (by serial)."""
    original = sample.build_sample_floor_plan_raw

    def build(network_id):
        raw = original(network_id)
        for devices in (raw["devices"], *(plan["devices"] for plan in raw["floor_plans"])):
            devices[:] = [{**d, "name": names.get(d["serial"], d.get("name"))} for d in devices]
        return raw

    monkeypatch.setattr(sample, "build_sample_floor_plan_raw", build)


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        # New: the Meraki name.
        (None, {"name": "AP1", "vendor_name": "AP1"}),
        # It had the last Meraki name: it follows; unchanged, it is not written.
        (("Old AP1", "Old AP1"), {"name": "AP1", "vendor_name": "AP1", "vendor_name_kept": ""}),
        (("AP1", "AP1"), {"vendor_name": "AP1", "vendor_name_kept": ""}),
        (("", "Old AP1"), {"name": "AP1", "vendor_name": "AP1", "vendor_name_kept": ""}),
        (("  ", ""), {"name": "AP1", "vendor_name": "AP1", "vendor_name_kept": ""}),
        # Meraki took the name given in Plexus: they are one again.
        (("AP1", "Old AP1"), {"vendor_name": "AP1", "vendor_name_kept": ""}),
        # Given in Plexus: kept, whatever Meraki says.
        (("Lobby", "AP1"), {"vendor_name": "AP1"}),
        (("Lobby", "Old AP1"), {"vendor_name": "AP1"}),
        # A planned AP, or one from before the Meraki name was stored.
        (("Lobby", ""), {"vendor_name": "AP1"}),
        (("AP1", ""), {"vendor_name": "AP1", "vendor_name_kept": ""}),
    ],
)
def test_synced_name(row, expected):
    stored = None if row is None else {"name": row[0], "vendor_name": row[1], "vendor_name_kept": ""}
    assert ap_planner.synced_name(stored, "AP1") == expected


@pytest.mark.parametrize(
    ("name", "vendor_name", "kept", "state"),
    [
        ("Lobby", "", "", "same"),
        ("AP1", "AP1", "", "same"),
        ("AP1", "AP1", "AP1", "same"),
        ("Lobby", "AP1", "", "differs"),
        ("Lobby", "AP1", "Old AP1", "differs"),
        ("Lobby", "AP1", "AP1", "kept"),
    ],
)
def test_name_state(name, vendor_name, kept, state):
    assert ap_planner.name_state({"name": name, "vendor_name": vendor_name, "vendor_name_kept": kept}) == state


def test_reimport_keeps_a_name_given_in_plexus(api, monkeypatch):
    org_ref = _sample_org(api)
    ground = _import(api, org_ref)["result"]["floors"][0]["floor_id"]
    aps = _aps(api, ground)
    ap1, ap2, ap3 = (aps[f"HQ-DataCenter-AP{n}"] for n in (1, 2, 3))
    assert (ap1["vendor_name"], ap1["name_state"]) == ("HQ-DataCenter-AP1", "same")
    url = f"/api/geo/floors/{ground}/aps/"
    # AP2 is locked too: an import updates it on another path.
    renamed = api.put(f"{url}{ap1['id']}", json={"name": "Lobby door"}).json()
    assert (renamed["name"], renamed["vendor_name"], renamed["name_state"]) == (
        "Lobby door",
        "HQ-DataCenter-AP1",
        "differs",
    )
    assert api.put(f"{url}{ap2['id']}", json={"name": "Stair", "x_pct": 0.9, "y_pct": 0.1}).status_code == 200

    # Meraki renames two of the three; AP3, not renamed in Plexus, follows.
    _rename_in_meraki(monkeypatch, {"Q2AP-0000-0001": "HQ-AP1-new", "Q2AP-0000-0003": "HQ-AP3-new"})
    _import(api, org_ref)
    by_id = {ap["id"]: ap for ap in api.get(f"/api/geo/floors/{ground}/aps").json()}

    def names(ap):
        now = by_id[ap["id"]]
        return now["name"], now["vendor_name"], now["name_state"]

    assert names(ap1) == ("Lobby door", "HQ-AP1-new", "differs")
    assert names(ap2) == ("Stair", "HQ-DataCenter-AP2", "differs") and by_id[ap2["id"]]["locked"] is True
    assert names(ap3) == ("HQ-AP3-new", "HQ-AP3-new", "same")


def test_reimport_keeps_a_rename_made_while_it_runs(api, monkeypatch):
    org_ref = _sample_org(api)
    ground = _import(api, org_ref)["result"]["floors"][0]["floor_id"]
    ap1 = _aps(api, ground)["HQ-DataCenter-AP1"]
    original = db_module.list_geo_aps_by_serials

    async def read_then_renamed(*args):
        rows = await original(*args)
        await db_module.update_geo_ap(ap1["id"], name="Lobby door")
        return rows

    monkeypatch.setattr(db_module, "list_geo_aps_by_serials", read_then_renamed)
    _import(api, org_ref)
    assert _aps(api, ground)["Lobby door"]["id"] == ap1["id"]


def test_reimport_keeps_the_names_from_before_the_meraki_name_was_stored(api):
    org_ref = _sample_org(api)
    ground = _import(api, org_ref)["result"]["floors"][0]["floor_id"]
    ap1 = _aps(api, ground)["HQ-DataCenter-AP1"]
    _run(pg_raw.execute("UPDATE geo_ap_placements SET vendor_name = ''"))
    _run(pg_raw.execute("UPDATE geo_ap_placements SET name = 'Lobby door' WHERE id = $1", ap1["id"]))
    # Nothing to compare with yet, so nothing to choose.
    before = _aps(api, ground)
    assert before["Lobby door"]["name_state"] == "same"
    url = f"/api/geo/floors/{ground}/aps/{ap1['id']}"
    for choice in ("meraki", "plexus"):
        assert api.put(url, json={"name_choice": choice}).status_code == 422
    _import(api, org_ref)
    aps = _aps(api, ground)
    assert (aps["Lobby door"]["vendor_name"], aps["Lobby door"]["name_state"]) == ("HQ-DataCenter-AP1", "differs")
    assert (aps["HQ-DataCenter-AP2"]["vendor_name"], aps["HQ-DataCenter-AP2"]["name_state"]) == (
        "HQ-DataCenter-AP2",
        "same",
    )


def test_planned_ap_keeps_its_name_when_meraki_reports_its_serial(api):
    org_ref = _sample_org(api)
    _, floor = _site_floor(api, "Example Branch", "Level 1")
    base = f"/api/geo/floors/{floor}/aps"
    planned = api.post(base, json={"name": "Front desk", "serial": "Q2AP-0000-0007"}).json()
    assert (planned["vendor_name"], planned["name_state"]) == ("", "same")
    _import(api, org_ref, fallback_floor_id=floor)
    ap = _aps(api, floor)["Front desk"]
    assert ap["id"] == planned["id"] and ap["org_ref"] == org_ref and ap["model"]
    assert (ap["vendor_name"], ap["name_state"]) == ("HQ-DataCenter-AP7", "differs")


def test_ap_name_choice(api, monkeypatch):
    org_ref = _sample_org(api)
    ground = _import(api, org_ref)["result"]["floors"][0]["floor_id"]
    ap1 = _aps(api, ground)["HQ-DataCenter-AP1"]
    url = f"/api/geo/floors/{ground}/aps/{ap1['id']}"

    def put(**body):
        resp = api.put(url, json=body)
        assert resp.status_code == 200, resp.text
        return resp.json()["name"], resp.json()["vendor_name"], resp.json()["name_state"]

    def synced():
        _import(api, org_ref)
        ap = next(a for a in api.get(f"/api/geo/floors/{ground}/aps").json() if a["id"] == ap1["id"])
        return ap["name"], ap["vendor_name"], ap["name_state"]

    # Keep the Plexus name: settled over every import, and over another name of one's own.
    assert put(name="Lobby") == ("Lobby", "HQ-DataCenter-AP1", "differs")
    assert put(name_choice="plexus") == ("Lobby", "HQ-DataCenter-AP1", "kept")
    assert synced() == ("Lobby", "HQ-DataCenter-AP1", "kept")
    assert put(name="Lobby door") == ("Lobby door", "HQ-DataCenter-AP1", "kept")
    # Another change of the AP leaves the choice alone.
    assert put(notes="Ceiling") == ("Lobby door", "HQ-DataCenter-AP1", "kept")
    # Meraki renames the AP: asked again.
    _rename_in_meraki(monkeypatch, {"Q2AP-0000-0001": "HQ-AP1-new"})
    assert synced() == ("Lobby door", "HQ-AP1-new", "differs")
    # Take the Meraki name: the AP follows Meraki again.
    assert put(name_choice="meraki") == ("HQ-AP1-new", "HQ-AP1-new", "same")
    _rename_in_meraki(monkeypatch, {"Q2AP-0000-0001": "HQ-AP1-newer"})
    assert synced() == ("HQ-AP1-newer", "HQ-AP1-newer", "same")
    # So does typing it, and the choice to keep is gone with it.
    put(name="Lobby")
    assert put(name_choice="plexus")[2] == "kept"
    assert put(name="HQ-AP1-newer") == ("HQ-AP1-newer", "HQ-AP1-newer", "same")
    assert put(name="Lobby") == ("Lobby", "HQ-AP1-newer", "differs")

    assert api.put(url, json={"name": "Lobby", "name_choice": "plexus"}).status_code == 422
    assert api.put(url, json={"name_choice": "both"}).status_code == 422
    # An AP Meraki has not reported has no name to choose.
    planned = api.post(f"/api/geo/floors/{ground}/aps", json={"name": "Planned"}).json()
    for choice in ("meraki", "plexus"):
        resp = api.put(f"/api/geo/floors/{ground}/aps/{planned['id']}", json={"name_choice": choice})
        assert resp.status_code == 422


def test_imported_floor_names_its_source_and_a_renamed_site_is_found_again(api):
    org_ref = _sample_org(api)
    first = _import(api, org_ref)["result"]
    floor = api.get(f"/api/geo/floors/{first['floors'][0]['floor_id']}").json()
    # What Sync needs to read the same network again, from any browser.
    assert floor["vendor"] == "meraki"
    assert floor["vendor_source"] == {"org_ref": org_ref, "network_id": "N_1000"}
    renamed = api.put(f"/api/geo/sites/{first['site_id']}", json={"name": "Example Headquarters"})
    assert renamed.status_code == 200, renamed.text

    # No site given: the site the floors are in, not a new one named after the network.
    second = _import(api, org_ref)["result"]
    assert second["site_id"] == first["site_id"] and second["site_name"] == "Example Headquarters"
    assert not any(f["created"] for f in second["floors"])
    assert [s["name"] for s in api.get("/api/geo/sites").json()] == ["Example Headquarters"]

    plain = _site_floor(api, site="Example Annex")
    plain_floor = api.get(f"/api/geo/floors/{plain[1]}").json()
    assert plain_floor["vendor"] is None and plain_floor["vendor_source"] is None


def test_meraki_import_reports_vanished_aps_and_keeps_them(api, monkeypatch):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    first_floor = result["floors"][1]["floor_id"]
    original = sample.build_sample_floor_plan_raw

    def without_ap6(network_id):
        raw = original(network_id)
        raw["devices"] = [d for d in raw["devices"] if d["serial"] != "Q2AP-0000-0006"]
        for plan in raw["floor_plans"]:
            plan["devices"] = [d for d in plan["devices"] if d["serial"] != "Q2AP-0000-0006"]
        return raw

    monkeypatch.setattr(sample, "build_sample_floor_plan_raw", without_ap6)
    job = _import(api, org_ref)
    assert job["status"] == "partial"
    assert any("Q2AP-0000-0006" in w and "no longer on this Meraki network" in w for w in job["result"]["warnings"])
    assert "HQ-DataCenter-AP6" in _aps(api, first_floor)


def test_meraki_import_image_failure_is_a_warning(api, monkeypatch):
    org_ref = _sample_org(api)

    def refuse(_plan_id):
        raise floor_plans.FloorImageFetchError("the image host answered HTTP 403")

    monkeypatch.setattr(sample, "sample_floor_image", refuse)
    job = _import(api, org_ref)
    assert job["status"] == "partial"
    assert not any(f["image"] for f in job["result"]["floors"])
    assert any("image not downloaded (the image host answered HTTP 403)" in w for w in job["result"]["warnings"])
    assert job["result"]["aps_placed"] == 6


def test_meraki_import_onto_a_fallback_floor_calibrated_by_anchors(api):
    org_ref = _sample_org(api)
    # The annex drawing: 40 m by 20 m at 10 px a meter.
    _, annex = _site_floor(api, "Example Annex", "Annex", image_width=400, image_height=200)
    result = _import(api, org_ref, fallback_floor_id=annex)["result"]
    assert result["aps_unassigned"] == []
    # No corners and no anchors yet: on the floor, unplaced.
    assert result["aps_unplaced"] == 3
    aps = _aps(api, annex)
    assert all(ap["x_pct"] is None for ap in aps.values())

    auto = api.post(f"/api/geo/floors/{annex}/aps/auto-place")
    assert auto.status_code == 200
    assert auto.json()["method"] is None and auto.json()["placed"] == 0 and auto.json()["message"]

    # Two anchors dragged to their place.
    for name, x in (("HQ-DataCenter-AP7", 0.2), ("HQ-DataCenter-AP8", 0.8)):
        resp = api.put(f"/api/geo/floors/{annex}/aps/{aps[name]['id']}", json={"x_pct": x, "y_pct": 0.5})
        assert resp.status_code == 200 and resp.json()["locked"] is True
    auto = api.post(f"/api/geo/floors/{annex}/aps/auto-place").json()
    assert auto["method"] == "anchors" and auto["placed"] == 1 and auto["skipped_no_location"] == 0
    ap9 = _aps(api, annex)["HQ-DataCenter-AP9"]
    assert (ap9["x_pct"], ap9["y_pct"]) == pytest.approx((0.5, 0.5), abs=0.01)
    assert ap9["position_source"] == "gps" and ap9["locked"] is False

    again = _import(api, org_ref, fallback_floor_id=annex)["result"]
    assert again["aps_kept"] == 2 and again["aps_unassigned"] == []
    assert _aps(api, annex)["HQ-DataCenter-AP9"]["position_source"] == "gps"


def test_meraki_import_without_radios(api):
    org_ref = _sample_org(api)
    result = _import(api, org_ref, read_radios=False)["result"]
    assert result["radios_read"] == 0
    ap = next(iter(_aps(api, result["floors"][0]["floor_id"]).values()))
    assert ap["radios"] == [] and ap["observed"] == [] and ap["observed_at"] is None and ap["rf_profile"] == ""


def test_meraki_import_is_callable_without_http(api):
    org_ref = _sample_org(api)
    org = _run(db_module.get_meraki_org(org_ref))
    images = []

    async def no_image(plan):
        images.append(plan["id"])
        return None

    result = _run(ap_planner.import_meraki_network(org, "N_1000", image_source=no_image, user="tester"))
    assert images == ["fp_sample_0001", "fp_sample_0002"]
    assert result["aps_placed"] == 6 and not any(f["image"] for f in result["floors"])


def test_meraki_import_request_checks(api):
    org_ref = _sample_org(api)
    url = "/api/geo/meraki/import"
    assert api.post(url, json={"org_ref": 999999, "network_id": "N_1"}).status_code == 404
    assert api.post(url, json={"org_ref": org_ref, "network_id": "N 1; x"}).status_code == 422
    assert api.post(url, json={"org_ref": org_ref, "network_id": ""}).status_code == 422
    assert api.post(url, json={"org_ref": org_ref, "network_id": "N_1", "site_id": 999999}).status_code == 404
    assert api.post(url, json={"org_ref": org_ref, "network_id": "N_1", "fallback_floor_id": 999999}).status_code == 404
    keyless = _run(db_module.create_meraki_org("Example keyless org", org_id="O_1"))
    resp = api.post(url, json={"org_ref": keyless["id"], "network_id": "N_1"})
    assert resp.status_code == 400
    geo_aps_routes._running_imports[org_ref] = "job"
    try:
        assert api.post(url, json={"org_ref": org_ref, "network_id": "N_1000"}).status_code == 409
    finally:
        geo_aps_routes._running_imports.clear()
    assert api.get("/api/geo/meraki/import/not-a-job").status_code == 404


def test_meraki_import_failure_is_generic(api, monkeypatch):
    org_ref = _sample_org(api)

    def boom(_network_id):
        raise RuntimeError("secret detail 203.0.113.9")

    monkeypatch.setattr(sample, "build_sample_floor_plan_raw", boom)
    resp = api.post("/api/geo/meraki/import", json={"org_ref": org_ref, "network_id": "N_1000"})
    job = _wait_for_import(api, resp.json()["job_id"])
    assert job["status"] == "failed"
    assert "secret detail" not in job["error"] and "203.0.113.9" not in job["error"]
    # The lock is released.
    assert org_ref not in geo_aps_routes._running_imports


# ── API: access points ────────────────────────────────────────────────────────


def test_ap_crud(api):
    _, floor = _site_floor(api)
    base = f"/api/geo/floors/{floor}/aps"
    radios = [{"band": "5", "enabled": True, "channel": 36, "width_mhz": 80, "power_dbm": 18}]
    placed = api.post(base, json={"name": " Planned 1 ", "x_pct": 0.25, "y_pct": 0.75, "radios": radios})
    assert placed.status_code == 201, placed.text
    ap = placed.json()
    assert ap["name"] == "Planned 1" and ap["locked"] is True and ap["position_source"] == "manual"
    assert ap["radios"] == radios and ap["observed"] == [] and ap["serial"] is None and ap["org_ref"] is None
    assert ap["status"] == "" and ap["clients"] is None and ap["utilization"] == []
    tray = api.post(base, json={"name": "Planned 2", "serial": "q2xx-aaaa-0002", "notes": "ceiling mount"}).json()
    assert tray["locked"] is False and tray["position_source"] is None and tray["x_pct"] is None
    assert tray["serial"] == "Q2XX-AAAA-0002" and tray["notes"] == "ceiling mount"

    listed = api.get(base).json()
    assert [a["name"] for a in listed] == ["Planned 1", "Planned 2"]
    floor_row = api.get(f"/api/geo/floors/{floor}").json()
    assert floor_row["ap_count"] == 2 and floor_row["vendor"] is None and floor_row["georeferenced"] is False

    one = f"{base}/{tray['id']}"
    moved = api.put(one, json={"x_pct": 0.5, "y_pct": 0.5}).json()
    assert (moved["x_pct"], moved["position_source"], moved["locked"]) == (0.5, "manual", True)
    unplaced = api.put(one, json={"x_pct": None, "y_pct": None}).json()
    assert (unplaced["x_pct"], unplaced["position_source"], unplaced["locked"]) == (None, None, True)
    unlocked = api.put(one, json={"locked": False, "name": "Renamed", "notes": ""}).json()
    assert unlocked["locked"] is False and unlocked["name"] == "Renamed" and unlocked["notes"] == ""
    cleared = api.put(one, json={"radios": []}).json()
    assert cleared["radios"] == []

    assert api.delete(one).status_code == 204
    assert api.delete(one).status_code == 404
    assert len(api.get(base).json()) == 1


def test_ap_not_found_and_conflicts(api):
    _, floor = _site_floor(api)
    _, other = _site_floor(api, "Example Depot", "Dock")
    base = f"/api/geo/floors/{floor}/aps"
    ap = api.post(base, json={"name": "A", "serial": "Q2XX-AAAA-0001"}).json()
    assert api.post(base, json={"name": "B", "serial": "Q2XX-AAAA-0001"}).status_code == 409
    # The same serial on another floor is fine.
    assert api.post(f"/api/geo/floors/{other}/aps", json={"name": "B", "serial": "Q2XX-AAAA-0001"}).status_code == 201
    assert api.get("/api/geo/floors/999999/aps").status_code == 404
    assert api.post("/api/geo/floors/999999/aps", json={"name": "x"}).status_code == 404
    assert api.put(f"{base}/999999", json={"name": "x"}).status_code == 404
    # An AP of another floor is unknown on this one.
    assert api.put(f"/api/geo/floors/{other}/aps/{ap['id']}", json={"name": "x"}).status_code == 404
    assert api.delete(f"/api/geo/floors/{other}/aps/{ap['id']}").status_code == 404
    assert api.post(f"/api/geo/floors/{other}/aps/{ap['id']}/reset-position").status_code == 404
    assert api.post("/api/geo/floors/999999/aps/auto-place").status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 201},
        {"name": "a", "x_pct": 1.5, "y_pct": 0.5},
        {"name": "a", "x_pct": -0.1, "y_pct": 0.5},
        {"name": "a", "x_pct": 0.5},
        {"name": "a", "serial": "Q2XX AAAA;0001"},
        {"name": "a", "radios": [{"band": "5"}, {"band": "5"}]},
        {"name": "a", "radios": [{"band": "2.4", "channel": 36}]},
        {"name": "a", "radios": [{"band": "5", "channel": 37}]},
        {"name": "a", "radios": [{"band": "6", "channel": 2}]},
        {"name": "a", "radios": [{"band": "2.4", "width_mhz": 80}]},
        {"name": "a", "radios": [{"band": "6", "width_mhz": 320}]},
        {"name": "a", "radios": [{"band": "5", "power_dbm": 37}]},
        {"name": "a", "radios": [{"band": "7"}]},
        {"name": "a", "notes": "x" * 2001},
    ],
)
def test_ap_create_refuses_bad_bodies(api, body):
    _, floor = _site_floor(api)
    assert api.post(f"/api/geo/floors/{floor}/aps", json=body).status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"x_pct": 0.5},
        {"x_pct": 0.5, "y_pct": None},
        {"y_pct": 2},
        {"name": ""},
        {"radios": [{"band": "2.4", "channel": 0}]},
        {"locked": "maybe"},
    ],
)
def test_ap_update_refuses_bad_bodies(api, body):
    _, floor = _site_floor(api)
    ap = api.post(f"/api/geo/floors/{floor}/aps", json={"name": "a"}).json()
    assert api.put(f"/api/geo/floors/{floor}/aps/{ap['id']}", json=body).status_code == 422


def test_reset_position_on_an_imported_floor_and_a_plain_one(api):
    org_ref = _sample_org(api)
    ground = _import(api, org_ref)["result"]["floors"][0]["floor_id"]
    ap1 = _aps(api, ground)["HQ-DataCenter-AP1"]
    api.put(f"/api/geo/floors/{ground}/aps/{ap1['id']}", json={"x_pct": 0.9, "y_pct": 0.9})
    reset = api.post(f"/api/geo/floors/{ground}/aps/{ap1['id']}/reset-position")
    assert reset.status_code == 200, reset.text
    body = reset.json()
    assert body["locked"] is False and body["position_source"] == "vendor"
    assert (body["x_pct"], body["y_pct"]) == pytest.approx((0.15, 0.30), abs=1e-4)
    # Auto-place on the georeferenced floor goes through the corners.
    auto = api.post(f"/api/geo/floors/{ground}/aps/auto-place").json()
    assert auto["method"] == "corners" and auto["placed"] == 3

    _, plain = _site_floor(api)
    ap = api.post(f"/api/geo/floors/{plain}/aps", json={"name": "a", "x_pct": 0.3, "y_pct": 0.3}).json()
    reset = api.post(f"/api/geo/floors/{plain}/aps/{ap['id']}/reset-position").json()
    assert reset["locked"] is False and reset["x_pct"] is None and reset["position_source"] is None


def test_planned_ap_with_a_serial_gets_the_live_state(api):
    _sample_org(api)
    _, floor = _site_floor(api)
    api.post(f"/api/geo/floors/{floor}/aps", json={"name": "Spare", "serial": "Q2AP-0000-0002"})
    assert _aps(api, floor)["Spare"]["status"] == "online"


def test_live_state_parses_a_snapshot_once_and_follows_a_new_one(api, monkeypatch):
    org_ref = _sample_org(api)
    ground = _import(api, org_ref)["result"]["floors"][0]["floor_id"]
    geo_aps_db._wireless_cache.clear()

    def section_reads(status: str = "online") -> int:
        with statements_counted(monkeypatch) as seen:
            assert _aps(api, ground)["HQ-DataCenter-AP1"]["status"] == status
        return sum("'wireless'" in sql for sql in seen)

    assert section_reads() == 1  # the snapshot body is parsed for its section
    assert section_reads() == 0  # the same snapshot: the newest-id lookup alone
    # A new collection stores a new snapshot: its section is read, once.
    columns = ", ".join(c for c in _run(pg_raw.table_columns("meraki_topology_snapshots")) if c != "id")
    _run(
        pg_raw.execute(
            f"INSERT INTO meraki_topology_snapshots ({columns}) "
            f"SELECT {columns} FROM meraki_topology_snapshots WHERE org_ref = $1 ORDER BY id DESC LIMIT 1",
            org_ref,
        )
    )
    assert section_reads() == 1
    assert section_reads() == 0
    # A source whose snapshots are gone loses its live state.
    _run(pg_raw.execute("DELETE FROM meraki_topology_snapshots WHERE org_ref = $1", org_ref))
    assert section_reads(status="") == 0
    assert org_ref not in geo_aps_db._wireless_cache


def test_floor_update_takes_size_and_image_dimensions(api):
    _, floor = _site_floor(api)
    url = f"/api/geo/floors/{floor}"
    resp = api.put(url, json={"width_m": 42.5, "height_m": 20, "image_width": 850, "image_height": 400})
    assert resp.status_code == 200, resp.text
    row = api.get(url).json()
    assert (row["width_m"], row["height_m"], row["image_width"], row["image_height"]) == (42.5, 20.0, 850, 400)
    assert api.put(url, json={"width_m": None}).status_code == 200
    row = api.get(url).json()
    assert row["width_m"] is None and row["height_m"] == 20.0
    for bad in ({"width_m": 0}, {"height_m": -3}, {"image_width": 0}, {"image_height": 1.5}):
        assert api.put(url, json=bad).status_code == 422, bad


def test_ap_changes_are_audited(api):
    _, floor = _site_floor(api)
    ap = api.post(f"/api/geo/floors/{floor}/aps", json={"name": "Audited"}).json()
    api.delete(f"/api/geo/floors/{floor}/aps/{ap['id']}")

    async def actions():
        conn = await db_module.get_db()
        try:
            cursor = await conn.execute("SELECT action FROM audit_events WHERE category = 'geolocation'")
            return {row[0] for row in await cursor.fetchall()}
        finally:
            await conn.close()

    assert {"geo_ap_create", "geo_ap_delete"} <= _run(actions())


# ── Permissions ───────────────────────────────────────────────────────────────


def test_feature_gating(api):
    org_ref = _sample_org(api)
    _, floor = _site_floor(api)
    ap = api.post(f"/api/geo/floors/{floor}/aps", json={"name": "Spare", "serial": "Q2AP-0000-0001"}).json()

    no_feature = user_client(api, "example-noplan", features=["topology"])
    assert no_feature.get(f"/api/geo/floors/{floor}/aps").status_code == 403
    assert no_feature.get("/api/geo/meraki/networks").status_code == 403

    reader = user_client(api, "example-reader", features=["floor-plan"])
    listed = reader.get(f"/api/geo/floors/{floor}/aps")
    assert listed.status_code == 200
    # No topology feature: no live state from the sources.
    assert listed.json()[0]["status"] == ""
    assert reader.post(f"/api/geo/floors/{floor}/aps", json={"name": "x"}).status_code == 403
    assert reader.put(f"/api/geo/floors/{floor}/aps/{ap['id']}", json={"name": "x"}).status_code == 403
    assert reader.post(f"/api/geo/floors/{floor}/aps/auto-place").status_code == 403
    assert reader.get("/api/geo/meraki/networks").status_code == 403

    writer = user_client(api, "example-writer", features=["floor-plan", "floor-plan.write"])
    assert writer.post(f"/api/geo/floors/{floor}/aps", json={"name": "x"}).status_code == 201
    # The Meraki import needs the topology feature as well.
    assert writer.post("/api/geo/meraki/import", json={"org_ref": org_ref, "network_id": "N_1000"}).status_code == 403

    planner = user_client(api, "example-planner", features=["floor-plan", "floor-plan.write", "topology"])
    assert planner.get(f"/api/geo/floors/{floor}/aps").json()[0]["status"] == "online"
    assert any(o["org_ref"] == org_ref for o in planner.get("/api/geo/meraki/networks").json())
    resp = planner.post("/api/geo/meraki/import", json={"org_ref": org_ref, "network_id": "N_1000"})
    assert resp.status_code == 202
    # Allowed to start and read it. The job itself does not run: this second
    # client's event loop ends with each request.
    assert planner.get(f"/api/geo/meraki/import/{resp.json()['job_id']}").status_code == 200


def test_floor_object_scope(api):
    org_ref = _sample_org(api)
    site_a, floor_a = _site_floor(api, "Example North", "N1")
    _, floor_b = _site_floor(api, "Example South", "S1")
    ap_b = api.post(f"/api/geo/floors/{floor_b}/aps", json={"name": "b"}).json()
    ap_a = api.post(f"/api/geo/floors/{floor_a}/aps", json={"name": "a", "serial": "Q2AP-0000-0001"}).json()
    rules = [{"model": "floor", "attribute": "site", "value_id": site_a, "can_write": False}]
    scoped = scope_rule_client(api, "example-scoped", rules, features=("floor-plan", "floor-plan.write", "topology"))
    assert scoped.get(f"/api/geo/floors/{floor_a}/aps").status_code == 200
    assert scoped.get(f"/api/geo/floors/{floor_b}/aps").status_code == 404
    assert scoped.put(f"/api/geo/floors/{floor_b}/aps/{ap_b['id']}", json={"name": "x"}).status_code == 404
    # Read-only on floor A.
    assert scoped.post(f"/api/geo/floors/{floor_a}/aps", json={"name": "x"}).status_code == 403
    assert scoped.delete(f"/api/geo/floors/{floor_a}/aps/{ap_a['id']}").status_code == 403
    assert scoped.post(f"/api/geo/floors/{floor_a}/aps/auto-place").status_code == 403
    # A source is no inventory object: no live state, no networks, no import.
    assert scoped.get(f"/api/geo/floors/{floor_a}/aps").json()[0]["status"] == ""
    assert scoped.get("/api/geo/meraki/networks").json() == []
    assert scoped.post("/api/geo/meraki/import", json={"org_ref": org_ref, "network_id": "N_1000"}).status_code == 403

    writer_rules = [{"model": "floor", "attribute": "site", "value_id": site_a, "can_write": True}]
    writer = scope_rule_client(api, "example-scoped-writer", writer_rules, features=("floor-plan", "floor-plan.write"))
    assert writer.post(f"/api/geo/floors/{floor_a}/aps", json={"name": "y"}).status_code == 201
    assert writer.post(f"/api/geo/floors/{floor_b}/aps", json={"name": "y"}).status_code == 404


def test_router_is_scope_enforced():
    from netcontrol.object_scope import SCOPE_ENFORCED_ROUTERS

    assert "netcontrol.routes.geo_aps:router" in SCOPE_ENFORCED_ROUTERS
    assert app_module.app is not None


# ── Imported networks, review, auto-sync ──────────────────────────────────────


def _with_new_ap(monkeypatch, serial: str = "Q2AP-0000-0010", name: str = "HQ-DataCenter-AP10") -> None:
    """The demo network with one more AP on its Ground Floor (beside AP1)."""
    original = sample.build_sample_floor_plan_raw

    def build(network_id):
        raw = original(network_id)
        if network_id != "N_1000":
            return raw

        def clone(device):
            return {**device, "serial": serial, "name": name, "mac": device["mac"][:-2] + serial[-2:]}

        ground = raw["floor_plans"][0]
        ground["devices"].append(clone(ground["devices"][0]))
        raw["devices"].append(clone(next(d for d in raw["devices"] if d["serial"] == "Q2AP-0000-0001")))
        return raw

    monkeypatch.setattr(sample, "build_sample_floor_plan_raw", build)


def _site_of(api, site_id: int) -> dict:
    resp = api.get(f"/api/geo/sites/{site_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _audits(action: str) -> list[str]:
    rows = _run(pg_raw.fetch('SELECT "user", detail FROM audit_events WHERE action = $1 ORDER BY id', action))
    return [f"{row['user']}|{row['detail']}" for row in rows]


def _wait_for_auto_sync(org_ref: int, passes: int) -> list[str]:
    """Wait for ``passes`` auto-sync audit lines and the source's guard to be
    released (the pass runs on the app's loop, in the background)."""
    for _ in range(500):
        lines = _audits("geo_meraki_auto_sync")
        if len(lines) >= passes and org_ref not in ap_planner.RUNNING_IMPORTS:
            return lines
        time.sleep(0.02)
    raise AssertionError("the auto-sync pass did not end")


def test_import_keeps_the_link_of_the_site_and_the_network(api, monkeypatch):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    site = _site_of(api, result["site_id"])
    [link] = site["ap_sources"]
    assert link["id"] == result["source_id"]
    assert {k: link[k] for k in ("org_ref", "org_name", "network_id", "network_name")} == {
        "org_ref": org_ref,
        "org_name": "Sample Organization (demo data)",
        "network_id": "N_1000",
        "network_name": "HQ-DataCenter",
    }
    assert link["fallback_floor_id"] is None and link["read_radios"] is True and link["auto_sync"] is True
    assert link["last_status"] == "completed" and link["last_synced_at"]
    assert link["last_message"].startswith("9 added, 2 floors, 6 APs placed, 3 unplaced")

    # A re-import updates the one link with its options.
    first_floor = result["floors"][1]["floor_id"]
    again = _import(api, org_ref, auto_sync=False, read_radios=False, fallback_floor_id=first_floor)["result"]
    assert again["source_id"] == link["id"]
    [link] = _site_of(api, result["site_id"])["ap_sources"]
    assert (link["auto_sync"], link["read_radios"], link["fallback_floor_id"]) == (False, False, first_floor)

    # A failed import records its outcome on the link.
    def boom(_network_id):
        raise RuntimeError("secret detail 203.0.113.9")

    monkeypatch.setattr(sample, "build_sample_floor_plan_raw", boom)
    org = _run(db_module.get_meraki_org(org_ref))
    with pytest.raises(ap_planner.ImportFailedError):
        _run(ap_planner.import_meraki_network(org, "N_1000"))
    [link] = _site_of(api, result["site_id"])["ap_sources"]
    assert link["last_status"] == "failed" and "secret" not in link["last_message"]
    assert link["last_message"] == "The floor plan import failed; see the server log for details"


def test_migration_0184_backfills_the_links_from_imported_floors(api):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    _run(pg_raw.execute("DELETE FROM geo_ap_sources"))
    # A floor of another form or of a source that is gone adds nothing.
    _, other = _site_floor(api, "Example Other", "O1")
    _run(pg_raw.execute("UPDATE geo_floors SET vendor_ref = 'meraki:999999:N_1:fp' WHERE id = $1", other))
    migration = importlib.import_module("routes.migrations.0184_ap_planner_sources")

    async def migrate():
        conn = await db_module.get_db()
        try:
            await migration.up(conn)
            await migration.up(conn)  # again: nothing changes
        finally:
            await conn.close()

    _run(migrate())
    [link] = _run(db_module.list_geo_ap_sources())
    assert (link["site_id"], link["org_ref"], link["network_id"]) == (result["site_id"], org_ref, "N_1000")
    assert link["auto_sync"] is True and link["read_radios"] is True and link["last_status"] == ""
    assert migration.VERSION == 184


def test_reimport_marks_new_aps_for_review(api, monkeypatch):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    ground = result["floors"][0]["floor_id"]
    assert not any(ap["needs_review"] for ap in _aps(api, ground).values())

    _with_new_ap(monkeypatch)
    _import(api, org_ref)
    aps = _aps(api, ground)
    new = aps["HQ-DataCenter-AP10"]
    # Placed from its map position, still to review.
    assert new["needs_review"] is True and new["x_pct"] is not None and new["position_source"] == "vendor"
    assert [name for name, ap in aps.items() if ap["needs_review"]] == ["HQ-DataCenter-AP10"]
    # Imported again: an AP already there is not new.
    _import(api, org_ref)
    assert _aps(api, ground)["HQ-DataCenter-AP10"]["needs_review"] is True

    url = f"/api/geo/floors/{ground}/aps/{new['id']}"
    assert api.put(url, json={"needs_review": True}).status_code == 422
    confirmed = api.put(url, json={"needs_review": False})
    assert confirmed.status_code == 200 and confirmed.json()["needs_review"] is False
    # Confirming changes nothing else.
    assert confirmed.json()["x_pct"] == new["x_pct"] and confirmed.json()["locked"] is False

    # Placing an AP by hand clears it too; the tray does not.
    _run(pg_raw.execute("UPDATE geo_ap_placements SET needs_review = 1 WHERE floor_id = $1", ground))
    ap1 = aps["HQ-DataCenter-AP1"]
    tray = api.put(f"/api/geo/floors/{ground}/aps/{ap1['id']}", json={"x_pct": None, "y_pct": None}).json()
    assert tray["needs_review"] is True and tray["locked"] is True
    placed = api.put(f"/api/geo/floors/{ground}/aps/{ap1['id']}", json={"x_pct": 0.4, "y_pct": 0.6}).json()
    assert placed["needs_review"] is False and placed["position_source"] == "manual"


def test_unlinked_network_imports_as_new(api, monkeypatch):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    resp = api.delete(f"/api/geo/ap-sources/{result['source_id']}")
    assert resp.status_code == 204
    assert _site_of(api, result["site_id"])["ap_sources"] == []
    # Unlinked only: the floors and APs stay.
    assert len(_aps(api, result["floors"][0]["floor_id"])) == 6
    _with_new_ap(monkeypatch)
    again = _import(api, org_ref)["result"]
    assert again["source_id"] != result["source_id"]
    assert not any(ap["needs_review"] for ap in _aps(api, result["floors"][0]["floor_id"]).values())
    assert api.delete(f"/api/geo/ap-sources/{result['source_id']}").status_code == 404


def test_aps_on_no_floor_plan_go_to_the_sites_first_floor(api, monkeypatch):
    org_ref = _sample_org(api)
    site, lobby = _site_floor(api, "Example HQ", "Lobby", floor_number=-1)
    result = _import(api, org_ref, site_id=site)["result"]
    assert result["aps_unassigned"] == [] and result["aps_unplaced"] == 3
    # The lobby comes first (floor number -1): no corners, so unplaced.
    assert sorted(_aps(api, lobby)) == ["HQ-DataCenter-AP7", "HQ-DataCenter-AP8", "HQ-DataCenter-AP9"]

    # A network with no floor plan into a site with no floor: unassigned.
    original = sample.build_sample_floor_plan_raw

    def no_plans(network_id):
        raw = original(network_id)
        raw["floor_plans"] = []
        return raw

    monkeypatch.setattr(sample, "build_sample_floor_plan_raw", no_plans)
    bare = api.post("/api/geo/sites", json={"name": "Example Bare"}).json()["id"]
    result = _import(api, org_ref, site_id=bare)["result"]
    assert result["floors"] == [] and len(result["aps_unassigned"]) == 9


def test_import_keeps_floor_images_unless_asked_to_refresh(api):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    org = _run(db_module.get_meraki_org(org_ref))
    asked: list[str] = []

    async def image(plan):
        asked.append(plan["id"])
        return sample.sample_floor_image(plan["id"])

    kept = _run(ap_planner.import_meraki_network(org, "N_1000", refresh_images=False, image_source=image))
    assert asked == [] and all(f["image"] for f in kept["floors"])
    # A floor without an image gets one even so.
    ground = result["floors"][0]["floor_id"]
    _run(pg_raw.execute("UPDATE geo_floors SET image_filename = NULL WHERE id = $1", ground))
    _run(ap_planner.import_meraki_network(org, "N_1000", refresh_images=False, image_source=image))
    assert asked == ["fp_sample_0001"]
    _run(ap_planner.import_meraki_network(org, "N_1000", image_source=image))
    assert asked == ["fp_sample_0001", "fp_sample_0001", "fp_sample_0002"]


@pytest.mark.parametrize(
    ("radios_refused", "profiles_refused", "warning"),
    [
        (True, True, "The organization radio status and RF profile read was refused"),
        (False, True, "The organization RF profile read was refused"),
        (False, False, None),
    ],
)
def test_read_network_without_per_ap_fallback(radios_refused, profiles_refused, warning):
    raw = sample.build_sample_floor_plan_raw("N_1000")
    refused = MerakiApiError("beta", status_code=403)
    answers = {
        "networks/N_1000": raw["network"],
        "networks/N_1000/floorPlans": raw["floor_plans"],
        "organizations/O_1/devices": raw["devices"],
        "organizations/O_1/wireless/radio/statuses/byDevice": refused if radios_refused else raw["radio_statuses"],
        "organizations/O_1/wireless/rfProfiles/assignments/byDevice": (
            refused if profiles_refused else raw["rf_profile_assignments"]
        ),
        "organizations/O_1/wireless/radio/overrides/byDevice": raw["radio_overrides"],
        "networks/N_1000/wireless/rfProfiles": raw["rf_profiles"],
    }
    client = _FakeMeraki(answers)
    data = asyncio.run(floor_plans.read_network(client, "O_1", "N_1000", per_ap_fallback=False))
    # The organization reads only: no call per AP.
    assert not any(c.startswith("devices/") for c in client.calls)
    # The RF profiles of the network are read when the radios and the profile of an AP are.
    assert len(client.calls) == (6 if radios_refused or profiles_refused else 7)
    if warning:
        assert len(data["warnings"]) == 1 and data["warnings"][0].startswith(warning)
    else:
        assert data["warnings"] == []
    assert data["radios_read"] == (0 if radios_refused else 9)
    if not radios_refused:
        # The demo AP set to Off in Meraki: its status says UP, the override off.
        assert data["radios"]["Q2AP-0000-0002"][0]["enabled"] is False
        assert data["radios"]["Q2AP-0000-0001"][0]["enabled"] is True
    assert (data["rf_profiles"] == {}) is profiles_refused


def test_auto_sync_warns_when_the_overrides_are_refused():
    raw = sample.build_sample_floor_plan_raw("N_1000")
    client = _FakeMeraki(
        {
            "networks/N_1000": raw["network"],
            "networks/N_1000/floorPlans": raw["floor_plans"],
            "organizations/O_1/devices": raw["devices"],
            "organizations/O_1/wireless/radio/statuses/byDevice": raw["radio_statuses"],
            "organizations/O_1/wireless/rfProfiles/assignments/byDevice": raw["rf_profile_assignments"],
            "organizations/O_1/wireless/radio/overrides/byDevice": MerakiApiError("x", status_code=403),
            "networks/N_1000/wireless/rfProfiles": raw["rf_profiles"],
        }
    )
    data = asyncio.run(floor_plans.read_network(client, "O_1", "N_1000", per_ap_fallback=False))
    assert not any(c.startswith("devices/") for c in client.calls)
    [warning] = data["warnings"]
    assert warning.startswith("The radios set to Off in Meraki were not read (HTTP 403)")
    assert data["overrides_unread"] == {ap["serial"] for ap in data["aps"]}


def test_auto_sync_after_a_collection_of_the_demo_source(api, monkeypatch):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    ground = result["floors"][0]["floor_id"]
    asked: list[str] = []
    original_image = sample.sample_floor_image

    def image(plan_id):
        asked.append(plan_id)
        return original_image(plan_id)

    monkeypatch.setattr(sample, "sample_floor_image", image)
    _with_new_ap(monkeypatch)
    sent = _channel(monkeypatch)

    # A new collection of the source: the network is imported again.
    resp = api.post("/api/sources/sample")
    assert resp.status_code == 201, resp.text
    [line] = _wait_for_auto_sync(org_ref, 1)
    # The new AP reaches the notification channels.
    [event] = sent
    assert event["alert_type"] == "ap_needs_location" and "HQ-DataCenter-AP10" in event["message"]
    assert line.startswith("auto-sync|Auto-synced Meraki network N_1000")
    new = _aps(api, ground)["HQ-DataCenter-AP10"]
    assert new["needs_review"] is True and new["x_pct"] is not None
    # The floors keep their images: none downloaded again.
    assert asked == []
    [link] = _site_of(api, result["site_id"])["ap_sources"]
    assert link["last_status"] == "completed" and "7 APs placed" in link["last_message"]
    assert "1 added" in line and link["last_message"].startswith("1 added, ")
    # The next pass finds nothing new: its outcome is on the link, not in the audit log.
    counts = _run(ap_planner.auto_sync_source(org_ref))
    assert counts == {"networks": 1, "synced": 1, "failed": 0, "skipped": 0}
    assert len(_audits("geo_meraki_auto_sync")) == 1 and len(sent) == 1
    [link] = _site_of(api, result["site_id"])["ap_sources"]
    assert link["last_status"] == "completed" and "added" not in link["last_message"]

    # The Dashboard task.
    pending = api.get("/api/geo/aps/pending").json()
    [site] = pending["sites"]
    assert pending["total"] == site["count"] == 4 and site["site_id"] == result["site_id"]
    assert site["aps"][0] == {
        "id": new["id"],
        "floor_id": ground,
        "floor_name": "Ground Floor",
        "name": "HQ-DataCenter-AP10",
        "reason": "new",
    }

    # A source whose networks are not set to auto-sync: nothing is read.
    api.put(f"/api/geo/ap-sources/{link['id']}", json={"auto_sync": False})
    counts = _run(ap_planner.auto_sync_source(org_ref))
    assert counts == {"networks": 0, "synced": 0, "failed": 0, "skipped": 0}


def test_auto_sync_pass_uses_each_links_settings(api, monkeypatch):
    org_ref = _sample_org(api)
    result = _import(api, org_ref, read_radios=False, fallback_floor_id=None)["result"]
    seen: list[tuple[str, dict]] = []

    async def fake_import(org, network_id, **options):
        seen.append((network_id, options))
        if network_id == "N_1001":
            raise ap_planner.ImportFailedError("Could not reach the Meraki API")
        return {**result, "warnings": []}

    # A second network of the source, set to auto-sync, and a third that is not.
    site = result["site_id"]
    _run(db_module.upsert_geo_ap_source(org_ref, "N_1001", site_id=site, auto_sync=True))
    _run(db_module.upsert_geo_ap_source(org_ref, "N_1002", site_id=site, auto_sync=False))
    monkeypatch.setattr(ap_planner, "import_meraki_network", fake_import)
    counts = _run(ap_planner.auto_sync_source(org_ref))
    assert counts == {"networks": 2, "synced": 1, "failed": 1, "skipped": 0}
    assert sorted(n for n, _ in seen) == ["N_1000", "N_1001"]
    options = dict(seen)["N_1000"]
    assert options == {
        "site_id": site,
        "fallback_floor_id": None,
        "read_radios": False,
        "auto_sync": True,
        "refresh_images": False,
        "per_ap_radio_fallback": False,
        "user": "auto-sync",
    }
    lines = _audits("geo_meraki_auto_sync")
    assert len(lines) == 2 and any("N_1001" in line and "failed: Could not reach" in line for line in lines)
    assert org_ref not in ap_planner.RUNNING_IMPORTS

    # One import per source: a pass is skipped while one runs.
    ap_planner.RUNNING_IMPORTS[org_ref] = "job"
    seen.clear()
    assert _run(ap_planner.auto_sync_source(org_ref))["skipped"] == 2 and seen == []
    assert ap_planner.RUNNING_IMPORTS[org_ref] == "job"
    ap_planner.RUNNING_IMPORTS.clear()


def test_auto_sync_failure_is_stored_and_the_collection_is_unaffected(api, monkeypatch):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]

    def boom(_network_id):
        raise RuntimeError("secret detail 203.0.113.9")

    monkeypatch.setattr(sample, "build_sample_floor_plan_raw", boom)
    resp = api.post("/api/sources/sample")
    assert resp.status_code == 201 and resp.json()["ok"] is True
    [line] = _wait_for_auto_sync(org_ref, 1)
    assert "failed: The floor plan import failed" in line and "secret" not in line
    [link] = _site_of(api, result["site_id"])["ap_sources"]
    assert link["last_status"] == "failed" and "secret" not in link["last_message"]

    # The hook never fails the collection, even when it cannot start.
    def refuse(_org):
        raise RuntimeError("no loop")

    monkeypatch.setattr(ap_planner, "start_auto_sync", refuse)
    assert api.post("/api/sources/sample").status_code == 201


def test_pending_aps_reasons_counts_and_scope(api, monkeypatch):
    org_ref = _sample_org(api)
    assert api.get("/api/geo/aps/pending").json() == {"total": 0, "sites": []}
    result = _import(api, org_ref)["result"]
    ground = result["floors"][0]["floor_id"]
    # A planned AP (no source) is never pending, placed or not.
    api.post(f"/api/geo/floors/{ground}/aps", json={"name": "Example Planned"})
    pending = api.get("/api/geo/aps/pending").json()
    [site] = pending["sites"]
    assert pending["total"] == 3 and site["floor_id"] == ground and site["site_name"] == result["site_name"]
    assert [(ap["name"], ap["reason"]) for ap in site["aps"]] == [
        ("HQ-DataCenter-AP7", "unplaced"),
        ("HQ-DataCenter-AP8", "unplaced"),
        ("HQ-DataCenter-AP9", "unplaced"),
    ]
    # Put in the tray by a person (locked): no longer pending.
    aps = _aps(api, ground)
    api.put(f"/api/geo/floors/{ground}/aps/{aps['HQ-DataCenter-AP9']['id']}", json={"x_pct": None, "y_pct": None})
    _with_new_ap(monkeypatch, "Q2AP-0000-0011", "HQ-DataCenter-AP11")
    _import(api, org_ref)
    [site] = api.get("/api/geo/aps/pending").json()["sites"]
    assert [(ap["name"], ap["reason"]) for ap in site["aps"]] == [
        ("HQ-DataCenter-AP11", "new"),
        ("HQ-DataCenter-AP7", "unplaced"),
        ("HQ-DataCenter-AP8", "unplaced"),
    ]
    # At most a few per site, with the full count; one query.
    with statements_counted(monkeypatch, this_thread=True) as seen:
        capped = _run(db_module.list_pending_geo_aps(per_site=2))
    assert len(seen) == 1
    assert capped["total"] == 3 and capped["sites"][0]["count"] == 3 and len(capped["sites"][0]["aps"]) == 2

    # Floor object scope: a caller limited to another site sees none.
    other_site, _ = _site_floor(api, "Example Elsewhere", "E1")
    rules = [{"model": "floor", "attribute": "site", "value_id": other_site, "can_write": False}]
    elsewhere = scope_rule_client(api, "example-elsewhere", rules, features=("floor-plan",))
    assert elsewhere.get("/api/geo/aps/pending").json() == {"total": 0, "sites": []}
    rules = [{"model": "floor", "attribute": "site", "value_id": result["site_id"], "can_write": False}]
    here = scope_rule_client(api, "example-here", rules, features=("floor-plan",))
    assert here.get("/api/geo/aps/pending").json()["total"] == 3
    # The floor plan feature is needed; the topology feature is not.
    assert (
        user_client(api, "example-pending-reader", features=["floor-plan"]).get("/api/geo/aps/pending").json()["total"]
        == 3
    )
    assert user_client(api, "example-no-plan", features=["topology"]).get("/api/geo/aps/pending").status_code == 403


def test_move_an_ap_to_another_floor_of_the_site(api, monkeypatch):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    ground, first = (f["floor_id"] for f in result["floors"])
    _with_new_ap(monkeypatch)
    _import(api, org_ref)
    aps = _aps(api, ground)
    new = aps["HQ-DataCenter-AP10"]

    moved = api.put(f"/api/geo/floors/{ground}/aps/{new['id']}", json={"floor_id": first})
    assert moved.status_code == 200, moved.text
    body = moved.json()
    assert body["floor_id"] == first and body["x_pct"] is None and body["y_pct"] is None
    assert body["position_source"] is None and body["locked"] is True and body["needs_review"] is True
    assert "HQ-DataCenter-AP10" in _aps(api, first) and "HQ-DataCenter-AP10" not in _aps(api, ground)
    # Locked: the next import leaves it on the floor it was moved to.
    _import(api, org_ref)
    assert "HQ-DataCenter-AP10" in _aps(api, first)
    # Also on a floor of no floor plan: an AP there is not added again.
    annex = api.post(f"/api/geo/sites/{result['site_id']}/floors", json={"name": "Annex", "floor_number": 5}).json()
    ap7 = aps["HQ-DataCenter-AP7"]
    assert api.put(f"/api/geo/floors/{ground}/aps/{ap7['id']}", json={"floor_id": annex["id"]}).status_code == 200
    again = _import(api, org_ref)["result"]
    assert again["aps_kept"] >= 1 and "HQ-DataCenter-AP7" not in _aps(api, ground)
    assert list(_aps(api, annex["id"])) == ["HQ-DataCenter-AP7"]

    # Moved and placed in one request: placed by hand, reviewed.
    ap1 = aps["HQ-DataCenter-AP1"]
    both = api.put(f"/api/geo/floors/{ground}/aps/{ap1['id']}", json={"floor_id": first, "x_pct": 0.3, "y_pct": 0.3})
    assert both.status_code == 200 and both.json()["floor_id"] == first and both.json()["x_pct"] == 0.3

    # The serial is on that floor already.
    ap2 = aps["HQ-DataCenter-AP2"]
    api.post(f"/api/geo/floors/{first}/aps", json={"name": "Example Spare", "serial": ap2["serial"]})
    clash = api.put(f"/api/geo/floors/{ground}/aps/{ap2['id']}", json={"floor_id": first})
    assert clash.status_code == 409
    # A floor of another site, an unknown floor.
    other_site, other_floor = _site_floor(api, "Example Elsewhere", "E1")
    url = f"/api/geo/floors/{ground}/aps/{ap2['id']}"
    assert api.put(url, json={"floor_id": other_floor}).status_code == 422
    assert api.put(url, json={"floor_id": 999999}).status_code == 404
    assert api.put(url, json={"floor_id": 0}).status_code == 422

    # Scope: write on both floors.
    site = result["site_id"]
    rules = [
        {"model": "floor", "attribute": "site", "value_id": site, "can_write": True},
        {"model": "floor", "attribute": "site", "value_id": other_site, "can_write": False},
    ]
    scoped = scope_rule_client(api, "example-mover", rules, features=("floor-plan", "floor-plan.write"))
    assert scoped.put(url, json={"floor_id": other_floor}).status_code == 403
    _, hidden_floor = _site_floor(api, "Example Hidden", "H1")
    assert scoped.put(url, json={"floor_id": hidden_floor}).status_code == 404
    ap3 = aps["HQ-DataCenter-AP3"]
    assert scoped.put(f"/api/geo/floors/{ground}/aps/{ap3['id']}", json={"floor_id": first}).status_code == 200


def test_ap_source_routes_and_gates(api):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    source = result["source_id"]
    first = result["floors"][1]["floor_id"]
    url = f"/api/geo/ap-sources/{source}"

    resp = api.put(url, json={"auto_sync": False, "read_radios": False, "fallback_floor_id": first})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["auto_sync"], body["read_radios"], body["fallback_floor_id"]) == (False, False, first)
    assert body["network_name"] == "HQ-DataCenter" and body["org_name"]
    # A key left out keeps its value; null clears the fallback floor.
    body = api.put(url, json={"fallback_floor_id": None}).json()
    assert body["fallback_floor_id"] is None and body["auto_sync"] is False
    assert api.put(url, json={"fallback_floor_id": 999999}).status_code == 404
    assert api.put("/api/geo/ap-sources/999999", json={"auto_sync": True}).status_code == 404

    # A Sync with the link's settings.
    sync = api.post(f"{url}/sync")
    assert sync.status_code == 202, sync.text
    job = _wait_for_import(api, sync.json()["job_id"])
    assert job["status"] == "completed" and job["result"]["source_id"] == source
    assert job["result"]["radios_read"] == 0  # the link reads no radios now
    assert _site_of(api, result["site_id"])["ap_sources"][0]["auto_sync"] is False
    assert len(_audits("geo_meraki_sync")) == 1 and len(_audits("geo_meraki_sync_start")) == 1
    # One import per source.
    geo_aps_routes._running_imports[org_ref] = "job"
    assert api.post(f"{url}/sync").status_code == 409
    geo_aps_routes._running_imports.clear()
    assert api.post("/api/geo/ap-sources/999999/sync").status_code == 404

    # Gates: topology and floor-plan.write, no scope restriction.
    reader = user_client(api, "example-src-reader", features=["floor-plan", "topology"])
    assert reader.put(url, json={"auto_sync": True}).status_code == 403
    assert reader.post(f"{url}/sync").status_code == 403
    assert reader.delete(url).status_code == 403
    writer = user_client(api, "example-src-writer", features=["floor-plan", "floor-plan.write"])
    assert writer.put(url, json={"auto_sync": True}).status_code == 403
    assert writer.delete(url).status_code == 403
    assert writer.post(f"{url}/sync").status_code == 403
    rules = [{"model": "floor", "attribute": "site", "value_id": result["site_id"], "can_write": True}]
    scoped = scope_rule_client(
        api, "example-src-scoped", rules, features=("floor-plan", "floor-plan.write", "topology")
    )
    assert scoped.put(url, json={"auto_sync": True}).status_code == 403
    assert scoped.delete(url).status_code == 403
    planner = user_client(api, "example-src-planner", features=["floor-plan", "floor-plan.write", "topology"])
    assert planner.put(url, json={"auto_sync": True}).json()["auto_sync"] is True
    assert planner.delete(url).status_code == 204


def test_site_detail_lists_its_imported_networks_by_feature_and_scope(api):
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    site = result["site_id"]
    assert [s["network_id"] for s in _site_of(api, site)["ap_sources"]] == ["N_1000"]
    assert set(_site_of(api, site)["ap_sources"][0]) == {
        "id",
        "org_ref",
        "org_name",
        "network_id",
        "network_name",
        "fallback_floor_id",
        "read_radios",
        "auto_sync",
        "last_synced_at",
        "last_status",
        "last_message",
    }
    reader = user_client(api, "example-site-reader", features=["floor-plan"])
    assert reader.get(f"/api/geo/sites/{site}").json()["ap_sources"] == []
    rules = [{"model": "site", "attribute": "site", "value_id": site, "can_write": True}]
    scoped = scope_rule_client(api, "example-site-scoped", rules, features=("floor-plan", "topology"))
    detail = scoped.get(f"/api/geo/sites/{site}")
    assert detail.status_code == 200 and detail.json()["ap_sources"] == []
    planner = user_client(api, "example-site-planner", features=["floor-plan", "topology"])
    assert len(planner.get(f"/api/geo/sites/{site}").json()["ap_sources"]) == 1


# ── The alert of new APs ──────────────────────────────────────────────────────


def _channel(monkeypatch) -> list[dict]:
    """The AP planner alerts that reach the notification channels (the hook
    every alert takes; the demo collection raises alerts of its own)."""
    sent: list[dict] = []

    async def capture(event: dict) -> None:
        if event.get("alert_type") == ap_planner.ALERT_TYPE:
            sent.append(event)

    monkeypatch.setattr(notification_channels, "on_alert_created", capture)
    return sent


def _alerted_site(api, monkeypatch) -> tuple[int, dict, dict, list[dict]]:
    """The demo network imported, then imported again with a new AP: the
    site's alert is open. Returns org_ref, the first result, the new AP and
    what the channels got."""
    sent = _channel(monkeypatch)
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    _with_new_ap(monkeypatch)
    _import(api, org_ref)
    new = _aps(api, result["floors"][0]["floor_id"])["HQ-DataCenter-AP10"]
    assert len(sent) == 1 and _run(db_module.get_geo_ap_alert(result["site_id"]))
    return org_ref, result, new, sent


def test_import_result_says_whether_it_is_a_reimport(api):
    org_ref = _sample_org(api)
    first = _import(api, org_ref)["result"]
    assert first["reimport"] is False and first["aps_added"] == 9
    again = _import(api, org_ref)["result"]
    assert again["reimport"] is True and again["aps_added"] == 0


def test_new_aps_message_names_five_and_links_the_planner():
    aps = [{"id": n, "floor_id": 4, "floor_name": "L1", "name": f"Example-AP{n}", "reason": "new"} for n in range(1, 6)]
    site = {"site_id": 3, "site_name": "Example Campus", "count": 7, "floor_id": 4, "aps": aps}
    assert ap_planner.new_aps_message(site) == (
        "7 new access points at Example Campus need a location: Example-AP1, Example-AP2, Example-AP3, "
        "Example-AP4, Example-AP5 and 2 more. AP Planner: /network-tools/ap-planner?site=3&floor=4"
    )
    one = {**site, "count": 1, "aps": [{**aps[0], "id": 17, "floor_id": 5}]}
    assert ap_planner.new_aps_message(one) == (
        "1 new access point at Example Campus needs a location: Example-AP1. "
        "AP Planner: /network-tools/ap-planner?site=3&floor=5&ap=17"
    )
    # Under a public base URL the link is absolute; the rest is the same.
    base = "https://plexus.example.com"
    assert ap_planner.new_aps_message(site, base) == ap_planner.new_aps_message(site).replace(
        "AP Planner: /", f"AP Planner: {base}/"
    )
    assert ap_planner.new_aps_message(one, base).endswith(
        "AP Planner: https://plexus.example.com/network-tools/ap-planner?site=3&floor=5&ap=17"
    )
    # The Dashboard row's link stays an in-app path.
    assert ap_planner.planner_link(3, 5, 17) == "/network-tools/ap-planner?site=3&floor=5&ap=17"


def test_new_ap_alert_is_raised_once_per_site_and_updated(api, monkeypatch):
    sent = _channel(monkeypatch)
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    site, ground = result["site_id"], result["floors"][0]["floor_id"]
    # A first import raises nothing; nor does a re-import that adds nothing.
    _import(api, org_ref)
    assert sent == [] and _run(db_module.get_geo_ap_alert(site)) is None

    _with_new_ap(monkeypatch)
    _import(api, org_ref)
    new = _aps(api, ground)["HQ-DataCenter-AP10"]
    [event] = sent
    assert {k: event[k] for k in ("host_id", "hostname", "alert_type", "metric", "severity", "dedup_key")} == {
        "host_id": None,
        "hostname": "HQ-DataCenter",
        "alert_type": "ap_needs_location",
        "metric": "ap_needs_location",
        "severity": "warning",
        "dedup_key": f"ap_needs_location:site:{site}",
    }
    assert event["message"] == (
        "1 new access point at HQ-DataCenter needs a location: HQ-DataCenter-AP10. "
        f"AP Planner: /network-tools/ap-planner?site={site}&floor={ground}&ap={new['id']}"
    )
    assert event["value"] == 1.0
    # Stored as the site's open alert; no monitoring alert: a site has no host.
    assert _run(db_module.get_geo_ap_alert(site))["ap_count"] == 1
    assert _run(pg_raw.fetchval("SELECT COUNT(*) FROM monitoring_alerts WHERE alert_type = 'ap_needs_location'")) == 0

    # Nothing added: nothing sent.
    _import(api, org_ref)
    assert len(sent) == 1
    # One more new AP while it is open: the alert is updated, nothing sent.
    _with_new_ap(monkeypatch, "Q2AP-0000-0011", "HQ-DataCenter-AP11")
    _import(api, org_ref)
    assert len(sent) == 1
    alert = _run(db_module.get_geo_ap_alert(site))
    assert alert["ap_count"] == 2
    assert alert["message"] == (
        "2 new access points at HQ-DataCenter need a location: HQ-DataCenter-AP10, HQ-DataCenter-AP11. "
        f"AP Planner: /network-tools/ap-planner?site={site}&floor={ground}"
    )
    # One open alert per site, whoever opens it.
    assert _run(db_module.open_geo_ap_alert(site, 2, "x")) is False

    # Confirmed and placed: closed when the last new AP is.
    aps = _aps(api, ground)
    api.put(f"/api/geo/floors/{ground}/aps/{aps['HQ-DataCenter-AP10']['id']}", json={"needs_review": False})
    # One still waits: the stored count and text are the remaining AP's; nothing sent.
    alert = _run(db_module.get_geo_ap_alert(site))
    assert alert["ap_count"] == 1 and alert["message"] == (
        "1 new access point at HQ-DataCenter needs a location: HQ-DataCenter-AP11. "
        f"AP Planner: /network-tools/ap-planner?site={site}&floor={ground}&ap={aps['HQ-DataCenter-AP11']['id']}"
    )
    assert len(sent) == 1
    api.put(f"/api/geo/floors/{ground}/aps/{aps['HQ-DataCenter-AP11']['id']}", json={"x_pct": 0.5, "y_pct": 0.5})
    assert _run(db_module.get_geo_ap_alert(site)) is None

    # A later new AP opens a new alert, sent again.
    _with_new_ap(monkeypatch, "Q2AP-0000-0012", "HQ-DataCenter-AP12")
    _import(api, org_ref)
    assert len(sent) == 2 and "HQ-DataCenter-AP12" in sent[1]["message"]


def test_new_ap_alert_links_under_the_public_base_url(api, monkeypatch):
    saved = api.put("/api/admin/public-url", json={"base_url": "https://plexus.example.com/"})
    assert saved.status_code == 200, saved.text
    org_ref, result, new, sent = _alerted_site(api, monkeypatch)
    site, ground = result["site_id"], result["floors"][0]["floor_id"]
    base = "https://plexus.example.com/network-tools/ap-planner"
    # Sent and stored with the same absolute link.
    [event] = sent
    assert event["message"].endswith(f"AP Planner: {base}?site={site}&floor={ground}&ap={new['id']}")
    assert _run(db_module.get_geo_ap_alert(site))["message"] == event["message"]
    # Updated while open: the stored text keeps the absolute link.
    _with_new_ap(monkeypatch, "Q2AP-0000-0011", "HQ-DataCenter-AP11")
    _import(api, org_ref)
    assert len(sent) == 1
    assert _run(db_module.get_geo_ap_alert(site))["message"].endswith(f"AP Planner: {base}?site={site}&floor={ground}")
    # Cleared: back to the in-app path.
    assert api.put("/api/admin/public-url", json={"base_url": ""}).json() == {"base_url": ""}
    _with_new_ap(monkeypatch, "Q2AP-0000-0012", "HQ-DataCenter-AP12")
    _import(api, org_ref)
    assert _run(db_module.get_geo_ap_alert(site))["message"].endswith(
        f"AP Planner: /network-tools/ap-planner?site={site}&floor={ground}"
    )


@pytest.mark.parametrize("change", ["place", "confirm", "delete", "unlink", "delete_floor", "move_and_place"])
def test_new_ap_alert_resolves(api, monkeypatch, change):
    org_ref, result, new, sent = _alerted_site(api, monkeypatch)
    site, (ground, first) = result["site_id"], (f["floor_id"] for f in result["floors"])
    url = f"/api/geo/floors/{ground}/aps/{new['id']}"
    if change == "place":
        resp = api.put(url, json={"x_pct": 0.2, "y_pct": 0.3})
    elif change == "confirm":
        resp = api.put(url, json={"needs_review": False})
    elif change == "delete":
        resp = api.delete(url)
    elif change == "unlink":
        resp = api.delete(f"/api/geo/ap-sources/{result['source_id']}")
        # Unlinked: the APs it added are no longer new.
        assert _aps(api, ground)["HQ-DataCenter-AP10"]["needs_review"] is False
    elif change == "delete_floor":
        resp = api.delete(f"/api/geo/floors/{ground}")
    else:
        resp = api.put(url, json={"floor_id": first, "x_pct": 0.4, "y_pct": 0.4})
    assert resp.status_code in (200, 204), resp.text
    assert _run(db_module.get_geo_ap_alert(site)) is None
    assert api.get("/api/geo/aps/pending").json()["sites"] == [] or all(
        ap["reason"] == "unplaced" for s in api.get("/api/geo/aps/pending").json()["sites"] for ap in s["aps"]
    )
    assert len(sent) == 1  # a resolve sends nothing


def test_new_ap_alert_stays_open_while_an_ap_is_only_moved(api, monkeypatch):
    _, result, new, _ = _alerted_site(api, monkeypatch)
    ground, first = (f["floor_id"] for f in result["floors"])
    moved = api.put(f"/api/geo/floors/{ground}/aps/{new['id']}", json={"floor_id": first}).json()
    # Moved to a floor, not yet placed: still new, the alert stays.
    assert moved["needs_review"] is True
    assert _run(db_module.get_geo_ap_alert(result["site_id"])) is not None


def test_new_ap_alert_follows_a_suppression_of_its_metric(api, monkeypatch):
    sent = _channel(monkeypatch)
    org_ref = _sample_org(api)
    result = _import(api, org_ref)["result"]
    suppression = _run(
        db_module.create_alert_suppression("Example mute", "2099-01-01 00:00:00", metric="ap_needs_location")
    )
    _with_new_ap(monkeypatch)
    _import(api, org_ref)
    # Muted: nothing sent, nothing open; the AP is still to review.
    assert sent == [] and _run(db_module.get_geo_ap_alert(result["site_id"])) is None
    _run(db_module.delete_alert_suppression(suppression))
    _with_new_ap(monkeypatch, "Q2AP-0000-0011", "HQ-DataCenter-AP11")
    _import(api, org_ref)
    [event] = sent
    assert event["message"].startswith("2 new access points at HQ-DataCenter need a location")


def test_new_ap_alert_failure_never_fails_the_import(api, monkeypatch):
    sent = _channel(monkeypatch)
    org_ref = _sample_org(api)
    _import(api, org_ref)

    async def broken(*_args, **_kw):
        raise RuntimeError("no table")

    monkeypatch.setattr(db_module, "open_geo_ap_alert", broken)
    _with_new_ap(monkeypatch)
    job = _import(api, org_ref)
    assert job["status"] == "completed" and job["result"]["aps_added"] == 1 and sent == []


def test_new_ap_alert_scope_and_what_a_limited_user_sees(api, monkeypatch):
    _, result, _, _ = _alerted_site(api, monkeypatch)
    site = result["site_id"]
    # The alert went to the channels only: Active Alerts (inventory hosts,
    # filtered by host group) has no row of it for anyone.
    assert api.get("/api/monitoring/alerts").status_code == 200
    assert not any(a.get("alert_type") == "ap_needs_location" for a in _alert_rows(api))
    # What a user sees of it is the Dashboard task, under floor scope.
    other_site, _ = _site_floor(api, "Example Elsewhere", "E1")
    rules = [{"model": "floor", "attribute": "site", "value_id": other_site, "can_write": False}]
    elsewhere = scope_rule_client(api, "example-alert-elsewhere", rules, features=("floor-plan",))
    assert elsewhere.get("/api/geo/aps/pending").json() == {"total": 0, "sites": []}
    rules = [{"model": "floor", "attribute": "site", "value_id": site, "can_write": False}]
    here = scope_rule_client(api, "example-alert-here", rules, features=("floor-plan",))
    reasons = [ap["reason"] for s in here.get("/api/geo/aps/pending").json()["sites"] for ap in s["aps"]]
    assert reasons[0] == "new"
    no_plan = user_client(api, "example-alert-noplan", features=["topology"])
    assert no_plan.get("/api/geo/aps/pending").status_code == 403


def _alert_rows(api) -> list[dict]:
    body = api.get("/api/monitoring/alerts").json()
    return body if isinstance(body, list) else body.get("alerts", [])
