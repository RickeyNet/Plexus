"""Recognising a device's make and kind from what it reports over SNMP
(``netcontrol.device_recognition``): a certain, an uncertain, a conflicting
and an unknown device, at discovery, at the SNMP test, when a person adds a
device, and on a host already in the inventory, whose type only a person
changes.

Every device, number and name here is invented.
"""

from __future__ import annotations

import asyncio
import json

import netcontrol.routes.inventory as inventory
import pytest
import routes.database as db
from netcontrol import device_definitions as dd, device_recognition as dr
from netcontrol.routes import state

from mcp_helpers import CsrfClient, admin_client, user_client
from test_synology_nas import _V2C, _fake_snmp_agent

BASE = "1.3.6.1.4.1.99999"
SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_NAME = "1.3.6.1.2.1.1.5.0"
FORTIGATE_ID = "1.3.6.1.4.1.12356.101.1.1001"
WRITER_FEATURES = ["inventory", "inventory.write"]


def _definition(key: str, title: str, match: str, device_type: str = "") -> dd.Definition:
    return dd.parse_definition(
        f"""\
schema: 1
key: {key}
revision: 1
title: {title}
vendor: Acme
device_type: {device_type or key}
os: acmeos
category: firewall
match:
{match}
"""
    )


# Known by the maker's object ID: certain.
GATEWAY = _definition("acme_gateway", "Acme Gateway", f'  sys_object_id: ["{BASE}.1"]')
# A more exact number below the gateway's: the better fit of the two.
GATEWAY_PRO = _definition("acme_gateway_pro", "Acme Gateway Pro", f'  sys_object_id: ["{BASE}.1.7"]')
# Known only by a word of the description: uncertain.
SWITCH = _definition("acme_switch", "Acme Switch", "  sys_descr_any: [acmeswitch]")
# Two that fit the same device equally well: a conflict.
RELAY_A = _definition("acme_relay_a", "Acme Relay A", f'  sys_object_id: ["{BASE}.5"]')
RELAY_B = _definition("acme_relay_b", "Acme Relay B", f'  sys_object_id: ["{BASE}.5"]')
# Known by an object only its kind answers.
BOX = _definition("acme_box", "Acme Box", f'  answers: ["{BASE}.9.1.0"]')
ALL = [GATEWAY, GATEWAY_PRO, SWITCH, RELAY_A, RELAY_B, BOX]


@pytest.fixture(autouse=True)
def _definitions():
    dd.install(dd.build(list(ALL)))
    yield
    dd.install(None)


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


@pytest.fixture
def group(admin) -> int:
    r = admin.post("/api/inventory", json={"name": "recognition", "description": ""})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _stored(host_id: int) -> dict:
    """The host's own device type and what it keeps of the recognition."""
    host = asyncio.run(db.get_host(host_id))
    assert host is not None
    # ``host_type``: the type the host has; ``device_type``: the type the
    # recognition names, which is another thing while a suggestion waits.
    return {"host_type": host["device_type"], **(dr.clean(host["type_recognition"]) or {})}


# ── The match itself ─────────────────────────────────────────────────────────


def test_a_certain_device_is_known_by_its_makers_object_id():
    found = dr.recognise(f"{BASE}.1.3", "Some appliance")
    assert found.outcome == dr.CERTAIN and found.definition is GATEWAY
    assert f"{BASE}.1.3" in found.why and "Acme Gateway" in found.why
    # A number that only starts with the same digits is another maker's.
    assert dr.recognise(f"{BASE}.10", "").outcome == dr.UNKNOWN
    # The longer number is the better fit, not a conflict.
    assert dr.recognise(f"{BASE}.1.7.2", "").definition is GATEWAY_PRO


def test_an_uncertain_device_is_known_only_by_words_of_its_description():
    found = dr.recognise("", "AcmeSwitch 24 port, version 4")
    assert found.outcome == dr.UNCERTAIN and found.definition is SWITCH
    assert "not certain" in found.why and '"acmeswitch"' in found.why


def test_a_conflicting_device_fits_two_definitions_and_gets_neither():
    found = dr.recognise(f"{BASE}.5.1", "")
    assert found.outcome == dr.CONFLICT and found.definition is None
    assert set(found.choices) == {RELAY_A, RELAY_B}
    assert "Acme Relay A and Acme Relay B" in found.why


def test_an_unknown_device_fits_nothing():
    found = dr.recognise("1.3.6.1.4.1.88888.1", "A device nobody described")
    assert found.outcome == dr.UNKNOWN and found.choices == () and found.definition is None
    assert dr.recognise("", "").outcome == dr.UNKNOWN
    # A "no such object" text is not an object ID.
    assert dr.object_id("No Such Object currently exists at this OID") == ""


def test_a_device_known_by_an_object_only_its_kind_answers():
    asked = dr.answer_oids(dr.shortlist("", "Linux"))
    assert asked == (f"{BASE}.9.1.0",)
    assert dr.recognise("", "Linux").outcome == dr.UNKNOWN
    found = dr.recognise("", "Linux", answered=asked)
    assert found.outcome == dr.CERTAIN and found.definition is BOX


def test_a_fault_in_the_definitions_gives_unknown_not_an_error():
    assert dr.recognise(f"{BASE}.1", "", definitions=[object()]).outcome == dr.UNKNOWN  # type: ignore[list-item]


def test_the_builtin_rules_stand_over_a_definition():
    # The description names a type the built-in rules know: that type stands.
    agrees = dr.discovery_entry("acme_gateway", "acme", dr.recognise(f"{BASE}.1.3", ""))
    assert (agrees["outcome"], agrees["source"], agrees["title"]) == (dr.CERTAIN, dr.BY_DESCRIPTION, "Acme Gateway")
    differs = dr.discovery_entry("cisco_ios", "cisco", dr.recognise(f"{BASE}.1.3", ""))
    assert differs["outcome"] == dr.CONFLICT and differs["device_type"] == ""
    assert [c["device_type"] for c in differs["choices"]] == ["acme_gateway"]
    assert not dr.set_by_definition(differs)
    # An uncertain match against a known type is not worth a word.
    quiet = dr.discovery_entry("cisco_ios", "cisco", dr.recognise("", "acmeswitch"))
    assert quiet["outcome"] == dr.CERTAIN and quiet["choices"] == []


def test_a_recognition_from_a_browser_is_held_to_its_fields():
    assert dr.clean({"outcome": "sure"}) is None
    assert dr.clean({"outcome": dr.CERTAIN, "device_type": "Not A Type!"}) is None
    assert dr.clean("not json") is None
    cleaned = dr.clean(
        {
            "outcome": dr.UNCERTAIN,
            "device_type": "acme_switch",
            "title": "x" * 999,
            "why": "y" * 9999,
            "sets_type": True,
            "extra": "dropped",
            "choices": [{"key": "acme_switch", "device_type": "acme_switch", "category": "not-a-category"}, "junk"],
        }
    )
    assert cleaned is not None and "extra" not in cleaned
    assert len(cleaned["title"]) == 255 and len(cleaned["why"]) == dr.MAX_WHY
    # Only a certain match may set a type.
    assert cleaned["sets_type"] is False and cleaned["choices"][0]["category"] == ""


# ── The discovery and SNMP test read ─────────────────────────────────────────


async def test_discovery_types_a_certain_device_and_says_why(monkeypatch):
    gets = _fake_snmp_agent(
        monkeypatch, {SYS_DESCR: "Secure appliance", SYS_NAME: "gw-a", dr.SYS_OBJECT_ID_OID: f"{BASE}.1.3"}
    )
    result = await inventory._snmp_get("192.0.2.10", 1.0, _V2C)
    assert result is not None
    assert (result["device_type"], result["device_category"]) == ("acme_gateway", "firewall")
    found = result["discovery"]
    assert (found["vendor"], found["os"], found["sys_object_id"]) == ("acme", "acmeos", f"{BASE}.1.3")
    assert found["recognition"]["outcome"] == dr.CERTAIN and found["recognition"]["sets_type"] is True
    assert "Acme Gateway" in found["recognition"]["why"]
    # sysObjectID rides in the identity GET; BOX's object is asked once more.
    assert dr.SYS_OBJECT_ID_OID in gets[0] and gets[1:] == [(f"{BASE}.9.1.0",)]


async def test_a_builtin_fortigate_is_known_without_the_word_in_its_description(monkeypatch):
    dd.install(None)  # the shipped definitions
    _fake_snmp_agent(monkeypatch, {SYS_DESCR: "Branch firewall", dr.SYS_OBJECT_ID_OID: FORTIGATE_ID})
    result = await inventory._snmp_get("192.0.2.11", 1.0, _V2C)
    assert result is not None and result["device_type"] == "fortinet"
    assert result["discovery"]["recognition"]["outcome"] == dr.CERTAIN


@pytest.mark.parametrize(
    ("answers", "outcome", "suggested"),
    [
        ({SYS_DESCR: "AcmeSwitch 24 port"}, dr.UNCERTAIN, ["acme_switch"]),
        ({SYS_DESCR: "Relay", dr.SYS_OBJECT_ID_OID: f"{BASE}.5.1"}, dr.CONFLICT, ["acme_relay_a", "acme_relay_b"]),
        ({SYS_DESCR: "A device nobody described", dr.SYS_OBJECT_ID_OID: "1.3.6.1.4.1.88888.1"}, dr.UNKNOWN, []),
    ],
)
async def test_discovery_leaves_the_type_unknown_when_it_is_not_certain(monkeypatch, answers, outcome, suggested):
    _fake_snmp_agent(monkeypatch, answers)
    result = await inventory._snmp_get("192.0.2.12", 1.0, _V2C)
    assert result is not None and result["device_type"] == "unknown"
    recognition = result["discovery"]["recognition"]
    assert recognition["outcome"] == outcome and recognition["sets_type"] is False
    assert sorted(dr.offered_types(recognition)) == suggested
    assert recognition["why"]


async def test_a_type_the_builtin_rules_know_is_not_replaced(monkeypatch):
    _fake_snmp_agent(
        monkeypatch,
        {SYS_DESCR: "Cisco IOS Software, Version 15.2(4)E10", dr.SYS_OBJECT_ID_OID: f"{BASE}.1.3"},
    )
    result = await inventory._snmp_get("192.0.2.13", 1.0, _V2C)
    assert result is not None and result["device_type"] == "cisco_ios"
    assert result["discovery"]["recognition"]["outcome"] == dr.CONFLICT


# ── Hosts: a new one is typed, one in the inventory keeps its type ───────────


def _found(ip: str, name: str, device_type: str, sys_object_id: str, descr: str = "") -> dict:
    recognition = dr.discovery_entry("unknown", "unknown", dr.recognise(sys_object_id, descr))
    return {
        "ip_address": ip,
        "hostname": name,
        "sys_name": name,
        "device_type": device_type,
        "discovery": {"protocol": "snmpv2c", "recognition": recognition},
    }


async def _no_walk(_ip: str) -> list[str]:
    return []


async def _sync(gid: int, *found: dict) -> dict[str, dict]:
    await inventory._sync_group_hosts(gid, list(found), interface_ip_resolver=_no_walk, address_confirmed=True)
    return {h["hostname"]: h for h in await db.get_hosts_for_group(gid)}


async def test_a_new_device_gets_a_certain_type_and_the_others_a_suggestion():
    await db.init_db()
    gid = await db.create_group("recognition-new")
    hosts = await _sync(
        gid,
        _found("192.0.2.20", "gw", "acme_gateway", f"{BASE}.1.3"),
        _found("192.0.2.21", "sw", "unknown", "", "acmeswitch"),
        _found("192.0.2.22", "relay", "unknown", f"{BASE}.5.1"),
        _found("192.0.2.23", "mystery", "unknown", "1.3.6.1.4.1.88888.1"),
    )
    certain = dr.clean(hosts["gw"]["type_recognition"])
    assert hosts["gw"]["device_type"] == "acme_gateway" and certain is not None
    assert (certain["state"], certain["outcome"]) == (dr.APPLIED, dr.CERTAIN) and certain["why"]
    uncertain = dr.clean(hosts["sw"]["type_recognition"])
    assert hosts["sw"]["device_type"] == "unknown" and uncertain is not None
    assert (uncertain["state"], uncertain["outcome"]) == (dr.SUGGESTED, dr.UNCERTAIN)
    conflict = dr.clean(hosts["relay"]["type_recognition"])
    assert hosts["relay"]["device_type"] == "unknown" and conflict is not None
    assert (conflict["state"], conflict["outcome"]) == (dr.SUGGESTED, dr.CONFLICT)
    assert (hosts["mystery"]["device_type"], hosts["mystery"]["type_recognition"]) == ("unknown", "")


async def test_a_host_in_the_inventory_keeps_its_type_and_gets_a_suggestion():
    await db.init_db()
    gid = await db.create_group("recognition-existing")
    chosen = await db.add_host(gid, "gw", "192.0.2.30", "cisco_ios")
    untyped = await db.add_host(gid, "gw2", "192.0.2.31", "unknown")
    ping = await db.add_host(gid, "gw3", "192.0.2.32", "icmp_only")
    await db.update_host_device_info(chosen, "", "", "switch")
    hosts = await _sync(
        gid,
        _found("192.0.2.30", "gw", "acme_gateway", f"{BASE}.1.3"),
        _found("192.0.2.31", "gw2", "acme_gateway", f"{BASE}.1.3"),
        _found("192.0.2.32", "gw3", "acme_gateway", f"{BASE}.1.3"),
    )
    # A person's type, and even "unknown", stands until someone accepts.
    assert (hosts["gw"]["device_type"], hosts["gw"]["device_category"]) == ("cisco_ios", "switch")
    assert hosts["gw2"]["device_type"] == "unknown"
    for name in ("gw", "gw2"):
        kept = dr.clean(hosts[name]["type_recognition"])
        assert kept is not None and (kept["state"], kept["device_type"]) == (dr.SUGGESTED, "acme_gateway")
    # Nothing is offered to a host that is only pinged.
    assert (hosts["gw3"]["device_type"], hosts["gw3"]["type_recognition"]) == ("icmp_only", "")
    assert {chosen, untyped, ping} == {h["id"] for h in hosts.values()}


def test_for_host_offers_nothing_to_a_host_of_a_vendor_source():
    certain = dr.discovery_entry("unknown", "unknown", dr.recognise(f"{BASE}.1.3", ""))
    assert dr.for_host(certain, "unknown", source_owned=True) == ""
    # A read that says nothing (no SNMP) leaves what is stored.
    assert dr.for_host(None, "unknown", "kept") is None


# ── A person's answer ────────────────────────────────────────────────────────


def _suggest(group: int, name: str, ip: str, device_type: str, sys_object_id: str) -> int:
    hosts = asyncio.run(_sync(group, _found(ip, name, "unknown", sys_object_id)))
    host_id = int(hosts[name]["id"])
    if device_type != "unknown":
        asyncio.run(db.set_host_device_type(host_id, device_type))
        asyncio.run(_sync(group, _found(ip, name, "acme_gateway", sys_object_id)))
    return host_id


def test_accepting_sets_the_type_and_a_later_discovery_does_not_ask_again(admin, group):
    host_id = _suggest(group, "gw", "192.0.2.40", "cisco_ios", f"{BASE}.1.3")
    assert _stored(host_id)["state"] == dr.SUGGESTED
    body = {"action": "accept", "device_type": "acme_gateway"}
    r = admin.post(f"/api/hosts/{host_id}/type-suggestion", json=body)
    assert r.status_code == 200, r.text
    after = _stored(host_id)
    assert (after["host_type"], after["state"]) == ("acme_gateway", dr.ACCEPTED)
    assert asyncio.run(db.get_host(host_id))["device_category"] == "firewall"
    # Answered once: a second answer (another person, a double click) is refused.
    assert admin.post(f"/api/hosts/{host_id}/type-suggestion", json=body).status_code == 409
    asyncio.run(_sync(group, _found("192.0.2.40", "gw", "acme_gateway", f"{BASE}.1.3")))
    assert _stored(host_id) == after


def test_an_accepted_type_is_not_changed_back_by_the_description(admin, group):
    """The description reads as one type and the object ID as another: the
    person chose, and the next discovery (which reads the description
    again) leaves their choice."""
    recognition = dr.discovery_entry("cisco_ios", "cisco", dr.recognise(f"{BASE}.1.3", ""))
    found = {
        "ip_address": "192.0.2.41",
        "hostname": "gw",
        "sys_name": "gw",
        "device_type": "cisco_ios",
        "discovery": {"protocol": "snmpv2c", "recognition": recognition},
    }
    host_id = int(asyncio.run(_sync(group, found))["gw"]["id"])
    assert (_stored(host_id)["host_type"], _stored(host_id)["state"]) == ("cisco_ios", dr.SUGGESTED)
    r = admin.post(f"/api/hosts/{host_id}/type-suggestion", json={"action": "accept", "device_type": "acme_gateway"})
    assert r.status_code == 200, r.text
    asyncio.run(_sync(group, found))
    after = _stored(host_id)
    assert (after["host_type"], after["state"]) == ("acme_gateway", dr.ACCEPTED)


def test_a_conflict_is_settled_by_the_choice_a_person_takes(admin, group):
    host_id = _suggest(group, "relay", "192.0.2.42", "unknown", f"{BASE}.5.1")
    wrong = {"action": "accept", "device_type": "acme_gateway"}
    assert admin.post(f"/api/hosts/{host_id}/type-suggestion", json=wrong).status_code == 409
    assert _stored(host_id)["host_type"] == "unknown"
    r = admin.post(f"/api/hosts/{host_id}/type-suggestion", json={"action": "accept", "device_type": "acme_relay_b"})
    assert r.status_code == 200, r.text
    after = _stored(host_id)
    assert (after["host_type"], after["state"], after["title"]) == ("acme_relay_b", dr.ACCEPTED, "Acme Relay B")


def test_dismissing_keeps_the_type_until_the_device_reports_something_else(admin, group):
    host_id = _suggest(group, "gw", "192.0.2.43", "cisco_ios", f"{BASE}.1.3")
    r = admin.post(f"/api/hosts/{host_id}/type-suggestion", json={"action": "dismiss", "device_type": "acme_gateway"})
    assert r.status_code == 200, r.text
    assert (_stored(host_id)["host_type"], _stored(host_id)["state"]) == ("cisco_ios", dr.DISMISSED)
    # The same answer from the device is not offered again.
    asyncio.run(_sync(group, _found("192.0.2.43", "gw", "acme_gateway", f"{BASE}.1.3")))
    assert _stored(host_id)["state"] == dr.DISMISSED
    # Another kind is.
    asyncio.run(_sync(group, _found("192.0.2.43", "gw", "acme_gateway_pro", f"{BASE}.1.7.1")))
    after = _stored(host_id)
    assert (after["device_type"], after["state"]) == ("acme_gateway_pro", dr.SUGGESTED)
    assert asyncio.run(db.get_host(host_id))["device_type"] == "cisco_ios"


def test_a_second_user_answers_only_for_hosts_they_may_change(admin, group):
    host_id = _suggest(group, "gw", "192.0.2.44", "cisco_ios", f"{BASE}.1.3")
    other = admin.post("/api/inventory", json={"name": "recognition-other", "description": ""}).json()["id"]
    body = {"action": "accept", "device_type": "acme_gateway"}
    outsider = user_client(admin, "type-outsider", features=WRITER_FEATURES, write_groups=[other])
    assert outsider.post(f"/api/hosts/{host_id}/type-suggestion", json=body).status_code == 404
    reader = user_client(admin, "type-reader", features=WRITER_FEATURES, read_groups=[group])
    assert reader.post(f"/api/hosts/{host_id}/type-suggestion", json=body).status_code == 403
    assert _stored(host_id)["host_type"] == "cisco_ios"
    writer = user_client(admin, "type-writer", features=WRITER_FEATURES, write_groups=[group])
    assert writer.post(f"/api/hosts/{host_id}/type-suggestion", json=body).status_code == 200
    assert _stored(host_id)["host_type"] == "acme_gateway"
    # The listing a page shows carries the recognition.
    listed = admin.get("/api/inventory?include_hosts=true").json()
    rows = [h for g in listed for h in g.get("hosts", []) if h["id"] == host_id]
    assert rows and json.loads(rows[0]["type_recognition"])["state"] == dr.ACCEPTED


# ── Adding a device by hand ──────────────────────────────────────────────────


def _answering(monkeypatch, sys_object_id: str) -> list[str]:
    """SNMP is enabled and the device answers with ``sys_object_id``; the
    list gains each address asked."""
    asked: list[str] = []

    async def probe(ip, _timeout, _config, **_kw):
        asked.append(ip)
        return _found(ip, "gw", "acme_gateway", sys_object_id)

    monkeypatch.setattr(state, "_resolve_host_snmp_config", lambda host, group_id=None: dict(_V2C))
    monkeypatch.setattr(inventory, "_probe_discovery_target_snmp", probe)
    return asked


def test_adding_a_device_keeps_the_persons_type_and_offers_what_it_reports(admin, group, monkeypatch):
    asked = _answering(monkeypatch, f"{BASE}.1.3")
    body = {"hostname": "gw", "ip_address": "192.0.2.50", "device_type": "cisco_ios"}
    r = admin.post(f"/api/inventory/{group}/hosts", json=body)
    assert r.status_code == 201, r.text
    kept = _stored(r.json()["id"])
    assert (kept["host_type"], kept["state"], kept["outcome"]) == ("cisco_ios", dr.SUGGESTED, dr.CERTAIN)
    assert asked == ["192.0.2.50"]
    # The type the device reports: nothing to offer.
    body = {"hostname": "gw-b", "ip_address": "192.0.2.51", "device_type": "acme_gateway"}
    same = _stored(admin.post(f"/api/inventory/{group}/hosts", json=body).json()["id"])
    assert (same["host_type"], same["state"]) == ("acme_gateway", dr.MATCHES)


def test_adding_a_device_asks_nothing_of_an_unconfirmed_address_or_a_silent_device(admin, group, monkeypatch):
    asked = _answering(monkeypatch, f"{BASE}.1.3")
    writer = user_client(admin, "type-adder", features=WRITER_FEATURES)
    body = {"hostname": "gw", "ip_address": "198.51.100.60", "device_type": "cisco_ios"}
    r = writer.post(f"/api/inventory/{group}/hosts", json=body)
    assert r.status_code == 201, r.text
    # The shared SNMP config goes only to an address an admin confirmed.
    assert asked == [] and _stored(r.json()["id"]) == {"host_type": "cisco_ios"}

    async def silent(*_a, **_kw):
        raise TimeoutError

    monkeypatch.setattr(inventory, "_probe_discovery_target_snmp", silent)
    body = {"hostname": "gw-c", "ip_address": "192.0.2.61", "device_type": "cisco_ios"}
    r = admin.post(f"/api/inventory/{group}/hosts", json=body)
    assert r.status_code == 201, r.text
    assert _stored(r.json()["id"]) == {"host_type": "cisco_ios"}


def test_migration_0261_adds_the_column_and_changes_no_type():
    import importlib

    import pg_raw

    async def run() -> tuple[str, str]:
        await db.init_db()
        gid = await db.create_group("recognition-old-data")
        host_id = await db.add_host(gid, "old", "192.0.2.70", "cisco_ios")
        await pg_raw.execute("ALTER TABLE hosts DROP COLUMN type_recognition")
        conn = await db.get_db()
        try:
            module = importlib.import_module("routes.migrations.0261_host_type_recognition")
            await module.up(conn)
            await module.up(conn)  # idempotent
        finally:
            await conn.close()
        host = await db.get_host(host_id)
        return host["device_type"], host["type_recognition"]

    assert asyncio.run(run()) == ("cisco_ios", "")
