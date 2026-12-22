"""Where the checks Plexus sends start from on the network: the source a path
trace of a path test or a synthetic probe is opened with
(``docs/path-trace.md``, "The URL of a trace").

A check of this server starts at the server's address on its network, the
software setting ``connectivity_source_address`` (a container does not know
it, so it is never guessed); a check of a remote poller at the address the
poller last reported from. ``""`` when neither is known: the page then asks
for the source.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Iterable

import routes.database as db


def _address(value: object) -> str:
    try:
        return str(ipaddress.ip_address(str(value or "").strip()))
    except ValueError:
        return ""


async def trace_sources(poller_ids: Iterable[int | None]) -> Callable[[int | None], str]:
    """The source address of the checks of each poller in ``poller_ids``
    (``None``: this server), as a function of the poller id. Read once for a
    whole list; no query for a list with no checks."""
    wanted = set(poller_ids)
    found: dict[int | None, str] = {}
    if None in wanted:
        # Imported here: the module pulls in the topology and its routes.
        from netcontrol.routes.software_connectivity import SOURCE_ADDRESS_SETTING

        found[None] = _address((await db.get_software_settings()).get(SOURCE_ADDRESS_SETTING))
    if wanted - {None}:
        for poller in await db.list_remote_pollers():
            found[int(poller["id"])] = _address(poller.get("last_address"))
    return lambda poller_id: found.get(poller_id, "")
