"""Allowed APIC inventory reads, projected fields and distinguished names."""

from __future__ import annotations

import ipaddress
import re
from datetime import UTC, datetime
from typing import Any

# Keep the policy reads independent: an empty class and a denied read have
# different meanings when evaluating the implicit inter-EPG deny.
POLICY = {
    "fvTenant": "name", "fvAp": "name", "fvCtx": "name seg pcEnfPref", "fvBD": "name seg unicastRoute",
    "fvRsCtx": "tDn tnFvCtxName state", "fvSubnet": "ip scope ctrl",
    "fvAEPg": "name pcTag pcEnfPref prefGrMemb matchT", "fvRsBd": "tDn tnFvBDName state",
    "fvRsPathAtt": "tDn encap mode instrImedcy state",
    "vzBrCP": "name scope", "fvRsProv": "tDn tnVzBrCPName state matchT", "fvRsCons": "tDn tnVzBrCPName state",
    "vzSubj": "name revFltPorts consMatchT provMatchT", "vzRsSubjFiltAtt": "tDn tnVzFilterName action state",
    "vzConsLbl": "name", "vzProvLbl": "name", "vzConsCtrctLbl": "name", "vzProvCtrctLbl": "name",
    "vzConsSubjLbl": "name", "vzProvSubjLbl": "name",
    "vzFilter": "name",
    "vzEntry": "name etherT prot sFromPort sToPort dFromPort dToPort tcpRules stateful applyToFrag icmpv4T icmpv6T",
    # Detect policy trees outside the common bidirectional filter model.
    "vzRsFiltAtt": "", "vzRsSubjGraphAtt": "", "fvRsConsIf": "", "fvRsSecInherited": "",
    "fvRsProtBy": "", "vzRsAnyToProv": "", "vzRsAnyToCons": "",
    "fvCEp": "mac encap bdDn vrfDn", "fvIp": "addr", "fvRsCEpToPathEp": "tDn state",
}
FIELDS = {
    "fabricNode": "id role name serial model address fabricSt version",
    "infraCont": "fbDmNm healthy",
    "fabricPod": "id",
    "topSystem": "id podId role serial state version",
    "infraWiNode": "podId id name addr apicMode adminSt operSt health",
    "firmwareCtrlrRunning": "version",
    "firmwareRunning": "version",
    "fabricLink": "n1 s1 p1 sp1 n2 s2 p2 sp2 linkState wiringIssues",
    "fabricPathEp": "name",
    "l1PhysIf": "id adminSt mtu speed autoNeg",
    "ethpmPhysIf": "operSt operStQual",
    "tunnelIf": "id src dest tType adminSt operSt",
    "bgpPeerEntry": "addr localIp operSt",
    "ospfAdjEp": "id peerIp operSt",
    "l3extOut": "name",
    "l3extInstP": "name matchT",
    "l3extRsEctx": "tDn tnFvCtxName state",
    "l3extSubnet": "ip scope",
    "l3extLNodeP": "name",
    "l3extLIfP": "name",
    "l3extRsNodeL3OutAtt": "tDn rtrId state",
    "l3extRsPathL3OutAtt": "tDn ifInstT addr encap state",
    "l2extOut": "name",
    "l2extInstP": "name",
    "l2extRsEBd": "tDn tnFvBDName encap state",
    "l2extLNodeP": "name",
    "l2extLIfP": "name",
    "l2extRsPathL2OutAtt": "tDn state",
    "fabricHealthTotal": "cur updTs",
    "healthInst": "cur updTs",
    **POLICY,
}
# Only the separate vendor feed reads faultInst. Never copy free-form APIC
# descriptions, which can include unrelated objects or secrets, into a snapshot.
READ_FIELDS = {
    **FIELDS, "faultInst": "code cause severity lc created lastTransition occur ack",
    # Never collect the free-form changeSet or description from the audit log.
    "aaaModLR": "affected user created",
}
REQUIRED = ("fabricNode", "infraCont")
PARTITIONED = {"l1PhysIf", "ethpmPhysIf", "tunnelIf", "bgpPeerEntry", "ospfAdjEp"}
POD = re.compile(r"topology/pod-([1-9][0-9]*)")
NODE = re.compile(POD.pattern + r"/node-([1-9][0-9]*)")
_ID = r"[1-9][0-9]*"
_NAME = r"[^/\[\]]+"
_TENANT = rf"uni/tn-{_NAME}"
TENANT = re.compile(_TENANT)
EPG = re.compile(rf"{_TENANT}/ap-{_NAME}/epg-{_NAME}")
_LINK_END = rf"({_ID})-({_ID})-({_ID})"
_LINK = re.compile(rf"{POD.pattern}/lnkcnt-{_ID}/lnk-{_LINK_END}-to-{_LINK_END}")
FABRIC_ROUTING_PROFILE = re.compile(rf"{_TENANT}/fabricExtConnP-{_ID}/fabricExtRoutingP-{_NAME}")
_PATH = re.compile(
    rf"{POD.pattern}/(?:paths-{_ID}(?:/extpaths-{_ID})?"
    rf"|protpaths-{_ID}-{_ID}(?:/extprotpaths-{_ID}-{_ID})?)/pathep-\[(?P<port>{_NAME}(?:/{_NAME})*)\]"
)
_ATTACHMENTS = {
    "l3extRsNodeL3OutAtt": ("l3extLNodeP", "rsnodeL3OutAtt", "fabricNode"),
    "l3extRsPathL3OutAtt": ("l3extLIfP", "rspathL3OutAtt", "fabricPathEp"),
    "l2extRsPathL2OutAtt": ("l2extLIfP", "rspathL2OutAtt", "fabricPathEp"),
}
_EXTERNAL = {
    "l3extRsEctx": rf"{_TENANT}/out-{_NAME}/rsectx",
    "l2extRsEBd": rf"{_TENANT}/l2out-{_NAME}/rseBd",
}
for _family, _prefix in (("l3ext", "out"), ("l2ext", "l2out")):
    _out = rf"{_TENANT}/{_prefix}-{_NAME}"
    _EXTERNAL.update({
        _family + "Out": _out,
        _family + "InstP": rf"{_out}/instP-{_NAME}",
        _family + "LNodeP": rf"{_out}/lnodep-{_NAME}",
        _family + "LIfP": rf"{_out}/lnodep-{_NAME}/lifp-{_NAME}",
    })


def attachment(name: str, row: dict) -> tuple[str, str] | None:
    """Check the typed owner and embedded target, including nested port brackets."""
    if name not in _ATTACHMENTS:
        return None
    owner, relation, target_class = _ATTACHMENTS[name]
    parts = segments(row["dn"])
    if not re.fullmatch(_EXTERNAL[owner], "/".join(parts[:-1])):
        raise ValueError
    target = row.get("tDn", "")
    pattern = NODE if target_class == "fabricNode" else _PATH
    if not pattern.fullmatch(target) or parts[-1] != f"{relation}-[{target}]":
        raise ValueError
    return owner, target_class


def _external_identity(name: str, row: dict[str, str], parts: list[str]) -> None:
    if attachment(name, row):
        return
    if name == "l3extSubnet":
        owner = "/".join(parts[:-1])
        if not re.fullmatch(_EXTERNAL["l3extInstP"], owner) and not FABRIC_ROUTING_PROFILE.fullmatch(owner):
            raise ValueError
        subnet = re.fullmatch(r"extsubnet-\[([^/\[\]]+/[0-9]+)\]", parts[-1])
        if not subnet or subnet[1] != row.get("ip"):
            raise ValueError
    elif not re.fullmatch(_EXTERNAL[name], row["dn"]):
        raise ValueError
    if name in ("l3extRsEctx", "l2extRsEBd") and row.get("tDn"):
        prefix = "ctx" if name == "l3extRsEctx" else "BD"
        if not re.fullmatch(rf"{_TENANT}/{prefix}-{_NAME}", row["tDn"]):
            raise ValueError


def timestamp(text: str) -> datetime | None:
    try:
        value = datetime.fromisoformat(text)
        return value.astimezone(UTC) if value.tzinfo else None
    except (ValueError, OverflowError):
        return None


def segments(dn: str) -> list[str]:
    """A relation or path can embed a complete DN or interface name in brackets."""
    if not dn or len(dn) > 4096 or not dn.isprintable() or any(c in dn for c in "\\?#%"):
        raise ValueError
    depth = start = 0
    parts = []
    for index, char in enumerate(dn):
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth < 0:
                raise ValueError
        elif char == "/" and not depth:
            parts.append(dn[start:index])
            start = index + 1
    parts.append(dn[start:])
    if depth or any(part in ("", ".", "..") for part in parts):
        raise ValueError
    return parts


def select_attributes(attrs: dict, fields: str) -> dict[str, str]:
    """Copy only approved scalar attributes for the requesting projection."""
    row = {}
    for key in fields.split():
        if key in attrs:
            value = attrs[key]
            if type(value) not in (str, int):
                raise ValueError
            row[key] = str(value)
    return row


def project(name: str, item: Any, root: str) -> dict[str, str]:
    if not isinstance(item, dict) or list(item) != [name] or not isinstance(item[name], dict):
        raise ValueError
    attrs = item[name].get("attributes")
    if not isinstance(attrs, dict) or not isinstance(attrs.get("dn"), str):
        raise ValueError
    row = {"dn": attrs["dn"], **select_attributes(attrs, READ_FIELDS[name])}
    dn = row["dn"]
    parts = segments(dn)
    if name == "aaaModLR":
        return row
    if root and not dn.startswith(root + "/"):
        raise ValueError
    if name == "fabricNode":
        match = NODE.fullmatch(dn)
        if not match or match[2] != row.get("id") or not row.get("role", "").strip():
            raise ValueError
    elif name == "fabricPod":
        match = POD.fullmatch(dn)
        if not match or match[1] != row.get("id"):
            raise ValueError
    elif name == "fabricPathEp":
        match = _PATH.fullmatch(dn)
        if not match or match["port"] != row.get("name"):
            raise ValueError
    elif name == "fabricLink":
        match = _LINK.fullmatch(dn)
        endpoints = tuple(row.get(k) for k in ("n1", "s1", "p1", "n2", "s2", "p2"))
        if not match or match.groups()[1:] != endpoints:
            raise ValueError
    elif name in POLICY:
        # A class read can include other parents (e.g. management EPGs).
        # Only direct children of typed objects participate in the projection.
        if parts[0] != "uni" or len(parts) < 2:
            raise ValueError
        row["parent"] = "/".join(parts[:-1])
        if name == "fvIp":
            match = re.fullmatch(r"ip-\[([^\[\]]+)\]", parts[-1])
            if not match or ipaddress.ip_address(match[1]) != ipaddress.ip_address(row.get("addr", "")):
                raise ValueError
        if name == "fvCEp" and EPG.fullmatch(row["parent"]):
            if not row.get("mac") or parts[-1].lower() != "cep-" + row["mac"].lower():
                raise ValueError
        if name in ("fvRsCEpToPathEp", "fvRsPathAtt") and row.get("tDn"):
            relation = "rscEpToPathEp" if name == "fvRsCEpToPathEp" else "rspathAtt"
            if not _PATH.fullmatch(row["tDn"]) or parts[-1] != f"{relation}-[{row['tDn']}]":
                raise ValueError
    elif name == "faultInst":
        if len(parts) < 2 or not re.fullmatch(r"fault-F[0-9]+", parts[-1]):
            raise ValueError
        row["parent"] = "/".join(parts[:-1])
    elif name in ("fabricHealthTotal", "healthInst"):
        # These classes also contain unrelated scores. Only exact parent
        # DNs are used by the health tracker.
        pass
    elif name.startswith(("l2ext", "l3ext")):
        _external_identity(name, row, parts)
    else:
        match = NODE.fullmatch("/".join(parts[:3]))
        if not match or len(parts) < 4 or parts[3] != ("av" if name.startswith("infra") else "sys"):
            raise ValueError
        if name == "topSystem" and (row.get("podId"), row.get("id")) != match.groups():
            raise ValueError
    return row
