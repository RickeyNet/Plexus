"""Read the inventory of a vCenter or of one ESXi host.

One pass opens a container view over the whole inventory and reads it in
parts, one object type at a time, through the property collector:

  ``datacenters``           data centers
  ``folders``               the folders between a data center and its contents
  ``clusters``              clusters and standalone compute resources
  ``resource_pools``        which cluster owns each resource pool
  ``hosts``                 hosts, their physical adapters and standard switches
  ``virtual_machines``      virtual machines (templates are left out)
  ``datastores``            datastores
  ``distributed_switches``  distributed virtual switches

Each part asks only for the properties named in :data:`SECTIONS`, is read in
pages (``RetrievePropertiesEx`` then ``ContinueRetrievePropertiesEx`` until
the server gives no token, also after a short page) and fails on its own: a
part that cannot be read is reported with its error and the others are still
read and returned. What a failed part would have said is unknown, never
"none": its lists are marked incomplete in ``complete_lists`` so nothing
downstream takes the gap for a removal.

Things that are told apart:

- a session that expired: the pass logs in again, opens a new view (the old
  one ended with the session) and reads the interrupted part from its first
  page. A continuation token is never sent twice;
- a right the account lacks: for one property of one object it is listed
  under the part's ``refused`` and the rest of the object is kept; for a
  whole part it is that part's error;
- a server that cannot be reached, a certificate or the credentials refused:
  the pass stops, keeping the parts already read.

The result holds only the named values, reduced to plain data. Managed
object references are opaque strings (``"HostSystem:host-12"``) that mean
something only to this server.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any, NamedTuple

from netcontrol.integrations.vsphere.client import (
    API_TYPE_VCENTER,
    Ref,
    VsphereApiError,
    VsphereClient,
    as_list,
)

SCHEMA = "plexus.vsphere.inventory/1"

# The design's first page size; a short page still continues while a token
# is returned.
DEFAULT_PAGE_SIZE = 100
# A part larger than this is abandoned (and its token cancelled): no real
# inventory is this large, so the server is not answering as documented.
MAX_OBJECTS_PER_SECTION = 200_000
# How many times one pass logs in again after its session expired.
MAX_RELOGINS = 2

_TOOLS_RUNNING = "guestToolsRunning"
_POWERED_ON = "poweredOn"
_MAC_RE = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")
_COMPUTE_TYPES = ("ClusterComputeResource", "ComputeResource")
# The subtypes a part's type also matches, where the inventory has any.
_SUBTYPES = {
    "ComputeResource": _COMPUTE_TYPES,
    "DistributedVirtualSwitch": ("DistributedVirtualSwitch", "VmwareDistributedVirtualSwitch"),
}
_MAX_ERROR_CHARS = 300
_MAX_PARENT_DEPTH = 64


class Section(NamedTuple):
    """One part of the pass: the object type read and the properties kept."""

    key: str
    type: str
    paths: tuple[str, ...]


# The types the container view holds. A type also matches its subtypes; the
# cluster type is named beside its base type as the design does.
VIEW_TYPES = [
    "Datacenter",
    "Folder",
    "ClusterComputeResource",
    "ComputeResource",
    "ResourcePool",
    "HostSystem",
    "VirtualMachine",
    "Datastore",
    "DistributedVirtualSwitch",
]

SECTIONS: tuple[Section, ...] = (
    Section("datacenters", "Datacenter", ("name", "overallStatus")),
    Section("folders", "Folder", ("parent",)),
    Section("clusters", "ComputeResource", ("name", "parent", "overallStatus", "host")),
    Section("resource_pools", "ResourcePool", ("owner",)),
    Section(
        "hosts",
        "HostSystem",
        (
            "name",
            "parent",
            "overallStatus",
            "runtime.connectionState",
            "runtime.powerState",
            "runtime.inMaintenanceMode",
            "summary.hardware.uuid",
            "summary.hardware.cpuMhz",
            "summary.hardware.numCpuCores",
            "summary.hardware.memorySize",
            "summary.config.product.name",
            "summary.config.product.version",
            "summary.config.product.build",
            "summary.quickStats.overallCpuUsage",
            "summary.quickStats.overallMemoryUsage",
            "config.network.pnic",
            "config.network.vswitch",
            "datastore",
        ),
    ),
    Section(
        "virtual_machines",
        "VirtualMachine",
        (
            "name",
            "overallStatus",
            "runtime.host",
            "runtime.powerState",
            "runtime.connectionState",
            "resourcePool",
            "config.instanceUuid",
            "config.template",
            "config.guestFullName",
            "config.hardware.numCPU",
            "config.hardware.memoryMB",
            "config.hardware.device",
            "guest.toolsRunningStatus",
            "guest.ipAddress",
            "guest.net",
            "summary.quickStats.overallCpuUsage",
            "summary.quickStats.guestMemoryUsage",
            "summary.quickStats.hostMemoryUsage",
            "summary.storage.committed",
            "summary.storage.uncommitted",
            "snapshot",
            "datastore",
        ),
    ),
    Section(
        "datastores",
        "Datastore",
        ("name", "parent", "overallStatus", "summary.type", "summary.capacity", "summary.freeSpace", "summary.accessible"),
    ),
    Section(
        "distributed_switches",
        "DistributedVirtualSwitch",
        ("name", "parent", "overallStatus", "uuid", "summary.numPorts", "summary.hostMember"),
    ),
)

# The parts each returned list is built from. A list is complete only when
# all of them were read; ``folders`` only places things in a data center, so
# its loss leaves the lists complete with ``datacenter`` unset.
LIST_SECTIONS: dict[str, tuple[str, ...]] = {
    "datacenters": ("datacenters",),
    "clusters": ("clusters",),
    "hosts": ("hosts",),
    "virtual_machines": ("virtual_machines",),
    "datastores": ("datastores",),
    "virtual_switches": ("hosts", "distributed_switches"),
}


class _Object(NamedTuple):
    """One object of a page: its reference, the properties that came back
    and the fault name of each property that was refused."""

    ref: Ref
    props: dict[str, Any]
    missing: dict[str, str]


# ── tolerant readers ─────────────────────────────────────────────────────────
# A value nested in a structure has no declared type in the answer, so a
# number or a flag may arrive as text.


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip() in ("true", "false"):
        return value.strip() == "true"
    return None


def _ref(value: Any) -> str | None:
    return value.key if isinstance(value, Ref) else None


def _refs(value: Any) -> list[str]:
    return [item.key for item in as_list(value) if isinstance(item, Ref)]


def _mac(value: Any) -> str | None:
    text = (_text(value) or "").lower().replace("-", ":")
    return text if _MAC_RE.match(text) else None


def _cidr(address: Any, prefix: Any) -> str | None:
    """``address/prefix`` as a checked CIDR, or ``None``."""
    text = _text(address)
    length = _int(prefix)
    if text is None or length is None:
        return None
    try:
        return ipaddress.ip_interface(f"{text}/{length}").with_prefixlen
    except ValueError:
        return None


def _megabytes(value: Any) -> int | None:
    size = _int(value)
    return size // 2**20 if size is not None and size >= 0 else None


def _cpu_capacity(props: dict[str, Any]) -> int | None:
    """What a host's processors give together, in MHz: the speed of one
    core times the cores. ``None`` when either was not read."""
    speed, cores = _int(props.get("summary.hardware.cpuMhz")), _int(props.get("summary.hardware.numCpuCores"))
    if speed is None or cores is None or speed <= 0 or cores <= 0:
        return None
    return speed * cores


# A snapshot tree deeper or wider than this is cut: no machine has so many.
_MAX_SNAPSHOTS = 500


def _snapshots(item: _Object) -> list[dict[str, Any]] | None:
    """Every snapshot of a machine, ``{"name", "created"}`` (the creation
    time as the server gave it), parents before children. ``[]``: it has
    none (the property is then not returned at all). ``None``: the account
    may not read them, which is not "none"."""
    if "snapshot" in item.missing:
        return None
    info = item.props.get("snapshot")
    found: list[dict[str, Any]] = []
    queue = as_list(info.get("rootSnapshotList")) if isinstance(info, dict) else []
    while queue and len(found) < _MAX_SNAPSHOTS:
        tree = queue.pop(0)
        if not isinstance(tree, dict):
            continue
        found.append({"name": _text(tree.get("name")), "created": _text(tree.get("createTime"))})
        queue.extend(as_list(tree.get("childSnapshotList")))
    return found


# ── one page, one part ───────────────────────────────────────────────────────


def _parse_object(item: Any) -> _Object | None:
    if not isinstance(item, dict) or not isinstance(item.get("obj"), Ref):
        return None
    props = {
        str(entry["name"]): entry.get("val")
        for entry in as_list(item.get("propSet"))
        if isinstance(entry, dict) and entry.get("name")
    }
    missing: dict[str, str] = {}
    for entry in as_list(item.get("missingSet")):
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        fault = entry.get("fault")
        inner = fault.get("fault") if isinstance(fault, dict) else None
        missing[str(entry["path"])] = str(inner.get("_type") or "") if isinstance(inner, dict) else ""
    return _Object(item["obj"], props, missing)


def _filter_spec(view: Ref, section: Section) -> dict[str, Any]:
    """The property filter of one part: start at the view, skip it, follow
    its ``view`` references, and of the objects of the part's type keep only
    the named properties."""
    return {
        "propSet": {"type": section.type, "all": False, "pathSet": list(section.paths)},
        "objectSet": {
            "obj": view,
            "skip": True,
            "selectSet": {
                "@xsi:type": "TraversalSpec",
                "name": "view",
                "type": "ContainerView",
                "path": "view",
                "skip": False,
            },
        },
    }


class _Pass:
    """The session state of one pass: the view, and how often it logged in
    again."""

    def __init__(self, client: VsphereClient, page_size: int) -> None:
        self.client = client
        self.page_size = max(1, int(page_size))
        self.view: Ref | None = None
        self.relogins = 0

    async def _open_view(self) -> Ref:
        content = self.client.content
        view = await self.client.call(
            "CreateContainerView",
            content["viewManager"],
            {"container": content["rootFolder"], "type": VIEW_TYPES, "recursive": True},
        )
        if not isinstance(view, Ref):
            raise VsphereApiError("The vSphere server did not open a view of its inventory")
        self.view = view
        return view

    async def _pages(self, section: Section) -> tuple[list[_Object], int]:
        """Every object of one part, and the number of pages it took."""
        view = self.view or await self._open_view()
        collector = self.client.content["propertyCollector"]
        found: dict[str, _Object] = {}
        pages = 0
        result = await self.client.call(
            "RetrievePropertiesEx",
            collector,
            {"specSet": _filter_spec(view, section), "options": {"maxObjects": self.page_size}},
        )
        while True:
            pages += 1
            token = ""
            if isinstance(result, dict):
                for item in as_list(result.get("objects")):
                    parsed = _parse_object(item)
                    if parsed is not None:
                        # A base type and its subtype can both return an object.
                        found.setdefault(parsed.ref.key, parsed)
                token = _text(result.get("token")) or ""
            if not token:
                return list(found.values()), pages
            if len(found) > MAX_OBJECTS_PER_SECTION:
                # Abandoned with a token not yet used: release it.
                try:
                    await self.client.call("CancelRetrievePropertiesEx", collector, {"token": token}, retry=False)
                except VsphereApiError:
                    pass
                raise VsphereApiError(f"More than {MAX_OBJECTS_PER_SECTION} objects were returned for {section.key}")
            # A token is used once: a call that failed may have consumed it,
            # so it is never sent again.
            result = await self.client.call("ContinueRetrievePropertiesEx", collector, {"token": token}, retry=False)

    async def read(self, section: Section) -> tuple[list[_Object], int]:
        """One part. When the session expired, log in again and read the
        part from its first page on a new view; a second expiry in the same
        part is the part's error."""
        try:
            return await self._pages(section)
        except VsphereApiError as exc:
            if not exc.not_authenticated or self.relogins >= MAX_RELOGINS:
                raise
        self.relogins += 1
        self.view = None  # it ended with the session
        await self.client.login()
        return await self._pages(section)

    async def close_view(self) -> None:
        if self.view is None:
            return
        view, self.view = self.view, None
        try:
            await self.client.call("DestroyView", view, retry=False)
        except VsphereApiError:
            pass


def _section_error(exc: VsphereApiError) -> str:
    text = str(exc)
    if exc.detail and exc.detail not in text:
        text = f"{text}: {exc.detail}"
    return text[:_MAX_ERROR_CHARS]


async def collect_vsphere(client: VsphereClient, *, page_size: int = DEFAULT_PAGE_SIZE) -> dict[str, Any]:
    """One full read of the inventory behind ``client``.

    Identifies the server and logs in when the client has not yet done so;
    that step raises :class:`VsphereApiError` (nothing can be read without
    it). After it nothing raises: each part reports its own outcome under
    ``sections`` (``complete``, ``objects``, ``pages``, ``skipped``,
    ``error``, ``refused``), ``errors`` lists the failures as sentences, and
    ``complete_lists`` says which returned lists hold everything. The view
    is destroyed at the end, also after a failure; the caller closes the
    client, which logs out.
    """
    if not client.content:
        await client.connect()
    run = _Pass(client, page_size)
    read: dict[str, list[_Object]] = {}
    sections: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    stopped = ""
    try:
        for section in SECTIONS:
            status = _new_status()
            sections[section.key] = status
            if stopped:
                status["error"] = f"not read: {stopped}"
                continue
            try:
                objects, pages = await run.read(section)
            except VsphereApiError as exc:
                status["error"] = _section_error(exc)
                errors.append(f"{section.key}: {status['error']}")
                if exc.stop:
                    stopped = status["error"]
                continue
            read[section.key] = objects
            status.update(complete=True, objects=len(objects), pages=pages)
            status["refused"] = [
                {"object": item.ref.key, "property": path, "fault": fault}
                for item in objects
                for path, fault in sorted(item.missing.items())
            ]
    finally:
        await run.close_view()

    return _result(client.about, read, sections, errors, {**client.stats, "relogins": run.relogins})


# What a test of a source reads: only the names, of every host and of every
# virtual machine (templates too), page by page.
ACCESS_SECTIONS: tuple[Section, ...] = (
    Section("hosts", "HostSystem", ("name",)),
    Section("virtual_machines", "VirtualMachine", ("name",)),
)


async def check_access(client: VsphereClient, *, page_size: int = DEFAULT_PAGE_SIZE) -> dict[str, int]:
    """Whether the account can read the inventory: how many hosts and
    virtual machines (templates included) it sees, read by name only and
    through every page. Signing in proves nothing about that, so a test of
    a source asks. Any failure raises :class:`VsphereApiError`; the view is
    destroyed either way and the caller closes the client."""
    if not client.content:
        await client.connect()
    run = _Pass(client, page_size)
    seen: dict[str, int] = {}
    try:
        for section in ACCESS_SECTIONS:
            objects, _pages = await run.read(section)
            seen[section.key] = len(objects)
    finally:
        await run.close_view()
    return seen


def _new_status() -> dict[str, Any]:
    return {"complete": False, "objects": 0, "pages": 0, "skipped": 0, "error": "", "refused": []}


def _result(
    about: dict[str, str],
    read: dict[str, list[_Object]],
    sections: dict[str, dict[str, Any]],
    errors: list[str],
    stats: dict[str, int],
) -> dict[str, Any]:
    """What a pass returns, from the parts it read and their outcomes."""
    lists = build_inventory(read)
    templates = lists.pop("_templates")
    sections["virtual_machines"]["skipped"] = templates
    complete_lists = {
        name: all(sections[key]["complete"] for key in keys) for name, keys in LIST_SECTIONS.items()
    }
    # A refused switch list hides entire standard switches even when every host was read.
    if any(entry["property"] == "config.network.vswitch" for entry in sections["hosts"]["refused"]):
        complete_lists["virtual_switches"] = False
    return {
        "schema": SCHEMA,
        "source": {
            "kind": "vcenter" if about.get("apiType") == API_TYPE_VCENTER else "esxi",
            "api_type": about.get("apiType", ""),
            "instance_uuid": about.get("instanceUuid", ""),
            "name": about.get("name", ""),
            "version": about.get("version", ""),
            "build": about.get("build", ""),
            "api_version": about.get("apiVersion", ""),
        },
        **lists,
        "sections": sections,
        "complete_lists": complete_lists,
        "complete": all(status["complete"] for status in sections.values()),
        "errors": errors,
        "stats": stats,
    }


def result_from_objects(about: dict[str, str], objects: list[dict[str, Any]]) -> dict[str, Any]:
    """What a complete pass over ``objects`` (each ``{"ref", "props"}``, as
    ``sample.build_sample_objects`` gives them) would return, with no server
    asked: the sample data of a source."""
    read: dict[str, list[_Object]] = {}
    sections: dict[str, dict[str, Any]] = {}
    for section in SECTIONS:
        # A type also matches its subtypes: a cluster is a compute resource.
        types = _SUBTYPES.get(section.type, (section.type,))
        found = [
            _Object(item["ref"], {path: item["props"][path] for path in section.paths if path in item["props"]}, {})
            for item in objects
            if item["ref"].type in types
        ]
        read[section.key] = found
        sections[section.key] = {**_new_status(), "complete": True, "objects": len(found), "pages": 1 if found else 0}
    return _result(about, read, sections, [], {"requests": 0, "retries": 0, "logins": 0, "relogins": 0})


# ── objects -> records ───────────────────────────────────────────────────────


def _guest_addresses(props: dict[str, Any]) -> dict[int, list[str]]:
    """The addresses the guest reports, by the key of the virtual adapter
    they are on. Entries that do not name an adapter are left out."""
    by_device: dict[int, list[str]] = {}
    for net in as_list(props.get("guest.net")):
        if not isinstance(net, dict):
            continue
        key = _int(net.get("deviceConfigId"))
        config = net.get("ipConfig")
        if key is None or not isinstance(config, dict):
            continue
        for entry in as_list(config.get("ipAddress")):
            if not isinstance(entry, dict):
                continue
            cidr = _cidr(entry.get("ipAddress"), entry.get("prefixLength"))
            if cidr and cidr not in by_device.setdefault(key, []):
                by_device[key].append(cidr)
    return by_device


def _vm_hardware(props: dict[str, Any], running: bool, addresses: dict[int, list[str]]) -> tuple[Any, Any]:
    """``(disk_bytes, nics)`` from the device list; both ``None`` when the
    list did not come back. The capacity is the sum over the current disks,
    and unknown when one of them gives none."""
    devices = props.get("config.hardware.device")
    if not isinstance(devices, list):
        return None, None
    disk_bytes: int | None = 0
    nics: list[dict[str, Any]] = []
    for device in devices:
        if not isinstance(device, dict):
            continue
        if device.get("_type") == "VirtualDisk":
            capacity = _int(device.get("capacityInBytes"))
            if capacity is None:
                kilobytes = _int(device.get("capacityInKB"))
                capacity = kilobytes * 1024 if kilobytes is not None else None
            disk_bytes = None if capacity is None or disk_bytes is None else disk_bytes + capacity
        elif "macAddress" in device:
            key = _int(device.get("key"))
            connectable = device.get("connectable")
            nics.append(
                {
                    "key": key,
                    "mac": _mac(device.get("macAddress")),
                    # Whether the adapter is attached is only observed on a running machine.
                    "connected": _bool(connectable.get("connected"))
                    if running and isinstance(connectable, dict)
                    else None,
                    "addresses": list(addresses.get(key, [])) if key is not None else [],
                }
            )
    return disk_bytes, nics


def build_inventory(read: dict[str, list[_Object]]) -> dict[str, Any]:
    """The returned lists, from the parts that were read. A part that is
    absent from ``read`` (it failed) leaves its lists empty and the joins
    that needed it unset; it never turns into a zero or an empty value on
    another record."""
    parents: dict[str, Ref] = {}
    for key in ("folders", "clusters", "hosts", "datastores", "distributed_switches"):
        for item in read.get(key, []):
            parent = item.props.get("parent")
            if isinstance(parent, Ref):
                parents[item.ref.key] = parent

    def datacenter_of(ref_key: str | None) -> str | None:
        current = parents.get(ref_key or "")
        for _ in range(_MAX_PARENT_DEPTH):
            if current is None:
                return None
            if current.type == "Datacenter":
                return current.key
            current = parents.get(current.key)
        return None

    datacenters = [
        {"ref": item.ref.key, "name": _text(item.props.get("name")), "status": _text(item.props.get("overallStatus"))}
        for item in read.get("datacenters", [])
    ]

    clusters: list[dict[str, Any]] = []
    host_cluster: dict[str, str] = {}
    for item in read.get("clusters", []):
        members = _refs(item.props.get("host"))
        for member in members:
            host_cluster.setdefault(member, item.ref.key)
        clusters.append(
            {
                "ref": item.ref.key,
                "name": _text(item.props.get("name")),
                # A compute resource that is not a cluster holds one host.
                "standalone": item.ref.type != "ClusterComputeResource",
                "status": _text(item.props.get("overallStatus")),
                "datacenter": datacenter_of(item.ref.key),
                "hosts": members,
            }
        )

    pool_owner = {
        item.ref.key: owner.key
        for item in read.get("resource_pools", [])
        if isinstance(owner := item.props.get("owner"), Ref)
    }

    hosts: list[dict[str, Any]] = []
    switches: list[dict[str, Any]] = []
    for item in read.get("hosts", []):
        props = item.props
        parent = props.get("parent")
        cluster = host_cluster.get(item.ref.key)
        if cluster is None and isinstance(parent, Ref) and parent.type in _COMPUTE_TYPES:
            cluster = parent.key
            host_cluster[item.ref.key] = cluster
        pnics = props.get("config.network.pnic")
        hosts.append(
            {
                "ref": item.ref.key,
                "name": _text(props.get("name")),
                "status": _text(props.get("overallStatus")),
                "cluster": cluster,
                "datacenter": datacenter_of(cluster) if cluster else datacenter_of(item.ref.key),
                "connection_state": _text(props.get("runtime.connectionState")),
                "power_state": _text(props.get("runtime.powerState")),
                "maintenance": _bool(props.get("runtime.inMaintenanceMode")),
                "hardware_uuid": _text(props.get("summary.hardware.uuid")),
                "product": {
                    "name": _text(props.get("summary.config.product.name")),
                    "version": _text(props.get("summary.config.product.version")),
                    "build": _text(props.get("summary.config.product.build")),
                },
                "cpu_usage_mhz": _int(props.get("summary.quickStats.overallCpuUsage")),
                "memory_usage_mb": _int(props.get("summary.quickStats.overallMemoryUsage")),
                # What the usage is a share of; unset when the hardware was not read.
                "cpu_capacity_mhz": _cpu_capacity(props),
                "memory_capacity_mb": _megabytes(props.get("summary.hardware.memorySize")),
                # ``None``: the adapter list did not come back (unknown, not "no adapters").
                "nics": [
                    {
                        "key": _text(nic.get("key")),
                        "device": _text(nic.get("device")),
                        "mac": _mac(nic.get("mac")),
                        # A link speed is only reported while the link is up.
                        "link_speed_mb": _int(nic["linkSpeed"].get("speedMb"))
                        if isinstance(nic.get("linkSpeed"), dict)
                        else None,
                    }
                    for nic in pnics
                    if isinstance(nic, dict)
                ]
                if isinstance(pnics, list)
                else None,
                "datastores": _refs(props.get("datastore")),
            }
        )
        vswitches = props.get("config.network.vswitch")
        for switch in vswitches if isinstance(vswitches, list) else []:
            if not isinstance(switch, dict):
                continue
            switches.append(
                {
                    "kind": "standard",
                    "ref": None,
                    "host": item.ref.key,
                    "name": _text(switch.get("name")),
                    "key": _text(switch.get("key")),
                    "ports": _int(switch.get("numPorts")),
                    "mtu": _int(switch.get("mtu")),
                    "uplinks": [text for uplink in as_list(switch.get("pnic")) if (text := _text(uplink))],
                }
            )

    virtual_machines: list[dict[str, Any]] = []
    templates = 0
    for item in read.get("virtual_machines", []):
        props = item.props
        if _bool(props.get("config.template")):
            templates += 1
            continue
        power = _text(props.get("runtime.powerState"))
        running = power == _POWERED_ON
        tools = running and _text(props.get("guest.toolsRunningStatus")) == _TOOLS_RUNNING
        host = _ref(props.get("runtime.host"))
        by_host = host_cluster.get(host or "")
        by_pool = pool_owner.get(_ref(props.get("resourcePool")) or "")
        # The host and the resource pool must name the same cluster; when
        # they do not, the placement waits for another full read.
        conflict = bool(by_host and by_pool and by_host != by_pool)
        cluster = None if conflict else by_host or by_pool
        disk_bytes, nics = _vm_hardware(props, running, _guest_addresses(props) if tools else {})
        virtual_machines.append(
            {
                "ref": item.ref.key,
                "name": _text(props.get("name")),
                "status": _text(props.get("overallStatus")),
                # The identity; unset when the configuration did not come back.
                "instance_uuid": _text(props.get("config.instanceUuid")),
                "host": host,
                "cluster": cluster,
                "placement_conflict": conflict,
                "datacenter": datacenter_of(cluster),
                "resource_pool": _ref(props.get("resourcePool")),
                "power_state": power,
                "connection_state": _text(props.get("runtime.connectionState")),
                "guest_os": _text(props.get("config.guestFullName")),
                "vcpus": _int(props.get("config.hardware.numCPU")),
                "memory_mb": _int(props.get("config.hardware.memoryMB")),
                "disk_bytes": disk_bytes,
                "nics": nics,
                "tools_running": tools,
                # Guest addresses count only while the machine runs with its tools.
                "ip_address": _text(props.get("guest.ipAddress")) if tools else None,
                "cpu_usage_mhz": _int(props.get("summary.quickStats.overallCpuUsage")) if running else None,
                "guest_memory_mb": _int(props.get("summary.quickStats.guestMemoryUsage")) if running else None,
                "host_memory_mb": _int(props.get("summary.quickStats.hostMemoryUsage")) if running else None,
                # The space its files take on its datastores, running or not.
                "storage_committed_bytes": _int(props.get("summary.storage.committed")),
                "storage_uncommitted_bytes": _int(props.get("summary.storage.uncommitted")),
                "snapshots": _snapshots(item),
                "datastores": _refs(props.get("datastore")),
            }
        )

    datastores = [
        {
            "ref": item.ref.key,
            "name": _text(item.props.get("name")),
            "status": _text(item.props.get("overallStatus")),
            "datacenter": datacenter_of(item.ref.key),
            "type": _text(item.props.get("summary.type")),
            "capacity_bytes": _int(item.props.get("summary.capacity")),
            "free_bytes": _int(item.props.get("summary.freeSpace")),
            "accessible": _bool(item.props.get("summary.accessible")),
        }
        for item in read.get("datastores", [])
    ]

    for item in read.get("distributed_switches", []):
        switches.append(
            {
                "kind": "distributed",
                "ref": item.ref.key,
                "name": _text(item.props.get("name")),
                "uuid": _text(item.props.get("uuid")),
                "status": _text(item.props.get("overallStatus")),
                "datacenter": datacenter_of(item.ref.key),
                "ports": _int(item.props.get("summary.numPorts")),
                "hosts": _refs(item.props.get("summary.hostMember")),
            }
        )

    return {
        "datacenters": datacenters,
        "clusters": clusters,
        "hosts": hosts,
        "virtual_machines": virtual_machines,
        "datastores": datastores,
        "virtual_switches": switches,
        "_templates": templates,
    }
