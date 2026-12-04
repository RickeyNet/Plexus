"""Synology NAS (DSM) readings: the Synology MIB objects parsed into the
NAS state, every enum value classified, the metric samples and the built-in
alerts raised, held and cleared.

The SNMP answers are invented values in the shape the DSM SNMP MIB Guide
defines (SYNOLOGY-SYSTEM-MIB scalars as their ``.0`` instance, one
``<entry>.<column>.<index>`` row per disk, RAID item and expansion unit).
"""

from __future__ import annotations

import json

import pytest
from netcontrol.integrations.synology import snmp as nas

NO_SUCH_OBJECT = "No Such Object currently exists at this OID"
GIB = 1024**3


def _values(**over) -> dict:
    """SYNOLOGY-SYSTEM-MIB values of a healthy NAS (``SYSTEM_OIDS`` key -> value)."""
    values = {
        "system_status": 1,
        "temperature": 41,
        "power_status": 1,
        "system_fan_status": 1,
        "cpu_fan_status": 1,
        "model": "DS1621+",
        "serial": "EXAMPLE0001",
        "version": "DSM 7.2.1-69057 Update 5",
        "upgrade_available": 2,
        "thermal_status": 1,
        "ha_cluster_status": NO_SUCH_OBJECT,
        "ha_heartbeat_status": NO_SUCH_OBJECT,
    }
    values.update(over)
    return values


def _table(entry: str, columns: dict[str, int], rows: list[dict]) -> dict:
    """A walked table: ``{entry.column.index: value}`` for each row (index from 0)."""
    out = {}
    for index, row in enumerate(rows):
        for key, value in row.items():
            out[f"{entry}.{columns[key]}.{index}"] = value
    return out


def _disk(name: str, **over) -> dict:
    row = {
        "model": "HAT5300-8T",
        "type": "SATA",
        "status": 1,
        "temperature": 36,
        "role": "data",
        "retries": 0,
        "bad_sectors": 0,
        "identify_failures": 0,
        "remaining_life": 100,
        "name": name,
        "health_status": 1,
    }
    row.update(over)
    return row


def _disks(*rows: dict) -> dict:
    return _table(nas.DISK_ENTRY_OID, nas.DISK_COLUMNS, list(rows or (_disk("Drive 1"), _disk("Drive 2"))))


def _storage(name: str, free: int, total: int, **over) -> dict:
    row = {"name": name, "status": 1, "free": free, "total": total, "hotspares": 0}
    row.update(over)
    return row


def _raids(*rows: dict) -> dict:
    default = (_storage("Storage Pool 1", 0, 100 * GIB), _storage("Volume 1", 60 * GIB, 100 * GIB))
    return _table(nas.RAID_ENTRY_OID, nas.RAID_COLUMNS, list(rows or default))


def _status(values: dict | None = None, disks: dict | None = None, raids: dict | None = None, ebox=None) -> dict:
    return nas.parse_nas_status(
        values if values is not None else _values(),
        disks if disks is not None else _disks(),
        raids if raids is not None else _raids(),
        ebox if ebox is not None else {},
    )


def _alerts(status: dict) -> dict[str, dict]:
    return {check["metric"]: check for check in nas.alert_checks(status)}


# ── Parsing ──────────────────────────────────────────────────────────────────


def test_a_healthy_nas_is_parsed():
    status = _status()
    assert (status["model"], status["serial"], status["version"], status["dsm_version"]) == (
        "DS1621+",
        "EXAMPLE0001",
        "DSM 7.2.1-69057 Update 5",
        "7.2.1-69057-5",
    )
    assert (status["upgrade_available"], status["upgrade_available_label"]) == (2, "Up to date")
    assert status["temperature_c"] == 41
    assert (status["system_status_label"], status["system_status_class"]) == ("Normal", "ok")
    # Not an HA cluster: the SHA objects are not there, so not read.
    assert (status["ha_cluster_status"], status["ha_cluster_status_class"]) == (None, "")
    disk = status["disks"][0]
    assert (disk["name"], disk["model"], disk["type"], disk["temperature_c"]) == ("Drive 1", "HAT5300-8T", "SATA", 36)
    assert (disk["status_label"], disk["health_label"], disk["role_label"]) == ("Normal", "Normal", "Data")
    assert (disk["bad_sectors"], disk["remaining_life"]) == (0, 100)
    pool, volume = status["volumes"]
    assert (pool["name"], pool["is_volume"], pool["used_pct"]) == ("Storage Pool 1", False, 100.0)
    assert (volume["name"], volume["is_volume"], volume["used_pct"]) == ("Volume 1", True, 40.0)
    assert (volume["free_bytes"], volume["total_bytes"]) == (60 * GIB, 100 * GIB)
    assert status["expansion_units"] == []
    assert nas.alert_checks(status) == []


def test_rows_are_in_index_order():
    disks = {f"{nas.DISK_ENTRY_OID}.12.{index}": f"Drive {index + 1}" for index in (10, 2, 0)}
    names = [d["name"] for d in nas.parse_nas_status(_values(), disks, {}, {})["disks"]]
    assert names == ["Drive 1", "Drive 3", "Drive 11"]


def test_no_synology_answer_is_no_state():
    nothing = dict.fromkeys(nas.SYSTEM_OIDS, NO_SUCH_OBJECT)
    assert nas.parse_nas_status(nothing, {}, {}, {}) == {}
    assert nas.parse_nas_status({}, None, None, None) == {}


def test_unanswered_readings_are_empty_not_zero():
    status = _status(_values(temperature=NO_SUCH_OBJECT, upgrade_available=None, serial="N/A"))
    assert status["temperature_c"] is None and status["serial"] == ""
    assert (status["upgrade_available"], status["upgrade_available_label"]) == (None, "")
    volume = nas.parse_nas_status(_values(), {}, _raids(_storage("Volume 1", NO_SUCH_OBJECT, 0)), {})["volumes"][0]
    assert (volume["free_bytes"], volume["used_pct"]) == (None, None)
    assert "synology_temperature_c" not in {m for _h, m, _l, _v in nas.metric_samples(1, status)}


def test_a_table_not_read_is_none():
    status = nas.parse_nas_status(_values(), None, None, None)
    assert (status["disks"], status["volumes"], status["expansion_units"]) == (None, None, None)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("DSM 7.2.1-69057 Update 5", "7.2.1-69057-5"),
        ("DSM 7.2-64570", "7.2-64570"),
        ("7.2.2-72806-1", "7.2.2-72806-1"),
        ("DSM UC 3.1.4-23079", "3.1.4-23079"),
        ("6.2.4-25556 Update 7", "6.2.4-25556-7"),
        ("Linux", ""),
        ("", ""),
    ],
)
def test_the_dsm_version(raw, expected):
    from netcontrol.integrations.software.versions import dsm_version

    assert dsm_version(raw) == expected


# ── Every enum value classified ──────────────────────────────────────────────


def test_every_documented_value_has_a_class():
    classes = {nas.OK, nas.DEGRADED, nas.FAILED, nas.ACTION, nas.UNUSED, nas.UNKNOWN}
    assert set(nas.NORMAL_FAILED) == {1, 2}
    assert set(nas.DISK_STATUS) == set(range(1, 7))
    assert set(nas.DISK_HEALTH) == set(range(1, 5))
    assert set(nas.RAID_STATUS) == set(range(1, 22))
    assert set(nas.RAID_SUMMARY) == set(range(0, 10))
    assert set(nas.EBOX_POWER) == {1, 2, 3}
    assert set(nas.HA_CLUSTER) == set(range(0, 5)) and set(nas.HA_HEARTBEAT) == set(range(0, 4))
    assert set(nas.UPGRADE_AVAILABLE) == set(range(1, 6))
    for table in (
        nas.NORMAL_FAILED,
        nas.DISK_STATUS,
        nas.DISK_HEALTH,
        nas.RAID_STATUS,
        nas.RAID_SUMMARY,
        nas.EBOX_POWER,
        nas.EBOX_REDUNDANT_POWER,
        nas.HA_CLUSTER,
        nas.HA_HEARTBEAT,
    ):
        assert {kind for _label, kind in table.values()} <= classes
    assert {kind for _label, kind in nas.DISK_ROLES.values()} <= classes


@pytest.mark.parametrize(
    ("code", "kind"),
    [(1, "ok"), (2, "action"), (10, "action"), (11, "degraded"), (12, "failed"), (13, "action"), (21, "unknown")],
)
def test_raid_status_classes(code, kind):
    volume = nas.parse_nas_status(_values(), {}, _raids(_storage("Volume 1", 1, 2, status=code)), {})["volumes"][0]
    assert volume["status_class"] == kind


def test_a_value_the_guide_does_not_list_is_unknown():
    status = _status(_values(power_status=7))
    assert (status["power_status_label"], status["power_status_class"]) == ("Unknown (7)", "unknown")


# ── Built-in alerts ──────────────────────────────────────────────────────────


def test_system_power_fan_and_thermal_failures():
    alerts = _alerts(
        _status(_values(system_status=2, power_status=2, system_fan_status=2, cpu_fan_status=2, thermal_status=2))
    )
    assert set(alerts) == {"synology_system", "synology_power", "synology_fan", "synology_thermal"}
    assert all(check["severity"] == "critical" and check["alert_type"] == "status" for check in alerts.values())
    assert alerts["synology_fan"]["message"] == "NAS fan failed: system fan, CPU fan"
    assert alerts["synology_thermal"]["message"] == "NAS thermal status abnormal (system temperature 41 °C)"


def test_system_temperature_thresholds():
    assert nas.SYSTEM_TEMPERATURE_C == (60.0, 70.0)
    assert "synology_temperature" not in _alerts(_status(_values(temperature=59)))
    warn = _alerts(_status(_values(temperature=60)))["synology_temperature"]
    assert (warn["severity"], warn["value"], warn["threshold"], warn["alert_type"]) == (
        "warning",
        60.0,
        60.0,
        "threshold",
    )
    assert warn["message"] == "NAS system temperature 60 °C (threshold 60 °C)"
    assert _alerts(_status(_values(temperature=75)))["synology_temperature"]["severity"] == "critical"


def test_disk_failures_and_health():
    disks = _disks(
        _disk("Drive 1", status=5),
        _disk("Drive 2", health_status=2),
        _disk("Drive 3", status=4),
        _disk("Drive 4", status=3, role="none"),  # not initialized, not in use: no alert
        _disk("Drive 5", role="unknown"),
    )
    check = _alerts(_status(disks=disks))["synology_disk"]
    assert check["severity"] == "critical" and check["value"] == 4.0
    assert check["message"] == (
        "NAS disk problem: Drive 1 status crashed, Drive 2 health warning, "
        "Drive 3 status system partition failed, Drive 5 role error"
    )
    warning_only = _alerts(_status(disks=_disks(_disk("Drive 1", health_status=2))))["synology_disk"]
    assert warning_only["severity"] == "warning"
    assert _alerts(_status(disks=_disks(_disk("Drive 1", health_status=4))))["synology_disk"]["severity"] == "critical"


def test_bad_sectors_are_their_own_alert():
    check = _alerts(_status(disks=_disks(_disk("Drive 1", bad_sectors=12), _disk("Drive 2"))))
    assert set(check) == {"synology_disk_bad_sectors"}
    bad = check["synology_disk_bad_sectors"]
    assert (bad["severity"], bad["value"], bad["message"]) == ("warning", 12.0, "NAS disk bad sectors: Drive 1 (12)")


def test_disk_temperature_thresholds():
    assert nas.DISK_TEMPERATURE_C == (55.0, 60.0)
    assert "synology_disk_temperature" not in _alerts(_status(disks=_disks(_disk("Drive 1", temperature=54))))
    warn = _alerts(_status(disks=_disks(_disk("Drive 1", temperature=56), _disk("Drive 2", temperature=55))))
    check = warn["synology_disk_temperature"]
    assert (check["severity"], check["value"], check["threshold"]) == ("warning", 56.0, 55.0)
    assert check["message"] == "NAS disk temperature 56 °C on Drive 1 (threshold 55 °C; 2 disks at or above 55 °C)"
    hot = _alerts(_status(disks=_disks(_disk("Drive 1", temperature=61))))["synology_disk_temperature"]
    assert (hot["severity"], hot["threshold"]) == ("critical", 60.0)


def test_storage_degraded_and_crashed():
    raids = _raids(
        _storage("Storage Pool 1", 0, 10 * GIB, status=11),
        _storage("Volume 1", 5 * GIB, 10 * GIB, status=12),
        _storage("Volume 2", 5 * GIB, 10 * GIB, hotspares=-1),
    )
    check = _alerts(_status(raids=raids))["synology_storage"]
    assert check["severity"] == "critical"
    assert check["message"] == (
        "NAS storage problem: Storage Pool 1 degraded, Volume 1 crashed, Volume 2 hot spare error"
    )
    degraded = _alerts(_status(raids=_raids(_storage("Volume 1", 1, 2, status=11))))["synology_storage"]
    assert degraded["severity"] == "warning"


def test_the_summary_wins_on_dsm_enterprise():
    raids = _raids(_storage("Volume 1", 5, 10, status=1, summary=3))
    check = _alerts(_status(raids=raids))["synology_storage"]
    assert (check["severity"], check["message"]) == ("critical", "NAS storage problem: Volume 1 read only")
    healthy = _status(raids=_raids(_storage("Volume 1", 5, 10, status=11, summary=1)))
    assert "synology_storage" not in _alerts(healthy)


def test_a_volume_nearly_full():
    assert nas.VOLUME_FULL_PCT == (90.0, 95.0)
    # A storage pool fully given to its volumes is not "full".
    assert "synology_volume_full" not in _alerts(_status())
    raids = _raids(_storage("Volume 1", 8 * GIB, 100 * GIB), _storage("Volume 2", 30 * GIB, 100 * GIB))
    check = _alerts(_status(raids=raids))["synology_volume_full"]
    assert (check["severity"], check["value"], check["threshold"], check["alert_type"]) == (
        "warning",
        92.0,
        90.0,
        "threshold",
    )
    assert check["message"] == "NAS volume nearly full: Volume 1 92% (threshold 90%)"
    full = _alerts(_status(raids=_raids(_storage("Volume 1", 2 * GIB, 100 * GIB))))["synology_volume_full"]
    assert full["severity"] == "critical"


def test_expansion_unit_power():
    ebox = _table(
        nas.EBOX_ENTRY_OID,
        nas.EBOX_COLUMNS,
        [{"model": "DX517", "power": 2, "redundant_power": 1}, {"model": "RX1217", "power": 1, "redundant_power": 3}],
    )
    status = _status(ebox=ebox)
    assert [u["power_label"] for u in status["expansion_units"]] == ["Poor", "Normal"]
    check = _alerts(status)["synology_expansion_power"]
    assert check["severity"] == "warning"
    assert check["message"] == "NAS expansion unit power: DX517 #0 power poor, RX1217 #1 redundant power disconnected"
    lost = _table(nas.EBOX_ENTRY_OID, nas.EBOX_COLUMNS, [{"model": "DX517", "power": 3}])
    assert _alerts(_status(ebox=lost))["synology_expansion_power"]["severity"] == "critical"


def test_high_availability_cluster():
    check = _alerts(_status(_values(ha_cluster_status=1, ha_heartbeat_status=2)))["synology_ha"]
    assert check["severity"] == "critical"
    assert check["message"] == "NAS High Availability cluster: cluster warning, heartbeat disconnected"
    # A healthy cluster (normal is 0, not a missing value) raises nothing.
    healthy = _status(_values(ha_cluster_status=0, ha_heartbeat_status=0))
    assert healthy["ha_cluster_status_label"] == "Normal" and "synology_ha" not in _alerts(healthy)


# ── Clearing ─────────────────────────────────────────────────────────────────


def test_alert_keys_and_cleared_alerts():
    assert nas.alert_dedup_key(3, "synology_disk") == "3:synology_disk:status"
    assert nas.alert_dedup_key(3, "synology_volume_full") == "3:synology_volume_full:threshold"
    status = _status(_values(power_status=2))
    checks = nas.alert_checks(status)
    cleared = nas.cleared_alerts(status, checks)
    assert "synology_power" not in cleared
    assert {"synology_system", "synology_disk", "synology_storage", "synology_volume_full"} <= set(cleared)
    # Nothing read: nothing cleared. Not an HA cluster: its alert is not judged.
    assert nas.cleared_alerts({}, []) == []
    assert "synology_ha" not in cleared


def test_a_table_not_read_clears_nothing_of_it():
    status = nas.parse_nas_status(_values(), None, None, None)
    cleared = set(nas.cleared_alerts(status, []))
    assert "synology_system" in cleared
    assert not cleared & {"synology_disk", "synology_disk_temperature", "synology_storage", "synology_volume_full"}


def test_an_operator_task_holds_the_storage_alert():
    """A degraded pool being repaired is not healthy yet: its alert neither
    clears nor is raised again until the pool reads normal."""
    repairing = _status(raids=_raids(_storage("Volume 1", 5, 10, status=2)))
    assert "synology_storage" not in _alerts(repairing)
    assert "synology_storage" not in nas.cleared_alerts(repairing, [])
    unknown_disk = _status(disks=_disks(_disk("Drive 1", status=9)))
    assert "synology_disk" not in nas.cleared_alerts(unknown_disk, [])


# ── Metrics ──────────────────────────────────────────────────────────────────


def test_the_metric_samples_and_rollups():
    from netcontrol.routes.metrics_engine import _DOWNSAMPLE_METRICS

    status = _status(disks=_disks(_disk("Drive 1", temperature=38), _disk("Drive 2", status=5, temperature=44)))
    rows = [(metric, json.loads(labels), value) for _h, metric, labels, value in nas.metric_samples(7, status)]
    assert ("synology_temperature_c", {}, 41.0) in rows
    assert ("synology_disk_temperature_c", {"disk": "Drive 1"}, 38.0) in rows
    assert ("synology_disk_temperature_c", {"disk": "Drive 2"}, 44.0) in rows
    assert ("synology_volume_used_pct", {"volume": "Volume 1"}, 40.0) in rows
    assert ("synology_disks_problem", {}, 1.0) in rows
    assert ("synology_storage_problem", {}, 0.0) in rows
    assert set(nas.METRICS) <= set(_DOWNSAMPLE_METRICS)
    # A table not read: no count sample (never a 0).
    unread = nas.parse_nas_status(_values(), None, None, None)
    assert {m for _h, m, _l, _v in nas.metric_samples(7, unread)} == {"synology_temperature_c"}
    assert nas.metric_samples(7, {}) == []


def test_the_rule_value_is_the_highest():
    status = _status(disks=_disks(_disk("Drive 1", temperature=38), _disk("Drive 2", temperature=47)))
    assert nas.metric_value(status, "synology_disk_temperature_c") == 47.0
    # Volumes only: the storage pool at 100% allocated is not a full volume.
    assert nas.metric_value(status, "synology_volume_used_pct") == 40.0
    assert nas.metric_value(status, "synology_temperature_c") == 41.0
    assert nas.metric_value(status, "synology_disks_problem") == 0.0
    assert nas.metric_value({}, "synology_storage_problem") is None
    assert nas.metric_value(None, "synology_disk_temperature_c") is None


# ── The read ─────────────────────────────────────────────────────────────────


async def test_the_state_is_read_with_one_get_and_three_walks():
    answers = {f"{oid}.0": _values()[key] for key, oid in nas.SYSTEM_OIDS.items()}
    tables = {nas.DISK_ENTRY_OID: _disks(), nas.RAID_ENTRY_OID: _raids(), nas.EBOX_ENTRY_OID: {}}
    gets: list[tuple[str, ...]] = []
    walks: list[tuple[str, int]] = []

    async def get(oids: tuple[str, ...]) -> dict:
        gets.append(oids)
        return {oid: answers.get(oid, NO_SUCH_OBJECT) for oid in oids}

    async def walk_table(oid: str, cap: int) -> tuple[dict, bool]:
        walks.append((oid, cap))
        # The poll's walks return the OIDs with a leading dot on some agents.
        return {f".{k}": v for k, v in tables[oid].items()}, oid != nas.EBOX_ENTRY_OID

    status = await nas.read_nas_status(get, walk_table)
    assert len(gets) == 1 and len(gets[0]) == len(nas.SYSTEM_OIDS)
    assert [oid for oid, _cap in walks] == [nas.DISK_ENTRY_OID, nas.RAID_ENTRY_OID, nas.EBOX_ENTRY_OID]
    assert status["model"] == "DS1621+" and len(status["disks"]) == 2 and len(status["volumes"]) == 2
    # The expansion unit walk did not run to its end: not read.
    assert status["expansion_units"] is None


async def test_a_nas_that_does_not_answer_is_not_walked():
    walks = []

    async def get(_oids):
        return {}

    async def walk_table(oid, cap):
        walks.append(oid)
        return {}, True

    assert await nas.read_nas_status(get, walk_table) == {}
    assert walks == []


def test_the_host_identity():
    assert nas.host_identity(_status()) == ("DS1621+", "DSM 7.2.1-69057 Update 5", "EXAMPLE0001")
    assert nas.host_identity({}) == ("", "", "")
