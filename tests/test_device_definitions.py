"""Device definitions read by the monitoring poll
(netcontrol/device_definitions): each kind of reading (CPU, memory and
uptime, readers by name, declared power, fan and temperature tables, special
readings) on central and through a remote poller's work, a broken
definition refused with its line and never in the way of the others, and
unchanged results for the vendors supported before. An invented vendor
under the reserved enterprise number 99999; invented hosts only."""

from __future__ import annotations

import asyncio
import copy
import importlib
import json
import re
from dataclasses import replace
from pathlib import Path

import netcontrol.routes.metrics_engine as metrics_engine
import netcontrol.routes.state as state
import pytest
import routes.database as db
import yaml
from netcontrol import (
    custom_oids,
    device_definitions as dd,
    device_recognition as recognition,
    environment_health as env,
    health_checks as hc,
    power_units,
    remote_poller as rp,
    snmp_health as sh,
    storage_units,
)
from netcontrol.device_definitions import catalogue, preview, support_file
from netcontrol.integrations.software.versions import classify_host
from netcontrol.integrations.synology import snmp as synology_snmp
from netcontrol.remote_poller_protocol import clean_result
from netcontrol.routes import snmp
from starlette.testclient import TestClient

from mcp_helpers import CsrfClient, admin_client, create_user, user_client
from snmp_health_fakes import SYS_UPTIME, Agent, add_host, evaluate, open_alerts, poll
from test_meraki_topology import api  # noqa: F401 - the fixture is used by name
from test_remote_pollers import _WORK, _poller_call, _setup
from test_synology_nas import _V2C, _fake_snmp_agent

BASE = "1.3.6.1.4.1.99999"
CPU = f"{BASE}.1.1.1"
MEM_USED = f"{BASE}.1.2.1"
MEM_TOTAL = f"{BASE}.1.2.2"
PSU_NAME = f"{BASE}.2.1.2"
PSU_STATE = f"{BASE}.2.1.3"
SENSOR_NAME = f"{BASE}.3.1.2"
SENSOR_STATE = f"{BASE}.3.1.3"
SESSIONS = f"{BASE}.4.1.0"
MODE = f"{BASE}.4.2.0"
TUNNEL_NAME = f"{BASE}.5.1.2"
TUNNEL_BYTES = f"{BASE}.5.1.3"
TCP_ESTAB = "1.3.6.1.2.1.6.9.0"  # tcpCurrEstab
MB = 1048576

ACME = f"""\
schema: 1
key: acme_gateway
revision: 3
title: Acme Gateway
vendor: Acme
device_type: acme_gateway
also_device_types: [acme_gateway_ha]
category: firewall

match:
  sys_object_id: ["{BASE}.1"]
  sys_descr_any: [acme]

identity:
  version:
    - oid: "{BASE}.1.9.0"
      after: "v"
      until: ","

cpu:
  oid: "{CPU}"
  walk: true
memory:
  used: "{MEM_USED}"
  total: "{MEM_TOTAL}"

health:
  - use: standard
  - table: psu
    kinds: [power]
    state_oid: "{PSU_STATE}"
    states: {{1: [ok, ok], 2: [failed, down], 3: [not present, absent]}}
    name_oid: "{PSU_NAME}"
  - table: sensors
    kinds: [fan, temperature]
    state_oid: "{SENSOR_STATE}"
    states: {{1: [normal, ok], 2: [warning, down], 3: [critical, down]}}
    name_oid: "{SENSOR_NAME}"
    kind_by_name:
      - {{any: [fan], kind: fan}}
      - {{any: [temp, thermal], kind: temperature}}
    severities: {{2: warning, 3: critical}}

readings:
  - metric_name: acme_sessions
    label: Active sessions
    oid: "{SESSIONS}"
    type: gauge
  - metric_name: acme_mode
    label: Mode
    oid: "{MODE}"
    type: enum
    enum: {{1: active, 2: standby}}
  - metric_name: acme_tunnel_bytes
    label: Tunnel bytes
    oid: "{TUNNEL_BYTES}"
    table: true
    label_oid: "{TUNNEL_NAME}"
    type: gauge
    aggregate: sum
"""

# What an invented Acme gateway answers: two processors, 512 of 2048 MB
# used, a failed and an absent power supply, a critical temperature sensor,
# a fan in warning, a row no rule names, a fan in a state the definition
# does not list, and two tunnels.
ROWS = {
    f"{SYS_UPTIME}.0": 360000,
    f"{CPU}.1": 30,
    f"{CPU}.2": 50,
    f"{MEM_USED}.1": 512 * MB,
    f"{MEM_TOTAL}.1": 2048 * MB,
    f"{PSU_STATE}.1": 1,
    f"{PSU_STATE}.2": 2,
    f"{PSU_STATE}.3": 3,
    f"{SENSOR_STATE}.1": 1,
    f"{SENSOR_STATE}.2": 3,
    f"{SENSOR_STATE}.3": 2,
    f"{SENSOR_STATE}.4": 2,
    f"{SENSOR_STATE}.5": 9,
    f"{TUNNEL_BYTES}.1": 100,
    f"{TUNNEL_BYTES}.2": 250,
    f"{TUNNEL_NAME}.1": "tun-a",
    f"{TUNNEL_NAME}.2": "tun-b",
}
ANSWERS = {
    f"{PSU_NAME}.2": "PSU B",
    f"{SENSOR_NAME}.2": "Inlet Temp",
    f"{SENSOR_NAME}.3": "Fan Tray 1",
    f"{SENSOR_NAME}.4": "Mystery",
    f"{SENSOR_NAME}.5": "Fan Tray 2",
    SESSIONS: 412,
    MODE: 2,
}
CUSTOM_METRICS = {"custom_acme_sessions": 412.0, "custom_acme_mode": 2.0, "custom_acme_tunnel_bytes": 350.0}


def _reset() -> None:
    dd.install(None)
    custom_oids.clear_cache()
    custom_oids._COUNTERS.clear()
    hc.forget_all()


@pytest.fixture(autouse=True)
def _fresh_state():
    _reset()
    yield
    _reset()


def _acme() -> dd.Definition:
    return dd.parse_definition(ACME)


API = "/api/device-definitions"


@pytest.fixture
def definition_admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def _saved(client, key="acme_gateway"):
    return next(r for r in client.get(API).json()["definitions"] if r["key"] == key and r["source"] == "custom")


def _toggle(client, row):
    return client.post(
        f"{API}/{row['key']}/enabled", json={"enabled": not row["enabled"], "updated_at": row["updated_at"]}
    )


def test_definition_create_activate_edit_usage_export_and_import(definition_admin):
    admin = definition_admin
    group = asyncio.run(db.create_group("gateways"))
    host = asyncio.run(db.add_host(group, "gateway-a", "192.0.2.43", "acme_gateway_ha"))
    assert admin.post(API, json={"body": ACME}).status_code == 201
    saved = _saved(admin)
    assert not saved["enabled"] and not saved["active_types"]
    assert dd.definition_for("acme_gateway") is None
    assert _toggle(admin, saved).status_code == 200
    enabled = _saved(admin)
    assert enabled["active_types"] == ["acme_gateway", "acme_gateway_ha"]
    assert [h["id"] for h in admin.get(API).json()["hosts"] if h["device_type"] in enabled["active_types"]] == [host]
    assert asyncio.run(metrics_engine.resolve_oids_for_device("acme_gateway_ha"))["cpu_oid"] == CPU
    changed = ACME.replace("revision: 3", "revision: 4").replace(CPU, f"{BASE}.1.6")
    url = f"{API}/acme_gateway"
    create_user(admin, "editor", role="admin")
    browser = TestClient(admin.raw.app)
    assert browser.get(API).status_code == 401
    login = browser.post("/api/auth/login", json={"username": "editor", "password": "password123"})
    other = CsrfClient(browser, login.json()["csrf_token"])
    assert other.put(url, json={"body": changed, "updated_at": _saved(other)["updated_at"]}).status_code == 200
    assert asyncio.run(metrics_engine.resolve_oids_for_device("acme_gateway_ha"))["cpu_oid"] == f"{BASE}.1.6"
    # A second open editor cannot silently replace the first one's change.
    stale = admin.put(url, json={"body": ACME, "updated_at": enabled["updated_at"]})
    assert stale.status_code == 409 and "editor" in stale.json()["error"]["message"]
    exported = admin.get(f"{API}/custom/acme_gateway")
    assert exported.text == changed and "acme_gateway.yaml" in exported.headers["content-disposition"]
    assert admin.post(API, json={"body": ACME}).status_code == 409
    assert _toggle(admin, _saved(admin)).status_code == 200
    assert dd.definition_for("acme_gateway") is None
    assert admin.delete(url, params={"updated_at": _saved(admin)["updated_at"]}).status_code == 200
    assert admin.get(f"{API}/custom/acme_gateway").status_code == 404
    assert admin.post(API, json={"body": exported.text}).status_code == 201
    assert _saved(admin)["revision"] == 4 and not _saved(admin)["enabled"]


def test_definition_import_uses_shipped_validation_and_prevents_alias_collision(definition_admin):
    admin = definition_admin
    for bad in (ACME.replace("schema: 1", "schema: 9"), ACME.replace(CPU, "bad"), ACME + "vendor: Duplicate\n"):
        with pytest.raises(dd.DefinitionError) as refused:
            dd.parse_definition(bad)
        response = admin.post(API, json={"body": bad})
        assert response.status_code == 422 and str(refused.value.problems[0]) in response.json()["error"]["message"]
    assert not asyncio.run(db.get_device_definitions())
    assert admin.post(API, json={"body": ACME}).status_code == 201
    assert _toggle(admin, _saved(admin)).status_code == 200
    other = ACME.replace("key: acme_gateway", "key: second").replace("device_type: acme_gateway", "device_type: new")
    assert admin.post(API, json={"body": other}).status_code == 201
    second = _saved(admin, "second")
    assert "Acme Gateway" in second["same_match"]
    assert _toggle(admin, second).status_code == 409
    assert dd.definition_for("acme_gateway_ha").key == "acme_gateway"


def test_definition_preview_reads_only_and_checks_access(definition_admin, monkeypatch):
    admin = definition_admin
    gid = asyncio.run(db.create_group("preview"))
    host_id = asyncio.run(db.add_host(gid, "preview-a", "192.0.2.44", "unknown"))
    outside = asyncio.run(db.create_group("other"))
    user = user_client(admin, "reader", features=["monitoring"], read_groups=[outside])
    assert user.get(API).json()["hosts"] == []
    assert user.post(API, json={"body": ACME}).status_code == 403
    agent = Agent(
        ROWS,
        {
            **ANSWERS,
            "1.3.6.1.2.1.1.1.0": "Acme",
            recognition.SYS_OBJECT_ID_OID: f"{BASE}.1.7",
            f"{BASE}.1.9.0": "v1.2, build",
        },
    )

    async def get(address, _timeout, config, oids, **kwargs):
        assert address == "192.0.2.44" and config["enabled"]
        return await agent.get(oids), None

    async def walk(address, _timeout, config, oid, **kwargs):
        return await agent.walk(oid), None

    monkeypatch.setattr(snmp, "_snmp_get_values", get)
    monkeypatch.setattr(snmp, "_snmp_walk", walk)
    monkeypatch.setattr(snmp, "PYSMNP_AVAILABLE", True)
    monkeypatch.setattr(snmp, "SnmpEngine", None)
    monkeypatch.setattr(state, "_resolve_host_snmp_config", lambda host: {"enabled": True})
    draft = {"host_id": host_id, "body": ACME.replace("type: gauge", "type: counter", 1)}
    assert user.post(f"{API}/test", json=draft).status_code == 403
    assert admin.post(f"{API}/test", json={**draft, "host_id": 999999}).status_code == 404
    assert not agent.gets
    before = asyncio.run(db.get_host(host_id))
    response = admin.post(f"{API}/test", json=draft)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["matched"] and result["identity"]["version"]["value"] == "1.2"
    assert result["cpu_percent"] == 40 and result["memory"]["memory_percent"] == 25
    assert result["tables"]["def_acme_gateway_psu"][1]["class"] == "down"
    assert result["readings"][0]["values"] == [["", 412, None]]
    assert not custom_oids._COUNTERS
    assert not asyncio.run(db.get_device_definitions()) and dd.definition_for("acme_gateway") is None
    assert asyncio.run(db.get_host(host_id)) == before
    agent.silent_gets = True
    assert admin.post(f"{API}/test", json=draft).status_code == 502
    monkeypatch.setattr(snmp, "PYSMNP_AVAILABLE", False)
    assert admin.post(f"{API}/test", json=draft).status_code == 503


# ── The support file of a device no definition fits ──────────────────────────

SYSTEM = "1.3.6.1.2.1.1"
SERIAL_COLUMN = "1.3.6.1.2.1.47.1.1.1.1.11"
# (what it counts as, instance, what the device answers, what the file holds)
PRIVATE = [
    (
        "addresses",
        f"{BASE}.9.1.0",
        "peer 198.51.100.7/24 via 2001:db8:1::9 at 00:11:22:33:44:55",
        r"peer 192\.0\.2\.\d+/24 via 2001:db8::[0-9a-f]+ at 00:00:5e:00:53:[0-9a-f]{2}",
    ),
    ("addresses", f"{BASE}.9.2.0", b"\x00\x11\x22\x33\x44\xfe", r"00:00:5e:00:53:[0-9a-f]{2}"),
    ("names", f"{SYSTEM}.5.0", "edge-7.lab.example.com", r"device-\d+\.example\.com"),
    (
        "names",
        f"{SYSTEM}.1.0",
        "Acme gateway on edge-7, image from files.lab.example.com",
        r"Acme gateway on device-\d+\.example\.com, image from device-\d+\.example\.com",
    ),
    ("serial numbers", f"{SERIAL_COLUMN}.1", "ACME12345678", r"EXAMPLE\d{4}"),
    ("serial numbers", f"{BASE}.9.3.0", "chassis ZX81QQ4410", r"chassis EXAMPLE\d{4}"),
    ("contacts and locations", f"{SYSTEM}.4.0", "Site team, +1 555 0100", r"contact-\d+@example\.com"),
    ("contacts and locations", f"{SYSTEM}.6.0", "Rack 4, Example Hall", r"Example location \d+"),
    ("contacts and locations", f"{BASE}.9.4.0", "mail noc@lab.example.com", r"mail contact-\d+@example\.com"),
    (
        "community strings",
        f"{BASE}.9.5.0",
        "trap to acme-secret as acme-user",
        r"trap to example-community-\d+ as example-community-\d+",
    ),
]
# No part of a private value may be left anywhere in the file.
NEEDLES = (
    "198.51.100.7",
    "203.0.113.9",
    "2001:db8:1::9",
    "00:11:22",
    "edge-7",
    "lab.example.com",
    "ACME12345678",
    "ZX81QQ4410",
    "555 0100",
    "Example Hall",
    "noc@",
    "acme-secret",
    "acme-user",
)
SUPPORT_HOST = {"hostname": "edge-7", "ip_address": "198.51.100.7", "serial_number": ""}
SUPPORT_CONFIG = {
    "enabled": True,
    "community": "acme-secret",
    "v3": {"username": "acme-user", "auth_password": "", "priv_password": ""},
}
# The Acme gateway of ROWS and ANSWERS with its private answers, an address
# of another inventory host as a table index, and the same name and serial
# number in a second place each.
SUPPORT_DEVICE = {
    **ROWS,
    **ANSWERS,
    **{oid: raw for _, oid, raw, _ in PRIVATE},
    recognition.SYS_OBJECT_ID_OID: f"{BASE}.1.7",
    f"{BASE}.1.9.0": "v1.2, build",
    f"{BASE}.9.6.0": "edge-7.lab.example.com",
    f"{BASE}.9.7.203.0.113.9": 1,
    f"{BASE}.9.8.0": "sn ACME12345678",
}


def _support_known() -> support_file.Known:
    return support_file.known_values(
        SUPPORT_HOST, [SUPPORT_HOST, {"hostname": "core-9", "ip_address": "203.0.113.9"}], [SUPPORT_CONFIG]
    )


# These enterprise objects cannot appear in the Acme agent's subtree.
FIREWALL_PRIVATE = [
    ("serial numbers", "1.3.6.1.4.1.2620.1.6.16.3.0", "EX-123", r"EXAMPLE\d{4}"),
    ("serial numbers", "1.3.6.1.4.1.8741.2.1.1.2.0", "EX-456", r"EXAMPLE\d{4}"),
    ("names", "1.3.6.1.4.1.8741.1.3.2.1.1.1.14.7", "example-vpn", r"device-\d+\.example\.com"),
    # A Supermicro BMC answers its users' passwords (ATEN-IPMI-MIB userTable).
    ("community strings", "1.3.6.1.4.1.21317.1.9.1.3.2", "example-pass", r"example-community-\d+"),
    ("serial numbers", "1.3.6.1.4.1.21317.1.16.3.6.0", "EX-789", r"EXAMPLE\d{4}"),
    # Its asset tag, and a mail server and an alert receiver named by one word.
    ("serial numbers", "1.3.6.1.4.1.21317.1.16.3.7.0", "example-tag", r"EXAMPLE\d{4}"),
    ("names", "1.3.6.1.4.1.21317.1.22.2.0", "examplemail", r"device-\d+\.example\.com"),
    ("contacts and locations", "1.3.6.1.4.1.21317.1.11.1.3.1", "example-receiver", r"contact-\d+@example\.com"),
    # A storage system names its pools, datasets and volumes after people and projects.
    ("names", "1.3.6.1.4.1.50536.1.1.1.1.2.1", "examplepool", r"device-\d+\.example\.com"),
    ("names", "1.3.6.1.4.1.50536.1.2.1.1.2.4", "examplepool/example-vm", r"device-\d+\.example\.com"),
    ("names", "1.3.6.1.4.1.50536.1.6.1.1.2.3", "examplepool/home/example-user", r"device-\d+\.example\.com"),
    ("names", "1.3.6.1.4.1.789.1.5.4.1.2.2", "/vol/example_project/", r"device-\d+\.example\.com"),
    # An APC environmental monitor: the unit's serial number, and the names
    # and places people give its sensors and contact inputs (module, then
    # sensor or input, in the index).
    ("serial numbers", "1.3.6.1.4.1.318.1.1.10.3.1.6.0", "EX-321", r"EXAMPLE\d{4}"),
    ("names", "1.3.6.1.4.1.318.1.1.10.4.2.3.1.3.1.2", "Example customer cage", r"device-\d+\.example\.com"),
    ("contacts and locations", "1.3.6.1.4.1.318.1.1.10.4.2.3.1.4.1.2", "Row 7", r"Example location \d+"),
    ("names", "1.3.6.1.4.1.318.1.1.10.4.3.2.1.3.2.1", "Example vault door", r"device-\d+\.example\.com"),
]


@pytest.mark.parametrize(("kind", "oid", "raw", "invented"), PRIVATE + FIREWALL_PRIVATE)
def test_support_file_replaces_each_kind_of_private_value(kind, oid, raw, invented):
    walk, replaced = support_file.sanitise({oid: raw}, _support_known())
    assert re.fullmatch(invented, walk[oid]), walk[oid]
    assert replaced[kind] >= 1


def test_support_file_keeps_readings_and_what_rows_share():
    result = support_file.build(SUPPORT_DEVICE, _support_known())
    assert not [needle for needle in NEEDLES if needle in result["content"]]
    assert set(result["replaced"]) == {kind for kind, *_ in PRIVATE}
    assert not result["incomplete"] and result["file_name"].endswith(".json")
    file = json.loads(result["content"])
    assert file.keys() == {"walk", "identity", "expected"}
    walk = file["walk"]
    assert result["rows"] == len(walk) == len(SUPPORT_DEVICE)
    # What a definition reads is as the device answered it.
    for oid, value in {**ROWS, **ANSWERS}.items():
        assert walk[oid] == value
    assert walk[recognition.SYS_OBJECT_ID_OID] == f"{BASE}.1.7" and walk[f"{BASE}.1.9.0"] == "v1.2, build"
    # One original, one invented value, wherever it stands.
    assert walk[f"{BASE}.9.6.0"] == walk[f"{SYSTEM}.5.0"]
    assert walk[f"{BASE}.9.8.0"] == "sn " + walk[f"{SERIAL_COLUMN}.1"]
    # An inventory address used as a table index.
    assert [oid for oid in walk if oid.startswith(f"{BASE}.9.7.")] == [f"{BASE}.9.7.192.0.2.2"]


async def test_support_file_walk_and_size_are_limited():
    many = {f"{BASE}.7.1.{n}": "x" * 300 for n in range(1, 6001)}
    agent = Agent({**many, f"{SYSTEM}.2.0": f"{BASE}.1.7", "1.3.6.1.2.1.6.9.0": 4})
    rows, complete = await support_file.collect(agent.walk_table)
    # Only the listed subtrees and the maker's own, and never the whole table.
    assert agent.walks == [SYSTEM, *(oid for oid, _ in support_file.SUBTREES), BASE] and not agent.gets
    assert not complete and len(rows) == support_file.ENTERPRISE_ROWS + 1
    assert "1.3.6.1.2.1.6.9.0" not in rows
    result = support_file.build(rows, support_file.Known(), complete)
    assert result["incomplete"] and 0 < result["rows"] < len(rows)
    assert len(result["content"].encode()) <= support_file.MAX_BYTES
    walk = json.loads(result["content"])["walk"]
    assert len(walk) == result["rows"] and all(len(value) <= support_file.MAX_VALUE for value in walk.values())
    # Short rows: the row limit applies before the size limit does.
    result = support_file.build({f"{BASE}.7.1.{n}": n for n in range(1, 6001)}, support_file.Known())
    assert result["incomplete"] and result["rows"] == support_file.MAX_ROWS
    with pytest.raises(ConnectionError):
        await support_file.collect(Agent({}).walk_table)


async def test_support_file_is_a_test_walk_for_a_new_definition():
    device = Agent(SUPPORT_DEVICE, SUPPORT_DEVICE)
    rows, complete = await support_file.collect(device.walk_table)
    walk = json.loads(support_file.build(rows, _support_known(), complete)["content"])["walk"]
    # The definition an author writes for it reads the file as it reads the device.
    definition = _acme()
    assert recognition.recognise(walk[recognition.SYS_OBJECT_ID_OID], walk[f"{SYSTEM}.1.0"], walk, [definition]).definition
    saved = Agent(walk, walk)
    from_file = await preview.readings(definition, saved.get, saved.walk_table)
    from_device = await preview.readings(definition, device.get, device.walk_table)
    assert {**from_file, "reason": ""} == {**from_device, "reason": ""}
    assert from_file["matched"] and from_file["identity"]["version"]["value"] == "1.2"
    assert from_file["cpu_percent"] == 40 and from_file["memory"]["memory_percent"] == 25
    assert from_file["uptime_seconds"] == 3600
    assert from_file["tables"]["def_acme_gateway_psu"][1]["class"] == "down"
    assert [list(value) for value in from_file["readings"][0]["values"]] == [["", 412, None]]


def test_support_file_is_made_by_an_administrator_and_stored_nowhere(definition_admin, monkeypatch):
    admin = definition_admin
    gid = asyncio.run(db.create_group("support"))
    host_id = asyncio.run(db.add_host(gid, "edge-7", "198.51.100.7", "unknown"))
    asyncio.run(db.add_host(gid, "core-9", "203.0.113.9", "unknown"))
    known_id = asyncio.run(db.add_host(gid, "edge-8", "198.51.100.8", "fortinet"))
    user = user_client(admin, "support-reader", features=["monitoring"], read_groups=[gid])
    agent = Agent(SUPPORT_DEVICE)

    async def walk(address, _timeout, config, oid, max_rows=500, **kwargs):
        assert address == "198.51.100.7" and config["enabled"]
        return await agent.walk(oid), None

    monkeypatch.setattr(snmp, "_snmp_walk", walk)
    monkeypatch.setattr(snmp, "PYSMNP_AVAILABLE", True)
    monkeypatch.setattr(snmp, "SnmpEngine", None)
    monkeypatch.setattr(state, "_resolve_host_snmp_config", lambda host: SUPPORT_CONFIG)
    url = f"{API}/support-file"
    assert user.post(url, json={"host_id": host_id}).status_code == 403
    assert admin.post(url, json={"host_id": 999999}).status_code == 404
    # A device type a definition already covers needs no support file.
    covered = admin.post(url, json={"host_id": known_id})
    assert covered.status_code == 409 and "FortiGate" in covered.json()["error"]["message"]
    assert not agent.walks
    before = asyncio.run(db.get_host(host_id))
    response = admin.post(url, json={"host_id": host_id})
    assert response.status_code == 200, response.text
    result = response.json()
    assert not [needle for needle in NEEDLES if needle in response.text]
    walk_rows = json.loads(result["content"])["walk"]
    assert len(walk_rows) == result["rows"] == len(SUPPORT_DEVICE) and not result["incomplete"]
    assert walk_rows[f"{CPU}.1"] == 30 and f"{BASE}.9.7.203.0.113.9" not in walk_rows
    assert set(result["replaced"]) == {kind for kind, *_ in PRIVATE}
    assert not agent.gets and not asyncio.run(db.get_device_definitions())
    assert asyncio.run(db.get_host(host_id)) == before
    agent.rows = {}
    assert admin.post(url, json={"host_id": host_id}).status_code == 502
    monkeypatch.setattr(snmp, "PYSMNP_AVAILABLE", False)
    assert admin.post(url, json={"host_id": host_id}).status_code == 503


def test_upgrade_keeps_custom_definition_and_shows_new_builtin(definition_admin, monkeypatch):
    admin = definition_admin
    key = "fortinet_fortigate"
    original = admin.get(f"{API}/builtin/{key}").text
    custom = original.replace("title: Fortinet FortiGate", "title: Our firewall")
    assert admin.post(API, json={"body": custom}).status_code == 201
    assert _toggle(admin, _saved(admin, key)).status_code == 200
    saved = _saved(admin, key)
    release = original.replace("revision: 1", "revision: 2")
    monkeypatch.setattr(dd, "builtins", lambda: dd.build([dd.parse_definition(release)]))

    async def upgrade():
        catalogue.stop()
        conn = await db.get_db()
        try:
            await importlib.import_module("routes.migrations.0275_device_definitions").up(conn)
        finally:
            await conn.close()
        await catalogue.refresh(force=True)

    asyncio.run(upgrade())
    after = _saved(admin, key)
    assert after["updated_at"] == saved["updated_at"] and after["based_on_revision"] == 1
    assert after["builtin_revision"] == 2 and dd.definition_for("fortinet").title == "Our firewall"
    assert admin.get(f"{API}/custom/{key}").text == custom
    assert "+revision: 2" in admin.get(f"{API}/compare/{key}").json()["diff"]
    assert _toggle(admin, after).status_code == 200
    assert dd.definition_for("fortinet").revision == 2


def test_unreadable_saved_schema_after_downgrade_is_exportable_and_falls_back(definition_admin):
    import pg_raw

    admin = definition_admin
    key = "fortinet_fortigate"
    builtin = admin.get(f"{API}/builtin/{key}").text
    assert admin.post(API, json={"body": builtin}).status_code == 201
    assert _toggle(admin, _saved(admin, key)).status_code == 200
    future = builtin.replace("schema: 1", "schema: 99")
    asyncio.run(pg_raw.execute("UPDATE device_definitions SET body=$1, schema=99 WHERE def_key=$2", future, key))
    asyncio.run(catalogue.refresh(force=True))
    assert "newer Plexus" in _saved(admin, key)["problem"]
    assert not dd.definition_for("fortinet").custom
    assert admin.get(f"{API}/custom/{key}").text == future


def _line(text: str, needle: str) -> int:
    return next(n for n, line in enumerate(text.splitlines(), start=1) if needle in line)


def _by_index(state: dict) -> dict[str, dict]:
    return {str(item["index"]): item for item in state["items"]}


def _assert_acme_reading(result: dict) -> None:
    """Every kind of reading of the Acme definition, in a poll result."""
    # CPU, memory, uptime: the definition's OID map, read by the generic rules.
    assert result["cpu_percent"] == 40.0
    assert result["memory_percent"] == 25.0
    assert result["uptime_seconds"] == 3600
    # A declared table of one kind: every present row is a power supply.
    power = _by_index(result["power_supply_health"])
    assert result["power_supply_health"]["source"] == "def_acme_gateway_psu"
    assert result["power_supply_health"]["vendor"] == "Acme"
    assert {index: item["class"] for index, item in power.items()} == {"1": sh.OK, "2": sh.DOWN}
    assert (power["2"]["name"], power["2"]["status"]) == ("PSU B", "failed")
    assert result["power_supply_health"]["down_count"] == 1
    # A declared table of two kinds: the row's name tells which.
    fans = _by_index(result["fan_health"])
    assert {index: item["class"] for index, item in fans.items()} == {"3": sh.DOWN, "5": sh.TRANSITIONAL}
    assert fans["3"]["name"] == "Fan Tray 1" and fans["5"]["status"] == "state 9"
    temperature = _by_index(result["temperature_health"])
    assert list(temperature) == ["2"]
    assert (temperature["2"]["name"], temperature["2"]["severity"]) == ("Inlet Temp", "critical")
    # Readers by name: the standard tables are still asked for.
    assert "bgp_health" in result
    # Special readings: a scalar, an enum and a table.
    assert result["custom_metrics"] == CUSTOM_METRICS


# ── The format ───────────────────────────────────────────────────────────────


def test_a_definition_compiles_to_an_oid_map_a_plan_and_readings():
    definition = _acme()
    assert (definition.key, definition.revision, definition.vendor) == ("acme_gateway", 3, "Acme")
    assert definition.device_types == ("acme_gateway", "acme_gateway_ha")
    assert definition.match.sys_object_id == (f"{BASE}.1",) and definition.match.sys_descr_any == ("acme",)
    assert definition.identity["version"][0] == dd.IdentitySource(oid=f"{BASE}.1.9.0", after="v", until=",")
    # A section left out takes the fallback entry's value (uptime).
    assert definition.oid_map("acme_gateway_ha") == {
        "vendor": "Acme",
        "device_type": "acme_gateway_ha",
        "cpu_oid": CPU,
        "cpu_walk": 1,
        "mem_used_oid": MEM_USED,
        "mem_free_oid": "",
        "mem_total_oid": MEM_TOTAL,
        "uptime_oid": "1.3.6.1.2.1.1.3",
    }
    assert definition.plan is not None
    assert definition.plan[: len(hc.STANDARD)] == hc.STANDARD
    psu, sensors = (chain.sources[0] for chain in definition.plan[len(hc.STANDARD) :])
    assert isinstance(psu, sh.TableSource) and isinstance(sensors, sh.TableSource)
    assert (psu.key, psu.kinds, psu.absent) == ("def_acme_gateway_psu", frozenset({env.KIND_POWER}), frozenset({3}))
    assert psu.states == {1: ("ok", sh.OK), 2: ("failed", sh.DOWN)}
    assert sensors.kinds == frozenset({env.KIND_FAN, env.KIND_TEMPERATURE})
    assert sensors.severities == {2: "warning", 3: "critical"}
    assert sensors.kind_of is not None
    assert sensors.kind_of({SENSOR_NAME: "CPU THERMAL zone"}) == env.KIND_TEMPERATURE
    assert sensors.kind_of({SENSOR_NAME: "Mystery"}) is None
    assert [entry.metric for entry in definition.readings] == list(CUSTOM_METRICS)


def test_a_use_item_names_one_reader_a_chain_or_a_group():
    text = ACME.replace(
        "  - use: standard",
        "  - use: [vrrpv3, vrrp]\n  - use: cisco_entity_sensor\n    kinds: [optics]\n  - use: standard_routing",
    )
    plan = dd.parse_definition(text).plan
    assert plan is not None
    assert plan[0] == hc.chain_of((hc.SOURCES["vrrpv3"], hc.SOURCES["vrrp"]))
    assert plan[1].sources == (env.CISCO_SENSOR_THRESHOLDS,) and plan[1].kinds == frozenset({env.KIND_OPTICS})
    assert plan[2:5] == hc.STANDARD_ROUTING
    # Every reader of every plan has a name a definition can use.
    named = {id(source) for source in hc.SOURCES.values()}
    for chains in (*hc.DEVICE_PLANS.values(), hc.STANDARD):
        assert all(id(source) in named for chain in chains for source in chain.sources)


# ── A broken definition ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("old", "new", "path", "message"),
    [
        (
            "states: {1: [ok, ok], 2: [failed, down], 3: [not present, absent]}",
            "states: {1: [ok, ok], 2: [failed, broken], 3: [not present, absent]}",
            "health[1].states.2[1]",
            "class must be",
        ),
        (f'state_oid: "{PSU_STATE}"', "state_oid: psuStatus", "health[1].state_oid", "dotted numeric OID"),
        ("  - use: standard", "  - use: no_such_reader", "health[0].use", "not a reader"),
        ("    type: enum", "    type: sideways", "readings[1].type", "type must be one of"),
        ("vendor: Acme", "vendr: Acme", "vendr", "unknown key"),
        ("  walk: true", '  walk: "yes"', "cpu.walk", "true or false"),
        ("category: firewall", "category: toaster", "category", "must be one of"),
        ("    kinds: [power]", "    kinds: [power, optics]", "health[1].kinds[1]", "must be one of"),
        ("revision: 3", "revision: three", "revision", "whole number"),
        ("  sys_descr_any: [acme]", "  sys_descr_any: [a]", "match.sys_descr_any[0]", "2 to 64 characters"),
    ],
)
def test_a_broken_definition_is_refused_with_the_line_at_fault(old, new, path, message):
    assert ACME.count(old) == 1
    text = ACME.replace(old, new)
    with pytest.raises(dd.DefinitionError) as caught:
        dd.parse_definition(text)
    assert len(caught.value.problems) == 1
    problem = caught.value.problems[0]
    assert (problem.line, problem.path) == (_line(text, new), path)
    assert message in problem.message
    assert caught.value.line == problem.line
    assert str(caught.value).startswith(f"line {problem.line}: {path}: ")


def test_every_problem_of_a_definition_is_listed_in_line_order():
    text = ACME.replace("category: firewall", "category: toaster").replace("  walk: true", "  walk: 7")
    with pytest.raises(dd.DefinitionError) as caught:
        dd.parse_definition(text)
    assert [(p.path, p.line) for p in caught.value.problems] == [
        ("category", _line(text, "category: toaster")),
        ("cpu.walk", _line(text, "walk: 7")),
    ]


def test_yaml_that_is_not_a_plain_document_is_refused():
    alias = ACME.replace("vendor: Acme", "vendor: &v Acme") + "os: *v\n"
    with pytest.raises(dd.DefinitionError) as caught:
        dd.parse_definition(alias)
    assert "aliases" in str(caught.value) and caught.value.line == _line(alias, "os: *v")

    with pytest.raises(dd.DefinitionError) as caught:
        dd.parse_definition(ACME + "notes: [unclosed\n")
    assert "YAML" in str(caught.value) and caught.value.line is not None

    deep = ACME + "notes: {a: {b: {c: {d: {e: {f: 1}}}}}}\n"
    with pytest.raises(dd.DefinitionError) as caught:
        dd.parse_definition(deep)
    assert "nested" in str(caught.value) and caught.value.line == _line(deep, "notes:")

    with pytest.raises(dd.DefinitionError, match="64 KB"):
        dd.parse_definition(ACME + "#" * (dd.MAX_BYTES + 1))
    with pytest.raises(dd.DefinitionError, match="empty"):
        dd.parse_definition("# nothing here\n")


def test_a_definition_of_a_newer_format_is_not_loaded():
    with pytest.raises(dd.DefinitionError) as caught:
        dd.parse_definition(ACME.replace("schema: 1", "schema: 2"))
    assert caught.value.newer_schema and caught.value.line == 1
    assert "needs a newer Plexus" in str(caught.value)


def test_a_definition_is_held_to_its_file_name_and_its_limits():
    with pytest.raises(dd.DefinitionError) as caught:
        dd.parse_definition(ACME, expected_key="other_name")
    assert caught.value.problems[0].path == "key"

    readings = "".join(f'  - metric_name: extra_{n}\n    oid: "{BASE}.9.{n}.0"\n' for n in range(dd.MAX_READINGS - 2))
    with pytest.raises(dd.DefinitionError, match=f"at most {dd.MAX_READINGS} readings"):
        dd.parse_definition(ACME + readings)

    twice = ACME + f'  - metric_name: acme_sessions\n    oid: "{BASE}.9.1.0"\n'
    with pytest.raises(dd.DefinitionError) as caught:
        dd.parse_definition(twice)
    assert caught.value.problems[0].path == "readings[3].metric_name"
    assert "used twice" in caught.value.problems[0].message


def test_a_declared_table_must_be_the_only_source_of_its_kinds():
    text = ACME.replace("  - use: standard", "  - use: fortinet_hw_sensor")
    with pytest.raises(dd.DefinitionError) as caught:
        dd.parse_definition(text)
    problem = caught.value.problems[0]
    assert problem.path == "health[1].kinds" and problem.line == _line(text, "kinds: [power]")
    assert "power is already read by fortinet_hw_sensor" in problem.message

    several = ACME.replace(
        "    kind_by_name:\n      - {any: [fan], kind: fan}\n      - {any: [temp, thermal], kind: temperature}\n", ""
    )
    with pytest.raises(dd.DefinitionError, match="needs kind_by_name"):
        dd.parse_definition(several)


def _folder(tmp_path) -> tuple[str, int]:
    """A folder with a good file, a broken one, one that serves a device
    type already served, and a file that is no definition; the broken
    file's name and the line at fault."""
    broken = (
        ACME.replace("key: acme_gateway", "key: acme_bad")
        .replace("device_type: acme_gateway", "device_type: acme_bad")
        .replace("also_device_types: [acme_gateway_ha]\n", "")
        .replace("[failed, down]", "[failed, broken]")
    )
    second = (
        ACME.replace("key: acme_gateway", "key: zeta_gateway")
        .replace("title: Acme Gateway", "title: Zeta Gateway")
        .replace("also_device_types: [acme_gateway_ha]\n", "")
    )
    (tmp_path / "acme_gateway.yaml").write_text(ACME, encoding="utf-8")
    (tmp_path / "acme_bad.yaml").write_text(broken, encoding="utf-8")
    (tmp_path / "zeta_gateway.yaml").write_text(second, encoding="utf-8")
    (tmp_path / "README.md").write_text("not a definition", encoding="utf-8")
    return "acme_bad.yaml", _line(broken, "[failed, broken]")


def test_a_broken_file_is_left_out_and_the_others_load(tmp_path):
    name, line = _folder(tmp_path)
    loaded = dd.load_folder(tmp_path)
    assert [definition.key for definition in loaded.definitions] == ["acme_gateway"]
    assert set(loaded.by_type) == {"acme_gateway", "acme_gateway_ha"}
    problems = {problem.name: problem for problem in loaded.problems}
    assert set(problems) == {name, "zeta_gateway"}
    assert problems[name].problems[0].line == line
    assert problems[name].problems[0].path == "health[1].states.2[1]"
    assert f"line {line}: " in str(problems[name])
    assert "acme_gateway is already served by Acme Gateway" in str(problems["zeta_gateway"])
    # A folder that is not there: no definition, and no error raised.
    assert dd.load_folder(tmp_path / "missing") == dd.Loaded()


async def test_a_broken_definition_never_stops_the_poll_of_the_others(tmp_path, monkeypatch):
    _folder(tmp_path)
    dd.install(dd.load_folder(tmp_path))
    # The broken definition's device type reads what it read without one.
    assert dd.definition_for("acme_bad") is None
    assert hc.plan_for_device("acme_bad") == hc.STANDARD
    _group_id, bad_id = await add_host("acme_bad", "192.0.2.93")
    result = await poll(monkeypatch, await db.get_host(bad_id), Agent(dict(ROWS), dict(ANSWERS)))
    assert result["uptime_seconds"] == 3600 and "power_supply_health" not in result
    assert "custom_metrics" not in result
    # The good definition beside it is read in full.
    group_id = await db.create_group("definitions-good")
    good_id = await db.add_host(group_id, "gateway-b", "192.0.2.94", "acme_gateway")
    _assert_acme_reading(await poll(monkeypatch, await db.get_host(good_id), Agent(dict(ROWS), dict(ANSWERS))))


# ── The central poll ─────────────────────────────────────────────────────────


async def test_the_poll_reads_each_kind_of_reading_into_metrics_checks_and_alerts(monkeypatch):
    dd.install(dd.build([_acme()]))
    group_id, host_id = await add_host("acme_gateway")
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    agent = Agent(dict(ROWS), dict(ANSWERS))
    result = await poll(monkeypatch, host, agent)
    _assert_acme_reading(result)
    # A row that is OK, or that no rule names, costs no name request.
    assert f"{SENSOR_NAME}.1" not in agent.asked() and f"{PSU_NAME}.1" not in agent.asked()
    # The same metrics the built-in tables write...
    samples = {row[1]: row[3] for row in hc.metric_sample_rows(result)}
    assert (samples["power_supply_down"], samples["fan_down"], samples["temperature_alarm"]) == (1.0, 1.0, 1.0)
    # ...and the same alerts, one per item down, at the device's severity.
    await evaluate(host_id, group_id, result)
    alerts = await open_alerts(host_id)
    assert alerts[f"{host_id}:power_supply_down:2"]["severity"] == "critical"
    assert alerts[f"{host_id}:fan_down:3"]["severity"] == "warning"
    assert alerts[f"{host_id}:temperature_alarm:2"]["severity"] == "critical"
    # A state the definition does not list raises nothing.
    assert f"{host_id}:fan_down:5" not in alerts
    # The power supply is replaced: its alert is resolved by the next poll.
    agent.rows[f"{PSU_STATE}.2"] = 1
    await evaluate(host_id, group_id, await poll(monkeypatch, host, agent))
    assert f"{host_id}:power_supply_down:2" not in await open_alerts(host_id)


async def test_an_administrators_entries_come_before_a_definition():
    dd.install(dd.build([_acme()]))
    await db.init_db()
    resolved = await metrics_engine.resolve_oids_for_device("acme_gateway")
    assert resolved == _acme().oid_map("acme_gateway")
    # A vendor OID entry of the administrator still wins for CPU and memory.
    await db.upsert_vendor_oid(vendor="Acme", device_type="acme_gateway", cpu_oid=f"{BASE}.8.1")
    metrics_engine.clear_oid_cache()
    assert (await metrics_engine.resolve_oids_for_device("acme_gateway"))["cpu_oid"] == f"{BASE}.8.1"

    # No profile: the readings of the definition, for each of its device types.
    for device_type in ("acme_gateway", "acme_gateway_ha"):
        entries = await custom_oids.entries_for_host(device_type, "Acme")
        assert [entry.metric for entry in entries] == list(CUSTOM_METRICS)
    assert await custom_oids.entries_for_host("another_type", "Acme") == []
    # A profile's entry beats the reading of the same metric name.
    await db.create_custom_oid_profile(
        name="own sessions",
        device_type="acme_gateway",
        oids_json=json.dumps([{"oid": TCP_ESTAB, "metric_name": "acme_sessions", "label": "", "type": "gauge"}]),
    )
    custom_oids.clear_cache()
    entries = await custom_oids.entries_for_host("acme_gateway", "Acme")
    assert [(entry.metric_name, entry.oid) for entry in entries] == [
        ("acme_sessions", TCP_ESTAB),
        ("acme_mode", MODE),
        ("acme_tunnel_bytes", TUNNEL_BYTES),
    ]
    # A host at its limit reads what its profiles say and nothing more.
    for half in range(2):
        mappings = [
            {"oid": f"1.3.6.1.2.1.2.2.1.10.{half * 50 + n}", "metric_name": f"filler_{half}_{n}"}
            for n in range(1, custom_oids.MAX_ENTRIES_PER_PROFILE + 1)
        ]
        await db.create_custom_oid_profile(
            name=f"filler {half}", device_type="acme_gateway", oids_json=json.dumps(mappings)
        )
    custom_oids.clear_cache()
    entries = await custom_oids.entries_for_host("acme_gateway", "Acme")
    assert len(entries) == custom_oids.MAX_OIDS_PER_HOST
    assert "acme_mode" not in {entry.metric_name for entry in entries}


# ── Every shipped definition, against independent MIB instances ──────────────


WALKS = Path(__file__).with_name("device_walks")
_SOURCE = re.compile(r"^[A-Za-z][\w-]*-(?:MIB|SMI)::[A-Za-z][\w-]* (1\.3\.6\.1(?:\.\d+)+)$", re.MULTILINE)
# Closed vocabulary: an arbitrary string could be a real short host name,
# even if it contains neither an address nor a domain. Review new labels here.
_WALK_TEXT = {
    "FortiGate",
    "PS2 Status",
    "Fan 1",
    "CPU Temp",
    # Invented models and descriptions in the form each system prints.
    "EXAMPLE-ON",
    "Dell EMC Networking OS10 Enterprise. OS Version: 10.5.6. System Type: EXAMPLE-ON",
    "EXAMPLE-48",
    "ExtremeXOS (EXAMPLE-48) version 32.7.1 by example",
    "EXAMPLE-24G",
    "HPE Comware Platform Software, Software Version 7.1.070, Release 0000 EXAMPLE-24G",
    # HOST-RESOURCES-TYPES hrStorageRam and hrStorageFixedDisk (hrStorageType values).
    "1.3.6.1.2.1.25.2.1.2",
    "1.3.6.1.2.1.25.2.1.4",
    # extremeMemoryMonitorSystemTotal / Free: Kbytes as text (a DisplayString).
    "1048576",
    "262144",
    # Ruckus ICX: an invented model, item descriptions and a FastIron version.
    "EXAMPLE-48P",
    "AC supply 1",
    "AC supply 2",
    "Rear fan 1",
    "Rear fan 2",
    "Rear fan 3",
    "09.0.10",
    # Huawei and Ubiquiti: an invented model, description and version each.
    "EXAMPLE-28",
    "Huawei Versatile Routing Platform Software VRP (R) software, Version 5.170 (EXAMPLE-28 V200R019C10) by example",
    "EXAMPLE-24",
    "EdgeSwitch EXAMPLE-24 by example",
    "1.9.3",
    # MikroTik, VyOS and Ubiquiti EdgeRouter: an invented board name or model,
    # the description forms and a version each.
    "EXAMPLE-16G",
    "7.16.1",
    "VyOS 1.4.0",
    "EXAMPLE-4",
    "EdgeOS EXAMPLE-4 by example",
    "2.0.9",
    # Firewall inventory, synthetic hardware readings and cluster roles.
    "EXAMPLE-GW",
    "R81.20",
    "4294967296",
    "1610612736",
    "81",
    "Up",
    "Down",
    "standby",
    "Voltage 1",
    "EXAMPLE-FW",
    "SonicOS 7.1.2-0123",
    "RPM",
    "C",
    "Firebox M290",
    "sysA: 12.10.2 sysB: 12.8.0",
    # UPS cards and power strips: invented descriptions, models, versions and
    # item names, and the UPS-MIB well-known alarms an alarm row points at
    # (upsAlarmBatteryBad, upsAlarmOnBattery, upsAlarmFanFailure).
    "Eaton UPS network card",
    "EXAMPLE-UPS",
    "1.40",
    "2.1.5",
    "Liebert UPS communications card",
    "EXAMPLE-GXT",
    "U2.06",
    "8.3.1.0",
    "1.3.6.1.2.1.33.1.6.3.1",
    "1.3.6.1.2.1.33.1.6.3.2",
    "1.3.6.1.2.1.33.1.6.3.16",
    "Sentry Switched PDU",
    "EXAMPLE-PDU",
    "8.2.1",
    "Cord B",
    "Outlet A1",
    "Outlet A2",
    "Rack inlet temperature",
    "Raritan PX EXAMPLE-PX",
    "EXAMPLE-PX",
    "4.4.0.5",
    # A server's management controller: an invented product and board name,
    # a sensor reading as text and a volume name.
    "EXAMPLE-SRV",
    "EXAMPLE-BRD",
    "4200",
    "Volume 1",
    # Storage systems: invented pool, dataset, drive, aggregate and volume
    # names, a Snapshot reserve row, and the pool health words of OpenZFS.
    "tank",
    "tank/data",
    "backup",
    "ONLINE",
    "DEGRADED",
    "sda",
    "sdb",
    "aggr1",
    "vol1",
    "vol1/.snapshot",
    # Wireless controllers and access points: an invented model, software
    # versions in the form each maker prints, and two radio names.
    "EXAMPLE-AP",
    "10.41.06",
    "6.6.55",
    "radio-a",
    "radio-b",
    # Printers and room sensor units: invented descriptions, models, a
    # firmware revision, and the names of supplies, a tray, a printer alert,
    # sensors and contact inputs.
    "Example printer",
    "EXAMPLE-PRT",
    "Tray 1",
    "Black toner",
    "Cyan toner",
    "Black toner low",
    "APC NetBotz Rack Monitor",
    "EXAMPLE-NB",
    "3.2.0",
    "Cold aisle sensor",
    "Hot aisle sensor",
    "Rack door",
    "Leak rope",
    "Geist environmental monitor",
}
# A maker whose published text names no sysObjectID is matched by its
# registered enterprise number, cited from the IANA registry in this form.
_ENTERPRISE = re.compile(r"^IANA enterprise number (\d+), [A-Za-z][\w .&-]*: 1\.3\.6\.1\.4\.1\.(\d+)$", re.MULTILINE)
# The cited columns whose rows have an index of two whole numbers: Huawei's
# fan and power tables, by slot and number in the slot.
_TWO_PART_INDEX = {
    "1.3.6.1.4.1.2011.5.25.31.1.1.10.1.7",  # hwEntityFanState { hwEntityFanSlot, hwEntityFanSn }
    "1.3.6.1.4.1.2011.5.25.31.1.1.18.1.6",  # hwEntityPwrState { hwEntityPwrSlot, hwEntityPwrSn }
}


_SENTRY4 = "1.3.6.1.4.1.1718.4.1"
_PDU2 = "1.3.6.1.4.1.13742.6"
_PRINTER = "1.3.6.1.2.1.43"
_APC_MEM = "1.3.6.1.4.1.318.1.1.10.4"
# The cited power strip columns and the number of index parts their MIB
# gives them (Sentry4-MIB: unit, then cord, sensor or fan, then phase or
# outlet; PDU2-MIB: pduId, then board type and index, an outlet, or an inlet
# or outlet and its sensor type). Printer-MIB: hrDeviceIndex, then the tray,
# marker, supply or alert. PowerNet-MIB memSensorsStatusTable and
# memInputsStatusTable: module, then sensor or input.
_INDEX_ARCS = {
    **dict.fromkeys(
        (
            f"{_PRINTER}.8.2.1.9",  # prtInputMaxCapacity
            f"{_PRINTER}.8.2.1.10",  # prtInputCurrentLevel
            f"{_PRINTER}.8.2.1.13",  # prtInputName
            f"{_PRINTER}.10.2.1.4",  # prtMarkerLifeCount
            f"{_PRINTER}.11.1.1.6",  # prtMarkerSuppliesDescription
            f"{_PRINTER}.11.1.1.8",  # prtMarkerSuppliesMaxCapacity
            f"{_PRINTER}.11.1.1.9",  # prtMarkerSuppliesLevel
            f"{_PRINTER}.18.1.1.2",  # prtAlertSeverityLevel
            f"{_PRINTER}.18.1.1.8",  # prtAlertDescription
            f"{_APC_MEM}.2.3.1.3",  # memSensorsStatusSensorName
            f"{_APC_MEM}.2.3.1.5",  # memSensorsTemperature
            f"{_APC_MEM}.2.3.1.6",  # memSensorsHumidity
            f"{_APC_MEM}.2.3.1.7",  # memSensorsCommStatus
            f"{_APC_MEM}.2.3.1.8",  # memSensorsAlarmStatus
            f"{_APC_MEM}.3.2.1.3",  # memInputsStatusInputName
            f"{_APC_MEM}.3.2.1.5",  # memInputsStatusCurrentState
            f"{_APC_MEM}.3.2.1.7",  # memInputsStatusAlarmStatus
            f"{_SENTRY4}.3.2.1.3",  # st4InputCordName
            f"{_SENTRY4}.3.3.1.1",  # st4InputCordState
            f"{_SENTRY4}.3.3.1.2",  # st4InputCordStatus
            f"{_SENTRY4}.3.3.1.3",  # st4InputCordActivePower
            f"{_SENTRY4}.3.3.1.7",  # st4InputCordPowerUtilized
            f"{_SENTRY4}.3.3.1.11",  # st4InputCordFrequency
            f"{_SENTRY4}.9.2.1.3",  # st4TempSensorName
            f"{_SENTRY4}.9.3.1.2",  # st4TempSensorStatus
            f"{_SENTRY4}.14.2.1.3",  # st4FanSensorName
            f"{_SENTRY4}.14.3.1.2",  # st4FanSensorStatus
            f"{_PDU2}.3.5.3.1.3",  # outletName
        ),
        2,
    ),
    **dict.fromkeys(
        (
            f"{_SENTRY4}.5.3.1.3",  # st4PhaseVoltage
            f"{_SENTRY4}.8.2.1.3",  # st4OutletName
            f"{_SENTRY4}.8.3.1.1",  # st4OutletState
            f"{_SENTRY4}.8.3.1.7",  # st4OutletActivePower
            f"{_PDU2}.3.2.3.1.6",  # boardFirmwareVersion
            f"{_PDU2}.3.3.4.1.7",  # inletSensorDecimalDigits
            f"{_PDU2}.3.5.4.1.7",  # outletSensorDecimalDigits
            f"{_PDU2}.5.2.3.1.3",  # measurementsInletSensorState
            f"{_PDU2}.5.2.3.1.4",  # measurementsInletSensorValue
            f"{_PDU2}.5.4.3.1.3",  # measurementsOutletSensorState
            f"{_PDU2}.5.4.3.1.4",  # measurementsOutletSensorValue
        ),
        3,
    ),
}


def _column(oid: str) -> str:
    """The object an instance of the walk belongs to."""
    # Check Point sk185047: only these two invented peer IPv4 indexes
    # with the documented trailing .0 are permitted, on this column alone.
    tunnel = "1.3.6.1.4.1.2620.500.9002.1.3"
    if oid in (f"{tunnel}.192.0.2.1.0", f"{tunnel}.192.0.2.2.0"):
        return tunnel
    column = oid.rpartition(".")[0]
    outer = column.rpartition(".")[0]
    if outer in _TWO_PART_INDEX or _INDEX_ARCS.get(outer) == 2:
        return outer
    outermost = outer.rpartition(".")[0]
    return outermost if _INDEX_ARCS.get(outermost) == 3 else column


def _unique(pairs: list) -> dict:
    fields = dict(pairs)
    assert len(fields) == len(pairs), "duplicate field or instance in walk fixture"
    return fields


def _walk_fixture(definition: dd.Definition, folder: Path = WALKS) -> dict:
    path = folder / f"{definition.key}.json"
    assert path.is_file(), f"missing invented walk: {path.name}"
    fixture = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    assert fixture.keys() == {"walk", "identity", "expected"}
    rows = fixture["walk"]
    assert isinstance(rows, dict) and rows, "empty walk"
    assert isinstance(fixture["expected"], dict) and fixture["expected"], "missing expected readings"
    sources = set(_SOURCE.findall(definition.notes))
    assert sources, "cite MODULE-MIB::object and its numeric OID in notes"
    # An enterprise prefix is a source only when both numbers of its line agree.
    sources |= {f"1.3.6.1.4.1.{number}" for number, arc in _ENTERPRISE.findall(definition.notes) if number == arc}
    assert set(definition.match.sys_object_id) <= sources, "uncited sysObjectID prefix"
    for oid, value in rows.items():
        # One instance arc only, except for the reviewed indexes in _column.
        assert custom_oids.OID_RE.fullmatch(oid) and _column(oid) in sources, f"uncited walk object: {oid}"
        if oid == recognition.SYS_OBJECT_ID_OID:
            assert custom_oids.OID_RE.fullmatch(value) and (value in sources or value.rpartition(".")[0] in sources)
        elif type(value) is not int:
            if not isinstance(value, str) or not (
                value in _WALK_TEXT or re.fullmatch(r"device-[0-9]+\.example\.com|EXAMPLE[0-9]+", value)
            ):
                raise ValueError(f"unapproved walk text at {oid}; use invented values only")
    return fixture


def _check_declared_objects(definition: dd.Definition, rows: dict, expected: dict) -> None:
    # Omitted sections inherit fallback OIDs. Only require samples for the
    # sections the author actually declared.
    data = yaml.safe_load((dd.FOLDER / f"{definition.key}.yaml").read_bytes())
    columns = {_column(oid) for oid in rows}
    for section, metric, fields in (
        ("cpu", "cpu_percent", ("cpu_oid",)),
        ("memory", "memory_percent", ("mem_used_oid", "mem_free_oid", "mem_total_oid")),
        ("uptime", "uptime_seconds", ("uptime_oid",)),
    ):
        oids = {definition.oids[key] for key in fields if definition.oids[key]}
        if section in data and oids:
            assert oids <= rows.keys() | columns, f"missing {section} instances"
            assert metric in expected, f"missing expected {metric}"
    health_keys = {check.kind: check.result_key for check in hc.CHECKS}
    for table in definition.health or ():
        if "table" in table:
            assert table["state_oid"] in columns
            if "name_oid" in table:
                assert table["name_oid"] in columns
            assert all(expected.get(health_keys[kind]) for kind in table["kinds"]), "missing expected table states"
    for entry in definition.readings:
        assert entry.oid in (columns if entry.table else rows)
        assert not entry.label_oid or entry.label_oid in columns
        assert entry.metric in {row[0] for row in expected["custom_values"]}


@pytest.mark.parametrize("key", sorted(p.stem for p in dd.FOLDER.glob("*.yaml")))
async def test_shipped_definition_against_its_walk(key, monkeypatch):
    # Collect from the shipping folder, never from the fixtures or just the
    # definitions the tolerant runtime loader happened to accept.
    loaded = dd.loaded()
    assert not loaded.problems
    definition = next(d for d in loaded.definitions if d.key == key)
    fixture = _walk_fixture(definition)
    rows = fixture["walk"]
    _check_declared_objects(definition, rows, fixture["expected"])
    match = recognition.recognise(rows.get(recognition.SYS_OBJECT_ID_OID, ""), rows.get("1.3.6.1.2.1.1.1.0", ""), rows)
    assert match.definition == definition
    # Identity sources are raw scalar instances in the definition format.
    identity = {field: [rows[source.oid] for source in sources] for field, sources in definition.identity.items()}
    assert identity == fixture["identity"]

    _, host_id = await add_host(definition.device_type)
    agent = Agent(rows, rows)
    result = await poll(monkeypatch, await db.get_host(host_id), agent)
    metrics = (
        "cpu_percent",
        "memory_percent",
        "memory_used_mb",
        "memory_total_mb",
        "uptime_seconds",
        "custom_metrics",
        "custom_values",
    )
    actual = {name: result[name] for name in metrics if result.get(name) is not None}
    if result.get("if_details"):
        actual["interfaces"] = {str(row["if_index"]): row["status"] for row in result["if_details"]}
    for check in (*hc.CHECKS, *hc.STATE_ONLY_CHECKS):
        items = (result.get(check.result_key) or {}).get(check.items_key)
        if items:
            actual[check.result_key] = {str(item["index"]): [item["class"], item["name"]] for item in items}
    if result.get("ups"):
        # A UPS or power strip: its whole power state (netcontrol/power_units.py).
        actual["ups"] = result["ups"]
    if result.get(storage_units.RESULT_KEY):
        # A storage system: its whole NAS state (netcontrol/storage_units.py).
        actual["nas"] = result[storage_units.RESULT_KEY]
    assert actual == fixture["expected"]


@pytest.mark.parametrize(
    ("key", "model", "serial", "version", "tracked"),
    [
        ("eaton_ups", "EXAMPLE-UPS", "", "2.1.5", ("eaton-ups-card", "2.1.5")),
        ("vertiv_ups", "EXAMPLE-GXT", "", "8.3.1.0", ("liebert-ups-card", "8.3.1.0")),
        ("servertech_pdu", "EXAMPLE-PDU", "EXAMPLE0001", "8.2.1", ("servertech-pro", "8.2.1")),
        ("raritan_pdu", "EXAMPLE-PX", "EXAMPLE0002", "4.4.0.5", ("raritan-px", "4.4.0.5")),
    ],
)
async def test_power_unit_walk_discovery_and_software(monkeypatch, key, model, serial, version, tracked):
    rows = _walk_fixture(dd.loaded().by_type[key])["walk"]
    _fake_snmp_agent(monkeypatch, rows)
    device = await snmp._snmp_get("192.0.2.12", 1.0, _V2C)
    assert device is not None
    assert (device["device_type"], device["device_category"]) == (key, "ups")
    assert (device["model"], device["serial_number"], device["software_version"]) == (model, serial, version)
    assert classify_host(device["device_type"], device["model"], device["software_version"]) == tracked


def test_power_unit_states_raise_the_ups_alerts():
    """The expected state of each walk, through the checks an APC UPS has."""

    def raised(key: str) -> dict[str, dict]:
        state = _walk_fixture(dd.loaded().by_type[key])["expected"]["ups"]
        checks = power_units.alert_checks(state)
        assert set(power_units.cleared_alerts(state, checks)) >= set(power_units.ALERT_METRICS) - {
            check["metric"] for check in checks
        }
        return {check["metric"]: check for check in checks}

    eaton = raised("eaton_ups")
    assert set(eaton) == {"ups_on_battery", "ups_battery", "ups_fault"}
    assert eaton["ups_on_battery"]["severity"] == "critical"  # on battery and the battery is low
    assert eaton["ups_fault"]["message"] == "UPS reports: fan failure"
    vertiv = raised("vertiv_ups")
    assert set(vertiv) == {"ups_battery"} and "needs replacing" in vertiv["ups_battery"]["message"]
    assert raised("servertech_pdu") == {}
    raritan = raised("raritan_pdu")
    assert set(raritan) == {"ups_overload"} and raritan["ups_overload"]["message"].startswith("PDU overloaded")
    off = {**_walk_fixture(dd.loaded().by_type["servertech_pdu"])["expected"]["ups"], "output_status": 7}
    assert [check["message"] for check in power_units.alert_checks(off)] == ["PDU output off: Off"]
    # An APC state has no reader: what it raised and cleared before, no more.
    apc_state = {"output_status": 2, "battery_status": 2}
    assert power_units.alert_checks(apc_state) == []
    assert "ups_fault" not in power_units.cleared_alerts(apc_state, [])
    samples = power_units.metric_samples(7, _walk_fixture(dd.loaded().by_type["raritan_pdu"])["expected"]["ups"])
    assert (7, "ups_outlet_power_w", '{"outlet": "Outlet A2"}', 130.5) in samples
    assert (7, "ups_outlet_power_max_w", "{}", 425.0) in samples and (7, "ups_input_power_w", "{}", 1850.0) in samples


@pytest.mark.parametrize(
    ("key", "model", "serial", "version", "tracked"),
    [
        ("checkpoint_gaia", "EXAMPLE-GW", "EXAMPLE0001", "R81.20", ("gaia", "81.20")),
        ("sonicwall_sonicos", "EXAMPLE-FW", "EXAMPLE0002", "SonicOS 7.1.2-0123", ("sonicos", "7.1.2.0123")),
        ("watchguard_firebox", "Firebox M290", "", "12.10.2", ("fireware", "12.10.2")),
    ],
)
async def test_firewall_walk_discovery_and_software(monkeypatch, key, model, serial, version, tracked):
    rows = _walk_fixture(dd.loaded().by_type[key])["walk"]
    _fake_snmp_agent(monkeypatch, rows)
    device = await snmp._snmp_get("192.0.2.10", 1.0, _V2C)
    assert device is not None
    assert (device["device_type"], device["device_category"]) == (key, "firewall")
    assert device["sys_name"] == "device-1.example.com"
    assert (device["model"], device["serial_number"], device["software_version"]) == (model, serial, version)
    assert classify_host(device["device_type"], device["model"], device["software_version"]) == tracked


async def test_server_controller_walk_discovery_and_software(monkeypatch):
    rows = _walk_fixture(dd.loaded().by_type["supermicro_bmc"])["walk"]
    _fake_snmp_agent(monkeypatch, rows)
    device = await snmp._snmp_get("192.0.2.13", 1.0, _V2C)
    assert device is not None
    assert (device["device_type"], device["device_category"]) == ("supermicro_bmc", "server")
    assert device["sys_name"] == "device-1.example.com"
    # The version is the MIB's three numbers (major, minor, build), joined.
    assert (device["model"], device["serial_number"], device["software_version"]) == (
        "EXAMPLE-SRV",
        "EXAMPLE0001",
        "1.73.6",
    )
    assert classify_host(device["device_type"], device["model"], device["software_version"]) == (
        "supermicro-bmc",
        "1.73.6",
    )
    # Two of the three numbers are no version, and a placeholder no serial.
    del rows["1.3.6.1.4.1.21317.1.5.7.0"]
    rows["1.3.6.1.4.1.21317.1.16.3.6.0"] = "N/A"
    device = await snmp._snmp_get("192.0.2.13", 1.0, _V2C)
    assert device is not None
    assert (device["serial_number"], device["software_version"]) == ("EXAMPLE0002", "")
    definition = dd.loaded().by_type["supermicro_bmc"]
    agent = Agent(rows, rows)
    view = await preview.readings(definition, agent.get, agent.walk_table)
    assert view["identity"]["version"] is None
    assert view["identity"]["serial"] == {"value": "EXAMPLE0002", "oid": "1.3.6.1.4.1.21317.1.16.2.4.0"}


@pytest.mark.parametrize(("key", "platform"), [("qnap_nas", "qts"), ("netapp_ontap", "ontap"), ("truenas", "truenas")])
async def test_storage_walk_discovery_and_software(monkeypatch, key, platform):
    rows = _walk_fixture(dd.loaded().by_type[key])["walk"]
    _fake_snmp_agent(monkeypatch, rows)
    device = await snmp._snmp_get("192.0.2.14", 1.0, _V2C)
    assert device is not None
    assert (device["device_type"], device["device_category"]) == (key, "server")
    assert device["sys_name"] == "device-1.example.com"
    # No maker documents a model, serial or version object openly: none is made up.
    assert (device["model"], device["serial_number"], device["software_version"]) == ("", "", "")
    # A version stored on the host some other way is tracked under the maker's platform.
    assert classify_host(key, "", "") == (platform, "")
    assert classify_host(key, "", "5.1.0") == (platform, "5.1.0")


def test_storage_states_raise_the_nas_alerts():
    """The expected state of each walk, through the checks a Synology NAS has."""

    def raised(key: str) -> tuple[dict[str, dict], list[str]]:
        state = _walk_fixture(dd.loaded().by_type[key])["expected"]["nas"]
        checks = synology_snmp.alert_checks(state)
        return {check["metric"]: check for check in checks}, synology_snmp.cleared_alerts(state, checks)

    truenas, cleared = raised("truenas")
    assert set(truenas) == {"synology_storage", "synology_volume_full", "synology_disk_temperature"}
    assert (truenas["synology_storage"]["severity"], truenas["synology_storage"]["message"]) == (
        "warning",
        "NAS storage problem: backup degraded",
    )
    assert truenas["synology_volume_full"]["message"] == "NAS volume nearly full: tank 90% (threshold 90%)"
    assert truenas["synology_disk_temperature"]["severity"] == "critical"
    assert "61.5 °C on sdb" in truenas["synology_disk_temperature"]["message"]
    # What the MIB has no object for (system, power, fans, expansion units) is never cleared.
    assert cleared == ["synology_disk", "synology_disk_bad_sectors"]
    netapp, cleared = raised("netapp_ontap")
    assert set(netapp) == {"synology_volume_full"}
    assert netapp["synology_volume_full"]["message"] == "NAS volume nearly full: vol1 92% (threshold 90%)"
    assert cleared == ["synology_storage"]
    state = _walk_fixture(dd.loaded().by_type["truenas"])["expected"]["nas"]
    samples = synology_snmp.metric_samples(7, state)
    assert (7, "synology_volume_used_pct", '{"volume": "tank"}', 90.0) in samples
    assert (7, "synology_disk_temperature_c", '{"disk": "sdb"}', 61.5) in samples
    assert synology_snmp.host_identity(state) == ("", "", "")
    # QNAP documents no storage object openly: its definition has no reader.
    assert "qnap_nas" not in storage_units.DEVICE_TYPES
    assert "nas" not in _walk_fixture(dd.loaded().by_type["qnap_nas"])["expected"]


@pytest.mark.parametrize(
    ("key", "category", "platform", "model", "serial", "version"),
    [
        # Ruckus gives the model and version in a table no definition can address.
        ("ruckus_smartzone", "wlc", "smartzone", "", "EXAMPLE0001", ""),
        # No Extreme object gives the model; no Ubiquiti object the serial.
        ("extreme_wireless", "wlc", "extreme-wireless", "", "EXAMPLE0001", "10.41.06"),
        ("ubiquiti_unifi_ap", "wireless", "unifi-ap", "EXAMPLE-AP", "", "6.6.55"),
    ],
)
async def test_wireless_walk_discovery_and_software(monkeypatch, key, category, platform, model, serial, version):
    rows = _walk_fixture(dd.loaded().by_type[key])["walk"]
    _fake_snmp_agent(monkeypatch, rows)
    device = await snmp._snmp_get("192.0.2.15", 1.0, _V2C)
    assert device is not None
    assert (device["device_type"], device["device_category"]) == (key, category)
    assert device["sys_name"] == "device-1.example.com"
    assert (device["model"], device["serial_number"], device["software_version"]) == (model, serial, version)
    assert classify_host(key, model, version) == (platform, version)
    # A version stored on the host some other way is tracked under the platform.
    assert classify_host(key, model, "7.1.0") == (platform, "7.1.0")


@pytest.mark.parametrize(
    ("key", "platform", "model", "serial", "version"),
    [
        # The standard Printer MIB has no version object.
        ("printer", "printer-firmware", "EXAMPLE-PRT", "EXAMPLE0001", ""),
        ("apc_netbotz", "netbotz", "EXAMPLE-NB", "EXAMPLE0001", "3.2.0"),
        # The Geist MIB was not reviewed: no model, serial or version is made up.
        ("geist_watchdog", "geist-monitor", "", "", ""),
    ],
)
async def test_printer_and_room_sensor_walk_discovery_and_software(monkeypatch, key, platform, model, serial, version):
    rows = _walk_fixture(dd.loaded().by_type[key])["walk"]
    _fake_snmp_agent(monkeypatch, rows)
    device = await snmp._snmp_get("192.0.2.16", 1.0, _V2C)
    assert device is not None
    # Neither kind has a category of its own: the map draws it by its type.
    assert (device["device_type"], device["device_category"]) == (key, "")
    assert device["sys_name"] == "device-1.example.com"
    assert (device["model"], device["serial_number"], device["software_version"]) == (model, serial, version)
    assert classify_host(key, model, version) == (platform, version)
    # A version stored on the host some other way is tracked under the platform.
    assert classify_host(key, model, "4.1.0") == (platform, "4.1.0")


async def test_a_low_printer_supply_raises_no_alert(monkeypatch):
    """The printer walk has a toner at 8 of 100, a warning device status and
    a printer alert: readings only."""
    printer = dd.loaded().by_type["printer"]
    assert printer.plan == () and all(entry.metric.startswith("custom_printer_") for entry in printer.readings)
    rows = _walk_fixture(printer)["walk"]
    group_id, host_id = await add_host("printer")
    result = await poll(monkeypatch, {**(await db.get_host(host_id)), "group_id": group_id}, Agent(rows, rows))
    assert result["custom_metrics"]["custom_printer_supply_level"] == 8
    await evaluate(host_id, group_id, result)
    assert await open_alerts(host_id) == {}


async def test_a_room_sensor_in_alarm_raises_the_temperature_alert(monkeypatch):
    """The walk has one sensor the unit holds in critical, and a leak input
    in alarm that is a reading."""
    rows = dict(_walk_fixture(dd.loaded().by_type["apc_netbotz"])["walk"])
    group_id, host_id = await add_host("apc_netbotz")
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    result = await poll(monkeypatch, host, Agent(rows, rows))
    assert result["custom_metrics"]["custom_netbotz_input_alarm"] == 3
    await evaluate(host_id, group_id, result)
    alerts = await open_alerts(host_id)
    assert set(alerts) == {f"{host_id}:temperature_alarm:1.2"}
    assert alerts[f"{host_id}:temperature_alarm:1.2"]["severity"] == "critical"
    # The unit holds the sensor as normal again: the next poll resolves it.
    rows["1.3.6.1.4.1.318.1.1.10.4.2.3.1.8.1.2"] = 1
    await evaluate(host_id, group_id, await poll(monkeypatch, host, Agent(rows, rows)))
    assert await open_alerts(host_id) == {}


def test_support_file_hides_the_access_points_of_a_wireless_controller():
    """An access point's name, serial number and location, a network name,
    and the AP MAC address in the index of the Ruckus access point tables."""
    ruckus_ap = "1.3.6.1.4.1.25053.1.8.1.1.1.2.1.1"
    extreme_ap = "1.3.6.1.4.1.4329.15.3.5.1.2.1"
    mac = "6.0.17.34.51.68.1"  # the length, then 00:11:22:33:44:01
    rows = {
        f"{ruckus_ap}.28.{mac}": "lobbyap",
        f"{ruckus_ap}.32.{mac}": "ZX81QQ4410",
        f"{ruckus_ap}.34.{mac}": "Hall B",
        f"{ruckus_ap}.65.{mac}": 12,
        f"{extreme_ap}.2.3": "atriumap",
        f"{extreme_ap}.4.3": "ZX81QQ4411AB1234",
        f"{extreme_ap}.30.3": "Hall C",
        "1.3.6.1.4.1.41112.1.6.1.2.1.6.1": "examplenet",
    }
    walk, replaced = support_file.sanitise(rows, _support_known())
    text = json.dumps(walk)
    for private in ("lobbyap", "atriumap", "ZX81QQ", "Hall B", "Hall C", "examplenet", "17.34.51.68"):
        assert private not in text
    # The rows keep their columns, under an invented MAC (00:00:5e:00:53:xx).
    invented = [oid for oid in walk if oid.startswith(f"{ruckus_ap}.28.6.0.0.94.0.83.")]
    assert len(invented) == 1 and re.fullmatch(r"device-\d+\.example\.com", str(walk[invented[0]]))
    assert re.fullmatch(r"EXAMPLE\d{4}", str(walk[f"{extreme_ap}.4.3"]))
    assert re.fullmatch(r"Example location \d+", str(walk[f"{extreme_ap}.30.3"]))
    assert replaced["serial numbers"] == 2 and replaced["addresses"] >= 1


async def test_storage_walk_unknown_health_and_a_table_cut_short():
    rows = dict(_walk_fixture(dd.loaded().by_type["truenas"])["walk"])
    rows["1.3.6.1.4.1.50536.1.1.1.1.3.2"] = "SUSPENDED"
    del rows["1.3.6.1.4.1.50536.1.6.1.1.4.1"]
    cut: set[str] = set()

    async def walk_table(oid, _cap):
        return {key: value for key, value in rows.items() if key.startswith(oid + ".")}, oid not in cut

    state = await storage_units.read_status("truenas", None, walk_table)
    tank, backup = state["volumes"]
    # A pool whose dataset gave no available bytes has no size, not a guessed one.
    assert (tank["total_bytes"], tank["free_bytes"], tank["used_pct"]) == (None, None, None)
    # A health word OpenZFS does not list is shown and held: not raised, not cleared.
    assert (backup["status_label"], backup["status_class"]) == ("SUSPENDED", "unknown")
    checks = synology_snmp.alert_checks(state)
    assert "synology_storage" not in {check["metric"] for check in checks}
    assert "synology_storage" not in synology_snmp.cleared_alerts(state, checks)
    # A table not read to its end: its alerts are neither raised nor cleared.
    cut.update({storage_units.DATASET_USED, storage_units.HDD_TEMP_VALUE})
    state = await storage_units.read_status("truenas", None, walk_table)
    assert (state["volumes"], state["disks"]) == (None, None)
    assert synology_snmp.alert_checks(state) == [] and synology_snmp.cleared_alerts(state, []) == []
    cut.add(storage_units.DF_FILE_SYS)
    state = await storage_units.read_status("netapp_ontap", None, walk_table)
    assert state["volumes"] is None and synology_snmp.cleared_alerts(state, []) == []
    # A device that answers none of the objects has no state at all.
    cut.clear()
    rows.clear()
    assert await storage_units.read_status("truenas", None, walk_table) == {}
    assert await storage_units.read_status("netapp_ontap", None, walk_table) == {}


def test_a_joined_identity_source_is_limited_and_needs_every_part():
    source = dd.IdentitySource(oid=f"{BASE}.1.0", join=(f"{BASE}.2.0", f"{BASE}.3.0"), after="v")
    assert source.oids == (f"{BASE}.1.0", f"{BASE}.2.0", f"{BASE}.3.0")
    assert source.read_from("version", {f"{BASE}.1.0": "v2", f"{BASE}.2.0": 0, f"{BASE}.3.0": " 14 "}) == "2.0.14"
    assert source.read_from("version", {f"{BASE}.1.0": "v2", f"{BASE}.3.0": 14}) == ""
    until = '      until: ","\n'
    three, four = (", ".join(f'"{BASE}.8.{n}.0"' for n in range(count)) for count in (3, 4))
    version = dd.parse_definition(ACME.replace(until, f"{until}      join: [{three}]\n")).identity["version"][0]
    assert version.join == tuple(f"{BASE}.8.{n}.0" for n in range(3))
    with pytest.raises(dd.DefinitionError, match="holds at most 3 OIDs"):
        dd.parse_definition(ACME.replace(until, f"{until}      join: [{four}]\n"))


async def test_firewall_walk_missing_and_unknown_values(monkeypatch):
    definition = dd.loaded().by_type["checkpoint_gaia"]
    rows = _walk_fixture(definition)["walk"]
    rows["1.3.6.1.4.1.2620.1.6.16.3.0"] = "N/A"
    rows["1.3.6.1.4.1.2620.1.6.7.9.1.1.2.2"] = "unknown"
    del rows["1.3.6.1.4.1.2620.1.6.7.4.3.0"]
    del rows["1.3.6.1.4.1.2620.1.5.6.0"]
    _fake_snmp_agent(monkeypatch, rows)
    device = await snmp._snmp_get("192.0.2.11", 1.0, _V2C)
    assert device is not None and device["serial_number"] == ""
    agent = Agent(rows, rows)
    view = await preview.readings(definition, agent.get, agent.walk_table)
    assert view["memory"] is None
    assert view["tables"]["checkpoint_power"][1]["class"] == sh.TRANSITIONAL
    assert not next(r["values"] for r in view["readings"] if r["metric"] == "custom_gaia_ha_state")
    del rows["1.3.6.1.4.1.2620.1.1.25.3.0"]
    assert recognition.recognise(rows[recognition.SYS_OBJECT_ID_OID], "", rows).definition is None


@pytest.mark.parametrize("suffix", [".0", ""])
def test_firewall_walk_hides_tunnel_index_without_address_column(suffix):
    tunnel = "1.3.6.1.4.1.2620.500.9002.1.3"
    walk, replaced = support_file.sanitise({f"{tunnel}.198.51.100.41{suffix}": 131})
    assert walk == {f"{tunnel}.192.0.2.1{suffix}": 131}
    assert replaced == {"addresses": 1}


async def test_firewall_walk_partial_tables_and_missing_sensors():
    definition = dd.loaded().by_type["sonicwall_sonicos"]
    rows = _walk_fixture(definition)["walk"]
    rows = {oid: value for oid, value in rows.items() if not oid.startswith("1.3.6.1.4.1.8741.1.3.3.")}
    agent = Agent(rows, rows, cut={"1.3.6.1.4.1.8741.1.3.2.1.1.1.1"})
    view = await preview.readings(definition, agent.get, agent.walk_table)
    assert [r["metric"] for r in view["readings"] if r["values"]] == ["custom_sonicos_connections"]
    del rows["1.3.6.1.4.1.8741.1.3.1.4.0"]
    assert recognition.recognise(rows[recognition.SYS_OBJECT_ID_OID], "", rows).definition is None


async def test_firewall_walk_invalid_cpu_and_missing_available_memory():
    definition = dd.loaded().by_type["watchguard_firebox"]
    rows = _walk_fixture(definition)["walk"]
    rows["1.3.6.1.4.1.3097.6.3.77.0"] = 10001
    del rows["1.3.6.1.4.1.2021.4.27.0"]
    agent = Agent(rows, rows)
    view = await preview.readings(definition, agent.get, agent.walk_table)
    assert view["cpu_percent"] is None and view["memory"] is None
    assert view["identity"]["version"]["value"] == "12.10.2"


def test_a_shipped_definition_needs_a_walk_and_sources(tmp_path):
    definition = dd.load_folder().by_type["fortinet"]
    with pytest.raises(AssertionError, match="missing invented walk"):
        _walk_fixture(definition, tmp_path)
    with pytest.raises(AssertionError, match="cite MODULE-MIB"):
        _walk_fixture(replace(definition, notes="Source to be confirmed"))
    with pytest.raises(AssertionError, match="uncited walk object"):
        _walk_fixture(replace(definition, notes=definition.notes.replace("SNMPv2-MIB::sysName", "unknown")))


@pytest.mark.parametrize(
    "text", ["example-edge", "edge.example.com", "Fan 1 at example-edge", "192.0.2.8", "2001:db8::8"]
)
def test_walk_rejects_unapproved_names_and_addresses_anywhere(tmp_path, text):
    definition = dd.load_folder().by_type["fortinet"]
    fixture = _walk_fixture(definition)
    fixture["walk"]["1.3.6.1.4.1.12356.101.4.3.2.1.2.4"] = text
    (tmp_path / f"{definition.key}.json").write_text(json.dumps(fixture), encoding="utf-8")
    with pytest.raises(ValueError, match="unapproved walk text"):
        _walk_fixture(definition, tmp_path)


# ── The vendors supported before ─────────────────────────────────────────────


def test_every_builtin_file_loads():
    loaded = dd.load_folder()
    assert loaded.problems == ()
    assert loaded.definitions and all(d.key and d.revision >= 1 for d in loaded.definitions)
    assert {d.key for d in loaded.definitions} == {p.stem for p in WALKS.glob("*.json")}
    fortigate = loaded.by_type["fortinet"]
    assert fortigate.oid_map() == metrics_engine.VENDOR_OID_DEFAULTS["fortinet"]
    assert fortigate.plan is not None
    assert [[id(s) for s in chain.sources] for chain in fortigate.plan] == [
        [id(s) for s in chain.sources] for chain in hc.DEVICE_PLANS["fortinet"]
    ]
    assert [chain.kinds for chain in fortigate.plan] == [chain.kinds for chain in hc.DEVICE_PLANS["fortinet"]]
    assert fortigate.readings == ()


# The kinds of device Plexus did not read before their definition: a file of
# these says what is read, so nothing is there to compare it with.
NEW_KINDS = {
    "printer",
    "apc_netbotz",
    "geist_watchdog",
    "ruckus_smartzone",
    "extreme_wireless",
    "ubiquiti_unifi_ap",
    "qnap_nas",
    "netapp_ontap",
    "truenas",
    "eaton_ups",
    "vertiv_ups",
    "servertech_pdu",
    "raritan_pdu",
    "supermicro_bmc",
    "checkpoint_gaia",
    "sonicwall_sonicos",
    "watchguard_firebox",
    "dell_os10",
    "extreme_exos",
    "hp_comware",
    "ruckus_fastiron",
    "huawei_vrp",
    "ubiquiti_edgeswitch",
    "mikrotik_routeros",
    "vyos",
    "ubiquiti_edgerouter",
}


async def test_the_builtin_definitions_change_nothing_read_before(monkeypatch):
    """The OID map, the health plan and the custom entries of every device
    type known before the definitions, and of every type a built-in file
    serves that is not a new kind (``NEW_KINDS``), are what they were
    without the files."""

    async def no_entry(_device_type):
        return None

    async def no_profiles():
        return ()

    monkeypatch.setattr(metrics_engine.db, "get_vendor_oid_for_host", no_entry)
    monkeypatch.setattr(custom_oids, "_load_profiles", no_profiles)
    known_before = {*hc.DEVICE_PLANS, *hc.NOT_READ, *metrics_engine.VENDOR_OID_DEFAULTS}
    # A type with a plan or an OID map of its own is never passed over as new.
    assert not NEW_KINDS & known_before
    device_types = sorted(
        {
            *hc.DEVICE_PLANS,
            *hc.NOT_READ,
            *(key for key in metrics_engine.VENDOR_OID_DEFAULTS if key != "_fallback"),
            *(set(dd.load_folder().by_type) - NEW_KINDS),
            "juniper_junos",
            "aruba_instant_on",
            "fortinet_fortiswitch",
            "FORTINET",
            "",
        }
    )

    async def read() -> dict:
        return {
            device_type: (
                await metrics_engine.resolve_oids_for_device(device_type),
                hc.plan_for_device(device_type),
                await custom_oids.entries_for_host(device_type, "Fortinet"),
            )
            for device_type in device_types
        }

    dd.install(dd.Loaded())
    before = await read()
    dd.install(None)
    custom_oids.clear_cache()
    assert dd.loaded().definitions
    after = await read()
    for device_type in device_types:
        assert after[device_type] == before[device_type], device_type


async def test_a_fortigate_poll_is_what_it_was(monkeypatch):
    fg_alarm = f"{env.FG_HW_SENSOR_ALARM}.4"
    rows = {
        f"{SYS_UPTIME}.0": 360000,
        "1.3.6.1.4.1.12356.101.4.1.3.0": 21,
        "1.3.6.1.4.1.12356.101.4.1.4.0": 44,
        "1.3.6.1.4.1.12356.101.4.1.5.0": 4194304,
        fg_alarm: 1,
    }
    answers = {f"{env.FG_HW_SENSOR_NAME}.4": "Fan 1"}
    # Two hosts of the type, each polled for the first time: the readers
    # that run on a cadence of their own run in both polls.
    group_id, first_id = await add_host("fortinet")
    second_id = await db.add_host(group_id, "device-b", "192.0.2.95", "fortinet")

    def comparable(result: dict) -> dict:
        skipped = ("host_id", "poll_started_at", "read_at", "response_time_ms")
        return {key: value for key, value in result.items() if key not in skipped}

    dd.install(dd.Loaded())
    without = Agent(dict(rows), dict(answers))
    before = comparable(await poll(monkeypatch, await db.get_host(first_id), without))
    dd.install(None)
    with_files = Agent(dict(rows), dict(answers))
    after = comparable(await poll(monkeypatch, await db.get_host(second_id), with_files))
    assert dd.definition_for("fortinet") is not None
    assert after == before
    assert sorted(with_files.walks) == sorted(without.walks)
    assert sorted(with_files.gets) == sorted(without.gets)
    assert after["fan_health"]["down_count"] == 1


# ── A remote poller ──────────────────────────────────────────────────────────


def _work(definition: dd.Definition, entries: list[custom_oids.OidEntry]) -> dict:
    """The work central would answer for one Acme gateway and one host of
    another type, as it arrives (through JSON)."""
    work = copy.deepcopy(_WORK)
    work["oid_maps"]["acme_gateway"] = {k: v for k, v in definition.oid_map("acme_gateway").items() if v}
    work["health_tables"] = {"acme_gateway": definition.health_work()}
    work["hosts"] = [
        {**work["hosts"][0], "device_type": "acme_gateway", "custom_oids": [entry.as_dict() for entry in entries]},
        work["hosts"][1],
    ]
    return json.loads(json.dumps(work))


async def test_a_remote_poller_reads_a_definition_from_its_work(monkeypatch):
    async def no_profiles():
        return ()

    monkeypatch.setattr(custom_oids, "_load_profiles", no_profiles)
    # Central: the definition is in use, and the work carries all of it.
    definition = _acme()
    dd.install(dd.build([definition]))
    work = _work(definition, await custom_oids.entries_for_host("acme_gateway", "Acme"))
    # The poller: a version that does not have the definition.
    dd.install(dd.Loaded())
    _settings, hosts, _now = rp.parse_work(work)
    host, snmp = hosts[0]
    assert host[hc.REMOTE_PLAN_KEY] == definition.plan
    assert [entry.metric for entry in host[custom_oids.REMOTE_ENTRIES_KEY]] == list(CUSTOM_METRICS)
    # A host of a type without a definition is given no plan: its own code's.
    assert hc.REMOTE_PLAN_KEY not in hosts[1][0]

    result = await poll(monkeypatch, host, Agent(dict(ROWS), dict(ANSWERS)))
    _assert_acme_reading(result)
    # Central takes the result as it takes any poller's.
    cleaned, _dropped = clean_result(host["id"], json.loads(json.dumps(result, default=str)))
    assert cleaned["power_supply_health"]["down_count"] == 1
    assert cleaned["temperature_health"]["items"][0]["severity"] == "critical"
    assert cleaned["custom_metrics"] == CUSTOM_METRICS
    assert (cleaned["cpu_percent"], cleaned["memory_percent"]) == (40.0, 25.0)


def test_a_poller_checks_a_plan_before_it_reads_by_it():
    definition = _acme()
    work = _work(definition, [])
    plan = work["health_tables"]["acme_gateway"]
    # A reader this version does not have, a wrong class, a key of another
    # shape: each plan is refused whole, and the hosts are still polled.
    for change in (
        {"health": [{"use": ["reader_of_a_newer_version"]}]},
        {"health": [{**plan["health"][1], "states": {"1": ["ok", "sideways"]}}]},
        {"health": [{**plan["health"][1], "state_oid": "not an oid"}]},
        {"key": "Not A Key"},
        {"health": "everything"},
    ):
        work["health_tables"] = {"acme_gateway": {**plan, **change}, "cisco_ios": "nonsense"}
        _settings, hosts, _now = rp.parse_work(work)
        assert [host["id"] for host, _snmp in hosts] == [1, 2]
        assert all(hc.REMOTE_PLAN_KEY not in host for host, _snmp in hosts)
    with pytest.raises(dd.DefinitionError) as caught:
        dd.compile_remote_plan({**plan, "health": [{"use": ["reader_of_a_newer_version"]}]})
    assert caught.value.problems[0].path == "health[0].use[0]" and caught.value.line is None
    # An older central sends no plans at all.
    del work["health_tables"]
    assert all(hc.REMOTE_PLAN_KEY not in host for host, _snmp in rp.parse_work(work)[1])
    # A type that is not read stays not read, whatever the work says.
    assert hc.plan_for_device("apc_ups", definition.plan) == ()


def test_a_poller_takes_every_entry_of_a_host():
    work = copy.deepcopy(_WORK)
    work["hosts"][0]["custom_oids"] = [
        {"oid": f"1.3.6.1.2.1.2.2.1.10.{n}", "metric_name": f"filler_{n}", "label": "", "type": "gauge"}
        for n in range(1, custom_oids.MAX_OIDS_PER_HOST + 1)
    ]
    host = rp.parse_work(work)[1][0][0]
    assert len(host[custom_oids.REMOTE_ENTRIES_KEY]) == custom_oids.MAX_OIDS_PER_HOST


def test_the_work_carries_the_plan_and_the_oid_map_of_a_definition(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    definition = dd.parse_definition(
        ACME.replace("device_type: acme_gateway", "device_type: cisco_ios").replace(
            "also_device_types: [acme_gateway_ha]\n", ""
        )
    )
    dd.install(dd.build([definition]))
    ids = _setup(api)
    body = _poller_call(api, ids["token"]).json()
    assert body["protocol"] == 1
    assert body["health_tables"] == {"cisco_ios": definition.health_work()}
    assert body["oid_maps"]["cisco_ios"]["vendor"] == "Acme" and body["oid_maps"]["cisco_ios"]["cpu_oid"] == CPU
    assert rp._health_plans(body["health_tables"]) == {"cisco_ios": definition.plan}
    # Without a definition, the key is there and empty.
    dd.install(dd.Loaded())
    assert _poller_call(api, ids["token"]).json()["health_tables"] == {}
