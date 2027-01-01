"""Availability of what a vSphere collection read: hosts, clusters,
datastores and virtual machines.

Pure mapping, no storage: ``entity_records`` reads the collector's result
(``collector.build_inventory``, stored as ``snapshot["inventory"]``) and
returns one record per tracked entity with its state (``up`` / ``degraded``
/ ``down`` / ``unknown``) and the words that explain it (``raw_status``).
``netcontrol.integrations.availability.extract_entity_states`` turns the
records into the entities the shared tracker follows: state changes, outage
history, uptime, SLA targets and alerts work as for every other source.

``down`` is an outage: it counts against uptime and raises an alert.
``unknown`` is time nothing is known about: it counts neither for nor
against uptime, raises no alert and closes none. So:

- **Something a person did on purpose is no outage.** A virtual machine
  that is powered off or suspended, a host in maintenance mode (whatever
  else it reports: it is usually restarted while in it), a host in standby
  and a host disconnected from vCenter by hand are ``unknown``.
- **A machine vCenter has lost is not known to have stopped.** A powered-on
  machine whose host is disconnected or which is orphaned is ``unknown``;
  only one whose files cannot be reached or whose configuration is invalid
  is ``down``: it was meant to run and cannot.
- **A value that was not read is never a state.** A missing connection or
  power state, a datastore whose accessibility did not come back, and a
  join that needs a part of the collection that failed give ``unknown``,
  never ``down``. A collection that fails as a whole stores nothing, so it
  changes no state at all.

A host is ``down`` when it does not respond or is powered off; a datastore
when it cannot be reached although a host that mounts it is in service or
down itself (one mounted only by hosts taken out of service is
``unknown``); a cluster when none of its hosts is in service and at least
one of them is down. ``degraded`` is a yellow or red overall status of
something that is otherwise in service; it counts as available.

Standalone compute resources hold one host and are not tracked apart from
it; templates are not collected; two machines with one identity, or a
machine with none, cannot be told apart and are left out
(``records.duplicate_uids``).
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.vsphere.records import duplicate_uids, vm_uid

# ``meta["kind"]`` of each tracked entity.
KIND_HOST = "host"
KIND_VM = "virtual_machine"
KIND_CLUSTER = "cluster"
KIND_DATASTORE = "datastore"

# The key of a collected host that holds the inventory host it is
# (``netcontrol.routes.meraki_topology`` sets it before the snapshot is
# stored): its alerts are raised on that host.
INVENTORY_HOST_KEY = "inventory_host_id"

_ALARM_STATUSES = ("yellow", "red")
_IN_SERVICE = ("up", "degraded")


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _by_status(status: Any, in_service: str) -> tuple[str, str]:
    """``degraded`` for a yellow or red overall status of something that is
    in service, else ``up`` with ``in_service`` as its words. A gray or
    unread status changes nothing: the connection and power say it runs."""
    colour = _text(status).lower()
    if colour in _ALARM_STATUSES:
        return "degraded", f"{colour} status"
    return "up", in_service


def host_state(host: dict[str, Any]) -> tuple[str, str]:
    """``(state, raw_status)`` of one collected host."""
    if host.get("maintenance") is True:
        return "unknown", "maintenance mode"
    connection = _text(host.get("connection_state"))
    if connection == "notResponding":
        return "down", "not responding"
    if connection != "connected":
        # Disconnected by a person, or not read.
        return "unknown", connection.lower()
    power = _text(host.get("power_state"))
    if power == "poweredOff":
        return "down", "powered off"
    if power == "standBy":
        return "unknown", "standby"
    if power != "poweredOn":
        return "unknown", power.lower()
    return _by_status(host.get("status"), "connected")


def vm_state(vm: dict[str, Any]) -> tuple[str, str]:
    """``(state, raw_status)`` of one collected virtual machine."""
    power = _text(vm.get("power_state"))
    if power == "poweredOff":
        return "unknown", "powered off"
    if power == "suspended":
        return "unknown", "suspended"
    if power != "poweredOn":
        return "unknown", power.lower()
    connection = _text(vm.get("connection_state"))
    if connection in ("inaccessible", "invalid"):
        return "down", connection
    if connection != "connected":
        # Disconnected (its host is), orphaned, or not read.
        return "unknown", connection.lower()
    return _by_status(vm.get("status"), "running")


def datastore_state(datastore: dict[str, Any], mounting: list[str] | None) -> tuple[str, str]:
    """``(state, raw_status)`` of one collected datastore. ``mounting``:
    the states of the hosts that mount it, or ``None`` when the hosts were
    not all read."""
    accessible = datastore.get("accessible")
    if accessible is True:
        return _by_status(datastore.get("status"), "accessible")
    if accessible is not False:
        return "unknown", ""
    if mounting and any(state != "unknown" for state in mounting):
        return "down", "inaccessible"
    # Its hosts are out of service on purpose, or are not known.
    return "unknown", "inaccessible, no host in service"


def cluster_state(cluster: dict[str, Any], members: list[str] | None) -> tuple[str, str]:
    """``(state, raw_status)`` of one collected cluster. ``members``: the
    states of its hosts, or ``None`` when the hosts were not all read."""
    if members and not any(state in _IN_SERVICE for state in members):
        if "down" in members:
            return "down", "no host in service"
        return "unknown", "hosts out of service"
    colour = _text(cluster.get("status")).lower()
    if colour in _ALARM_STATUSES:
        return "degraded", f"{colour} status"
    if colour == "green" or members:
        return "up", "green status" if colour == "green" else "hosts in service"
    return "unknown", colour


def _host_model(host: dict[str, Any]) -> str:
    found = host.get("product")
    product: dict[str, Any] = found if isinstance(found, dict) else {}
    return " ".join(part for part in (_text(product.get("name")), _text(product.get("version"))) if part)


def linked_host_id(host: dict[str, Any]) -> int | None:
    """Return the inventory host ID recorded on a collected vSphere host, if valid."""
    raw = host.get(INVENTORY_HOST_KEY)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return None
    return raw


def _rows(inventory: dict[str, Any], key: str) -> list[dict[str, Any]]:
    found = inventory.get(key)
    return [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []


def entity_records(inventory: object) -> list[dict[str, Any]]:
    """The tracked entities of one collected inventory, each ``entity_type``
    (``device`` for a host or a virtual machine, ``service`` for a cluster
    or a datastore), ``entity_id`` (the server's own reference; a machine's
    instance UUID, which it keeps when it moves), ``name``, ``state``,
    ``raw_status``, ``site`` (its data center), ``model``, ``host_id`` (the
    inventory host a host is, if any) and ``meta``."""
    if not isinstance(inventory, dict):
        return []
    found = inventory.get("complete_lists")
    complete: dict[str, Any] = found if isinstance(found, dict) else {}
    datacenters = {_text(d.get("ref")): _text(d.get("name")) for d in _rows(inventory, "datacenters")}

    def site(row: dict[str, Any]) -> str:
        return datacenters.get(_text(row.get("datacenter")), "")

    records: list[dict[str, Any]] = []

    def add(entity_type: str, entity_id: str, name: str, state: tuple[str, str], row: dict[str, Any], **more: Any):
        records.append(
            {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "name": name or entity_id,
                "state": state[0],
                "raw_status": state[1],
                "site": site(row),
                "model": _text(more.pop("model", "")),
                "host_id": more.pop("host_id", None),
                "meta": {key: value for key, value in more.items() if value},
            }
        )

    hosts = [h for h in _rows(inventory, "hosts") if _text(h.get("ref"))]
    host_states = {_text(h["ref"]): host_state(h) for h in hosts}
    host_names = {_text(h["ref"]): _text(h.get("name")) for h in hosts}
    # The joins below need every host: a part that failed proves nothing.
    hosts_known = bool(complete.get("hosts"))
    clusters = [c for c in _rows(inventory, "clusters") if _text(c.get("ref"))]
    cluster_names = {_text(c["ref"]): _text(c.get("name")) for c in clusters}

    for host in hosts:
        ref = _text(host["ref"])
        add(
            "device",
            ref,
            host_names[ref],
            host_states[ref],
            host,
            model=_host_model(host),
            host_id=linked_host_id(host),
            kind=KIND_HOST,
            cluster=cluster_names.get(_text(host.get("cluster")), ""),
        )

    for cluster in clusters:
        if cluster.get("standalone"):
            continue
        refs = [_text(ref) for ref in cluster.get("hosts") or []]
        members = [host_states[ref][0] for ref in refs if ref in host_states] if hosts_known else None
        add(
            "service",
            _text(cluster["ref"]),
            cluster_names[_text(cluster["ref"])],
            cluster_state(cluster, members),
            cluster,
            model="Cluster",
            kind=KIND_CLUSTER,
        )

    mounted: dict[str, list[str]] = {}
    for host in hosts:
        for ref in host.get("datastores") or []:
            mounted.setdefault(_text(ref), []).append(host_states[_text(host["ref"])][0])
    for datastore in _rows(inventory, "datastores"):
        ref = _text(datastore.get("ref"))
        if not ref:
            continue
        add(
            "service",
            ref,
            _text(datastore.get("name")),
            datastore_state(datastore, mounted.get(ref) if hosts_known else None),
            datastore,
            model=_text(datastore.get("type")) or "Datastore",
            kind=KIND_DATASTORE,
        )

    machines = _rows(inventory, "virtual_machines")
    twice = duplicate_uids(machines)
    for vm in machines:
        uid = vm_uid(vm)
        if not uid or uid in twice:
            continue
        add(
            "device",
            f"vm:{uid}",
            _text(vm.get("name")),
            vm_state(vm),
            vm,
            model=_text(vm.get("guest_os")),
            kind=KIND_VM,
            host=host_names.get(_text(vm.get("host")), ""),
            cluster=cluster_names.get(_text(vm.get("cluster")), ""),
        )
    return records
