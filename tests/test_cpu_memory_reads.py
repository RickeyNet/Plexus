"""CPU and memory as the poll reads them, per vendor family of
``VENDOR_OID_DEFAULTS``, against the invented SNMP agent of
``snmp_health_fakes``: a walk returns the rows under its base OID and stops
at ``max_rows`` rows, as a device's does (netcontrol/cpu_memory.py)."""

from __future__ import annotations

import json

import pytest
import routes.database as db
from netcontrol import cpu_memory as cm
from netcontrol.remote_poller_protocol import clean_result
from netcontrol.routes.metrics_engine import VENDOR_OID_DEFAULTS

from snmp_health_fakes import SYS_UPTIME, Agent, add_host, poll

CPM_5MIN = "1.3.6.1.4.1.9.9.109.1.1.1.1.8"
CPM_5SEC = "1.3.6.1.4.1.9.9.109.1.1.1.1.7"
AVG_BUSY5 = "1.3.6.1.4.1.9.2.1.58.0"
POOL_USED = "1.3.6.1.4.1.9.9.48.1.1.1.5"
POOL_FREE = "1.3.6.1.4.1.9.9.48.1.1.1.6"
CEMP_USED = "1.3.6.1.4.1.9.9.221.1.1.1.1.18"
CEMP_FREE = "1.3.6.1.4.1.9.9.221.1.1.1.1.20"
HP_CPU = "1.3.6.1.4.1.11.2.14.11.5.1.9.6.1"
HP_MEM_ALLOC = "1.3.6.1.4.1.11.2.14.11.5.1.1.2.1.1.1.7"
HP_MEM_FREE = "1.3.6.1.4.1.11.2.14.11.5.1.1.2.1.1.1.6"
FG_CPU = "1.3.6.1.4.1.12356.101.4.1.3"
IF_OPER = "1.3.6.1.2.1.2.2.1.8"
IF_ADMIN = "1.3.6.1.2.1.2.2.1.7"
IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
HR_DISK = "1.3.6.1.2.1.25.2.1.4"
HR_VIRTUAL = "1.3.6.1.2.1.25.2.1.3"
MB = 1048576


async def _poll(monkeypatch, device_type: str, rows: dict) -> dict:
    """One poll of a host of ``device_type`` against ``rows`` (given in OID
    order, as a device walks them)."""
    group_id, host_id = await add_host(device_type)
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    return await poll(monkeypatch, host, Agent(rows))


def _up(**more) -> dict:
    return {f"{SYS_UPTIME}.0": 4200, **more}


def _memory(res: dict) -> tuple:
    return res["memory_percent"], res["memory_used_mb"], res["memory_total_mb"]


# ── One reading per vendor family ────────────────────────────────────────────


@pytest.mark.parametrize("device_type", ["cisco_ios", "cisco_nxos"])
async def test_cisco_cpu_is_the_mean_of_every_cpu_and_memory_the_processor_pool(monkeypatch, device_type):
    rows = _up(
        **{
            f"{CPM_5MIN}.1": 10,
            f"{CPM_5MIN}.2": 30,
            f"{POOL_USED}.1": 300 * MB,  # processor pool
            f"{POOL_FREE}.1": 100 * MB,
            f"{POOL_USED}.2": 90 * MB,  # I/O pool
            f"{POOL_FREE}.2": 10 * MB,
        }
    )
    res = await _poll(monkeypatch, device_type, rows)
    assert res["cpu_percent"] == 20.0
    assert res[cm.PER_CPU_KEY] == {"1": 10.0, "2": 30.0}
    assert _memory(res) == (75.0, 300.0, 400.0)


async def test_cisco_legacy_avgbusy5_scalar_is_read(monkeypatch):
    """No CISCO-PROCESS-MIB row: the old avgBusy5 scalar (given as its .0
    instance) is read; a walk of the .0 itself returned nothing."""
    res = await _poll(monkeypatch, "cisco_ios", _up(**{AVG_BUSY5: 42}))
    assert res["cpu_percent"] == 42.0


@pytest.mark.parametrize("device_type", ["cisco_asa", "cisco_ftd"])
async def test_asa_and_ftd_cpu_mean_and_enhanced_mempool(monkeypatch, device_type):
    rows = _up(
        **{
            f"{CPM_5SEC}.1": 5,
            f"{CPM_5SEC}.2": 15,
            f"{CEMP_USED}.1.1": 1024 * MB,  # System memory
            f"{CEMP_FREE}.1.1": 3072 * MB,
            f"{CEMP_USED}.1.2": 10 * MB,  # DMA pool
            f"{CEMP_FREE}.1.2": 90 * MB,
        }
    )
    res = await _poll(monkeypatch, device_type, rows)
    assert res["cpu_percent"] == 10.0
    assert _memory(res) == (25.0, 1024.0, 4096.0)


async def test_juniper_reads_the_routing_engines_not_the_chassis_row(monkeypatch):
    """jnxOperatingTable has a row per chassis component; its first row (the
    midplane) reads 0. Only the Routing Engine rows are processors."""
    jnx = cm.JNX_OPERATING_CPU
    rows = _up(
        **{
            f"{cm.JNX_OPERATING_DESCR}.1.1.0.0": "midplane",
            f"{cm.JNX_OPERATING_DESCR}.7.1.0.0": "FPC: EX-example @ 0/*/*",
            f"{cm.JNX_OPERATING_DESCR}.9.1.0.0": "Routing Engine 0",
            f"{cm.JNX_OPERATING_DESCR}.9.2.0.0": "Routing Engine 1",
            f"{jnx}.1.1.0.0": 0,
            f"{jnx}.7.1.0.0": 0,
            f"{jnx}.9.1.0.0": 40,
            f"{jnx}.9.2.0.0": 20,
            f"{cm.JNX_OPERATING_BUFFER}.1.1.0.0": 0,
            f"{cm.JNX_OPERATING_BUFFER}.9.1.0.0": 60,
            f"{cm.JNX_OPERATING_BUFFER}.9.2.0.0": 50,
            f"{cm.JNX_OPERATING_MEMORY}.9.1.0.0": 2048,
        }
    )
    res = await _poll(monkeypatch, "juniper_junos", rows)
    assert res["cpu_percent"] == 30.0
    assert res[cm.PER_CPU_KEY] == {"9.1.0.0": 40.0, "9.2.0.0": 20.0}
    assert _memory(res) == (60.0, 1228.8, 2048.0)


async def test_fortinet_scalars_given_with_their_instance_are_read(monkeypatch):
    """The Fortinet OIDs end in .0: walked as given they returned nothing."""
    assert VENDOR_OID_DEFAULTS["fortinet"]["cpu_oid"].endswith(".0")
    rows = _up(
        **{
            f"{FG_CPU}.0": 23,
            f"{cm.FG_SYS_MEM_USAGE}.0": 61,
            f"{cm.FG_SYS_MEM_CAPACITY}.0": 2_000_000,  # KB
        }
    )
    res = await _poll(monkeypatch, "fortinet", rows)
    assert res["cpu_percent"] == 23.0
    assert _memory(res) == (61.0, 1191.4, 1953.1)


def _host_resources(ram_used_units: int = 2_097_152) -> dict:
    """Processor rows and an hrStorage table whose first row is a disk."""
    return {
        f"{cm.HR_PROCESSOR_LOAD}.196608": 10,
        f"{cm.HR_PROCESSOR_LOAD}.196609": 20,
        f"{cm.HR_PROCESSOR_LOAD}.196610": 30,
        f"{cm.HR_PROCESSOR_LOAD}.196611": 40,
        f"{cm.HR_STORAGE_TYPE}.1": HR_DISK,
        f"{cm.HR_STORAGE_UNITS}.1": 4096,
        f"{cm.HR_STORAGE_SIZE}.1": 1_000_000,
        f"{cm.HR_STORAGE_USED}.1": 900_000,
        f"{cm.HR_STORAGE_TYPE}.2": cm.HR_STORAGE_RAM,
        f"{cm.HR_STORAGE_UNITS}.2": 1024,
        f"{cm.HR_STORAGE_SIZE}.2": 8_388_608,  # 8 GiB in 1 KiB units
        f"{cm.HR_STORAGE_USED}.2": ram_used_units,
        f"{cm.HR_STORAGE_TYPE}.3": HR_VIRTUAL,
        f"{cm.HR_STORAGE_UNITS}.3": 1024,
        f"{cm.HR_STORAGE_SIZE}.3": 10_000_000,
        f"{cm.HR_STORAGE_USED}.3": 9_000_000,
    }


@pytest.mark.parametrize("device_type", ["arista_eos", "paloalto_panos", "cato_socket", "linux"])
async def test_host_resources_reads_the_ram_row_times_its_unit(monkeypatch, device_type):
    res = await _poll(monkeypatch, device_type, _up(**_host_resources()))
    assert res["cpu_percent"] == 25.0
    assert len(res[cm.PER_CPU_KEY]) == 4
    assert _memory(res) == (25.0, 2048.0, 8192.0)


@pytest.mark.parametrize("device_type", ["aruba_osswitch", "hp_procurve", "aruba_procurve"])
async def test_aos_switch_cpu_scalar_and_first_module_memory(monkeypatch, device_type):
    rows = _up(
        **{
            f"{HP_CPU}.0": 7,
            f"{HP_MEM_ALLOC}.1": 100 * MB,
            f"{HP_MEM_FREE}.1": 300 * MB,
            f"{HP_MEM_ALLOC}.2": 1 * MB,  # a second stack member
            f"{HP_MEM_FREE}.2": 1 * MB,
        }
    )
    res = await _poll(monkeypatch, device_type, rows)
    assert res["cpu_percent"] == 7.0
    assert _memory(res) == (25.0, 100.0, 400.0)


async def test_a_ups_has_no_cpu_or_memory(monkeypatch):
    res = await _poll(monkeypatch, "apc_ups", _up(**_host_resources()))
    assert res["cpu_percent"] is None
    assert res["memory_percent"] is None


async def test_every_vendor_family_is_covered():
    """A new entry in VENDOR_OID_DEFAULTS gets a reading test above."""
    covered = {
        "cisco_ios",
        "cisco_nxos",
        "cisco_asa",
        "cisco_ftd",
        "juniper",
        "fortinet",
        "arista_eos",
        "paloalto",
        "_fallback",
        "aruba_osswitch",
        "hp_procurve",
        "aruba_procurve",
        "apc_ups",
        "cato_socket",
    }
    assert set(VENDOR_OID_DEFAULTS) == covered


# ── Rows that are not processors or RAM ──────────────────────────────────────


def test_no_ram_row_reads_no_memory_rather_than_another_row():
    rows = {k: v for k, v in _host_resources().items() if not k.endswith(".2")}
    oid_map = VENDOR_OID_DEFAULTS["_fallback"]
    extra = {cm.HR_STORAGE_TYPE: rows, cm.HR_STORAGE_UNITS: rows}
    assert cm.read_memory(oid_map, rows, {}, rows, extra) is None


def test_juniper_without_a_routing_engine_row_reads_no_cpu():
    rows = {f"{cm.JNX_OPERATING_CPU}.1.1.0.0": 0}
    descr = {cm.JNX_OPERATING_DESCR: {f"{cm.JNX_OPERATING_DESCR}.1.1.0.0": "midplane"}}
    assert cm.read_cpu(cm.JNX_OPERATING_CPU, rows, descr) == (None, {})


def test_walk_oid_strips_a_scalar_instance_only():
    assert cm.walk_oid("1.3.6.1.4.1.12356.101.4.1.3.0") == "1.3.6.1.4.1.12356.101.4.1.3"
    assert cm.walk_oid(".1.3.6.1.2.1.25.3.3.1.2") == "1.3.6.1.2.1.25.3.3.1.2"
    assert cm.walk_oid("1.3.6.1.2.1.25.2.3.1.10") == "1.3.6.1.2.1.25.2.3.1.10"


# ── Per-CPU values kept ──────────────────────────────────────────────────────


def test_per_cpu_samples_only_for_several_cpus():
    one = {"host_id": 5, cm.PER_CPU_KEY: {"1": 12.0}}
    two = {"host_id": 5, cm.PER_CPU_KEY: {"1": 12.0, "2": 30.0}}
    assert cm.metric_sample_rows(one) == []
    assert cm.metric_sample_rows(two) == [
        (5, cm.PER_CPU_METRIC, json.dumps({"cpu": "1"}), 12.0),
        (5, cm.PER_CPU_METRIC, json.dumps({"cpu": "2"}), 30.0),
    ]


def test_a_remote_poller_may_send_the_per_cpu_values():
    result, dropped = clean_result(5, {"cpu_percent": 20.0, cm.PER_CPU_KEY: {"1": 10.0, "2": 30.0}})
    assert dropped == 0
    assert result[cm.PER_CPU_KEY] == {"1": 10.0, "2": 30.0}


# ── A chassis with many interfaces ───────────────────────────────────────────


def _interfaces(count: int) -> dict:
    rows: dict = {}
    for idx in range(1, count + 1):
        rows[f"{IF_OPER}.{idx}"] = 1
        rows[f"{IF_ADMIN}.{idx}"] = 1
        rows[f"{IF_NAME}.{idx}"] = f"Ethernet{idx}"
    return rows


async def test_a_chassis_with_more_than_500_interfaces_is_read_whole(monkeypatch):
    """The walks stopped at 500 rows (the walk's default): a bigger chassis
    lost its interfaces past the 500th."""
    res = await _poll(monkeypatch, "cisco_nxos", _up(**_interfaces(1200)))
    assert len(res["if_details"]) == 1200
    assert res["if_up_count"] == 1200
    assert res["poll_status"] == "ok"
    assert res["poll_error"] == ""


async def test_an_interface_table_cut_at_the_cap_is_said_in_the_poll(monkeypatch):
    import netcontrol.routes.monitoring as monitoring

    monkeypatch.setattr(monitoring, "IF_WALK_MAX_ROWS", 50)
    res = await _poll(monkeypatch, "cisco_nxos", _up(**_interfaces(60)))
    assert len(res["if_details"]) == 50
    assert res["poll_status"] == "ok"
    assert res["poll_error"] == monitoring.if_walk_cut_text(50)
