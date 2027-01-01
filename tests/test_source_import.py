"""Tests for importing a topology source's devices into the inventory
(``netcontrol.routes.source_import``).

Covers, over HTTP with no network access:
  * listing    - the devices of the latest collection, for every provider's
                 bundled sample, and the reason when there are none
  * import     - a new group, devices already in the inventory skipped,
                 never changed, and a second import adding nothing
  * validation - unknown devices, group choice, unknown SNMP profile, a
                 backup asked for devices that cannot be backed up
  * follow-ups - the SNMP profile assigned to the group (an assignment
                 already there is kept), a daily backup policy created once
  * cato       - a Socket becomes a cato_socket host polled over SNMP on its LAN
                 address; an HA pair is two hosts; an existing host is updated,
                 not duplicated, keeps its poll mode, and a second run changes nothing
"""

from __future__ import annotations

import asyncio

import netcontrol.routes.source_import as source_import
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol.integrations import inventory_import
from netcontrol.routes import meraki_topology

from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name


@pytest.fixture(autouse=True)
def _fresh_snmp_state(monkeypatch):
    """SNMP profiles and their group assignments are process state: start empty."""
    monkeypatch.setattr(state, "SNMP_PROFILES", {})
    monkeypatch.setattr(state, "GROUP_SNMP_ASSIGNMENTS", {})


def _message(resp) -> str:
    body = resp.json()
    return str((body.get("error") or {}).get("message") or body.get("detail") or "")


def _sample(client, provider: str) -> int:
    built = client.post(f"/api/sources/sample?provider={provider}")
    assert built.status_code == 201, built.text
    return built.json()["org_ref"]


def _importable(client, org_ref: int) -> dict:
    resp = client.get(f"/api/sources/{org_ref}/importable-devices")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _import(client, org_ref: int, **body):
    return client.post(f"/api/sources/{org_ref}/import-devices", json=body)


def _profile(client, name: str) -> str:
    created = client.post("/api/admin/snmp-profiles", json={"name": name, "enabled": True, "community": "example-ro"})
    assert created.status_code == 200, created.text
    return created.json()["id"]


# ── Listing ──────────────────────────────────────────────────────────────────


def test_listing_needs_authentication_and_a_known_source(api):  # noqa: F811
    assert api.get("/api/sources/999999/importable-devices").status_code == 404
    api._c.cookies.clear()
    assert api.get("/api/sources/1/importable-devices").status_code == 401


def test_a_source_never_collected_lists_nothing_and_cannot_import(api):  # noqa: F811
    org = api.post(
        "/api/sources", json={"name": "Branch FMC", "provider": "fmc", "base_url": "https://fmc.example.com"}
    )
    org_ref = org.json()["org"]["id"]
    found = _importable(api, org_ref)
    assert found["devices"] == [] and found["snapshot_id"] is None
    assert found["reason"] == inventory_import.NO_SNAPSHOT_REASON
    refused = _import(api, org_ref, device_keys=["d:1"], new_group_name="Branch FMC")
    assert refused.status_code == 409


@pytest.mark.parametrize("provider", ["meraki", "cato", "fmc", "panorama", "appgate", "opnsense", "bigip", "cisco_sdwan", "cisco_aci"])
def test_every_provider_lists_its_devices_or_says_why_not(api, provider):  # noqa: F811
    found = _importable(api, _sample(api, provider))
    assert found["provider"] == provider and found["snapshot_id"]
    assert found["provider_note"] and found["suggested_group_name"]
    assert found["max_devices"] > 0
    assert found["devices"] or found["reason"]
    for device in found["devices"]:
        # Nothing was imported, so a device is in the inventory only when a
        # seeded host has its address (the Meraki sample's LLDP neighbor
        # overlaps the dev-bootstrap seed).
        assert device["existing"] is None or device["existing"]["ip_address"] == device["ip"]
        assert set(device["capabilities"]) == {"snmp_polling", "config_backup"}
    assert "api_key" not in str(found)


# ── Import ───────────────────────────────────────────────────────────────────


def test_bigip_sample_links_only_selected_devices_and_keeps_existing_hosts(api):  # noqa: F811
    ref = _sample(api, "bigip")
    devices = _importable(api, ref)["devices"]
    assert len(devices) == 2
    key = devices[0]["key"]
    result = _import(api, ref, device_keys=[key], new_group_name="Sample pair").json()
    group = result["group"]["id"]
    hosts = _hosts_by_ip(api, group)
    assert list(hosts) == [devices[0]["ip"]]
    host = hosts[devices[0]["ip"]]
    assert host["effective_monitoring_mode"] == "source"
    assert host["source_provider"] == "bigip" and host["source_device_id"] == key
    assert _sample(api, "bigip") == ref
    again = _import(api, ref, device_keys=[key], group_id=group).json()
    assert again["counts"] == {"added": 0, "skipped": 1, "errors": 0}
    assert _hosts_by_ip(api, group)[devices[0]["ip"]]["id"] == host["id"]


def test_import_adds_new_devices_to_a_new_group_and_skips_existing_hosts(api):  # noqa: F811
    org_ref = _sample(api, "fmc")
    devices = _importable(api, org_ref)["devices"]
    assert len(devices) >= 3 and all(d["device_type"] == "cisco_ftd" for d in devices)

    # One device is in the inventory already, under another name and type.
    group = api.post("/api/inventory", json={"name": "Existing", "description": ""}).json()
    existing = api.post(
        f"/api/inventory/{group['id']}/hosts",
        json={"hostname": "kept-name", "ip_address": devices[0]["ip"], "device_type": "cisco_asa"},
    )
    assert existing.status_code == 201, existing.text
    listed = {d["key"]: d for d in _importable(api, org_ref)["devices"]}
    assert listed[devices[0]["key"]]["existing"]["host_id"] == existing.json()["id"]

    keys = [d["key"] for d in devices[:3]]
    done = _import(api, org_ref, device_keys=keys, new_group_name="  Firewalls   East ")
    assert done.status_code == 200, done.text
    result = done.json()
    assert result["group"]["name"] == "Firewalls East" and result["group"]["created"] is True
    assert result["counts"] == {"added": 2, "skipped": 1, "errors": 0}
    assert result["skipped"][0]["ip_address"] == devices[0]["ip"]
    assert result["snmp_profile"]["status"] == "none" and result["backup_policy"]["status"] == "none"

    hosts = api.get(f"/api/inventory/{result['group']['id']}/hosts").json()
    assert sorted(h["ip_address"] for h in hosts) == sorted(d["ip"] for d in devices[1:3])
    assert {h["device_type"] for h in hosts} == {"cisco_ftd"}
    # The existing host is untouched.
    kept = api.get(f"/api/inventory/{group['id']}/hosts").json()
    assert [(h["hostname"], h["device_type"]) for h in kept] == [("kept-name", "cisco_asa")]

    # Importing the same devices again into the same group adds nothing.
    again = _import(api, org_ref, device_keys=keys, group_id=result["group"]["id"])
    assert again.status_code == 200, again.text
    assert again.json()["counts"] == {"added": 0, "skipped": 3, "errors": 0}
    assert again.json()["group"]["created"] is False


def test_import_validates_before_writing(api):  # noqa: F811
    org_ref = _sample(api, "panorama")
    key = _importable(api, org_ref)["devices"][0]["key"]
    groups_before = len(api.get("/api/inventory").json())

    unknown = _import(api, org_ref, device_keys=[key, "d:not-in-snapshot"], new_group_name="PAN")
    assert unknown.status_code == 400 and "d:not-in-snapshot" in _message(unknown)
    assert _import(api, org_ref, device_keys=[key]).status_code == 400
    assert _import(api, org_ref, device_keys=[key], group_id=1, new_group_name="PAN").status_code == 400
    assert _import(api, org_ref, device_keys=[key], group_id=999999).status_code == 404
    assert _import(api, org_ref, device_keys=[], new_group_name="PAN").status_code == 422
    assert _import(api, org_ref, device_keys=[key], new_group_name="PAN", extra=1).status_code == 422
    no_profile = _import(api, org_ref, device_keys=[key], new_group_name="PAN", snmp_profile_id="nope")
    assert no_profile.status_code == 400
    # PAN-OS configuration lives in Panorama: Config Backups cannot read it.
    no_backup = _import(api, org_ref, device_keys=[key], new_group_name="PAN", backup_credential_id=1)
    assert no_backup.status_code == 400 and "Config Backups" in _message(no_backup)

    api.post("/api/inventory", json={"name": "Taken", "description": ""})
    taken = _import(api, org_ref, device_keys=[key], new_group_name="Taken")
    assert taken.status_code == 409
    # Nothing was written by any refused request.
    assert len(api.get("/api/inventory").json()) == groups_before + 1


def test_import_assigns_the_snmp_profile_and_keeps_an_existing_assignment(api):  # noqa: F811
    org_ref = _sample(api, "panorama")
    keys = [d["key"] for d in _importable(api, org_ref)["devices"]]
    read_only = _profile(api, "Read-only v2c")

    done = _import(api, org_ref, device_keys=keys[:1], new_group_name="PAN East", snmp_profile_id=read_only)
    assert done.status_code == 200, done.text
    snmp = done.json()["snmp_profile"]
    assert snmp == {"status": "assigned", "profile_id": read_only, "profile_name": "Read-only v2c"}
    group_id = done.json()["group"]["id"]
    assigned = api.get(f"/api/inventory/{group_id}/snmp-profile-assignment").json()
    assert assigned["snmp_profile_id"] == read_only

    other = _profile(api, "Other v2c")
    again = _import(api, org_ref, device_keys=keys[1:2], group_id=group_id, snmp_profile_id=other)
    assert again.json()["snmp_profile"]["status"] == "kept"
    assert api.get(f"/api/inventory/{group_id}/snmp-profile-assignment").json()["snmp_profile_id"] == read_only


def test_import_creates_one_backup_policy_for_devices_that_can_be_backed_up(api, monkeypatch):  # noqa: F811
    org_ref = _sample(api, "meraki")
    real = source_import.importable_devices

    def with_a_catalyst(snapshot, provider, hosts=None, **kwargs):
        # The bundled sample has no device of a platform Config Backups reads:
        # make its CDP/LLDP neighbor one, as a real IOS-XE switch would be.
        found = real(snapshot, provider, hosts, **kwargs)
        for device in found["devices"]:
            if device["key"].startswith("x:"):
                device["device_type"] = "cisco_xe"
                device["capabilities"] = inventory_import.capabilities("cisco_xe")
        return found

    monkeypatch.setattr(source_import, "importable_devices", with_a_catalyst)
    neighbor = next(d for d in _importable(api, org_ref)["devices"] if d["key"].startswith("x:"))
    assert neighbor["capabilities"]["config_backup"] is True

    credential = api.post("/api/credentials", json={"name": "netops", "username": "netops", "password": "pw-123456"})
    assert credential.status_code == 201, credential.text
    cred_id = credential.json()["id"]
    assert (
        _import(
            api, org_ref, device_keys=[neighbor["key"]], new_group_name="Core", backup_credential_id=999999
        ).status_code
        == 404
    )

    done = _import(api, org_ref, device_keys=[neighbor["key"]], new_group_name="Core", backup_credential_id=cred_id)
    assert done.status_code == 200, done.text
    backup = done.json()["backup_policy"]
    assert backup["status"] == "created" and backup["name"] == "Core daily backup"
    group_id = done.json()["group"]["id"]
    policies = api.get(f"/api/config-backups/policies?group_id={group_id}").json()
    assert [(p["id"], p["credential_id"], p["interval_seconds"]) for p in policies] == [
        (backup["policy_id"], cred_id, 86400)
    ]

    again = _import(api, org_ref, device_keys=[neighbor["key"]], group_id=group_id, backup_credential_id=cred_id)
    assert again.json()["backup_policy"]["status"] == "exists"
    assert len(api.get(f"/api/config-backups/policies?group_id={group_id}").json()) == 1


# ── Cato Sockets ─────────────────────────────────────────────────────────────


def _socket(node_id: str, label: str, ip: str, serial: str) -> dict:
    """A Cato Socket node in the shape the Cato normalizer writes (invented names)."""
    return {
        "id": node_id,
        "kind": "appliance",
        "label": label,
        "site": "site-1",
        "status": "online",
        "model": "X1500",
        "serial": serial,
        "mac": "",
        "ip": ip,
        "sections": [],
    }


def _cato_snapshot(*sockets: dict) -> dict:
    return {"sites": [{"id": "site-1", "name": "Branch One"}], "nodes": list(sockets), "edges": []}


@pytest.fixture
def cato_snapshot(monkeypatch):
    """Use stored collections until the test supplies a Socket snapshot."""
    latest: dict = {"snapshot": None}
    stored = meraki_topology.latest_snapshot_of

    async def latest_of(org_ref):
        if latest["snapshot"] is None:
            return await stored(org_ref)
        return {"id": 1, "created_at": "2026-12-21T00:00:00+00:00"}, latest["snapshot"]

    monkeypatch.setattr(meraki_topology, "latest_snapshot_of", latest_of)
    return latest


def _hosts_by_ip(api, group_id: int) -> dict[str, dict]:  # noqa: F811
    return {h["ip_address"]: h for h in api.get(f"/api/inventory/{group_id}").json()["hosts"]}


@pytest.fixture
def sdwan_edge(api):  # noqa: F811
    manager = _sample(api, "cisco_sdwan")
    imported = _import(api, manager, device_keys=["d:unit-4"], new_group_name="WAN edges")
    assert imported.status_code == 200, imported.text
    group_id = imported.json()["group"]["id"]
    host = _hosts_by_ip(api, group_id)["192.0.2.4"]
    assert host["hostname"] == "orchard-4" and host["device_type"] == "icmp_only"
    assert host["effective_monitoring_mode"] == "source"
    assert host["source_provider"] == "cisco_sdwan" and host["source_org_ref"] == manager
    assert host["source_device_id"] == "d:unit-4"
    return host


@pytest.mark.parametrize("match", ["ip", "name", "alias", "snapshot"])
def test_socket_matching_sdwan_is_a_conflict_in_picker_and_on_submit(api, sdwan_edge, cato_snapshot, match):  # noqa: F811
    cato = _sample(api, "cato")
    name = "orchard-4" if match == "name" else "Branch Socket"
    ip = "192.0.2.4" if match == "ip" else "198.51.100.44"
    socket = _socket("d:branch", name, ip, "X1500-0004-DDDD")
    if match == "alias":
        asyncio.run(db.set_host_ip_aliases(sdwan_edge["id"], sdwan_edge["ip_address"], [ip]))
    if match == "snapshot":
        socket["inventory"] = {"host_id": sdwan_edge["id"]}
    cato_snapshot["snapshot"] = _cato_snapshot(socket)

    listed = _importable(api, cato)["devices"][0]
    assert listed["existing"] is None and "SD-WAN" in listed["conflict"]
    group_id = sdwan_edge["group_id"]
    refused = _import(api, cato, device_keys=[socket["id"]], group_id=group_id)
    assert refused.status_code == 409 and listed["conflict"] in _message(refused)
    assert _hosts_by_ip(api, group_id) == {sdwan_edge["ip_address"]: sdwan_edge}


def test_socket_bulk_skip_on_new_sdwan_alias_is_an_error_before_updates(api, sdwan_edge, cato_snapshot, monkeypatch):  # noqa: F811
    cato = _sample(api, "cato")
    socket = _socket("d:branch", "Branch Socket", "198.51.100.45", "X1500-0005-EEEE")
    cato_snapshot["snapshot"] = _cato_snapshot(socket)
    listed = _importable(api, cato)["devices"][0]
    assert listed["existing"] is None and not listed.get("conflict")
    bulk_add = source_import._bulk_add

    async def add_after_alias(*args):
        await db.set_host_ip_aliases(sdwan_edge["id"], sdwan_edge["ip_address"], [socket["ip"]])
        return await bulk_add(*args)

    monkeypatch.setattr(source_import, "_bulk_add", add_after_alias)
    group_id = sdwan_edge["group_id"]
    response = _import(api, cato, device_keys=[socket["id"]], group_id=group_id)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["counts"] == {"added": 0, "skipped": 0, "errors": 1}
    assert "SD-WAN" in result["errors"][0]["error"]
    assert result["updated"] == [] and result["polled"] == 0 and result["source_links"]["linked"] == 0
    assert _hosts_by_ip(api, group_id) == {sdwan_edge["ip_address"]: sdwan_edge}


def test_an_ha_pair_imports_as_two_polled_cato_socket_hosts_and_a_second_run_changes_nothing(
    api,  # noqa: F811
    cato_snapshot,
):
    org_ref = _sample(api, "cato")
    # An HA pair: each member is its own node on its own LAN address.
    cato_snapshot["snapshot"] = _cato_snapshot(
        _socket("d:ha-primary", "Branch One (primary)", "192.0.2.11", "X1500-0001-AAAA"),
        _socket("d:ha-secondary", "Branch One (secondary)", "192.0.2.12", "X1500-0002-BBBB"),
    )
    group = api.post("/api/inventory", json={"name": "Cato Sockets", "description": ""}).json()
    # The secondary is already a host, added by hand as ping only, with no source link.
    manual = api.post(
        f"/api/inventory/{group['id']}/hosts",
        json={"hostname": "branch-two-manual", "ip_address": "192.0.2.12", "device_type": "icmp_only"},
    )
    assert manual.status_code == 201, manual.text
    manual_id = manual.json()["id"]
    keys = [d["key"] for d in _importable(api, org_ref)["devices"]]
    assert len(keys) == 2

    first = _import(api, org_ref, device_keys=keys, group_id=group["id"])
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["counts"] == {"added": 1, "skipped": 1, "errors": 0}
    assert body["updated"] == [
        {
            "host_id": manual_id,
            "hostname": "branch-two-manual",
            "previous_device_type": "icmp_only",
            "device_type": "cato_socket",
            "monitoring_mode": "full",
        }
    ]
    assert body["polled"] == 1
    # Only a Socket was added, so the hosts that were set are reported as full.
    assert body["monitoring_mode"] == {"mode": "full", "set_on": "hosts"}
    assert body["source_links"]["linked"] == 2

    hosts = _hosts_by_ip(api, group["id"])
    assert set(hosts) == {"192.0.2.11", "192.0.2.12"}
    primary = hosts["192.0.2.11"]
    assert primary["hostname"] == "Branch One (primary)"
    assert primary["device_type"] == "cato_socket" and primary["serial_number"] == "X1500-0001-AAAA"
    assert primary["effective_monitoring_mode"] == "full"
    assert hosts["192.0.2.12"]["id"] == manual_id and hosts["192.0.2.12"]["device_type"] == "cato_socket"

    # The user switches the secondary's poll off; the next import must not switch it back.
    off = api.post("/api/hosts/monitoring-mode", json={"host_ids": [manual_id], "monitoring_mode": "off"})
    assert off.status_code == 200, off.text
    before = api.get(f"/api/inventory/{group['id']}").json()

    again = _import(api, org_ref, device_keys=keys, group_id=group["id"])
    assert again.status_code == 200, again.text
    assert again.json()["counts"] == {"added": 0, "skipped": 2, "errors": 0}
    assert again.json()["updated"] == []
    assert again.json()["polled"] == 0
    assert again.json()["source_links"]["linked"] == 0
    assert api.get(f"/api/inventory/{group['id']}").json() == before
    assert _hosts_by_ip(api, group["id"])["192.0.2.12"]["effective_monitoring_mode"] == "off"


@pytest.mark.parametrize("set_on", ["host", "group"])
def test_reimporting_a_socket_in_source_mode_switches_it_to_full(api, cato_snapshot, set_on):  # noqa: F811
    org_ref = _sample(api, "cato")
    cato_snapshot["snapshot"] = _cato_snapshot(_socket("d:old", "Old Socket", "192.0.2.21", "X1500-0003-CCCC"))
    keys = [d["key"] for d in _importable(api, org_ref)["devices"]]
    first = _import(api, org_ref, device_keys=keys, new_group_name="Old Sockets")
    assert first.status_code == 200, first.text
    group_id = first.json()["group"]["id"]
    host_id = first.json()["added"][0]["id"]
    # What an import before Sockets were polled left: mode source, on the host or inherited from the group.
    if set_on == "host":
        response = api.post("/api/hosts/monitoring-mode", json={"host_ids": [host_id], "monitoring_mode": "source"})
    else:
        response = api.put(f"/api/inventory/{group_id}", json={"name": "Old Sockets", "monitoring_mode": "source"})
        assert response.status_code == 200, response.text
        response = api.post("/api/hosts/monitoring-mode", json={"host_ids": [host_id], "monitoring_mode": None})
    assert response.status_code == 200, response.text
    assert _hosts_by_ip(api, group_id)["192.0.2.21"]["effective_monitoring_mode"] == "source"

    # The app can opt this Socket in using just the import list, including
    # when the host has no mode of its own. It needs no new group or profile.
    listed = _importable(api, org_ref)["devices"][0]
    assert listed["device_type"] == "cato_socket"
    assert listed["existing"]["effective_monitoring_mode"] == "source"
    again = _import(api, org_ref, device_keys=[listed["key"]], group_id=listed["existing"]["group_id"])
    assert again.status_code == 200, again.text
    assert again.json()["added"] == []
    assert [(u["host_id"], u["monitoring_mode"], u["previous_monitoring_mode"]) for u in again.json()["updated"]] == [
        (host_id, "full", "source")
    ]
    host = _hosts_by_ip(api, group_id)["192.0.2.21"]
    assert host["id"] == host_id
    assert host["effective_monitoring_mode"] == "full"
    assert host["device_type"] == "cato_socket"
    assert _importable(api, org_ref)["devices"][0]["existing"]["effective_monitoring_mode"] == "full"
