"""Synology NAS (DSM) support: the SNMP-only ``synology_dsm`` device type,
its detection by Synology's enterprise subtree, the software platform, and
the NAS state in the monitoring poll (stored, sampled and alerted).

The SNMP answers are invented values in the shape the DSM SNMP MIB Guide
defines, so the poll is checked against the rows it would receive without a
device. The sysDescr is the generic Linux one a DSM agent reports.
"""

from __future__ import annotations

import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import health_checks, remote_poller_protocol
from netcontrol.device_categories import device_type_category
from netcontrol.drivers import (
    DriverCapabilityError,
    get_driver,
    registered_device_types,
    supports_cli,
    supports_config_capture,
)
from netcontrol.drivers.synology import SynologyDsmDriver
from netcontrol.integrations.inventory_import import capabilities
from netcontrol.integrations.software.versions import PLATFORMS, classify_host, compare_versions, version_matches
from netcontrol.integrations.synology import snmp as nas
from netcontrol.routes.snmp import SYNOLOGY_MODEL_OID, SYNOLOGY_SERIAL_OID, SYNOLOGY_VERSION_OID

NO_SUCH_OBJECT = "No Such Object currently exists at this OID"
LINUX_DESCR = "Linux nas-a 4.4.302+ #69057 SMP Fri Jan 1 00:00:00 CST 2026 x86_64"
GIB = 1024**3


# ── Device type and driver ───────────────────────────────────────────────────


def test_registry_resolves_the_nas_type():
    assert isinstance(get_driver("synology_dsm"), SynologyDsmDriver)
    assert "synology_dsm" in registered_device_types()
    driver = get_driver("synology_dsm")
    assert (driver.vendor, driver.display_name) == ("synology", "Synology NAS (DSM)")


def test_the_nas_is_snmp_only(monkeypatch):
    netmiko = pytest.importorskip("netmiko")
    from netcontrol.routes import inventory_collection
    from netcontrol.routes.shared import _open_netmiko_session

    assert not supports_cli("synology_dsm") and not supports_config_capture("synology_dsm")
    assert capabilities("synology_dsm") == {"snmp_polling": True, "config_backup": False}
    assert not inventory_collection._collectable({"device_type": "synology_dsm"})
    driver = get_driver("synology_dsm")
    for capability in (driver.capture_running_config_command, driver.show_version_command, driver.route_table_commands):
        with pytest.raises(DriverCapabilityError):
            capability()

    def _never(**_kw):
        raise AssertionError("an SSH session was opened")

    monkeypatch.setattr(netmiko, "ConnectHandler", _never)
    with pytest.raises(DriverCapabilityError, match="no command line"):
        _open_netmiko_session(
            {"ip_address": "192.0.2.80", "device_type": "synology_dsm"}, {"username": "x", "password": "x"}
        )


def test_no_network_health_tables_are_walked():
    from netcontrol.hardware_components import readers_for

    assert "synology_dsm" in health_checks.NOT_READ
    assert health_checks.plan_for_device("synology_dsm") == ()
    assert readers_for("synology_dsm") == ()


def test_the_category_and_manufacturer():
    from netcontrol.device_model import manufacturer_name

    assert device_type_category("synology_dsm") == "server"
    assert manufacturer_name("", "synology_dsm") == "Synology"
    assert manufacturer_name("synology", "unknown") == "Synology"


async def test_cpu_and_memory_come_from_host_resources():
    from netcontrol.routes.metrics_engine import VENDOR_OID_DEFAULTS, resolve_oids_for_device

    await db.init_db()
    assert await resolve_oids_for_device("synology_dsm") == VENDOR_OID_DEFAULTS["_fallback"]


# ── SNMP detection ───────────────────────────────────────────────────────────


def _fake_snmp_agent(monkeypatch, answers: dict[str, str]) -> list[tuple[str, ...]]:
    """Stand in for pysnmp's GET in ``netcontrol.routes.snmp``: each GET
    answers ``answers`` (a missing OID as noSuchObject), recorded as its OIDs."""
    pytest.importorskip("pysnmp")
    from netcontrol.routes import snmp as snmp_module

    gets: list[tuple[str, ...]] = []

    class _Engine:
        def close_dispatcher(self):
            pass

    class _Transport:
        @staticmethod
        async def create(*_a, **_kw):
            return object()

    async def _get_cmd(_engine, _auth, _transport, _context, *oids):
        gets.append(oids)
        return None, 0, 0, [(oid, answers.get(oid, NO_SUCH_OBJECT)) for oid in oids]

    monkeypatch.setattr(snmp_module, "PYSMNP_AVAILABLE", True)
    monkeypatch.setattr(snmp_module, "SnmpEngine", _Engine)
    monkeypatch.setattr(snmp_module, "UdpTransportTarget", _Transport)
    monkeypatch.setattr(snmp_module, "ObjectIdentity", lambda oid: oid)
    monkeypatch.setattr(snmp_module, "ObjectType", lambda identity: identity)
    monkeypatch.setattr(snmp_module, "get_cmd", _get_cmd)
    return gets


_V2C = {"enabled": True, "version": "2c", "community": "example"}


async def test_discovery_knows_a_nas_by_the_synology_subtree(monkeypatch):
    from netcontrol.routes.snmp import _snmp_get

    gets = _fake_snmp_agent(
        monkeypatch,
        {
            "1.3.6.1.2.1.1.1.0": LINUX_DESCR,
            "1.3.6.1.2.1.1.5.0": "nas-a",
            f"{SYNOLOGY_MODEL_OID}.0": "DS1621+",
            f"{SYNOLOGY_SERIAL_OID}.0": "EXAMPLE0001",
            f"{SYNOLOGY_VERSION_OID}.0": "DSM 7.2.1-69057 Update 5",
        },
    )
    result = await _snmp_get("192.0.2.80", 1.0, _V2C)
    assert result is not None
    assert (result["device_type"], result["device_category"]) == ("synology_dsm", "server")
    assert (result["model"], result["serial_number"], result["software_version"]) == (
        "DS1621+",
        "EXAMPLE0001",
        "DSM 7.2.1-69057 Update 5",
    )
    assert (result["discovery"]["vendor"], result["discovery"]["os"]) == ("synology", "dsm")
    # One GET: the Synology objects ride in the identity GET.
    assert len(gets) == 1 and f"{SYNOLOGY_MODEL_OID}.0" in gets[0]


async def test_a_plain_linux_host_is_not_a_nas(monkeypatch):
    from netcontrol.routes.snmp import _snmp_get

    gets = _fake_snmp_agent(monkeypatch, {"1.3.6.1.2.1.1.1.0": LINUX_DESCR})
    result = await _snmp_get("192.0.2.81", 1.0, _V2C)
    assert result is not None and result["device_type"] == "unknown" and result["model"] == ""
    assert len(gets) == 1


async def test_a_known_platform_is_not_taken_for_a_nas(monkeypatch):
    from netcontrol.routes.snmp import _snmp_get

    _fake_snmp_agent(
        monkeypatch,
        {
            "1.3.6.1.2.1.1.1.0": "Cisco IOS Software, Version 17.9.4a, RELEASE SOFTWARE",
            f"{SYNOLOGY_MODEL_OID}.0": "DS1621+",
        },
    )
    result = await _snmp_get("192.0.2.82", 1.0, _V2C)
    assert result is not None and result["device_type"] == "cisco_ios"


# ── Software platform ────────────────────────────────────────────────────────


def test_the_software_platform():
    assert PLATFORMS["dsm"]["label"] == "Synology DSM"
    assert classify_host("synology_dsm", "DS1621+", "DSM 7.2.1-69057 Update 5") == ("dsm", "7.2.1-69057-5")
    assert classify_host("synology_dsm", "DS1621+", "DSM 7.2-64570") == ("dsm", "7.2-64570")
    # A host whose type is not set is still recognised from its text.
    assert classify_host("", "DS1621+", "DSM 7.2.2-72806") == ("dsm", "7.2.2-72806")
    assert classify_host("", "Synology DS1621+", "")[0] == "dsm"


def test_dsm_versions_order_by_version_build_and_update():
    assert compare_versions("7.2.1-69057-5", "7.2.1-69057") == 1
    assert compare_versions("7.2.1-69057-5", "7.2.1-69057-6") == -1
    assert compare_versions("7.2.2-72806", "7.2.1-69057-6") == 1
    # An advisory written the way Synology writes its fixed versions.
    assert version_matches("7.2.1-69057-5", "<7.2.1-69057-6")
    assert not version_matches("7.2.2-72806-1", "<7.2.1-69057-6")


# ── The monitoring poll, end to end ──────────────────────────────────────────


def _rows(**system_over) -> dict[str, dict]:
    """What the poll's walks return per base OID for a NAS (the GETs answer
    the same instances)."""
    raid_status = system_over.pop("raid_status", 1)
    system = {
        "system_status": 1,
        "temperature": 40,
        "power_status": 1,
        "system_fan_status": 1,
        "cpu_fan_status": 1,
        "model": "DS1621+",
        "serial": "EXAMPLE0001",
        "version": "DSM 7.2.1-69057 Update 5",
        "upgrade_available": 1,
        "thermal_status": 1,
    }
    system.update(system_over)
    rows: dict[str, dict] = {nas.SYSTEM_OIDS[key]: {f"{nas.SYSTEM_OIDS[key]}.0": v} for key, v in system.items()}
    disk, raid = nas.DISK_ENTRY_OID, nas.RAID_ENTRY_OID
    rows[disk] = {
        f"{disk}.5.0": 1,
        f"{disk}.6.0": 35,
        f"{disk}.12.0": "Drive 1",
        f"{disk}.13.0": 1,
        f"{disk}.5.1": 1,
        f"{disk}.6.1": 37,
        f"{disk}.12.1": "Drive 2",
        f"{disk}.13.1": 1,
    }
    rows[raid] = {
        f"{raid}.2.0": "Volume 1",
        f"{raid}.3.0": raid_status,
        f"{raid}.4.0": 25 * GIB,
        f"{raid}.5.0": 100 * GIB,
    }
    rows["1.3.6.1.2.1.1.3"] = {"1.3.6.1.2.1.1.3.0": 360_000}  # sysUpTime: one hour
    rows["1.3.6.1.2.1.2.2.1.8"] = {"1.3.6.1.2.1.2.2.1.8.2": 1}  # ifOperStatus
    rows["1.3.6.1.2.1.2.2.1.7"] = {"1.3.6.1.2.1.2.2.1.7.2": 1}  # ifAdminStatus
    rows["1.3.6.1.2.1.31.1.1.1.1"] = {"1.3.6.1.2.1.31.1.1.1.1.2": "eth0"}  # ifName
    rows["1.3.6.1.2.1.25.3.3.1.2"] = {"1.3.6.1.2.1.25.3.3.1.2.196608": 12}  # hrProcessorLoad
    rows["1.3.6.1.2.1.25.2.3.1.6"] = {"1.3.6.1.2.1.25.2.3.1.6.1": 2_000_000}  # hrStorageUsed
    rows["1.3.6.1.2.1.25.2.3.1.5"] = {"1.3.6.1.2.1.25.2.3.1.5.1": 8_000_000}  # hrStorageSize
    rows["1.3.6.1.2.1.25.2.3.1.2"] = {"1.3.6.1.2.1.25.2.3.1.2.1": "1.3.6.1.2.1.25.2.1.2"}  # hrStorageType: RAM
    rows["1.3.6.1.2.1.25.2.3.1.4"] = {"1.3.6.1.2.1.25.2.3.1.4.1": 1024}  # hrStorageAllocationUnits
    return rows


class _FakeNas:
    """The SNMP side of a poll: answers ``rows`` to the poll's walks and GETs."""

    def __init__(self, rows: dict[str, dict], *, silent: bool = False):
        self.rows = rows
        self.answers = {oid: value for walked in rows.values() for oid, value in walked.items()}
        self.silent = silent
        self.walked: list[str] = []

    class _Engine:
        def close_dispatcher(self):
            pass

    async def walk(self, _ip, _timeout, _cfg, oid, *_args, return_errors=False, engine=None, **_kwargs):
        from netcontrol.routes.snmp import SNMP_TIMEOUT_ERROR

        self.walked.append(oid)
        rows = {} if self.silent else self.rows.get(oid, {})
        return (rows, SNMP_TIMEOUT_ERROR if self.silent else None) if return_errors else rows

    async def get(self, _ip, _timeout, _cfg, oids, *, engine=None):
        from netcontrol.routes.snmp import SNMP_TIMEOUT_ERROR

        if self.silent:
            return {}, SNMP_TIMEOUT_ERROR
        return {oid: self.answers.get(oid, NO_SUCH_OBJECT) for oid in oids}, None

    def install(self, monkeypatch) -> None:
        import netcontrol.routes.monitoring as monitoring

        monkeypatch.setattr(monitoring, "PYSMNP_AVAILABLE", True)
        monkeypatch.setattr(monitoring, "SnmpEngine", self._Engine)
        monkeypatch.setattr(monitoring, "_snmp_walk", self.walk)
        monkeypatch.setattr(monitoring, "_snmp_get_values", self.get)
        monkeypatch.setitem(state.MONITORING_CONFIG, "icmp_enabled", False)


async def _nas_host() -> tuple[int, int]:
    await db.init_db()
    group_id = await db.create_group("nas-test")
    host_id = await db.add_host(group_id, "nas-a", "192.0.2.80", "synology_dsm")
    return group_id, host_id


async def _poll(monkeypatch, host: dict, rows: dict, *, silent: bool = False) -> tuple[dict, _FakeNas]:
    import netcontrol.routes.monitoring as monitoring

    agent = _FakeNas(rows, silent=silent)
    agent.install(monkeypatch)
    return await monitoring._poll_host_monitoring(host, None, {"enabled": True}), agent


async def test_the_poll_reads_stores_and_alerts(monkeypatch):
    from netcontrol.routes.monitoring import _process_poll_result
    from netcontrol.routes.software import collect_software_entries

    group_id, host_id = await _nas_host()
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    assert host["device_category"] == "server"

    result, agent = await _poll(monkeypatch, host, _rows(power_status=2, temperature=62))
    # CPU and memory from the generic HOST-RESOURCES read; no network health walks.
    assert result["cpu_percent"] == 12.0 and result["memory_percent"] == 25.0
    assert not any(oid.startswith("1.3.6.1.2.1.15") for oid in agent.walked)  # BGP4-MIB
    nas_state = result["synology"]
    assert nas_state["power_status_label"] == "Failed" and nas_state["volumes"][0]["used_pct"] == 75.0
    await _process_poll_result(host, result, [])

    stored = await db.get_host_vendor_status(host_id)
    assert stored["kind"] == "synology_dsm" and stored["status"]["upgrade_available_label"] == "Update available"
    updated = await db.get_host(host_id)
    assert (updated["model"], updated["serial_number"], updated["software_version"]) == (
        "DS1621+",
        "EXAMPLE0001",
        "DSM 7.2.1-69057 Update 5",
    )
    samples = await db.query_metric_samples("synology_temperature_c", [host_id])
    assert [s["value"] for s in samples] == [62.0]
    alerts = {a["metric"]: a["severity"] for a in await db.get_monitoring_alerts(host_id, acknowledged=False)}
    assert alerts == {"synology_power": "critical", "synology_temperature": "warning"}

    entries = {e["device_key"]: e for e in await collect_software_entries() if e["host_id"] == host_id}
    assert (entries[f"host:{host_id}"]["platform"], entries[f"host:{host_id}"]["version"]) == ("dsm", "7.2.1-69057-5")

    # The power supply is back and the NAS cooled down: both resolved.
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    result, _agent = await _poll(monkeypatch, host, _rows())
    await _process_poll_result(host, result, [])
    assert await db.get_monitoring_alerts(host_id, acknowledged=False) == []
    resolved = {a["metric"] for a in await db.get_monitoring_alerts(host_id, acknowledged=True)}
    assert resolved == {"synology_power", "synology_temperature"}


async def test_a_poll_that_read_nothing_resolves_nothing(monkeypatch):
    from netcontrol.routes.monitoring import _evaluate_alerts_for_poll

    group_id, host_id = await _nas_host()
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    poll_id = await db.create_monitoring_poll(host_id)
    base = {
        "host_id": host_id,
        "cpu_percent": None,
        "memory_percent": None,
        "if_down_count": 0,
        "if_details": [],
        "vpn_tunnels_down": 0,
        "vpn_details": [],
    }
    failed, _agent = await _poll(monkeypatch, host, _rows(raid_status=12))
    await _evaluate_alerts_for_poll({**base, "synology": failed["synology"]}, poll_id, group_id, [])
    assert [a["metric"] for a in await db.get_monitoring_alerts(host_id, acknowledged=False)] == ["synology_storage"]

    silent, agent = await _poll(monkeypatch, host, _rows(), silent=True)
    assert not silent.get("synology")
    # A silent NAS is not asked for the Synology tables.
    assert nas.DISK_ENTRY_OID not in agent.walked
    await _evaluate_alerts_for_poll({**base, "synology": silent.get("synology") or {}}, poll_id, group_id, [])
    assert [a["metric"] for a in await db.get_monitoring_alerts(host_id, acknowledged=False)] == ["synology_storage"]


async def test_an_alert_can_be_suppressed_by_metric(monkeypatch):
    from netcontrol.routes.monitoring import _evaluate_alerts_for_poll

    group_id, host_id = await _nas_host()
    poll_id = await db.create_monitoring_poll(host_id)
    status = nas.parse_nas_status({"power_status": 2, "system_status": 2}, {}, {}, {})
    res = {
        "host_id": host_id,
        "cpu_percent": None,
        "memory_percent": None,
        "if_down_count": 0,
        "if_details": [],
        "vpn_tunnels_down": 0,
        "vpn_details": [],
        "synology": status,
    }
    suppression = {"host_id": host_id, "metric": "synology_power", "group_id": None, "expires_at": None}
    await _evaluate_alerts_for_poll(res, poll_id, group_id, [], suppressions=[suppression])
    assert [a["metric"] for a in await db.get_monitoring_alerts(host_id, acknowledged=False)] == ["synology_system"]


async def test_a_user_rule_can_use_a_nas_metric():
    from netcontrol.routes.monitoring import _evaluate_alerts_for_poll

    group_id, host_id = await _nas_host()
    poll_id = await db.create_monitoring_poll(host_id)
    raid = nas.RAID_ENTRY_OID
    status = nas.parse_nas_status(
        {"system_status": 1},
        {},
        {f"{raid}.2.0": "Volume 1", f"{raid}.4.0": 30 * GIB, f"{raid}.5.0": 100 * GIB},
        {},
    )
    res = {
        "host_id": host_id,
        "cpu_percent": None,
        "memory_percent": None,
        "if_down_count": 0,
        "if_details": [],
        "vpn_tunnels_down": 0,
        "vpn_details": [],
        "synology": status,
        "poll_status": "ok",
    }
    rule_id = await db.create_alert_rule("volume use", "synology_volume_used_pct", operator=">=", value=60.0)
    rule = {"id": rule_id, "name": "volume use", "metric": "synology_volume_used_pct", "operator": ">=", "value": 60.0}
    assert await _evaluate_alerts_for_poll(res, poll_id, group_id, [rule]) == 1
    alerts = await db.get_monitoring_alerts(host_id)
    assert alerts[0]["metric"] == "synology_volume_used_pct" and alerts[0]["value"] == 70.0


def test_a_remote_poller_may_report_the_nas_state():
    assert "synology" in remote_poller_protocol.extra_result_keys()
