"""An invented vCenter and an invented ESXi host, for tests and previews.

Nothing here was read from a real environment: the names are made up, the
addresses are from the documentation ranges (``192.0.2.0/24``,
``198.51.100.0/24``, ``2001:db8::/32``) and the identifiers are fabricated.

:func:`build_sample_objects` returns the inventory the way the property
collector hands it out: one entry per managed object, with its reference and
its properties keyed by the same paths the collector asks for. A value is
plain data: text, a number, a flag, a :class:`Ref`, a list of them, or a
structure as a dict whose ``"_type"`` is the vendor's type name.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.vsphere.client import Ref

VCENTER_URL = "https://vcenter.example.com"
ESXI_URL = "https://esx-solo.example.com"
SAMPLE_USERNAME = "plexus-reader@vsphere.local"
SAMPLE_PASSWORD = "invented-sample-password"  # nosec B105 - sample data, opens nothing
VCENTER_INSTANCE_UUID = "5b1f0c1e-7a44-4d0e-9b6a-0f3c2d9e8a11"

VCENTER_ABOUT: dict[str, str] = {
    "name": "VMware vCenter Server",
    "fullName": "VMware vCenter Server 8.0.3 build-24022515",
    "vendor": "VMware, Inc.",
    "version": "8.0.3",
    "build": "24022515",
    "apiType": "VirtualCenter",
    "apiVersion": "8.0.3.0",
    "instanceUuid": VCENTER_INSTANCE_UUID,
}

ESXI_ABOUT: dict[str, str] = {
    "name": "VMware ESXi",
    "fullName": "VMware ESXi 8.0.3 build-24022510",
    "vendor": "VMware, Inc.",
    "version": "8.0.3",
    "build": "24022510",
    "apiType": "HostAgent",
    "apiVersion": "8.0.3.0",
}


def _object(ref: Ref, **props: Any) -> dict[str, Any]:
    return {"ref": ref, "props": {name.replace("__", "."): value for name, value in props.items()}}


def _pnic(key: str, device: str, mac: str, speed_mb: int | None) -> dict[str, Any]:
    nic: dict[str, Any] = {"_type": "PhysicalNic", "key": key, "device": device, "mac": mac}
    if speed_mb is not None:
        nic["linkSpeed"] = {"speedMb": speed_mb, "duplex": True}
    return nic


def _vswitch(name: str, ports: int, mtu: int, uplinks: list[str]) -> dict[str, Any]:
    return {
        "_type": "HostVirtualSwitch",
        "name": name,
        "key": f"key-vim.host.VirtualSwitch-{name}",
        "numPorts": ports,
        "mtu": mtu,
        "pnic": uplinks,
    }


def _disk(key: int, gigabytes: int) -> dict[str, Any]:
    return {"_type": "VirtualDisk", "key": key, "capacityInBytes": gigabytes * 2**30}


def _nic(key: int, mac: str, connected: bool) -> dict[str, Any]:
    return {
        "_type": "VirtualVmxnet3",
        "key": key,
        "macAddress": mac,
        "connectable": {"startConnected": True, "connected": connected},
    }


def _guest_nic(device_key: int, addresses: list[tuple[str, int]]) -> dict[str, Any]:
    return {
        "_type": "GuestNicInfo",
        "deviceConfigId": device_key,
        "ipConfig": {"ipAddress": [{"ipAddress": address, "prefixLength": prefix} for address, prefix in addresses]},
    }


def snapshot_tree(name: str, created: str, children: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """One snapshot of a machine as the server describes it, with the
    snapshots taken after it."""
    tree: dict[str, Any] = {"_type": "VirtualMachineSnapshotTree", "name": name, "createTime": created}
    if children:
        tree["childSnapshotList"] = children
    return tree


def _host(
    ref: Ref,
    name: str,
    parent: Ref,
    *,
    uuid: str,
    build: str,
    pnics: list[dict[str, Any]],
    vswitches: list[dict[str, Any]],
    datastores: list[Ref],
    maintenance: bool = False,
) -> dict[str, Any]:
    return _object(
        ref,
        name=name,
        parent=parent,
        overallStatus="green",
        runtime__connectionState="connected",
        runtime__powerState="poweredOn",
        runtime__inMaintenanceMode=maintenance,
        summary__hardware__uuid=uuid,
        summary__hardware__cpuMhz=2400,
        summary__hardware__numCpuCores=16,
        summary__hardware__memorySize=256 * 2**30,
        summary__config__product__name="VMware ESXi",
        summary__config__product__version="8.0.3",
        summary__config__product__build=build,
        summary__quickStats__overallCpuUsage=4200,
        summary__quickStats__overallMemoryUsage=98304,
        config__network__pnic=pnics,
        config__network__vswitch=vswitches,
        datastore=datastores,
    )


def _vm(
    ref: Ref,
    name: str,
    *,
    uuid: str,
    host: Ref | None,
    pool: Ref,
    power: str = "poweredOn",
    tools: bool = True,
    template: bool = False,
    disks: list[int],
    nics: list[dict[str, Any]],
    guest_nics: list[dict[str, Any]] | None = None,
    ip_address: str = "",
    datastores: list[Ref],
    snapshots: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "name": name,
        "overallStatus": "green",
        "runtime.powerState": power,
        "runtime.connectionState": "connected",
        "resourcePool": pool,
        "config.instanceUuid": uuid,
        "config.template": template,
        "config.guestFullName": "Ubuntu Linux (64-bit)",
        "config.hardware.numCPU": 4,
        "config.hardware.memoryMB": 8192,
        "config.hardware.device": [_disk(2000 + index, size) for index, size in enumerate(disks)] + nics,
        "guest.toolsRunningStatus": "guestToolsRunning" if tools else "guestToolsNotRunning",
        "summary.quickStats.overallCpuUsage": 350,
        "summary.quickStats.guestMemoryUsage": 2048,
        "summary.quickStats.hostMemoryUsage": 6144,
        "summary.storage.committed": 30 * 2**30,
        "summary.storage.uncommitted": 10 * 2**30,
        "datastore": datastores,
    }
    if snapshots:
        # A machine without snapshots has no such property at all.
        props["snapshot"] = {"_type": "VirtualMachineSnapshotInfo", "rootSnapshotList": snapshots}
    if host is not None:
        props["runtime.host"] = host
    if ip_address:
        props["guest.ipAddress"] = ip_address
    if guest_nics:
        props["guest.net"] = guest_nics
    return {"ref": ref, "props": props}


# vCenter references.
DATACENTER = Ref("Datacenter", "datacenter-2")
ROOT_FOLDER = Ref("Folder", "group-d1")
HOST_FOLDER = Ref("Folder", "group-h4")
VM_FOLDER = Ref("Folder", "group-v3")
DATASTORE_FOLDER = Ref("Folder", "group-s5")
NETWORK_FOLDER = Ref("Folder", "group-n6")
CLUSTER = Ref("ClusterComputeResource", "domain-c10")
STANDALONE = Ref("ComputeResource", "domain-s30")
CLUSTER_POOL = Ref("ResourcePool", "resgroup-11")
STANDALONE_POOL = Ref("ResourcePool", "resgroup-31")
HOST_A = Ref("HostSystem", "host-21")
HOST_B = Ref("HostSystem", "host-22")
HOST_LAB = Ref("HostSystem", "host-32")
DATASTORE_A = Ref("Datastore", "datastore-41")
DATASTORE_B = Ref("Datastore", "datastore-42")
DVS = Ref("VmwareDistributedVirtualSwitch", "dvs-51")
VM_WEB = Ref("VirtualMachine", "vm-101")
VM_DB = Ref("VirtualMachine", "vm-102")
VM_OFF = Ref("VirtualMachine", "vm-103")
VM_TEMPLATE = Ref("VirtualMachine", "vm-104")
VM_LAB = Ref("VirtualMachine", "vm-105")


def _vcenter_objects() -> list[dict[str, Any]]:
    return [
        _object(DATACENTER, name="dc-east", overallStatus="green", parent=ROOT_FOLDER),
        _object(ROOT_FOLDER, name="Datacenters"),
        _object(HOST_FOLDER, name="host", parent=DATACENTER),
        _object(VM_FOLDER, name="vm", parent=DATACENTER),
        _object(DATASTORE_FOLDER, name="datastore", parent=DATACENTER),
        _object(NETWORK_FOLDER, name="network", parent=DATACENTER),
        _object(CLUSTER, name="prod-cluster", parent=HOST_FOLDER, overallStatus="yellow", host=[HOST_A, HOST_B]),
        _object(
            STANDALONE, name="esx-lab-01.example.com", parent=HOST_FOLDER, overallStatus="green", host=[HOST_LAB]
        ),
        _object(CLUSTER_POOL, name="Resources", owner=CLUSTER),
        _object(STANDALONE_POOL, name="Resources", owner=STANDALONE),
        _host(
            HOST_A,
            "esx-prod-01.example.com",
            CLUSTER,
            uuid="4c4c4544-0031-4a10-8052-b4c04f4d3101",
            build="24022510",
            pnics=[
                _pnic("key-vim.host.PhysicalNic-vmnic0", "vmnic0", "02:00:5e:10:00:01", 10000),
                _pnic("key-vim.host.PhysicalNic-vmnic1", "vmnic1", "02:00:5e:10:00:02", None),
            ],
            vswitches=[_vswitch("vSwitch0", 128, 1500, ["key-vim.host.PhysicalNic-vmnic0"])],
            datastores=[DATASTORE_A, DATASTORE_B],
        ),
        _host(
            HOST_B,
            "esx-prod-02.example.com",
            CLUSTER,
            uuid="4c4c4544-0031-4a10-8052-b4c04f4d3102",
            build="24022510",
            pnics=[_pnic("key-vim.host.PhysicalNic-vmnic0", "vmnic0", "02:00:5e:10:00:11", 10000)],
            vswitches=[
                _vswitch(
                    "vSwitch0",
                    128,
                    9000,
                    ["key-vim.host.PhysicalNic-vmnic0", "key-vim.host.PhysicalNic-vmnic1"],
                )
            ],
            datastores=[DATASTORE_A, DATASTORE_B],
            maintenance=True,
        ),
        _host(
            HOST_LAB,
            "esx-lab-01.example.com",
            STANDALONE,
            uuid="4c4c4544-0031-4a10-8052-b4c04f4d3103",
            build="23305546",
            pnics=[_pnic("key-vim.host.PhysicalNic-vmnic0", "vmnic0", "02:00:5e:10:00:21", 1000)],
            vswitches=[_vswitch("vSwitch0", 64, 1500, ["key-vim.host.PhysicalNic-vmnic0"])],
            datastores=[DATASTORE_B],
        ),
        _vm(
            VM_WEB,
            "web-01",
            uuid="50210a11-1111-4aaa-8aaa-000000000101",
            host=HOST_A,
            pool=CLUSTER_POOL,
            disks=[40, 100],
            nics=[_nic(4000, "02:00:5e:20:01:01", True), _nic(4001, "02:00:5e:20:01:02", False)],
            guest_nics=[_guest_nic(4000, [("192.0.2.21", 24), ("2001:db8:10::21", 64)])],
            ip_address="192.0.2.21",
            datastores=[DATASTORE_A],
        ),
        _vm(
            VM_DB,
            "db-01",
            uuid="50210a11-1111-4aaa-8aaa-000000000102",
            host=HOST_B,
            pool=CLUSTER_POOL,
            disks=[200],
            nics=[_nic(4000, "02:00:5e:20:02:01", True)],
            guest_nics=[_guest_nic(4000, [("192.0.2.22", 24)])],
            ip_address="192.0.2.22",
            datastores=[DATASTORE_A],
        ),
        # Powered off and on no host: placed in the cluster by its resource pool.
        _vm(
            VM_OFF,
            "batch-01",
            uuid="50210a11-1111-4aaa-8aaa-000000000103",
            host=None,
            pool=CLUSTER_POOL,
            power="poweredOff",
            tools=False,
            disks=[60],
            nics=[_nic(4000, "02:00:5e:20:03:01", True)],
            datastores=[DATASTORE_B],
        ),
        _vm(
            VM_TEMPLATE,
            "ubuntu-template",
            uuid="50210a11-1111-4aaa-8aaa-000000000104",
            host=HOST_A,
            pool=CLUSTER_POOL,
            power="poweredOff",
            tools=False,
            template=True,
            disks=[20],
            nics=[_nic(4000, "02:00:5e:20:04:01", False)],
            datastores=[DATASTORE_A],
        ),
        # Running without its tools: the addresses it last reported do not count.
        _vm(
            VM_LAB,
            "lab-01",
            uuid="50210a11-1111-4aaa-8aaa-000000000105",
            host=HOST_LAB,
            pool=STANDALONE_POOL,
            tools=False,
            disks=[30],
            nics=[_nic(4000, "02:00:5e:20:05:01", True)],
            guest_nics=[_guest_nic(4000, [("198.51.100.5", 24)])],
            ip_address="198.51.100.5",
            datastores=[DATASTORE_B],
        ),
        _object(
            DATASTORE_A,
            name="ds-prod-ssd",
            parent=DATASTORE_FOLDER,
            overallStatus="green",
            summary__type="VMFS",
            summary__capacity=4 * 2**40,
            summary__freeSpace=3 * 2**39,
            summary__accessible=True,
        ),
        _object(
            DATASTORE_B,
            name="ds-shared-nfs",
            parent=DATASTORE_FOLDER,
            overallStatus="green",
            summary__type="NFS",
            summary__capacity=8 * 2**40,
            summary__freeSpace=5 * 2**40,
            summary__accessible=True,
        ),
        _object(
            DVS,
            name="dvs-prod",
            parent=NETWORK_FOLDER,
            overallStatus="green",
            uuid="50 21 0a 11 22 33 44 55-66 77 88 99 aa bb cc dd",
            summary__numPorts=256,
            summary__hostMember=[HOST_A, HOST_B],
        ),
    ]


# ESXi references (a host on its own names them this way).
ESXI_DATACENTER = Ref("Datacenter", "ha-datacenter")
ESXI_ROOT_FOLDER = Ref("Folder", "ha-folder-root")
ESXI_HOST_FOLDER = Ref("Folder", "ha-folder-host")
ESXI_DATASTORE_FOLDER = Ref("Folder", "ha-folder-datastore")
ESXI_COMPUTE = Ref("ComputeResource", "ha-compute-res")
ESXI_POOL = Ref("ResourcePool", "ha-root-pool")
ESXI_HOST = Ref("HostSystem", "ha-host")
ESXI_DATASTORE = Ref("Datastore", "65f0c0de-0a1b2c3d-4e5f-020000000001")
ESXI_VM_ONE = Ref("VirtualMachine", "1")
ESXI_VM_TWO = Ref("VirtualMachine", "2")


def _esxi_objects() -> list[dict[str, Any]]:
    return [
        _object(ESXI_DATACENTER, name="ha-datacenter", overallStatus="green", parent=ESXI_ROOT_FOLDER),
        _object(ESXI_ROOT_FOLDER, name="ha-folder-root"),
        _object(ESXI_HOST_FOLDER, name="host", parent=ESXI_DATACENTER),
        _object(ESXI_DATASTORE_FOLDER, name="datastore", parent=ESXI_DATACENTER),
        _object(
            ESXI_COMPUTE,
            name="esx-solo.example.com",
            parent=ESXI_HOST_FOLDER,
            overallStatus="green",
            host=[ESXI_HOST],
        ),
        _object(ESXI_POOL, name="Resources", owner=ESXI_COMPUTE),
        _host(
            ESXI_HOST,
            "esx-solo.example.com",
            ESXI_COMPUTE,
            uuid="4c4c4544-0031-4a10-8052-b4c04f4d3201",
            build="24022510",
            pnics=[_pnic("key-vim.host.PhysicalNic-vmnic0", "vmnic0", "02:00:5e:30:00:01", 1000)],
            vswitches=[_vswitch("vSwitch0", 64, 1500, ["key-vim.host.PhysicalNic-vmnic0"])],
            datastores=[ESXI_DATASTORE],
        ),
        _vm(
            ESXI_VM_ONE,
            "backup-01",
            uuid="52aa0b22-2222-4bbb-8bbb-000000000201",
            host=ESXI_HOST,
            pool=ESXI_POOL,
            disks=[500],
            nics=[_nic(4000, "02:00:5e:40:01:01", True)],
            guest_nics=[_guest_nic(4000, [("198.51.100.31", 24)])],
            ip_address="198.51.100.31",
            datastores=[ESXI_DATASTORE],
        ),
        _vm(
            ESXI_VM_TWO,
            "test-01",
            uuid="52aa0b22-2222-4bbb-8bbb-000000000202",
            host=ESXI_HOST,
            pool=ESXI_POOL,
            power="poweredOff",
            tools=False,
            disks=[16],
            nics=[_nic(4000, "02:00:5e:40:02:01", True)],
            datastores=[ESXI_DATASTORE],
        ),
        _object(
            ESXI_DATASTORE,
            name="datastore1",
            parent=ESXI_DATASTORE_FOLDER,
            overallStatus="green",
            summary__type="VMFS",
            summary__capacity=2**40,
            summary__freeSpace=2**39,
            summary__accessible=True,
        ),
    ]


def build_sample_objects(kind: str = "vcenter") -> list[dict[str, Any]]:
    """The managed objects of the invented vCenter (``"vcenter"``) or of
    the invented ESXi host (``"esxi"``), each ``{"ref", "props"}``. A fresh
    copy every call, so a test can change it."""
    return _esxi_objects() if kind == "esxi" else _vcenter_objects()


def sample_about(kind: str = "vcenter") -> dict[str, str]:
    """What the invented server says about itself."""
    return dict(ESXI_ABOUT if kind == "esxi" else VCENTER_ABOUT)


def build_sample_raw(kind: str = "vcenter") -> dict[str, Any]:
    """What a complete collection of the invented vCenter (or ESXi host)
    returns: the collector's result, built from the objects above with no
    server asked."""
    # Imported here: the collector is not needed to describe the objects.
    from netcontrol.integrations.vsphere.collector import result_from_objects
    from netcontrol.integrations.vsphere.perf import apply_values

    raw = result_from_objects(sample_about(kind), build_sample_objects(kind))
    apply_values(raw, sample_performance(kind))
    return raw


# The counters the invented server lists (``perfManager.perfCounter``): the
# three the collection wants among others it must not pick.
def _counter(key: int, group: str, name: str, rollup: str, stats: str, unit: str) -> dict[str, Any]:
    return {
        "_type": "PerfCounterInfo",
        "key": key,
        "nameInfo": {"label": name, "summary": name, "key": name},
        "groupInfo": {"label": group, "summary": group, "key": group},
        "unitInfo": {"label": unit, "summary": unit, "key": unit},
        "rollupType": rollup,
        "statsType": stats,
    }


LATENCY_COUNTER = 133
NET_IN_COUNTER = 148
NET_OUT_COUNTER = 149
PERF_COUNTERS: list[dict[str, Any]] = [
    _counter(2, "cpu", "usage", "average", "rate", "percent"),
    _counter(125, "disk", "usage", "average", "rate", "kiloBytesPerSecond"),
    # The same name with another rollup: not the wanted one.
    _counter(132, "disk", "maxTotalLatency", "average", "absolute", "millisecond"),
    _counter(LATENCY_COUNTER, "disk", "maxTotalLatency", "latest", "absolute", "millisecond"),
    _counter(143, "net", "usage", "average", "rate", "kiloBytesPerSecond"),
    _counter(NET_IN_COUNTER, "net", "received", "average", "rate", "kiloBytesPerSecond"),
    _counter(NET_OUT_COUNTER, "net", "transmitted", "average", "rate", "kiloBytesPerSecond"),
]
PERF_REFRESH_SECONDS = 20
PERF_SAMPLE_TIME = "2026-01-10T12:00:20Z"


def sample_perf_readings(kind: str = "vcenter") -> dict[str, dict[int, int]]:
    """What the invented server's performance manager reads now, by object
    and counter number: milliseconds, and kilobytes per second. Only a
    connected host and a running machine have readings."""
    hosts = [ESXI_HOST] if kind == "esxi" else [HOST_A, HOST_B, HOST_LAB]
    machines = [ESXI_VM_ONE] if kind == "esxi" else [VM_WEB, VM_DB, VM_LAB]
    readings: dict[str, dict[int, int]] = {}
    for index, ref in enumerate(hosts):
        readings[ref.key] = {LATENCY_COUNTER: 4 + index, NET_IN_COUNTER: 2000 + 100 * index, NET_OUT_COUNTER: 1500}
    for index, ref in enumerate(machines):
        readings[ref.key] = {LATENCY_COUNTER: 2 + index, NET_IN_COUNTER: 300 + 10 * index, NET_OUT_COUNTER: 120}
    return readings


def sample_performance(kind: str = "vcenter") -> dict[str, dict[str, float]]:
    """The same readings as ``perf.collect_performance`` would put them on
    the records: milliseconds and bits per second."""
    return {
        ref: {
            "disk_latency_ms": float(values[LATENCY_COUNTER]),
            "net_in_bps": float(values[NET_IN_COUNTER] * 8 * 1024),
            "net_out_bps": float(values[NET_OUT_COUNTER] * 8 * 1024),
        }
        for ref, values in sample_perf_readings(kind).items()
    }
