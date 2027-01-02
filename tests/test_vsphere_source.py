"""A VMware vCenter or ESXi host as a source: add, test, edit, collect, remove.

No network and no vendor SDK: the fake server of ``test_vsphere_collection``
(``_FakeVsphere``) answers the SOAP calls from the invented inventory in
``netcontrol.integrations.vsphere.sample``.

Covered:
  * settings      - the user name and the CA certificate; a private key or
                    text that is no certificate is refused
  * messages      - a refused password, an untrusted certificate and a
                    missing right each read differently
  * adding        - the password is write-only and encrypted at rest
  * testing       - a sign-in that works, and each of the three failures
  * editing       - a moved address or another CA needs the password again;
                    a moved address drops the pinned vCenter identity
  * collecting    - by hand and by the scheduler; a part the account may not
                    read is a warning, not a failure
  * removing      - the entry and what it collected are gone
  * sample data   - loaded with no server asked, never collected
"""

from __future__ import annotations

import ssl
from datetime import UTC, datetime, timedelta

import httpx
import netcontrol.routes.meraki_topology as topology
import netcontrol.routes.state as state
import pytest
import routes.database as db_module
from netcontrol.integrations.vsphere import sample, source
from netcontrol.integrations.vsphere.client import (
    FAULT_INVALID_LOGIN,
    FAULT_NO_PERMISSION,
    VsphereApiError,
)

import pg_raw
from saml_fake import make_key_and_cert
from source_build_wait import wait_for_build
from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name
from test_vsphere_collection import _FakeVsphere

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)
# The client class itself: the helpers below replace the routes' name for it.
_REAL_CLIENT = topology.VsphereClient
INVALID_LOGIN = (
    "vSphere rejected the user name or password. Check both on this source; the account may also be locked or disabled"
)


@pytest.fixture(autouse=True)
def _no_build_left_running(monkeypatch):
    monkeypatch.setattr(topology, "_running_builds", {})


def _serve(monkeypatch, fake: _FakeVsphere) -> list[dict]:
    """Every client the routes open talks to ``fake``. Returns the settings
    each client was opened with."""
    opened: list[dict] = []

    def factory(base_url, **kwargs):
        opened.append({"base_url": base_url, **kwargs})
        kwargs.update(transport=httpx.MockTransport(fake.handler), requests_per_second=1000.0)
        return _REAL_CLIENT(base_url, **kwargs)

    monkeypatch.setattr(topology, "VsphereClient", factory)
    return opened


def _untrusted(monkeypatch) -> list[httpx.Request]:
    """Every client the routes open meets a certificate it does not trust."""
    attempts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        raise httpx.ConnectError("TLS handshake failed") from ssl.SSLCertVerificationError(
            1, "certificate verify failed: self-signed certificate"
        )

    def factory(base_url, **kwargs):
        kwargs.update(transport=httpx.MockTransport(handler), requests_per_second=1000.0)
        return _REAL_CLIENT(base_url, **kwargs)

    monkeypatch.setattr(topology, "VsphereClient", factory)
    return attempts


def _body(**fields) -> dict:
    body = {
        "name": "Lab vCenter",
        "provider": "vsphere",
        "base_url": sample.VCENTER_URL,
        "api_key": sample.SAMPLE_PASSWORD,
        "options": {"username": sample.SAMPLE_USERNAME},
    }
    body.update(fields)
    return body


def _add(api, **fields) -> dict:  # noqa: F811
    created = api.post("/api/sources", json=_body(**fields))
    assert created.status_code == 201, created.text
    return created.json()["org"]


def _stored(api, org_ref: int) -> dict:  # noqa: F811
    return next(o for o in api.get("/api/sources").json()["orgs"] if o["id"] == org_ref)


def _count(objects: list[dict], *types: str) -> int:
    return sum(1 for item in objects if item["ref"].type in types)


# ── Settings ─────────────────────────────────────────────────────────────────


def test_options_keep_the_user_name_and_a_ca_certificate():
    _key, cert = make_key_and_cert("ca.example.com")
    options = source.sanitize_options({"username": "  reader@vsphere.local ", "ca_pem": f"\n{cert}\n", "verify_tls": 0})
    assert options["username"] == "reader@vsphere.local"
    assert options["ca_pem"].startswith("-----BEGIN CERTIFICATE-----") and options["ca_pem"].endswith("\n")
    # There is no switch that turns the certificate check off.
    assert set(options) == {"username", "ca_pem"} == set(source.DEFAULT_OPTIONS)
    assert source.sanitize_options(None) == source.DEFAULT_OPTIONS


def test_a_ca_certificate_must_be_certificates_only():
    key, cert = make_key_and_cert("ca.example.com")
    assert source.clean_ca_pem("") == ""
    assert source.clean_ca_pem(cert + cert).count("BEGIN CERTIFICATE") == 2
    for bad in (
        key,
        cert + key,
        "not a certificate",
        "-----BEGIN CERTIFICATE-----\nbm90IGEgY2VydGlmaWNhdGU=\n-----END CERTIFICATE-----",
        cert * 200,
    ):
        with pytest.raises(ValueError) as excinfo:
            source.clean_ca_pem(bad)
        assert str(excinfo.value) == source.CA_PEM_INVALID
        # Stored options never hold what was refused.
        assert source.sanitize_options({"ca_pem": bad})["ca_pem"] == ""


def test_only_a_vcenter_instance_id_pins_an_entry():
    assert source.pinned_instance_uuid(f" {sample.VCENTER_INSTANCE_UUID.upper()} ") == sample.VCENTER_INSTANCE_UUID
    for none in ("", None, "local", "sample", "5b1f0c1e"):
        assert source.pinned_instance_uuid(none) == ""


# ── Messages ─────────────────────────────────────────────────────────────────


def test_each_failure_has_its_own_message():
    wrong_password = source.error_message(VsphereApiError("refused", status_code=500, fault=FAULT_INVALID_LOGIN))
    untrusted = source.error_message(
        VsphereApiError("Plexus reached the vSphere server but does not trust its TLS certificate", certificate=True)
    )
    missing_right = source.error_message(
        VsphereApiError("refused", status_code=500, fault=FAULT_NO_PERMISSION, privilege="System.View")
    )
    assert wrong_password == INVALID_LOGIN
    assert "does not trust its TLS certificate" in untrusted
    assert missing_right == (
        "The vSphere account signed in but lacks a right it needs (System.View). "
        "Give the account the Read-only role at the top of the inventory and let it apply to everything below"
    )
    assert len({wrong_password, untrusted, missing_right, source.nothing_visible_message()}) == 4
    assert source.failure_reason(VsphereApiError("refused", fault=FAULT_INVALID_LOGIN)) == "password"
    assert source.failure_reason(VsphereApiError("refused", certificate=True)) == "certificate"
    assert source.failure_reason(VsphereApiError("refused", fault=FAULT_NO_PERMISSION)) == "permission"
    assert source.failure_reason(VsphereApiError("Could not reach the vSphere server")) == ""
    # Anything else keeps the server's own words.
    assert source.error_message(VsphereApiError("vSphere Login -> HTTP 500", status_code=500)) == (
        "vSphere API error (HTTP 500)"
    )
    assert source.error_message(VsphereApiError("Could not reach the vSphere server")) == (
        "Could not reach the vSphere server"
    )


# ── Adding ───────────────────────────────────────────────────────────────────


def test_api_adding_keeps_the_password_write_only(api):  # noqa: F811
    listing = api.get("/api/sources").json()
    assert listing["vsphere_default_options"] == source.DEFAULT_OPTIONS

    created = api.post("/api/sources", json=_body(base_url="vcenter.example.com/sdk"))
    assert created.status_code == 201, created.text
    org = created.json()["org"]
    assert org["provider"] == "vsphere" and org["has_api_key"] is True
    # The address is the https host only; nothing is pinned before the vCenter answered.
    assert org["base_url"] == sample.VCENTER_URL and org["org_id"] == ""
    assert org["options"] == {"username": sample.SAMPLE_USERNAME, "ca_pem": ""}
    assert org["auto_collect"] is True
    for text in (created.text, api.get("/api/sources").text, api.get("/api/topology/sources").text):
        assert sample.SAMPLE_PASSWORD not in text and "api_key_enc" not in text

    assert api.post("/api/sources", json=_body()).status_code == 409
    for bad_url in (
        "http://vcenter.example.com",
        "https://vcenter.example.com/other",
        "https://u:p@vcenter.example.com",
    ):
        refused = api.post("/api/sources", json=_body(name="Bad", base_url=bad_url))
        assert refused.status_code == 400 and "vSphere address must be an https URL" in refused.text
    key, _cert = make_key_and_cert("ca.example.com")
    refused = api.post("/api/sources", json=_body(name="Bad", options={"username": "u", "ca_pem": key}))
    assert refused.status_code == 400 and refused.json()["error"]["message"] == source.CA_PEM_INVALID
    refused = api.post("/api/sources", json=_body(name="Bad", org_id="local"))
    assert refused.status_code == 400 and refused.json()["error"]["message"] == topology.VSPHERE_INSTANCE_ID_INVALID
    unknown = api.post("/api/sources", json={"name": "X", "provider": "hypervisor"})
    assert unknown.status_code == 400
    assert "Provider must be meraki, cato, fmc, panorama, appgate, opnsense, vsphere, bigip, cisco_sdwan or cisco_aci" in unknown.text


async def test_the_password_is_encrypted_at_rest():
    org = await db_module.create_meraki_org(
        "Lab vCenter",
        provider="vsphere",
        base_url=sample.VCENTER_URL,
        api_key=sample.SAMPLE_PASSWORD,
        options=source.sanitize_options({"username": sample.SAMPLE_USERNAME}),
    )
    assert org and org["has_api_key"] is True and "api_key_enc" not in org
    stored = await pg_raw.fetchval("SELECT api_key_enc FROM meraki_orgs WHERE id = $1", org["id"])
    assert stored and sample.SAMPLE_PASSWORD not in stored
    assert sample.SAMPLE_PASSWORD not in str(
        await pg_raw.fetchval("SELECT options_json FROM meraki_orgs WHERE id = $1", org["id"])
    )
    assert await db_module.get_meraki_org_api_key(org["id"]) == sample.SAMPLE_PASSWORD


# ── Testing ──────────────────────────────────────────────────────────────────


def test_api_a_test_signs_in_reads_the_names_and_pins_the_vcenter(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    opened = _serve(monkeypatch, fake)
    org = _add(api)

    checked = api.post(f"/api/sources/{org['id']}/validate").json()
    hosts = _count(fake.objects, "HostSystem")
    machines = _count(fake.objects, "VirtualMachine")
    assert hosts and machines
    assert checked == {
        "ok": True,
        "message": f"Sign-in OK: vCenter 8.0.3, {hosts} hosts, {machines} virtual machines (templates included)",
        "organizations": [{"id": sample.VCENTER_INSTANCE_UUID, "name": "Lab vCenter"}],
    }
    assert opened[0]["username"] == sample.SAMPLE_USERNAME and opened[0]["password"] == sample.SAMPLE_PASSWORD
    assert opened[0]["expected_instance_uuid"] == "" and opened[0]["ca_pem"] == ""
    # Signed out, and the view it read through is gone.
    assert fake.session is None and fake.views == set() and fake.counts["Logout"] == 1
    assert _stored(api, org["id"])["org_id"] == sample.VCENTER_INSTANCE_UUID

    # From now on another vCenter behind the address is refused before the sign-in.
    fake.about["instanceUuid"] = "00000000-1111-2222-3333-444444444444"
    logins = fake.counts["Login"]
    checked = api.post(f"/api/sources/{org['id']}/validate").json()
    assert opened[-1]["expected_instance_uuid"] == sample.VCENTER_INSTANCE_UUID
    assert checked["ok"] is False and "A different server answers at this address" in checked["message"]
    assert checked["reason"] == ""
    assert fake.counts["Login"] == logins


@pytest.mark.parametrize("change", ["move", "delete"])
def test_api_validation_does_not_pin_a_moved_or_deleted_source(api, monkeypatch, change):  # noqa: F811
    fake = _FakeVsphere()
    opened = _serve(monkeypatch, fake)
    org = _add(api)
    assert org["org_id"] == ""
    new_url = "https://vcenter-2.example.com"
    check_access = topology.check_vsphere_access

    async def change_after_sign_in(client):
        # Another operator saves a change while validation reads the old server.
        assert fake.logins == 1 and opened[0]["base_url"] == sample.VCENTER_URL
        if change == "move":
            await db_module.update_meraki_org(org["id"], base_url=new_url)
        else:
            assert await db_module.delete_meraki_org(org["id"])
        return await check_access(client)

    monkeypatch.setattr(topology, "check_vsphere_access", change_after_sign_in)
    checked = api.post(f"/api/sources/{org['id']}/validate").json()
    assert checked["ok"] is True
    assert checked["organizations"][0]["id"] == sample.VCENTER_INSTANCE_UUID
    if change == "move":
        stored = _stored(api, org["id"])
        assert stored["base_url"] == new_url and stored["org_id"] == ""
    else:
        sources = api.get("/api/sources").json()["orgs"]
        assert not any(o["id"] == org["id"] or o["name"] == org["name"] for o in sources)


def test_api_a_test_of_an_esxi_host_pins_nothing(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere("esxi")
    _serve(monkeypatch, fake)
    org = _add(api, name="Solo host", base_url=sample.ESXI_URL)
    checked = api.post(f"/api/sources/{org['id']}/validate").json()
    assert checked["ok"] is True and checked["message"].startswith("Sign-in OK: ESXi host 8.0.3, 1 host, ")
    assert checked["organizations"] == [{"id": "", "name": "Solo host"}]
    assert _stored(api, org["id"])["org_id"] == ""


def test_api_a_test_with_a_wrong_password_says_so_and_tries_once(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    _serve(monkeypatch, fake)
    org = _add(api, api_key="not-the-password")
    checked = api.post(f"/api/sources/{org['id']}/validate").json()
    assert checked == {"ok": False, "message": INVALID_LOGIN, "organizations": [], "reason": "password"}
    # One attempt: a second could lock the account.
    assert fake.counts["Login"] == 1 and fake.logins == 0
    assert "not-the-password" not in str(checked)


def test_api_a_test_against_an_untrusted_certificate_says_so_before_signing_in(api, monkeypatch):  # noqa: F811
    attempts = _untrusted(monkeypatch)
    org = _add(api)
    checked = api.post(f"/api/sources/{org['id']}/validate").json()
    assert checked["ok"] is False and checked["organizations"] == [] and checked["reason"] == "certificate"
    assert "does not trust its TLS certificate" in checked["message"]
    assert "Give this source the CA certificate that signed it" in checked["message"]
    assert checked["message"] != INVALID_LOGIN and "lacks a right" not in checked["message"]
    # Not retried, and the password never left.
    assert len(attempts) == 1 and b"Login" not in attempts[0].content
    assert sample.SAMPLE_PASSWORD not in str(checked)


def test_api_a_test_with_a_missing_right_says_which(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    fake.fault_types = {"HostSystem": FAULT_NO_PERMISSION}
    _serve(monkeypatch, fake)
    org = _add(api)
    checked = api.post(f"/api/sources/{org['id']}/validate").json()
    assert checked == {
        "ok": False,
        "message": (
            "The vSphere account signed in but lacks a right it needs (System.Read). "
            "Give the account the Read-only role at the top of the inventory and let it apply to everything below"
        ),
        "organizations": [],
        "reason": "permission",
    }
    # It did sign in, and signed out again.
    assert fake.logins == 1 and fake.session is None and fake.views == set()


def test_api_a_test_of_an_account_that_sees_nothing_reads_as_a_missing_right(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    fake.objects = []
    _serve(monkeypatch, fake)
    org = _add(api)
    checked = api.post(f"/api/sources/{org['id']}/validate").json()
    assert checked == {
        "ok": False,
        "message": source.nothing_visible_message(),
        "organizations": [],
        "reason": "permission",
    }
    assert "can see no host and no virtual machine" in checked["message"]


def test_api_a_source_needs_a_user_name(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    _serve(monkeypatch, fake)
    org = _add(api, options={})
    checked = api.post(f"/api/sources/{org['id']}/validate").json()
    assert checked == {"ok": False, "message": "Set the vSphere user name on this entry", "organizations": []}
    job = wait_for_build(api, api.post(f"/api/sources/{org['id']}/build").json()["job_id"])
    assert job["status"] == "failed" and job["error"] == "Set the vSphere user name on this entry"
    assert fake.calls == []


# ── Editing ──────────────────────────────────────────────────────────────────


def test_api_editing_keeps_the_password_unless_the_destination_changes(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    _serve(monkeypatch, fake)
    org = _add(api)
    assert api.post(f"/api/sources/{org['id']}/validate").json()["ok"] is True
    assert _stored(api, org["id"])["org_id"] == sample.VCENTER_INSTANCE_UUID

    # A new name or user name keeps the stored password and the pinned vCenter.
    updated = api.put(
        f"/api/sources/{org['id']}", json={"name": "Prod vCenter", "options": {"username": "reader@vsphere.local"}}
    )
    assert updated.status_code == 200, updated.text
    kept = updated.json()["org"]
    assert kept["name"] == "Prod vCenter" and kept["has_api_key"] is True
    assert kept["options"]["username"] == "reader@vsphere.local" and kept["org_id"] == sample.VCENTER_INSTANCE_UUID
    assert sample.SAMPLE_PASSWORD not in updated.text

    # Another CA decides who is trusted with the password: it must be typed again.
    _key, cert = make_key_and_cert("ca.example.com")
    options = {"username": "reader@vsphere.local", "ca_pem": cert}
    refused = api.put(f"/api/sources/{org['id']}", json={"options": options})
    assert (
        refused.status_code == 400
        and "CA certificate changed" in refused.text
        and "enter password again" in refused.text
    )
    accepted = api.put(f"/api/sources/{org['id']}", json={"options": options, "api_key": sample.SAMPLE_PASSWORD})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["org"]["options"]["ca_pem"] == source.clean_ca_pem(cert)
    # Saving the same settings again is no change.
    assert api.put(f"/api/sources/{org['id']}", json={"options": options}).status_code == 200

    # So does another address, which also drops the pinned identity.
    refused = api.put(f"/api/sources/{org['id']}", json={"base_url": "https://vcenter-2.example.com"})
    assert refused.status_code == 400 and "address changed" in refused.text
    assert _stored(api, org["id"])["base_url"] == sample.VCENTER_URL
    moved = api.put(
        f"/api/sources/{org['id']}",
        json={
            "base_url": "https://vcenter-2.example.com",
            "org_id": sample.VCENTER_INSTANCE_UUID,
            "api_key": sample.SAMPLE_PASSWORD,
        },
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["org"]["base_url"] == "https://vcenter-2.example.com" and moved.json()["org"]["org_id"] == ""

    # The identity can be cleared or set by hand, to an instance ID only.
    other = "00000000-1111-2222-3333-444444444444"
    assert api.put(f"/api/sources/{org['id']}", json={"org_id": other.upper()}).json()["org"]["org_id"] == other
    bad = api.put(f"/api/sources/{org['id']}", json={"org_id": "the new one"})
    assert bad.status_code == 400 and bad.json()["error"]["message"] == topology.VSPHERE_INSTANCE_ID_INVALID
    assert api.put(f"/api/sources/{org['id']}", json={"org_id": ""}).json()["org"]["org_id"] == ""

    key, _cert = make_key_and_cert("ca.example.com")
    bad = api.put(
        f"/api/sources/{org['id']}",
        json={"options": {"username": "u", "ca_pem": key}, "api_key": sample.SAMPLE_PASSWORD},
    )
    assert bad.status_code == 400 and bad.json()["error"]["message"] == source.CA_PEM_INVALID


# ── Collecting ───────────────────────────────────────────────────────────────


def test_api_collect_now_stores_the_inventory(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    _serve(monkeypatch, fake)
    org = _add(api)
    job = wait_for_build(api, api.post(f"/api/sources/{org['id']}/build").json()["job_id"])
    assert job["status"] == "completed", job
    summary = job["result"]["summary"]
    assert job["result"]["warning_count"] == 0 and summary["complete"] is True and summary["kind"] == "vcenter"
    assert summary["hosts"] == _count(fake.objects, "HostSystem") and summary["datacenters"] == 1
    assert summary["clusters"] == _count(fake.objects, "ClusterComputeResource", "ComputeResource")
    assert 0 < summary["virtual_machines"] <= _count(fake.objects, "VirtualMachine")

    snapshot = api.get(f"/api/sources/snapshots/{job['result']['snapshot_id']}/data")
    data = snapshot.json()
    assert data["provider"] == "vsphere" and data["org"]["name"] == "Lab vCenter"
    assert data["org"]["id"] == sample.VCENTER_INSTANCE_UUID and data["org"]["url"] == sample.VCENTER_URL
    # Stored as read; nothing of it is drawn.
    assert data["nodes"] == [] and data["edges"] == [] and data["sites"] == []
    inventory = data["inventory"]
    assert inventory["complete"] is True and all(inventory["complete_lists"].values())
    assert len(inventory["hosts"]) == summary["hosts"]
    assert len(inventory["virtual_machines"]) == summary["virtual_machines"]
    for secret in (sample.SAMPLE_PASSWORD, "vmware_soap_session", "session-1"):
        assert secret not in snapshot.text
    assert fake.session is None and fake.counts["Logout"] == 1

    stored = _stored(api, org["id"])
    assert stored["last_build_status"] == "success" and stored["org_id"] == sample.VCENTER_INSTANCE_UUID
    listed = next(s for s in api.get("/api/topology/sources").json()["sources"] if s["type"] == "vsphere")
    assert listed["status"] == "success" and listed["can_collect"] is True and listed["demo"] is False
    assert listed["detail"] == f"{summary['hosts']} hosts, {summary['virtual_machines']} virtual machines"
    # The map is served with the source on it.
    assert api.get("/api/topology").status_code == 200


def test_api_sample_hosts_and_machines_reach_virtualization_availability_and_the_map(api):  # noqa: F811
    built = api.post("/api/sources/sample?provider=vsphere")
    assert built.status_code == 201, built.text
    org_ref = built.json()["org_ref"]
    raw = sample.build_sample_raw()

    # The Virtualization page reads hosts from tracked states and joins VM
    # health to the discovered records by record id, even without inventory hosts.
    response = api.get("/api/virtualization/health")
    assert response.status_code == 200, response.text
    health = response.json()
    hosts = {host["name"]: host for host in health["hosts"]}
    assert set(hosts) == {host["name"] for host in raw["hosts"]}
    first = hosts["esx-prod-01.example.com"]
    assert first["entity"] == f"vsphere:{org_ref}:device:{sample.HOST_A.key}"
    assert first["state"] == "up"
    assert hosts["esx-prod-02.example.com"]["state"] == "unknown"

    machines = api.get("/api/virtualization/virtual-machines").json()["virtual_machines"]
    assert {vm["name"] for vm in machines} == {vm["name"] for vm in raw["virtual_machines"]}
    vm_health = health["virtual_machines"]
    assert {vm["name"]: vm_health[str(vm["id"])]["state"] for vm in machines} == {
        "web-01": "up",
        "db-01": "up",
        "batch-01": "unknown",
        "lab-01": "up",
    }

    availability = api.get(f"/api/availability/topology/summary?provider=vsphere&org_ref={org_ref}&days=1")
    assert availability.status_code == 200, availability.text
    tracked = next(row for row in availability.json()["entities"] if row["entity_id"] == sample.HOST_A.key)
    assert tracked["current_state"] == first["state"]

    # The all-groups map draws hosts from the inventory, with VMs on their host.
    nodes = api.get("/api/topology").json()["nodes"]
    blocks = [node["virtualization"] for node in nodes if node.get("virtualization")]
    assert {block["host"] for block in blocks} == set(hosts)
    web_host = next(block for block in blocks if block["host"] == first["name"])
    assert [vm["name"] for vm in web_host["machines"]] == ["web-01"]


async def test_api_health_includes_every_reported_vm_beyond_the_inventory_limit(api):  # noqa: F811
    built = api.post("/api/sources/sample?provider=vsphere")
    assert built.status_code == 201, built.text
    source_id = built.json()["org_ref"]
    cluster_id = await pg_raw.fetchval("SELECT min(cluster_id) FROM virtual_machines WHERE source_id = $1", source_id)

    # Add a full page of reported machines ahead of the sample VMs in name order.
    await pg_raw.execute(
        """WITH added AS (
               INSERT INTO virtual_machines (name, cluster_id, origin, source_id, source_uid)
               SELECT 'app-' || n, $1, 'discovered', $2, 'guest-' || n FROM generate_series(1, 5000) AS n
               RETURNING name, source_id, source_uid
           )
           INSERT INTO topology_entity_state (provider, org_ref, entity_type, entity_id, name, state, meta_json)
           SELECT 'vsphere', source_id, 'device', 'vm:' || source_uid, name, 'up', '{"kind":"virtual_machine"}'
           FROM added""",
        cluster_id,
        source_id,
    )
    await pg_raw.execute("INSERT INTO virtual_machines (name, cluster_id) VALUES ('manual', $1)", cluster_id)
    reported = await pg_raw.fetch("SELECT id, name FROM virtual_machines WHERE source_id = $1", source_id)
    assert len(reported) > 5000

    response = api.get("/api/virtualization/health")
    assert response.status_code == 200, response.text
    health = response.json()["virtual_machines"]
    assert {key: item["name"] for key, item in health.items()} == {str(vm["id"]): vm["name"] for vm in reported}


def test_api_a_part_the_account_may_not_read_is_a_warning(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    fake.fault_types = {"Datastore": FAULT_NO_PERMISSION}
    _serve(monkeypatch, fake)
    org = _add(api)
    job = wait_for_build(api, api.post(f"/api/sources/{org['id']}/build").json()["job_id"])
    assert job["status"] == "partial", job
    assert job["result"]["warning_count"] == 1 and job["result"]["summary"]["complete"] is False
    assert job["result"]["summary"]["hosts"] == _count(fake.objects, "HostSystem")
    warnings = api.get(f"/api/sources/snapshots/{job['result']['snapshot_id']}/warnings").json()["warnings"]
    assert [(w["scope"], w["path"]) for w in warnings] == [("Lab vCenter", "datastores")]
    assert "lacks a right" in warnings[0]["message"] and "System.Read" in warnings[0]["message"]
    inventory = api.get(f"/api/sources/snapshots/{job['result']['snapshot_id']}/data").json()["inventory"]
    # What the failed part would have said is unknown, not "none".
    assert inventory["complete_lists"]["datastores"] is False and inventory["complete_lists"]["hosts"] is True
    assert _stored(api, org["id"])["last_build_status"] == "partial"


def test_api_a_failed_collection_keeps_its_reason(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    _serve(monkeypatch, fake)
    org = _add(api, api_key="not-the-password")
    job = wait_for_build(api, api.post(f"/api/sources/{org['id']}/build").json()["job_id"])
    assert job["status"] == "failed" and job["error"] == INVALID_LOGIN
    stored = _stored(api, org["id"])
    assert stored["last_build_status"] == "failed" and stored["last_build_message"] == INVALID_LOGIN
    assert fake.counts["Login"] == 1

    _untrusted(monkeypatch)
    job = wait_for_build(api, api.post(f"/api/sources/{org['id']}/build").json()["job_id"])
    assert job["status"] == "failed" and "does not trust its TLS certificate" in job["error"]
    assert api.get("/api/sources/snapshots").json()["snapshots"] == []


def test_api_a_source_has_its_own_schedule(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(state, "SOURCE_COLLECTION_SYNC_CONFIG", {"enabled": True, "interval_seconds": 3600})
    org = _add(api, collect_interval_seconds=900)
    assert org["auto_collect"] is True and org["collect_interval_seconds"] == 900
    # Never collected: due at once.
    assert org["next_collection_at"] is not None
    off = api.put(f"/api/sources/{org['id']}", json={"auto_collect": False}).json()["org"]
    assert off["auto_collect"] is False and off["next_collection_at"] is None
    on = api.put(f"/api/sources/{org['id']}", json={"auto_collect": True, "collect_interval_seconds": 0}).json()["org"]
    assert on["collect_interval_seconds"] == 0 and on["next_collection_at"] is not None


async def test_the_scheduler_collects_a_source_that_is_due(monkeypatch):
    monkeypatch.setattr(state, "SOURCE_COLLECTION_SYNC_CONFIG", {"enabled": True, "interval_seconds": 3600})
    fake = _FakeVsphere()
    _serve(monkeypatch, fake)

    async def _source(name: str, **fields) -> dict:
        org = await db_module.create_meraki_org(
            name,
            provider="vsphere",
            base_url=sample.VCENTER_URL,
            api_key=sample.SAMPLE_PASSWORD,
            options=source.sanitize_options({"username": sample.SAMPLE_USERNAME}),
            **fields,
        )
        assert org
        return org

    due = await _source("Due vCenter")
    opted_out = await _source("Opted out vCenter", auto_collect=False)

    counts = await topology.run_scheduled_collections(NOW)
    assert counts == {"sources": 2, "due": 1, "started": 1, "skipped": 1, "errors": 0}
    assert fake.logins == 1 and fake.session is None

    collected = await db_module.get_meraki_org(due["id"])
    assert collected and collected["last_build_status"] == "success"
    assert collected["org_id"] == sample.VCENTER_INSTANCE_UUID
    snapshots = await db_module.list_meraki_snapshots(due["id"])
    assert len(snapshots) == 1 and snapshots[0]["built_by"] == topology.SCHEDULER_USER
    assert await db_module.list_meraki_snapshots(opted_out["id"]) == []

    # The clock runs from that collection: not due again until the interval has passed.
    last = topology._parse_stamp(collected["last_build_at"])
    assert last is not None
    assert not topology.collection_due(collected, last + timedelta(minutes=59))
    assert topology.collection_due(collected, last + timedelta(minutes=61))
    counts = await topology.run_scheduled_collections(last + timedelta(minutes=5))
    assert counts["due"] == 0 and counts["started"] == 0 and fake.logins == 1


async def test_a_scheduled_collection_that_fails_is_counted_and_not_retried_at_once(monkeypatch):
    monkeypatch.setattr(state, "SOURCE_COLLECTION_SYNC_CONFIG", {"enabled": True, "interval_seconds": 3600})
    fake = _FakeVsphere(password="changed-on-the-server")
    _serve(monkeypatch, fake)
    org = await db_module.create_meraki_org(
        "Lab vCenter",
        provider="vsphere",
        base_url=sample.VCENTER_URL,
        api_key=sample.SAMPLE_PASSWORD,
        options=source.sanitize_options({"username": sample.SAMPLE_USERNAME}),
    )
    assert org
    counts = await topology.run_scheduled_collections(NOW)
    assert counts["started"] == 1 and counts["errors"] == 1
    stored = await db_module.get_meraki_org(org["id"])
    assert stored and stored["last_build_status"] == "failed" and stored["last_build_message"] == INVALID_LOGIN
    # A refused password is not sent again on every pass.
    assert not topology.collection_due(stored)
    assert fake.counts["Login"] == 1


# ── Removing ─────────────────────────────────────────────────────────────────


def test_api_removing_a_source_removes_what_it_collected(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    _serve(monkeypatch, fake)
    org = _add(api)
    job = wait_for_build(api, api.post(f"/api/sources/{org['id']}/build").json()["job_id"])
    snapshot_id = job["result"]["snapshot_id"]
    assert api.get(f"/api/sources/snapshots/{snapshot_id}").status_code == 200

    assert api.delete(f"/api/sources/{org['id']}").status_code == 200
    assert api.get("/api/sources").json()["orgs"] == []
    assert api.get("/api/sources/snapshots").json()["snapshots"] == []
    assert api.get(f"/api/sources/snapshots/{snapshot_id}").status_code == 404
    assert [s for s in api.get("/api/topology/sources").json()["sources"] if s["type"] == "vsphere"] == []
    assert api.delete(f"/api/sources/{org['id']}").status_code == 404
    assert api.post(f"/api/sources/{org['id']}/validate").status_code == 404
    # The name is free again.
    assert api.post("/api/sources", json=_body()).status_code == 201


# ── Sample data ──────────────────────────────────────────────────────────────


def test_sample_raw_is_a_complete_collection_of_the_invented_servers():
    for kind in ("vcenter", "esxi"):
        raw = sample.build_sample_raw(kind)
        assert raw["source"]["kind"] == kind and raw["complete"] is True and raw["errors"] == []
        assert all(raw["complete_lists"].values()) and all(part["complete"] for part in raw["sections"].values())
        assert raw["hosts"] and raw["virtual_machines"] and raw["datastores"] and raw["virtual_switches"]
        assert raw["stats"]["requests"] == 0


def test_api_sample_data_can_be_loaded(api):  # noqa: F811
    built = api.post("/api/sources/sample?provider=vsphere")
    assert built.status_code == 201, built.text
    raw = sample.build_sample_raw()
    summary = built.json()["summary"]
    assert summary["hosts"] == len(raw["hosts"]) and summary["virtual_machines"] == len(raw["virtual_machines"])
    assert built.json()["warning_count"] == 0
    org_ref = built.json()["org_ref"]

    org = _stored(api, org_ref)
    assert org["name"] == "Sample VMware vCenter (demo data)" and org["provider"] == "vsphere"
    assert org["base_url"] == sample.VCENTER_URL and org["options"]["username"] == sample.SAMPLE_USERNAME
    # No password is stored, so it is never collected, by hand or by the scheduler.
    assert org["has_api_key"] is False and org["next_collection_at"] is None
    assert api.post(f"/api/sources/{org_ref}/build").status_code == 400
    listed = next(s for s in api.get("/api/topology/sources").json()["sources"] if s["type"] == "vsphere")
    assert listed["demo"] is True and listed["can_collect"] is False and listed["status"] == "success"
    assert listed["detail"] == f"{summary['hosts']} hosts, {summary['virtual_machines']} virtual machines"

    data = api.get(f"/api/sources/snapshots/{built.json()['snapshot_id']}/data").json()
    assert data["provider"] == "vsphere" and data["inventory"]["source"]["kind"] == "vcenter"
    assert data["inventory"]["source"]["instance_uuid"] == sample.VCENTER_INSTANCE_UUID
    assert api.get("/api/topology").status_code == 200

    # Loading it again refreshes the same entry, and it can be removed.
    assert api.post("/api/sources/sample?provider=vsphere").json()["org_ref"] == org_ref
    assert api.delete(f"/api/sources/{org_ref}").status_code == 200


def test_api_sample_data_never_replaces_a_real_source_of_the_same_name(api):  # noqa: F811
    real = _add(api, name=topology.SAMPLE_VSPHERE_NAME)
    refused = api.post("/api/sources/sample?provider=vsphere")
    assert refused.status_code == 409
    assert _stored(api, real["id"])["has_api_key"] is True
    assert api.get("/api/sources/snapshots").json()["snapshots"] == []
