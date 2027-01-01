"""The routing state of a device that its route table does not show: what a
backup path is worked out from (docs/path-trace.md "Routing state").

A route table holds the routes a device uses now. The second OSPF path is in
the link-state database, the second BGP path in the BGP table, the other
gateway of a pair in the group's state. This module names the commands that
print those, per platform, and parses the answers into one record per kind
(``KINDS``):

* ``ospf``: the link-state database (router, network, summary, ASBR summary,
  external and NSSA external entries per process and area), the OSPF
  interfaces with area and cost, and the neighbors.
* ``bgp``: the sessions (peer, state, the local address of the session) and
  every path, not only the best, of the prefixes that are kept (``_kept``);
  the prefixes advertised to each outside peer.
* ``gateway``: the HSRP, VRRP and virtual-router groups with their state and
  virtual address and, where the platform prints them, priority, preempt and
  tracking.
* ``port_channel``: each port channel's members and whether each is bundled.
* ``spanning_tree``: the mode, bridge priority and root of each instance, each
  port's role, state and cost, and the ports in a state spanning tree does
  not recover from (inconsistent, err-disabled).
* ``pair``: the units of a firewall pair, which is primary, whether the
  secondary is ready and in sync, and the interfaces the pair monitors.

``next_commands`` says what to send given what was answered so far (the
database is read only from a device that runs OSPF; a BGP table larger than
``BGP_READ_LIMIT`` is not read). Every command is on the driver's allow list
(``drivers/show_commands.py``): one that is not is never sent. ``parse``
returns ``{kind: record | None}``:

* a record is ``{"status", "reason", "truncated", "data"}``. ``status`` is
  ``ok`` or ``unknown``: the platform has no reader for the kind, the device
  refused the command, or the answer was not recognised (``reason`` says
  which). Nothing is assumed in place of what was not read: OSPF or BGP is
  recorded as not running only on an empty answer or the device's own "not
  active" line.
* ``None``: the device was asked and did not answer (a timeout, a session
  that ended). Nothing is stored, so the last capture stays.

Ages, timers and counters are left out, so two reads of a network nothing
happened to give the same record.

Pure (no I/O).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from collections.abc import Iterable
from typing import Any

from netcontrol import device_state
from netcontrol.drivers import get_driver
from netcontrol.drivers.show_commands import command_rejected
from netcontrol.integrations.pathtrace import platforms

__all__ = [
    "BGP_READ_LIMIT",
    "KINDS",
    "MAX_ROUNDS",
    "next_commands",
    "parse",
    "state_hash",
    "state_json",
]

# Kind -> its name, in the order they are read.
KINDS: dict[str, str] = {
    "ospf": "OSPF",
    "bgp": "BGP",
    "gateway": "Gateway groups (HSRP, VRRP)",
    "port_channel": "Port channels",
    "spanning_tree": "Spanning tree",
    "pair": "Firewall pair",
}

# A BGP table with more network entries is not read: a full internet table
# takes minutes to print and is never stored.
BGP_READ_LIMIT = 20_000
# The paths kept of a BGP table, the entries of a link-state database and
# the ports of a spanning tree capture; more makes the capture truncated.
MAX_BGP_PATHS = 20_000
MAX_LSAS = 20_000
MAX_STP_PORTS = 20_000
# The outside peers whose advertised prefixes are read.
MAX_ADVERTISED_PEERS = 8
# The stored form of one capture, in characters; a larger one is not stored.
MAX_STATE_CHARS = 2_000_000
# How often ``next_commands`` is asked in one capture: the first commands,
# what they call for, and what that calls for (a peer's advertised routes).
MAX_ROUNDS = 4

NOT_ON_PLATFORM = "Not read on this platform"
REFUSED = "The device refused the command '{command}'"
NOT_RECOGNISED = "The answer to '{command}' was not recognised"
NOT_ALLOWED = "The command '{command}' is not on the platform's allow list"
TOO_LARGE = "The capture is larger than the storage limit"

Outputs = dict[str, tuple[str, str]]
Record = dict[str, Any]


def _record(data: dict[str, Any], *, truncated: bool = False) -> Record:
    return {"status": "ok", "reason": "", "truncated": truncated, "data": data}


def _unknown(reason: str, *, truncated: bool = False) -> Record:
    return {"status": "unknown", "reason": reason, "truncated": truncated, "data": {}}


def state_json(record: Record) -> str:
    """The stored text of a record's data."""
    return json.dumps(record.get("data") or {}, sort_keys=True, separators=(",", ":"))


def state_hash(record: Record) -> str:
    """What two captures that say the same have in common."""
    text = json.dumps(
        [record.get("status"), record.get("reason"), bool(record.get("truncated")), record.get("data") or {}],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _text(outputs: Outputs, command: str) -> str:
    """The answer to ``command``; empty when it was not read or was refused."""
    text, error = outputs.get(command, ("", "NotRead"))
    if error or command_rejected(text):
        return ""
    return text.replace("\r", "").replace("\x00", "")


def _address(text: str) -> str:
    try:
        return str(ipaddress.IPv4Address(text.strip().rstrip(",")))
    except ValueError:
        return ""


def _int(text: str) -> int | None:
    text = text.strip()
    return int(text) if text.isdigit() else None


# ── OSPF ─────────────────────────────────────────────────────────────────────

_LSA_READS = ("router", "network", "summary", "asbr-summary", "external", "nssa-external")
_OSPF_PROCESS = re.compile(r"OSPF Router with ID \((?P<id>[\d.]+)\)(?:\s*\(Process ID (?P<pid>\d+)\))?")
_OSPF_SECTION = re.compile(r"^\s+(?P<title>[A-Za-z0-9][\w -]*Link States)\s*(?:\(Area (?P<area>[\w.]+)[^)]*\))?\s*$")
_LSA_FIELD = re.compile(
    r"^\s*(?P<name>Link State ID|Advertising Router|Network Mask|Forward Address)\s*:\s*(?P<value>\S+)"
)
_LSA_AGE = re.compile(r"^\s*LS age:\s*(?P<age>\S+)")
_LSA_METRIC = re.compile(r"\bMetrics?:\s*(\d+)")
_LSA_METRIC_TYPE = re.compile(r"Metric Type:\s*(\d)")
_LSA_ATTACHED = re.compile(r"Attached Router:\s*([\d.]+)")
_LINK_VALUE = re.compile(r"\((?P<name>Link ID|Link Data)\)[^:]*:\s*(?P<value>\S+)")
_OSPF_MAX_AGE = 3600


def _area(text: str) -> str:
    """An area as dotted decimal: ``0`` and ``0.0.0.0`` are one area."""
    text = text.strip()
    if text.isdigit():
        return str(ipaddress.IPv4Address(int(text)))
    return text


def _prefix(address: str, mask: str) -> str:
    """``address`` and a mask (``/24`` or dotted) as a network; empty when
    they are not one."""
    try:
        return str(ipaddress.IPv4Network(f"{address}/{mask.lstrip('/')}", strict=False))
    except ValueError:
        return ""


def _section_kind(title: str) -> str:
    lowered = title.lower()
    if "type-7" in lowered or "nssa" in lowered:
        return "nssa_externals"
    if "external" in lowered:
        return "externals"
    if "asb" in lowered:
        return "asbr_summaries"
    if "summary" in lowered:
        return "summaries"
    if lowered.startswith("net"):
        return "networks"
    if lowered.startswith("router"):
        return "routers"
    return ""


def _link_type(text: str) -> str:
    lowered = text.lower()
    if "transit" in lowered:
        return "transit"
    if "stub" in lowered:
        return "stub"
    if "virtual" in lowered:
        return "virtual"
    if "point-to-point" in lowered or "another router" in lowered:
        return "point-to-point"
    return "other"


def _router_links(lines: list[str]) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    for line in lines:
        if "Link connected to:" in line:
            links.append({"type": _link_type(line.split(":", 1)[1]), "id": "", "data": "", "metric": None})
            continue
        if not links:
            continue
        value = _LINK_VALUE.search(line)
        if value:
            links[-1]["id" if value["name"] == "Link ID" else "data"] = value["value"]
            continue
        metric = _LSA_METRIC.search(line)
        if metric and "TOS 0" in line and links[-1]["metric"] is None:
            links[-1]["metric"] = int(metric.group(1))
    return links


def _lsa(kind: str, lines: list[str]) -> dict[str, Any] | None:
    """One entry of the database; ``None`` for one that has aged out or
    names no advertising router."""
    fields: dict[str, str] = {}
    for line in lines:
        age = _LSA_AGE.match(line)
        if age and ("MAXAGE" in age["age"].upper() or (_int(age["age"]) or 0) >= _OSPF_MAX_AGE):
            return None
        found = _LSA_FIELD.match(line)
        if found and found["name"] not in fields:
            fields[found["name"]] = found["value"]
    link_id, router = fields.get("Link State ID", ""), fields.get("Advertising Router", "")
    if not _address(link_id) or not _address(router):
        return None
    body = "\n".join(lines)
    entry: dict[str, Any] = {"id": link_id, "adv_router": router}
    if kind == "routers":
        entry["abr"] = "Area Border Router" in body or bool(re.search(r"Flags:.*\bABR\b", body))
        entry["asbr"] = "AS Boundary Router" in body or bool(re.search(r"Flags:.*\bASBR\b", body))
        entry["links"] = _router_links(lines)
        return entry
    mask = fields.get("Network Mask", "")
    if kind == "asbr_summaries":
        metrics = _LSA_METRIC.findall(body)
        entry["metric"] = int(metrics[-1]) if metrics else None
        return entry
    entry["prefix"] = _prefix(link_id, mask)
    if not entry["prefix"]:
        return None
    if kind == "networks":
        entry["attached"] = sorted(_LSA_ATTACHED.findall(body))
        return entry
    metrics = [m for line in lines if "Metric Type" not in line for m in _LSA_METRIC.findall(line)]
    entry["metric"] = int(metrics[-1]) if metrics else None
    if kind in ("externals", "nssa_externals"):
        metric_type = _LSA_METRIC_TYPE.search(body)
        entry["metric_type"] = int(metric_type.group(1)) if metric_type else None
        entry["forward"] = fields.get("Forward Address", "")
    return entry


def _ospf_database(texts: Iterable[str]) -> tuple[list[dict[str, Any]], int, bool]:
    """The processes of the database answers, how many process headings were
    seen, and whether entries were left out at ``MAX_LSAS``."""
    processes: dict[tuple[str, str], dict[str, Any]] = {}
    headings = 0
    kept = 0
    truncated = False

    def add(process: dict[str, Any] | None, kind: str, area: str, block: list[str]) -> None:
        nonlocal kept, truncated
        if process is None or not kind or not block:
            return
        entry = _lsa(kind, block)
        if entry is None:
            return
        if kept >= MAX_LSAS:
            truncated = True
            return
        kept += 1
        if kind == "externals":
            process["externals"].append(entry)
        else:
            process["areas"].setdefault(area, {}).setdefault(kind, []).append(entry)

    for text in texts:
        process: dict[str, Any] | None = None
        kind, area = "", ""
        block: list[str] = []
        for line in text.splitlines():
            heading = _OSPF_PROCESS.search(line)
            section = None if heading else _OSPF_SECTION.match(line)
            if heading or section or _LSA_AGE.match(line):
                add(process, kind, area, block)
                block = []
            if heading:
                headings += 1
                key = (heading["id"], heading["pid"] or "")
                kind = ""
                process = processes.setdefault(
                    key, {"process": key[1], "router_id": key[0], "areas": {}, "externals": []}
                )
            elif section:
                kind, area = _section_kind(section["title"]), _area(section["area"] or "")
            elif _LSA_AGE.match(line) or block:
                block.append(line)
        add(process, kind, area, block)
    ordered = [processes[key] for key in sorted(processes)]
    for found in ordered:
        found["externals"].sort(key=lambda e: (e["prefix"], e["adv_router"]))
        for sections in found["areas"].values():
            for entries in sections.values():
                entries.sort(key=lambda e: (e.get("prefix") or e["id"], e["id"], e["adv_router"]))
    return ordered, headings, truncated


def _ospf_interfaces_brief(text: str) -> list[dict[str, Any]]:
    """The rows of ``show ip ospf interface brief``."""
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        words = line.split()
        if len(words) < 7 or not words[1].isdigit() or "/" not in words[3] or not words[4].isdigit():
            continue
        rows.append(
            {
                "name": words[0],
                "process": words[1],
                "area": _area(words[2]),
                "address": words[3],
                "cost": int(words[4]),
                "state": words[5].upper(),
            }
        )
    return rows


_OSPF_IF_HEAD = re.compile(r"^(?P<name>\S+) is (?P<state>[\w ]+?), line protocol is (?P<line>\w+)")
_OSPF_IF_ADDRESS = re.compile(r"Internet Address (?P<address>[\d./]+),\s*Area (?P<area>[\w.]+)")


def _ospf_interfaces_detail(text: str) -> list[dict[str, Any]]:
    """The interfaces of a ``show ip ospf interface`` style answer, the form
    FortiOS prints."""
    rows: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in text.splitlines():
        head = _OSPF_IF_HEAD.match(line)
        if head:
            current = None
            if head["line"].lower() == "up":
                current = {"name": head["name"], "process": "", "area": "", "address": "", "cost": None, "state": ""}
            continue
        if current is None:
            continue
        address = _OSPF_IF_ADDRESS.search(line)
        if address:
            current["address"], current["area"] = address["address"], _area(address["area"])
            rows.append(current)
        process = re.search(r"Process ID (\d+)", line)
        if process:
            current["process"] = process.group(1)
        cost = re.search(r"Cost: (\d+)", line)
        if cost:
            current["cost"] = int(cost.group(1))
        state = re.search(r"\bState (\w+)", line)
        if state:
            current["state"] = state.group(1).upper()
    return rows


def _ospf_neighbors(text: str) -> list[dict[str, str]]:
    """The rows of ``show ip ospf neighbor``: router ID, state, address and
    interface. The dead time is left out."""
    rows: list[dict[str, str]] = []
    for line in text.splitlines():
        words = line.split()
        if len(words) < 6 or not _address(words[0]) or not words[1].isdigit():
            continue
        state = words[2].split("/")[0].upper()
        addresses = [word for word in words[3:] if _address(word)]
        if not addresses:
            continue
        rows.append({"id": words[0], "state": state, "address": addresses[-1], "interface": words[-1]})
    return sorted(rows, key=lambda row: (row["id"], row["interface"]))


def _ospf_record(interfaces: list[dict[str, Any]], neighbors: list[dict[str, str]], database: list[str]) -> Record:
    processes, headings, truncated = _ospf_database(database)
    if any(text.strip() for text in database) and not headings:
        return _unknown("The link-state database was not recognised")
    if truncated:
        return _unknown("The link-state database is larger than the storage limit", truncated=True)
    return _record(
        {
            "running": True,
            "processes": processes,
            "interfaces": sorted(interfaces, key=lambda row: row["name"]),
            "neighbors": neighbors,
        }
    )


# ── BGP ──────────────────────────────────────────────────────────────────────

_BGP_IDENTITY = re.compile(r"BGP router identifier (?P<id>[\d.]+), local AS number (?P<asn>[\d.]+)")
_BGP_ENTRIES = re.compile(r"^(?P<count>\d+) network entries", re.MULTILINE)
_BGP_NEIGHBOR = re.compile(
    r"^BGP neighbor is (?P<peer>[\d.]+),\s+(?:vrf \S+,\s+)?remote AS (?P<asn>[\d.]+),.*?(?P<kind>external|internal) link",
    re.IGNORECASE,
)
_BGP_ORIGINS = ("i", "e", "?")


def _bgp_summary(text: str) -> dict[str, Any]:
    """Whether BGP runs, its identity, the size of its table and its
    sessions, from the summary."""
    identity = _BGP_IDENTITY.search(text)
    if not identity:
        return {"running": False}
    sessions: list[dict[str, Any]] = []
    received = 0
    for line in text.splitlines():
        words = line.split()
        if len(words) < 10 or not _address(words[0]) or words[1] != "4":
            continue
        state = " ".join(words[9:])
        established = words[9].isdigit()
        received += int(words[9]) if established else 0
        sessions.append(
            {
                "peer": words[0],
                "remote_as": words[2],
                "state": "Established" if established else state,
                "established": established,
                "external": None,
                "update_source": "",
                "local_address": "",
            }
        )
    entries = _BGP_ENTRIES.search(text)
    return {
        "running": True,
        "router_id": identity["id"],
        "local_as": identity["asn"],
        "entries": int(entries["count"]) if entries else received,
        "sessions": sorted(sessions, key=lambda row: row["peer"]),
    }


def _bgp_neighbors(text: str) -> dict[str, dict[str, Any]]:
    """Per peer of the neighbors answer: outside or inside, the state, and
    the address or interface the session is sourced from."""
    peers: dict[str, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    for line in text.splitlines():
        head = _BGP_NEIGHBOR.match(line.strip())
        if head:
            current = peers.setdefault(
                head["peer"],
                {"external": head["kind"].lower() == "external", "state": "", "local_address": "", "update_source": ""},
            )
            continue
        if current is None:
            continue
        state = re.search(r"BGP state = (\w+)", line)
        if state and not current["state"]:
            current["state"] = state.group(1)
        local = re.search(r"Local host: ([\d.]+)", line)
        if local:
            current["local_address"] = local.group(1)
        source = re.search(r"Update source is (\S+?),?\s*$", line)
        if source:
            current["update_source"] = source.group(1)
    return peers


def _classful(text: str) -> str:
    """A prefix as the table prints it: one without a length has its class's."""
    if "/" in text:
        return _prefix(*text.split("/", 1))
    address = _address(text)
    if not address:
        return ""
    if address == "0.0.0.0":  # nosec B104 - the default route, not a socket bind
        return "0.0.0.0/0"
    first = int(address.split(".")[0])
    return _prefix(address, "8" if first < 128 else "16" if first < 192 else "24")


def _kept(prefix: str, next_hop: str, keep: tuple[ipaddress.IPv4Network, ...]) -> bool:
    """Whether a BGP prefix is stored: the default route, a prefix that is
    not public address space, one this router originates (its next hop is
    0.0.0.0: an own range), and one that overlaps a network of ``keep``."""
    network = ipaddress.IPv4Network(prefix)
    if network.prefixlen == 0 or not network.is_global or next_hop == "0.0.0.0":  # nosec B104 - a next hop, not a socket bind
        return True
    return any(network.overlaps(other) for other in keep)


def _bgp_table(text: str, keep: tuple[ipaddress.IPv4Network, ...] = ()) -> dict[str, Any] | None:
    """The paths of a BGP table answer (``show bgp ipv4 unicast``, a peer's
    advertised routes): every path of the kept prefixes. ``None`` when the
    answer has no table heading. The columns are read by where the heading
    puts them; a prefix too long for its column stands alone on a line and
    its path follows on the next."""
    lines = text.splitlines()
    head = next(
        (i for i, line in enumerate(lines) if "Network" in line and "Next Hop" in line and "Path" in line), None
    )
    if head is None:
        return None
    title = lines[head]
    network_at, hop_at = title.index("Network"), title.index("Next Hop")
    ends = [title.index(name) + len(name) if name in title else -1 for name in ("Metric", "LocPrf", "Weight")]
    if -1 in ends:
        return None
    metric_end, pref_end, weight_end = ends
    paths: list[dict[str, Any]] = []
    seen: set[str] = set()
    truncated = False
    prefix, status = "", ""
    for line in lines[head + 1 :]:
        if not line.strip():
            continue
        if line.startswith(("Total number", "Displayed", "Processed")):
            break
        named = line[network_at:].split()[0] if line[network_at:hop_at].strip() else ""
        if named:
            found = _classful(named)
            if not found:  # not a row of the table
                prefix = ""
                continue
            prefix, status = found, line[:network_at].strip()
            seen.add(prefix)
            if len(line[network_at:].split()) == 1:
                continue  # a prefix too long for its column: its path is on the next line
            if len(named) >= hop_at - network_at:
                # It ran into the next column, so the columns cannot be told apart.
                truncated = True
                continue
        else:
            status = line[:network_at].strip() or status
        if not prefix or len(line) <= hop_at:
            continue
        tail = line[hop_at:]
        words = tail.split()
        if not words or not _address(words[0]):
            continue
        hop_end = hop_at + tail.index(words[0]) + len(words[0])
        weight = _int(line[max(pref_end, hop_end) : weight_end])
        if weight is None:
            truncated = True  # a path this reader cannot place: not passed over in silence
            continue
        if not _kept(prefix, words[0], keep):
            continue
        if len(paths) >= MAX_BGP_PATHS:
            truncated = True
            break
        route = line[weight_end:].split()
        origin = route.pop() if route and route[-1] in _BGP_ORIGINS else ""
        paths.append(
            {
                "prefix": prefix,
                "next_hop": words[0],
                "metric": _int(line[hop_end:metric_end]) if hop_end < metric_end else None,
                "local_pref": _int(line[max(metric_end, hop_end) : pref_end]) if hop_end < pref_end else None,
                "weight": weight,
                "as_path": " ".join(route),
                "origin": origin,
                "status": status,
                "valid": "*" in status,
                "best": ">" in status,
                "internal": "i" in status,
            }
        )
    return {"paths": paths, "prefixes_seen": len(seen), "truncated": truncated}


def _outside_peers(summary: dict[str, Any], neighbors: dict[str, dict[str, Any]]) -> list[str]:
    """The established outside peers whose advertised routes are read."""
    peers = [
        session["peer"]
        for session in summary.get("sessions", [])
        if session["established"] and neighbors.get(session["peer"], {}).get("external")
    ]
    return peers[:MAX_ADVERTISED_PEERS]


def _bgp_record(
    summary: dict[str, Any],
    neighbors_text: str,
    table_command: str,
    table_text: str | None,
    advertised: dict[str, str],
    keep: tuple[ipaddress.IPv4Network, ...],
) -> Record:
    """``table_text``: ``None`` when the table was too large to read."""
    neighbors = _bgp_neighbors(neighbors_text)
    sessions = []
    for session in summary["sessions"]:
        more = neighbors.get(session["peer"], {})
        sessions.append(
            {
                **session,
                "external": more.get("external"),
                "update_source": more.get("update_source", ""),
                "local_address": more.get("local_address", ""),
            }
        )
    data: dict[str, Any] = {
        "running": True,
        "router_id": summary["router_id"],
        "local_as": summary["local_as"],
        "sessions": sessions,
    }
    truncated = False
    if table_text is None:
        truncated = True
        data["table"] = {
            "read": False,
            "reason": f"The BGP table has more than {BGP_READ_LIMIT} prefixes and is not read",
            "paths": [],
            "prefixes_seen": summary["entries"],
        }
    else:
        table = _bgp_table(table_text, keep) if table_text.strip() else {"paths": [], "prefixes_seen": 0}
        if table is None:
            return _unknown(NOT_RECOGNISED.format(command=table_command))
        truncated = bool(table.get("truncated"))
        data["table"] = {"read": True, "reason": "", "paths": table["paths"], "prefixes_seen": table["prefixes_seen"]}
    sent: dict[str, Any] = {}
    for peer, text in sorted(advertised.items()):
        listed = _bgp_table(text, (ipaddress.IPv4Network("0.0.0.0/0"),)) if text.strip() else {"paths": []}
        if listed is None:
            sent[peer] = {"read": False, "prefixes": []}
            continue
        truncated = truncated or bool(listed.get("truncated"))
        sent[peer] = {"read": True, "prefixes": sorted({path["prefix"] for path in listed["paths"]})}
    data["advertised"] = sent
    return _record(data, truncated=truncated)


# ── Gateway groups ───────────────────────────────────────────────────────────

_GROUP_HEAD = re.compile(r"^(?P<interface>\S+) - Group (?P<group>\d+)\b(?P<rest>.*)$")
_TRACK = re.compile(
    r"^\s+Track (?P<kind>object|interface) (?P<name>\S+) state (?P<state>\S+)(?:\s+decrement (?P<by>\d+))?"
)


def _groups_detail(protocol: str, text: str) -> list[dict[str, Any]] | None:
    """The groups of ``show standby`` or ``show vrrp``: state, virtual
    address, priority, preempt and what is tracked. ``None`` when the answer
    is not that form; IPv6 groups are left out."""
    groups: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    recognised = False
    for line in text.splitlines():
        head = _GROUP_HEAD.match(line)
        if head:
            recognised = True
            current = None
            if "ipv6" not in head["rest"].lower():
                current = {
                    "protocol": protocol,
                    "interface": head["interface"],
                    "group": head["group"],
                    "state": "",
                    "virtual_ip": "",
                    "priority": None,
                    "preempt": None,
                    "tracking": [],
                }
                groups.append(current)
            continue
        if current is None:
            continue
        state = re.match(r"^\s+State is (\w+)", line)
        if state and not current["state"]:
            current["state"] = state.group(1).capitalize()
        address = re.match(r"^\s+Virtual IP address is ([\d.]+)", line)
        if address and not current["virtual_ip"]:
            current["virtual_ip"] = address.group(1)
        priority = re.match(r"^\s+Priority (?:is )?(\d+)", line)
        if priority and current["priority"] is None:
            current["priority"] = int(priority.group(1))
        preempt = re.match(r"^\s+Preemption (enabled|disabled)", line)
        if preempt:
            current["preempt"] = preempt.group(1) == "enabled"
        track = _TRACK.match(line)
        if track:
            current["tracking"].append(
                {
                    "kind": track["kind"],
                    "name": track["name"],
                    "state": track["state"],
                    "decrement": int(track["by"]) if track["by"] else None,
                }
            )
    if text.strip() and not recognised:
        return None
    return [group for group in groups if group["state"] and group["virtual_ip"]]


def _groups_brief(items: dict[str, str]) -> list[dict[str, Any]]:
    """The groups a state capture's brief table lists (``device_state``):
    state and virtual address. Priority, preempt and tracking are not in
    it: ``None``, not collected."""
    groups = []
    for key, value in sorted(items.items()):
        name, told = key.split(), value.split()
        if len(name) < 3 or len(told) < 2 or "ipv6" in name[3:] or not _address(told[-1]):
            continue
        groups.append(
            {
                "protocol": name[0],
                "interface": name[1],
                "group": name[2],
                "state": told[0],
                "virtual_ip": told[-1],
                "priority": None,
                "preempt": None,
                "tracking": None,
            }
        )
    return groups


_CX_VRRP_HEAD = re.compile(r"^Interface\s+Grp\s+A-F\s+Pri\s+Time\s+Own\s+Pre\s+State\b")


def _cx_vrrp_settings(text: str) -> dict[tuple[str, str], tuple[int, bool]]:
    """Priority and preempt per interface and group of an AOS-CX ``show vrrp
    brief`` that prints those columns."""
    settings: dict[tuple[str, str], tuple[int, bool]] = {}
    if not any(_CX_VRRP_HEAD.match(line) for line in text.splitlines()):
        return settings
    for line in text.splitlines():
        words = line.split()
        if len(words) >= 8 and words[1].isdigit() and words[2] == "IPv4" and words[3].isdigit():
            settings[(words[0], words[1])] = (int(words[3]), words[6].upper() == "Y")
    return settings


_VARP_COMMAND = "show ip virtual-router"


def _varp_groups(text: str) -> list[dict[str, Any]]:
    """The virtual router addresses of an Arista ``show ip virtual-router``:
    every switch that holds one answers for it, so there is no priority."""
    groups: list[dict[str, Any]] = []
    listed = False
    for line in text.splitlines():
        if "Virtual IP Address" in line and line.lstrip().startswith("Interface"):
            listed = True
            continue
        words = line.split()
        if not listed or len(words) < 5 or not _address(words[2]):
            continue
        groups.append(
            {
                "protocol": "varp",
                "interface": words[0],
                "group": "",
                "state": words[-1].capitalize(),
                "virtual_ip": words[2],
                "priority": None,
                "preempt": None,
                "tracking": None,
            }
        )
    return groups


# ── Port channels ────────────────────────────────────────────────────────────

_CHANNEL_MEMBER = re.compile(r"(\S+)\((\w+)\)")
# Platforms whose port channel table ``device_state`` writes with Cisco's
# flags: ``P`` a bundled member, ``U`` a channel that is up.
_FLAGGED_CHANNELS = ("ios", "nxos", "eos", "aoscx")
_JUNOS_BUNDLED = "Collecting distributing"


def _channels(platform: str, items: dict[str, str]) -> list[dict[str, Any]]:
    """Port channels and members from a state capture's ``port_channels``
    items. ``bundled`` and ``up`` are ``None`` where the platform's flags are
    not ones this reader knows; the flag itself is kept."""
    channels: dict[str, dict[str, Any]] = {}
    known = platform in _FLAGGED_CHANNELS
    for key, value in sorted(items.items()):
        name = key.split()
        if len(name) == 2:  # Junos: one item per member, its LACP mux state
            channel = channels.setdefault(name[0], {"name": name[0], "flags": "", "protocol": "LACP", "up": None})
            channel.setdefault("members", []).append(
                {"port": name[1], "flag": value, "bundled": value == _JUNOS_BUNDLED if platform == "junos" else None}
            )
            continue
        words = value.split()
        flags = words[0] if words and "(" not in words[0] else ""
        protocol = words[1] if len(words) > 1 and "(" not in words[1] else ""
        channels[key] = {
            "name": key,
            "flags": flags,
            "protocol": protocol,
            "up": ("U" in flags) if known and flags else None,
            "members": [
                {"port": port, "flag": flag, "bundled": ("P" in flag) if known else None}
                for port, flag in _CHANNEL_MEMBER.findall(value)
            ],
        }
    for channel in channels.values():
        members = channel.get("members", [])
        if channel["up"] is None and platform == "junos" and members:
            channel["up"] = any(member["bundled"] for member in members)
    return [channels[name] for name in sorted(channels)]


# ── Spanning tree ────────────────────────────────────────────────────────────

_STP_INSTANCE = re.compile(r"^\s*(?P<name>\S+) is executing the (?P<mode>\S+) compatible Spanning Tree protocol", re.I)
_STP_BRIDGE = re.compile(
    r"Bridge Identifier has priority (?P<priority>\d+),(?: sysid (?P<sysid>\d+),)? address (?P<mac>\S+)"
)
_STP_ROOT = re.compile(r"Current root has priority (?P<priority>\d+), address (?P<mac>\S+)")
_STP_PORT = re.compile(r"^\s*Port \d+ \((?P<port>[^)]+)\) of (?P<instance>\S+) is (?P<told>.+?)\s*$")
_STP_COST = re.compile(r"Port path cost (?P<cost>\d+), Port priority (?P<priority>\d+)")


def _stp_detail(text: str) -> tuple[list[dict[str, Any]], bool] | None:
    """The instances of ``show spanning-tree detail`` with their ports, and
    whether ports were left out at ``MAX_STP_PORTS``. ``None`` when the
    answer is not that form."""
    instances: dict[str, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    port: dict[str, Any] | None = None
    ports = 0
    truncated = False
    for line in text.splitlines():
        head = _STP_INSTANCE.match(line)
        if head:
            port = None
            current = instances.setdefault(
                head["name"],
                {
                    "name": head["name"],
                    "mode": head["mode"].lower(),
                    "priority": None,
                    "address": "",
                    "is_root": False,
                    "root_priority": None,
                    "root_address": "",
                    "ports": [],
                },
            )
            continue
        if current is None:
            continue
        named = _STP_PORT.match(line)
        if named:
            port = None
            if ports >= MAX_STP_PORTS:
                truncated = True
                continue
            ports += 1
            told = named["told"]
            words = told.split("(")[0].split()
            reason = told.split("(", 1)[1].rstrip(") ").strip() if "(" in told else ""
            port = {
                "port": named["port"],
                "role": words[0].lower() if len(words) > 1 else "",
                "state": words[-1].lower() if words else "",
                "inconsistent": reason,
                "cost": None,
                "priority": None,
                "bpdu_filter": False,
            }
            current["ports"].append(port)
            continue
        if port is not None:
            cost = _STP_COST.search(line)
            if cost:
                port["cost"], port["priority"] = int(cost["cost"]), int(cost["priority"])
            if re.search(r"bpdu ?filter is enabled", line, re.I):
                port["bpdu_filter"] = True
            continue
        bridge = _STP_BRIDGE.search(line)
        if bridge:
            current["priority"] = int(bridge["priority"]) + int(bridge["sysid"] or 0)
            current["address"] = bridge["mac"]
        root = _STP_ROOT.search(line)
        if root:
            current["root_priority"], current["root_address"] = int(root["priority"]), root["mac"]
        if "We are the root" in line:
            current["is_root"] = True
            current["root_priority"], current["root_address"] = current["priority"], current["address"]
    if not instances and text.strip() and "no spanning tree instance" not in text.lower():
        return None
    return [instances[name] for name in sorted(instances)], truncated


def _stp_inconsistent(text: str) -> list[dict[str, str]] | None:
    """The rows of ``show spanning-tree inconsistentports``; ``None`` when
    the answer is not that table."""
    if text.strip() and "Inconsistency" not in text and "inconsistent ports" not in text.lower():
        return None
    rows: list[dict[str, str]] = []
    listed = False
    for line in text.splitlines():
        if line.startswith("---"):
            listed = True
            continue
        words = line.split()
        if not listed or len(words) < 3 or line.lower().startswith("number of"):
            continue
        rows.append({"instance": words[0], "port": words[1], "reason": " ".join(words[2:])})
    return rows


# ── Firewall pair ────────────────────────────────────────────────────────────

_HA_UNIT = re.compile(
    r"^(?P<role>Primary|Secondary|Master|Slave)\s*:\s*(?P<name>\S+)\s*,\s*(?P<serial>[^,\s]+)\s*,\s*(?:HA )?cluster index",
    re.I,
)
_HA_STATUS = re.compile(r"^\s+(?P<serial>\S+?)\(updated[^)]*\):\s*(?P<told>\S*)\s*$")
_HA_PORT = re.compile(r"^\s+(?P<port>[\w./-]+): (?P<told>.+)$")
_HA_MODES = {"a-p": "active-passive", "a-a": "active-active", "standalone": "standalone"}


def _fortios_pair(text: str) -> dict[str, Any] | None:
    """The pair of ``get system ha status``; ``None`` when the answer names
    no mode."""
    mode_line = re.search(r"^Mode:\s*(.+?)\s*$", text, re.MULTILINE)
    if not mode_line:
        return None
    told = mode_line.group(1).lower()
    mode = next((name for word, name in _HA_MODES.items() if word in told), told)
    health = re.search(r"^HA Health Status:\s*(.+?)\s*$", text, re.MULTILINE)
    sync: dict[str, bool] = {}
    monitored: list[dict[str, Any]] = []
    units: list[dict[str, Any]] = []
    section, unit = "", ""
    for line in text.splitlines():
        if line and not line[0].isspace():
            section, unit = line.split(":")[0].strip().lower(), ""
            found = _HA_UNIT.match(line)
            if found and not any(row["serial"] == found["serial"] for row in units):
                role = "primary" if found["role"].lower() in ("primary", "master") else "secondary"
                units.append({"name": found["name"], "serial": found["serial"], "role": role, "in_sync": None})
            continue
        status = _HA_STATUS.match(line)
        if section == "configuration status" and status:
            sync[status["serial"]] = status["told"].lower() == "in-sync"
        elif section == "mondev stats" and status:
            unit = status["serial"]
        elif section == "mondev stats" and unit:
            port = _HA_PORT.match(line)
            if port:
                words = [word.strip().lower() for word in port["told"].split(",")]
                up = True if "up" in words else False if "down" in words else None
                monitored.append({"unit": unit, "interface": port["port"], "up": up})
    for row in units:
        row["in_sync"] = sync.get(row["serial"])
    secondary = [row for row in units if row["role"] == "secondary"]
    paired = mode != "standalone" and bool(secondary)
    healthy = health.group(1).strip().upper() == "OK" if health else None
    return {
        "paired": paired,
        "mode": mode,
        "health": health.group(1).strip() if health else "",
        "units": units,
        "standby_ready": (healthy if healthy is not None else None) if paired else False,
        "in_sync": (all(sync.values()) if sync else None) if paired else None,
        "monitored": sorted(monitored, key=lambda row: (row["unit"], row["interface"])),
    }


# ── What each platform is asked ──────────────────────────────────────────────

_IOS_OSPF_INTERFACES = "show ip ospf interface brief"
_IOS_OSPF_NEIGHBORS = "show ip ospf neighbor"
_IOS_OSPF_DATABASE = "show ip ospf database {read}"
_IOS_BGP_SUMMARY = "show bgp ipv4 unicast summary"
_IOS_BGP_NEIGHBORS = "show bgp ipv4 unicast neighbors"
_IOS_BGP_TABLE = "show bgp ipv4 unicast"
_IOS_BGP_ADVERTISED = "show bgp ipv4 unicast neighbors {peer} advertised-routes"
_IOS_HSRP = "show standby"
_IOS_VRRP = "show vrrp"
_IOS_STP_DETAIL = "show spanning-tree detail"
_IOS_STP_INCONSISTENT = "show spanning-tree inconsistentports"

_FORTIOS_OSPF_INTERFACES = "get router info ospf interface"
_FORTIOS_OSPF_NEIGHBORS = "get router info ospf neighbor"
_FORTIOS_OSPF_DATABASE = "get router info ospf database {read} lsa"
_FORTIOS_BGP_SUMMARY = "get router info bgp summary"
_FORTIOS_BGP_NEIGHBORS = "get router info bgp neighbors"
_FORTIOS_BGP_TABLE = "get router info bgp network"
_FORTIOS_PAIR = "get system ha status"


def _profile(device_type: str | None) -> str:
    """The platform whose readers a device type gets: a path trace platform
    key, or empty for a type no platform names (the path trace reads such a
    type as Cisco IOS; its routing state is not guessed)."""
    flavour = str(device_type or "").strip().lower()
    platform = platforms.platform_of(flavour)
    if not any(word in flavour for word in platform.matches):
        return ""
    return platform.key


def _state_reads(device_type: str | None, read: str) -> tuple[str, ...]:
    return tuple(get_driver(device_type).show_commands.state.get(read, ()))


def _ospf_plan(outputs: Outputs, interfaces: str, neighbors: str, database: str, *, brief: bool) -> list[str]:
    text = _text(outputs, interfaces)
    rows = _ospf_interfaces_brief(text) if brief else _ospf_interfaces_detail(text)
    reads = [database.format(read=read) for read in _LSA_READS] if rows else []
    return [interfaces, neighbors, *reads]


def _bgp_plan(outputs: Outputs, summary: str, neighbors: str, table: str, advertised: str) -> list[str]:
    told = _bgp_summary(_text(outputs, summary))
    if not told["running"]:
        return [summary]
    if told["entries"] > BGP_READ_LIMIT:
        return [summary, neighbors]
    commands = [summary, neighbors, table]
    if advertised and neighbors in outputs:
        peers = _outside_peers(told, _bgp_neighbors(_text(outputs, neighbors)))
        commands += [advertised.format(peer=peer) for peer in peers]
    return commands


def _plan(device_type: str | None, outputs: Outputs) -> dict[str, list[str] | None]:
    """Kind -> the commands it is read with, given what was answered so far.
    ``None``: the platform has no reader for the kind."""
    profile = _profile(device_type)
    plan: dict[str, list[str] | None] = dict.fromkeys(KINDS)
    if profile == "ios":
        plan["ospf"] = _ospf_plan(outputs, _IOS_OSPF_INTERFACES, _IOS_OSPF_NEIGHBORS, _IOS_OSPF_DATABASE, brief=True)
        plan["bgp"] = _bgp_plan(outputs, _IOS_BGP_SUMMARY, _IOS_BGP_NEIGHBORS, _IOS_BGP_TABLE, _IOS_BGP_ADVERTISED)
        plan["gateway"] = [_IOS_HSRP, _IOS_VRRP]
        plan["spanning_tree"] = [_IOS_STP_DETAIL, _IOS_STP_INCONSISTENT, *_state_reads(device_type, "err_disabled")]
    elif profile == "fortios":
        plan["ospf"] = _ospf_plan(
            outputs, _FORTIOS_OSPF_INTERFACES, _FORTIOS_OSPF_NEIGHBORS, _FORTIOS_OSPF_DATABASE, brief=False
        )
        plan["bgp"] = _bgp_plan(outputs, _FORTIOS_BGP_SUMMARY, _FORTIOS_BGP_NEIGHBORS, _FORTIOS_BGP_TABLE, "")
        plan["pair"] = [_FORTIOS_PAIR]
    if profile and plan["gateway"] is None:
        reads = list(_state_reads(device_type, "fhrp"))
        if profile == "eos":
            reads.append(_VARP_COMMAND)
        plan["gateway"] = reads or None
    if profile:
        plan["port_channel"] = list(_state_reads(device_type, "port_channels")) or None
    return plan


def next_commands(device_type: str | None, outputs: Outputs) -> tuple[str, ...]:
    """The commands to send now: those of the plan that are on the driver's
    allow list and have no answer in ``outputs`` yet, each once. Empty when
    the capture is complete (or nothing can be read)."""
    allowed = get_driver(device_type).show_commands
    due: dict[str, None] = {}
    for commands in _plan(device_type, outputs).values():
        for command in commands or ():
            if command not in outputs and allowed.allows(command):
                due[command] = None
    return tuple(due)


# ── Reading the answers ──────────────────────────────────────────────────────


def _unread(commands: Iterable[str], outputs: Outputs) -> bool:
    """Whether the device did not answer one of ``commands``."""
    return any(outputs.get(command, ("", "NotRead"))[1] for command in commands)


def _refused(outputs: Outputs, command: str) -> bool:
    return command_rejected(outputs.get(command, ("", ""))[0])


# What a device says of a protocol it does not run.
_OSPF_OFF = re.compile(r"ospf\b.*\b(?:not enabled|not running|not configured|no router process)", re.I)
_BGP_OFF = re.compile(r"bgp\b.*\bnot (?:active|running|enabled|configured)", re.I)
_OSPF_BRIEF_HEAD = re.compile(r"^Interface[ \t]+PID[ \t]+Area\b.*", re.MULTILINE)


def _not_understood(outputs: Outputs, command: str, off: re.Pattern[str]) -> Record | None:
    """The record for an answer that gave nothing to read, unless it is one
    that says the protocol does not run: an empty answer, the device's own
    "not active" line (``off``) or a recognised empty interface list.
    A refusal or any other text is not "it does not run here"."""
    if _refused(outputs, command):
        return _unknown(REFUSED.format(command=command))
    text = _text(outputs, command)
    if command == _IOS_OSPF_INTERFACES and (heading := _OSPF_BRIEF_HEAD.search(text)):
        # Skipped rows (for example, unnumbered tunnels) are not an empty table.
        if not text[heading.end() :].strip():
            return None
    elif command == _FORTIOS_OSPF_INTERFACES and _OSPF_IF_HEAD.search(text):
        return None
    elif not text.strip() or off.search(text):
        return None
    return _unknown(NOT_RECOGNISED.format(command=command))


def _parse_ospf(profile: str, commands: list[str], outputs: Outputs) -> Record:
    interfaces_command, neighbors_command, *database = commands
    text = _text(outputs, interfaces_command)
    interfaces = _ospf_interfaces_brief(text) if profile == "ios" else _ospf_interfaces_detail(text)
    if not interfaces:
        unread = _not_understood(outputs, interfaces_command, _OSPF_OFF)
        if unread is not None:
            return unread
        return _record({"running": False, "processes": [], "interfaces": [], "neighbors": []})
    refused = next((command for command in database if _refused(outputs, command)), "")
    if refused and refused.split()[-1 if profile == "ios" else -2] in ("router", "network"):
        return _unknown(REFUSED.format(command=refused))
    return _ospf_record(
        interfaces, _ospf_neighbors(_text(outputs, neighbors_command)), [_text(outputs, c) for c in database]
    )


def _parse_bgp(commands: list[str], outputs: Outputs, keep: tuple[ipaddress.IPv4Network, ...]) -> Record:
    summary_command = commands[0]
    summary = _bgp_summary(_text(outputs, summary_command))
    if not summary["running"]:
        unread = _not_understood(outputs, summary_command, _BGP_OFF)
        if unread is not None:
            return unread
        table = {"read": True, "reason": "", "paths": [], "prefixes_seen": 0}
        return _record({"running": False, "sessions": [], "table": table, "advertised": {}})
    neighbors_command = commands[1]
    table_command = commands[2] if len(commands) > 2 else ""
    if table_command and _refused(outputs, table_command):
        return _unknown(REFUSED.format(command=table_command))
    advertised = {command.split()[-2]: _text(outputs, command) for command in commands[3:]}
    return _bgp_record(
        summary,
        _text(outputs, neighbors_command),
        table_command,
        _text(outputs, table_command) if table_command else None,
        advertised,
        keep,
    )


def _state_area(
    device_type: str | None, area: str, commands: list[str], outputs: Outputs
) -> tuple[dict[str, str], Record | None]:
    """The items of a state capture area (``device_state.parse_state``), and
    the record that says why there are none to read when there are none."""
    reads = {command: outputs[command] for command in commands if command in outputs}
    told = device_state.parse_state(device_type, reads, (area,))[area]
    if told["status"] == "failed":
        return {}, _unknown(str(told["error"]))
    if told["status"] == "ok" and told["items"] is None:
        return {}, _unknown(TOO_LARGE, truncated=True)
    return dict(told["items"] or {}), None


def _parse_gateway(device_type: str | None, profile: str, commands: list[str], outputs: Outputs) -> Record:
    groups: list[dict[str, Any]] = []
    if profile == "ios":
        for protocol, command in (("hsrp", _IOS_HSRP), ("vrrp", _IOS_VRRP)):
            if _refused(outputs, command):
                return _unknown(REFUSED.format(command=command))
            found = _groups_detail(protocol, _text(outputs, command))
            if found is None:
                return _unknown(NOT_RECOGNISED.format(command=command))
            groups += found
        return _record({"groups": groups})
    brief = [command for command in commands if command != _VARP_COMMAND]
    items, failed = _state_area(device_type, "fhrp", brief, outputs)
    if failed is not None:
        return failed
    groups = _groups_brief(items)
    if profile == "aoscx":
        settings: dict[tuple[str, str], tuple[int, bool]] = {}
        for command in brief:
            settings.update(_cx_vrrp_settings(_text(outputs, command)))
        for group in groups:
            if (group["interface"], group["group"]) in settings:
                group["priority"], group["preempt"] = settings[(group["interface"], group["group"])]
    if profile == "eos":
        groups += _varp_groups(_text(outputs, _VARP_COMMAND))
    return _record({"groups": groups})


def _parse_port_channel(device_type: str | None, profile: str, commands: list[str], outputs: Outputs) -> Record:
    items, failed = _state_area(device_type, "port_channels", commands, outputs)
    if failed is not None:
        return failed
    return _record({"channels": _channels(profile, items)})


def _parse_spanning_tree(device_type: str | None, commands: list[str], outputs: Outputs) -> Record:
    required = (_IOS_STP_DETAIL, _IOS_STP_INCONSISTENT)
    for command in required:
        if _refused(outputs, command):
            return _unknown(REFUSED.format(command=command))
    detail = _stp_detail(_text(outputs, _IOS_STP_DETAIL))
    if detail is None:
        return _unknown(NOT_RECOGNISED.format(command=_IOS_STP_DETAIL))
    instances, truncated = detail
    if truncated:
        return _unknown(TOO_LARGE, truncated=True)
    inconsistent = _stp_inconsistent(_text(outputs, _IOS_STP_INCONSISTENT))
    if inconsistent is None:
        return _unknown(NOT_RECOGNISED.format(command=_IOS_STP_INCONSISTENT))
    # None: the platform has no table of err-disabled ports to read.
    err_disabled: dict[str, str] | None = None
    extra = [command for command in commands if command not in required]
    if extra:
        err_disabled, failed = _state_area(device_type, "err_disabled", extra, outputs)
        if failed is not None:
            return failed
    return _record(
        {
            "running": bool(instances),
            "instances": instances,
            "inconsistent": inconsistent,
            "err_disabled": err_disabled,
        }
    )


def _parse_pair(commands: list[str], outputs: Outputs) -> Record:
    command = commands[0]
    if _refused(outputs, command):
        return _unknown(REFUSED.format(command=command))
    pair = _fortios_pair(_text(outputs, command))
    return _record(pair) if pair is not None else _unknown(NOT_RECOGNISED.format(command=command))


def parse(device_type: str | None, outputs: Outputs, keep: Iterable[str] = ()) -> dict[str, Record | None]:
    """The routing state of a device from ``{command: (output, error type)}``.

    ``keep``: networks whose BGP prefixes are stored beside the ones
    ``_kept`` always stores. See the module docstring for the result.
    """
    profile = _profile(device_type)
    allowed = get_driver(device_type).show_commands
    networks = tuple(ipaddress.IPv4Network(text, strict=False) for text in keep)
    result: dict[str, Record | None] = {}
    for kind, commands in _plan(device_type, outputs).items():
        if not commands:
            result[kind] = _unknown(NOT_ON_PLATFORM)
            continue
        barred = next((command for command in commands if not allowed.allows(command)), "")
        if barred:
            result[kind] = _unknown(NOT_ALLOWED.format(command=barred))
            continue
        if _unread(commands, outputs):
            result[kind] = None
            continue
        if kind == "ospf":
            record = _parse_ospf(profile, commands, outputs)
        elif kind == "bgp":
            record = _parse_bgp(commands, outputs, networks)
        elif kind == "gateway":
            record = _parse_gateway(device_type, profile, commands, outputs)
        elif kind == "port_channel":
            record = _parse_port_channel(device_type, profile, commands, outputs)
        elif kind == "spanning_tree":
            record = _parse_spanning_tree(device_type, commands, outputs)
        else:
            record = _parse_pair(commands, outputs)
        if len(state_json(record)) > MAX_STATE_CHARS:
            record = _unknown(TOO_LARGE, truncated=True)
        result[kind] = record
    return result
