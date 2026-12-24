"""Readers of NX-OS show output, one for every caller.

A state capture (``netcontrol/device_state.py``) keeps the texts they return
to compare two reads; the upgrade checks (``CiscoNXOSDriver``) judge the same
rows. Pure text, no I/O.
"""

from __future__ import annotations

import re
from typing import NamedTuple

_MODULE_ROW = re.compile(
    r"^(?P<slot>\d+)\s+\d+\s+(?P<card>.*?)\s(?P<model>\S+)\s+(?P<status>[a-z][\w/-]*)(?:\s+\*)?\s*$"
)


class ModuleRow(NamedTuple):
    """One line of ``show module``. ``status`` is empty when the line could
    not be read, ``model`` when its column is blank."""

    kind: str  # "slot" or "xbar"
    slot: int
    card_type: str
    model: str
    status: str


def nxos_module_rows(text: str) -> list[ModuleRow]:
    """The modules and fabric modules of ``show module``. The software,
    serial number and diagnostic tables are left out."""
    rows: list[ModuleRow] = []
    kind = ""
    model_column = 0
    for line in text.splitlines():
        words = line.split()
        if words[:2] in (["Mod", "Ports"], ["Xbar", "Ports"]) and words[-1] == "Status":
            kind, model_column = "slot" if words[0] == "Mod" else "xbar", 0
        elif not words:
            kind = ""
        elif kind and words[0].startswith("-"):
            columns = [dashes.start() for dashes in re.finditer("-+", line)]
            model_column = columns[3] if len(columns) > 3 else 0
        elif kind and (found := _MODULE_ROW.match(line)):
            # A word that ends before the model column is the module type's.
            if found.end("model") > model_column:
                card, model = found["card"].strip(), found["model"]
            else:
                card, model = f"{found['card']} {found['model']}".strip(), ""
            rows.append(ModuleRow(kind, int(found["slot"]), card, model, found["status"]))
        elif kind and words[0].isdecimal():
            rows.append(ModuleRow(kind, int(words[0]), " ".join(words[1:]), "", ""))
    return rows


def nxos_modules(text: str) -> dict[str, str]:
    """The modules of ``show module``: model and status per slot, the model
    ``-`` where its column is blank."""
    return {
        f"{row.kind} {row.slot}": f"{row.model or '-'} {row.status}" for row in nxos_module_rows(text) if row.status
    }


def nxos_redundancy(text: str) -> tuple[str, str]:
    """``(operational mode, state of the other supervisor)`` of ``show system
    redundancy status``; the state is empty without a second supervisor."""
    mode = section = standby = ""
    for raw in text.splitlines():
        line = raw.strip()
        label, _, value = (part.strip() for part in line.partition(":"))
        if line.startswith(("This supervisor", "Other supervisor")):
            section = line.split()[0]
        elif label == "operational":
            mode = value
        elif section == "Other" and label == "Supervisor state" and value.lower() != "not present":
            standby = value
    return mode, standby


_PEER_LINK_ROW = re.compile(r"^\d+\s+Po\d+\s+(?P<status>up|down)\b", re.IGNORECASE)
_VPC_ROW = re.compile(r"^\d+\s+Po\d+\s+(?P<status>up|down)\*?\s", re.IGNORECASE)


def nxos_stack(text: str) -> dict[str, str]:
    """Supervisor redundancy (``show system redundancy status``: the
    operational mode and the other supervisor's state; no item without a
    second one) and vPC (``show vpc brief``: the peer's adjacency and
    keep-alive, and whether each vPC is up)."""
    items: dict[str, str] = {}
    mode, standby = nxos_redundancy(text)
    if standby:
        items["redundancy"] = f"mode {mode or '-'} standby {standby}"
    adjacency = alive = ""
    in_vpcs = False
    for raw in text.splitlines():
        line = raw.strip()
        label, _, value = (part.strip() for part in line.partition(":"))
        if label == "Peer status":
            adjacency = value
        elif label == "vPC keep-alive status":
            alive = value
        elif line in ("vPC status", "vPC Peer-link status"):
            in_vpcs = line == "vPC status"
        elif in_vpcs and (row := _VPC_ROW.match(line)):
            items[f"vpc {line.split()[0]}"] = f"vpc {row['status'].lower()}"
    if adjacency:
        items["vpc peer"] = f"{adjacency}, {alive or '-'}"
    return items


def nxos_vpc(text: str) -> tuple[dict[str, str], str]:
    """The ``label : value`` lines of ``show vpc brief`` or ``show vpc role``
    (labels in lower case), and the state of the peer-link."""
    values: dict[str, str] = {}
    peer_link = ""
    in_link = False
    for raw in text.splitlines():
        line = raw.strip()
        label, colon, value = (part.strip() for part in line.partition(":"))
        if line in ("vPC status", "vPC Peer-link status"):
            in_link = line == "vPC Peer-link status"
        elif in_link and (row := _PEER_LINK_ROW.match(line)):
            peer_link = row["status"].lower()
        elif colon and label:
            values.setdefault(label.lower(), value)
    return values, peer_link


_SUPPLY_ROW = re.compile(r"^(?P<number>\d+)\s+\S+\s.*\bW\s+(?P<status>[A-Za-z][A-Za-z /_-]*?)\s*$")


def nxos_environment(text: str) -> dict[str, str]:
    """The fans and power supplies of ``show environment``: a status each.
    Watts, speeds and the temperature table are left out."""
    items: dict[str, str] = {}
    section = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.endswith(":") and line[:-1] in ("Fan", "Power Supply", "Power Usage Summary", "Temperature"):
            section = line[:-1]
            continue
        if line.split()[:1] in (["Mod"], ["Module"]):  # a Nexus 7000's per-module power follows the supplies
            section = ""
        columns = re.split(r"\s{2,}", line)
        if section == "Fan" and len(columns) >= 3 and columns[0].startswith("Fan") and columns[-1] != "Status":
            items[f"fan {columns[0]}"] = columns[-1].lower().replace(" ", "-")  # "Not Ok" is not "ok"
        elif section == "Power Supply" and (found := _SUPPLY_ROW.match(line)):
            items[f"PS {found['number']}"] = found["status"].lower().replace(" ", "-")
    return items
