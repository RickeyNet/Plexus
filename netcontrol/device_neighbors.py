"""The neighbors of one device, for its device page: the CDP / LLDP links
that name it as either end, as one row per neighbor port.

A neighbor that resolved to an inventory host the caller may not read is
left out (its name is not shown either); a neighbor that is not in the
inventory (a phone, an unmanaged switch) is listed by the name it announced,
with no host to open.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def name_key(name: Any) -> str:
    """A device name as neighbors are matched by it (no domain, lower case):
    one device may announce ``sw1.example.com`` and be stored as ``sw1``."""
    return str(name or "").strip().lower().split(".")[0]


def neighbor_rows(
    host_id: int,
    links: Iterable[Mapping[str, Any]],
    names: Mapping[int, Mapping[str, Any]],
    readable: frozenset[int] | None,
    hidden: Iterable[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Rows ``{local_interface, neighbor_host_id, neighbor_name,
    neighbor_ip, neighbor_interface, protocol}`` for the links of ``host_id``.

    ``names``: the inventory hosts of the links' other ends, by id.
    ``readable``: the host ids the caller may read; ``None`` for all.
    ``hidden``: the inventory hosts the caller may not read; a neighbor with no
    resolved host whose announced name (compared by ``name_key``) or address
    matches one is left out.
    """
    hidden_names = {name_key(h.get("hostname")) for h in hidden} - {""}
    hidden_ips = {str(h.get("ip_address") or "") for h in hidden} - {""}
    rows: dict[tuple[Any, ...], dict[str, Any]] = {}
    for link in links:
        source = link.get("source_host_id")
        target = link.get("target_host_id")
        if source is not None and int(source) == host_id:
            other = int(target) if target is not None else None
            local, remote = link.get("source_interface") or "", link.get("target_interface") or ""
            name = link.get("target_device_name") or ""
            ip = link.get("target_ip") or ""
        elif target is not None and int(target) == host_id and source is not None:
            # Seen from the other side: that device lists this one.
            other = int(source)
            local, remote = link.get("target_interface") or "", link.get("source_interface") or ""
            name = link.get("source_hostname") or ""
            ip = link.get("source_ip") or ""
        else:
            continue
        if other == host_id:
            continue
        if other is not None:
            if readable is not None and other not in readable:
                continue
            known = names.get(other)
            if known is None:
                other = None  # the host is gone: the announced name stays, with no link
            else:
                name = str(known.get("hostname") or name or known.get("ip_address") or "")
                ip = str(known.get("ip_address") or ip)
        if other is None and (name_key(name) in hidden_names or ip in hidden_ips):
            continue
        key = (other, name.lower() if other is None else "", local, remote)
        rows.setdefault(
            key,
            {
                "local_interface": local,
                "neighbor_host_id": other,
                "neighbor_name": name,
                "neighbor_ip": ip,
                "neighbor_interface": remote,
                "protocol": str(link.get("protocol") or ""),
            },
        )
    return sorted(
        rows.values(),
        key=lambda r: (r["local_interface"], r["neighbor_name"].lower(), r["neighbor_interface"]),
    )
