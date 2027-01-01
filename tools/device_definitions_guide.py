"""Write, or check, the list of recognised makes in the device definitions guide.

``docs/device-definitions.md`` holds one section, "What Plexus recognises",
that says for every built-in device definition
(``netcontrol/device_definitions/<key>.yaml``) how a device of the kind is
recognised, what is read from it and what it names no source for. This script makes that
section from the definitions as Plexus loads them, so the guide cannot say
something the files do not.

With no arguments it rewrites the section in place and leaves the rest of
the guide as it is. With ``--check`` (the CI step) it changes nothing and
fails when:

* a built-in definition does not load (it would be missing from the list);
* the guide, or its generated section, is missing;
* the section differs from what the definitions give.

The section runs from its heading to the next heading of the same level.
Line endings are not compared: a checkout may hold the guide with CRLF.

Usage:
  python tools/device_definitions_guide.py
  python tools/device_definitions_guide.py --check
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from netcontrol import (  # noqa: E402
    device_definitions as dd,
    health_checks,
    power_units,
    storage_units,
    wireless_health,
)
from netcontrol.routes import metrics_engine  # noqa: E402

GUIDE = "docs/device-definitions.md"
HEADING = "## What Plexus recognises"
COMMAND = "python tools/device_definitions_guide.py"

IDENTITY_LABELS = {"name": "name", "model": "model", "serial": "serial number", "version": "software version"}
# What a definition's ``identity`` may leave out. The name is not listed:
# a device without a source for it keeps the name it was added with.
IDENTITY_GAPS = ("model", "serial", "version")

# A health kind (``health_checks.KINDS``) in the reader's words. Kinds that
# belong together share a label; a kind not listed here shows by its own
# name, so a new kind never breaks the list.
KIND_LABELS = {
    "power": "power supplies",
    "fan": "fans",
    "temperature": "temperature sensors",
    "module": "modules",
    "optics": "optics",
    "bgp_peer": "BGP peers",
    "ospf_neighbor": "OSPF neighbours",
    "isis_adjacency": "IS-IS adjacencies",
    "eigrp_neighbor": "EIGRP neighbours",
    "fhrp_group": "gateway redundancy groups",
    "lacp_bundle": "LACP bundles",
    "lacp_member": "LACP bundles",
    "poe_budget": "PoE",
    "poe_port": "PoE",
    "poe_supply": "PoE",
    "ha_peer": "high availability",
    "ha_link": "high availability",
    "stp_instance": "spanning tree",
    "ip_sla": "IP SLA",
    "ipsec_tunnel": "IPsec tunnels",
}
# The hardware kinds a reader expects of any device: named as not read
# when a definition's plan has no table for them.
HARDWARE_KINDS = ("power", "fan", "temperature")

# Readers in Python that a device type turns on beside its definition.
TYPE_READERS = (
    (power_units.READERS, "UPS or power strip state"),
    (storage_units.READERS, "storage state"),
    (wireless_health.TYPE_VENDORS, "wireless access points and clients"),
)

MAX_SHOWN = 3


def _cell(text: str) -> str:
    """Text safe inside a table cell."""
    return " ".join(str(text).split()).replace("|", "\\|")


def _code(values: tuple[str, ...]) -> str:
    shown = ", ".join(f"`{_cell(v)}`" for v in values[:MAX_SHOWN])
    more = len(values) - MAX_SHOWN
    return f"{shown} and {more} more" if more > 0 else shown


def _recognised_by(match: dd.Match) -> str:
    """Every part of ``match`` has to hold, so the parts are joined by "and"."""
    parts = []
    if match.sys_object_id:
        parts.append(f"the maker's number ({_code(match.sys_object_id)})")
    words = (*match.sys_descr_any, *match.sys_descr_all)
    if words:
        parts.append(f"its description ({_code(words)})")
    if match.answers:
        parts.append(f"an object it answers ({_code(match.answers)})")
    return " and ".join(parts)


def _metrics(definition: dd.Definition) -> tuple[list[str], list[str]]:
    """CPU, memory and uptime: read, and not read."""
    oids = definition.oids
    fallback = metrics_engine.VENDOR_OID_DEFAULTS["_fallback"]
    read: list[str] = []
    gaps: list[str] = []

    def add(label: str, keys: tuple[str, ...]) -> None:
        if not any(oids.get(key) for key in keys):
            gaps.append(label)
        elif all(oids.get(key) == fallback[key] for key in keys):
            read.append(f"{label} (standard objects)")
        else:
            read.append(label)

    add("CPU", ("cpu_oid",))
    add("memory", ("mem_used_oid", "mem_free_oid", "mem_total_oid"))
    if oids.get("uptime_oid"):
        read.append("uptime")
    else:
        gaps.append("uptime")
    return read, gaps


def _health(definition: dd.Definition) -> tuple[list[str], list[str]]:
    """The kinds of item whose state is read, and the hardware kinds that
    are not. Without a ``health`` section the type keeps its built-in plan."""
    plan = definition.plan if definition.plan is not None else health_checks.plan_for_device(definition.device_type)
    kinds = {kind for chain in plan for kind in chain.kinds}
    ordered = [k for k in KIND_LABELS if k in kinds] + sorted(kinds - set(KIND_LABELS))
    read = list(dict.fromkeys(KIND_LABELS.get(k, k.replace("_", " ")) for k in ordered))
    gaps = [KIND_LABELS[k] for k in HARDWARE_KINDS if k not in kinds]
    return read, gaps


def _row(definition: dd.Definition) -> str:
    types = ", ".join(f"`{t}`" for t in definition.device_types)
    discovery = [label for name, label in IDENTITY_LABELS.items() if definition.identity.get(name)]
    gaps = [IDENTITY_LABELS[name] for name in IDENTITY_GAPS if not definition.identity.get(name)]
    poll, metric_gaps = _metrics(definition)
    state, state_gaps = _health(definition)
    gaps += metric_gaps
    if state_gaps:
        gaps.append("state of " + ", ".join(state_gaps))
    if state:
        poll.append("state of " + ", ".join(state))
    poll += [label for readers, label in TYPE_READERS if definition.device_type in readers]
    if definition.readings:
        labels = [_cell(entry.label or entry.metric_name) for entry in definition.readings]
        poll.append("readings: " + ", ".join(labels))
    cells = (
        _cell(definition.vendor),
        _cell(definition.title),
        types,
        _recognised_by(definition.match),
        ", ".join(discovery) or "nothing",
        "; ".join(poll) or "nothing",
        "; ".join(gaps) or "nothing",
    )
    return "| " + " | ".join(cells) + " |"


def render(loaded: dd.Loaded) -> str:
    """The generated section, from its heading to its last line."""
    definitions = sorted(loaded.definitions, key=lambda d: (d.vendor.lower(), d.title.lower(), d.key))
    lines = [
        HEADING,
        "",
        f"Plexus has {len(definitions)} built-in device definition{'s' if len(definitions) != 1 else ''}. "
        "This list is made from the definition files "
        f"themselves (`{COMMAND}`), and a check fails when the two differ, so do not edit it by hand.",
        "",
        "| Maker | Kind of device | Device type | Recognised by | Read at discovery | Read at each poll | No source for |",
        "|---|---|---|---|---|---|---|",
        *(_row(definition) for definition in definitions),
    ]
    return "\n".join(lines) + "\n"


def split(text: str) -> tuple[str, str, str] | None:
    """The guide as (before, section, after), or None without the section."""
    lines = text.splitlines(keepends=True)
    start = next((n for n, line in enumerate(lines) if line.strip() == HEADING), None)
    if start is None:
        return None
    end = next((n for n in range(start + 1, len(lines)) if lines[n].startswith("## ")), len(lines))
    return "".join(lines[:start]), "".join(lines[start:end]), "".join(lines[end:])


def problems(root: Path) -> tuple[list[str], str | None]:
    """What stops the guide being right, and the guide's text with the
    section as it should be (None when it cannot be written)."""
    loaded = dd.load_folder()
    found = [f"a built-in definition does not load: {problem}" for problem in loaded.problems]
    path = root / GUIDE
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [*found, f"{GUIDE} is not readable: {type(exc).__name__}"], None
    newline = "\r\n" if "\r\n" in text else "\n"
    parts = split(text.replace("\r\n", "\n"))
    if parts is None:
        return [*found, f'{GUIDE} has no "{HEADING}" section'], None
    before, section, after = parts
    wanted = render(loaded) + ("\n" if after else "")
    if section != wanted:
        found.append(f'the "{HEADING[3:]}" section of {GUIDE} differs from the built-in definitions')
    return found, (before + wanted + after).replace("\n", newline)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="change nothing; fail when the list is out of date")
    args = parser.parse_args(argv)
    found, text = problems(ROOT)
    if args.check:
        for problem in found:
            print(f"ERROR: {problem}", file=sys.stderr)
        if found:
            print(f"Run: {COMMAND}", file=sys.stderr)
            return 1
        print(f"{GUIDE}: the list matches the built-in definitions.")
        return 0
    if text is None:
        for problem in found:
            print(f"ERROR: {problem}", file=sys.stderr)
        return 1
    (ROOT / GUIDE).write_bytes(text.encode("utf-8"))
    loading = [problem for problem in found if "does not load" in problem]
    for problem in loading:
        print(f"ERROR: {problem}", file=sys.stderr)
    print(f"Wrote {GUIDE}.")
    return 1 if loading else 0


if __name__ == "__main__":
    sys.exit(main())
