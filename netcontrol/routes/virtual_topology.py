"""Virtualization hosts for the topology map and the path trace: what
``netcontrol.integrations.virtual_hosts`` needs, read from storage. No routes
here; ``netcontrol.routes.topology`` and ``netcontrol.routes.meraki_topology``
call it.

The hosts come from the newest collection of every vSphere source and from
the stored reports of the Hyper-V servers. Only a caller that sees the whole
map gets them (as with every other source): a scoped caller's map and traces
hold its inventory groups only.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import routes.database as db

from netcontrol.integrations import virtual_hosts
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.virtual_topology")


async def load_virtual_hosts() -> list[dict[str, Any]]:
    """Every virtualization host known now (``virtual_hosts.vsphere_hosts``,
    ``virtual_hosts.hyperv_hosts``). A source that cannot be read is logged
    and left out: the other one is still returned."""
    from netcontrol.routes import hyperv_monitoring
    from netcontrol.routes.meraki_topology import latest_snapshots

    hosts: list[dict[str, Any]] = []
    try:
        collections = [
            (org_ref, snapshot)
            for org_ref, snapshot in await latest_snapshots()
            if snapshot.get("provider") == virtual_hosts.PROVIDER_VSPHERE
        ]
        if collections:
            inventory_hosts = await db.get_all_hosts(thin=True)
            for org_ref, snapshot in collections:
                hosts.extend(virtual_hosts.vsphere_hosts(org_ref, snapshot, inventory_hosts))
    except Exception:  # noqa: BLE001 - the map is drawn without them
        LOGGER.warning("virtual hosts: vSphere collections not read", exc_info=True)
    try:
        hosts.extend(virtual_hosts.hyperv_hosts(await hyperv_monitoring.build_inventory()))
    except Exception:  # noqa: BLE001 - the map is drawn without them
        LOGGER.warning("virtual hosts: Hyper-V reports not read", exc_info=True)
    return hosts


async def merge_into_graph(
    nodes_by_id: dict[Any, dict],
    edges: list[dict],
    host_node_factory: Callable[[dict], dict],
    dup_host_map: dict[int, int],
) -> None:
    """Fold the virtualization hosts into the topology graph being built:
    their nodes with the machines and networks on them, and their links to
    switch ports with how certain each is."""
    hosts = await load_virtual_hosts()
    if not hosts:
        return
    sightings = await db.get_mac_endpoint_locations(virtual_hosts.mac_addresses(hosts))
    # A host or a switch that has no discovered link is not on the map yet.
    wanted = {int(host["host_id"]) for host in hosts if host.get("host_id") is not None}
    wanted.update(int(seen["host_id"]) for seen in sightings.values())
    missing = [host_id for host_id in wanted if dup_host_map.get(host_id, host_id) not in nodes_by_id]
    extra = {row["id"]: row for row in await db.get_hosts_by_ids(missing)} if missing else {}

    def host_node(host_id: int) -> dict | None:
        canonical = dup_host_map.get(host_id, host_id)
        if canonical not in nodes_by_id and canonical in extra:
            nodes_by_id[canonical] = host_node_factory(extra[canonical])
        return nodes_by_id.get(canonical)

    virtual_hosts.merge_virtual_hosts(nodes_by_id, edges, hosts, sightings, host_node=host_node)


async def resolve_ends(
    source: str, destination: str | None, *, is_service_name: Callable[[str], bool] | None = None
) -> tuple[str, str | None, dict[str, dict[str, Any]]]:
    """``(source, destination, machines)`` of a trace as it was asked: a
    virtual machine's name becomes the address its guest reports
    (``virtual_hosts.resolve_end``), and ``machines`` holds the machine of
    each end (``"source"`` / ``"destination"``) that is one. Raises
    ``ValueError`` as ``resolve_end`` does."""
    hosts = await load_virtual_hosts()
    machines: dict[str, dict[str, Any]] = {}
    if not hosts:
        return source, destination, machines
    source, found = virtual_hosts.resolve_end(hosts, source, is_service_name=is_service_name)
    if found is not None:
        machines["source"] = found
    if destination is not None:
        destination, found = virtual_hosts.resolve_end(hosts, destination, is_service_name=is_service_name)
        if found is not None:
            machines["destination"] = found
    return source, destination, machines


def attach_machines(result: dict[str, Any], machines: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Name the virtual machine and its host on each end of ``result`` that
    is one (``virtual_machine`` of ``source`` / ``destination``)."""
    for name, machine in machines.items():
        end = result.get(name)
        if isinstance(end, dict):
            end["virtual_machine"] = machine
    return result
