"""Read-only APIC policy versions, keyed by full managed-object DN within a source."""

from __future__ import annotations

import json
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import datetime
from operator import itemgetter

from .model import TENANT, select_attributes, timestamp

# Configuration is a separate projection of the APIC class responses. Keep
# explicit positive lists even for relations the map only checks for existence.
# No free-form descriptions, change sets, secrets, operational state or IDs
# assigned at runtime (seg, pcTag).
CONFIG_FIELDS = {
    "fvTenant": "name",
    "fvAp": "name prio",
    "fvCtx": "name pcEnfPref pcEnfDir bdEnforcedEnable knwMcastAct ipDataPlaneLearning",
    "fvBD": (
        "name unicastRoute arpFlood unkMacUcastAct unkMcastAct v6unkMcastAct multiDstPktAct "
        "ipLearning limitIpLearnToSubnets mac virtualMac mcastAllow ipv6McastAllow "
        "epMoveDetectMode hostBasedRouting enableRogueExcept intersiteBumTrafficAllow "
        "intersiteL2Stretch optimizeWanBandwidth type"
    ),
    "fvRsCtx": "tDn tnFvCtxName",
    "fvSubnet": "ip scope ctrl preferred virtual ipDPLearning enableVip",
    "fvAEPg": (
        "name pcEnfPref prefGrMemb matchT prio floodOnEncap fwdCtrl hasMcastSource "
        "isAttrBasedEPg shutdown exceptionTag intraCepIsolation"
    ),
    "fvRsBd": "tDn tnFvBDName",
    "fvRsPathAtt": "tDn encap primaryEncap mode instrImedcy",
    "fvRsProv": "tDn tnVzBrCPName matchT prio",
    "fvRsCons": "tDn tnVzBrCPName prio",
    "fvRsConsIf": "tDn tnVzCPIfName prio",
    "fvRsSecInherited": "tDn",
    "fvRsProtBy": "tDn tnVzTabooName",
    "vzBrCP": "name scope prio targetDscp",
    "vzSubj": "name revFltPorts consMatchT provMatchT prio targetDscp",
    "vzRsSubjFiltAtt": "tDn tnVzFilterName action directives priority",
    "vzRsFiltAtt": "tDn tnVzFilterName action directives priority",
    "vzRsSubjGraphAtt": "tDn tnVnsAbsGraphName",
    "vzRsAnyToProv": "tDn tnVzBrCPName matchT prio",
    "vzRsAnyToCons": "tDn tnVzBrCPName prio",
    "vzConsLbl": "name tag",
    "vzProvLbl": "name tag",
    "vzConsCtrctLbl": "name tag",
    "vzProvCtrctLbl": "name tag",
    "vzConsSubjLbl": "name tag",
    "vzProvSubjLbl": "name tag",
    "vzFilter": "name",
    "vzEntry": (
        "name etherT prot sFromPort sToPort dFromPort dToPort tcpRules stateful applyToFrag "
        "icmpv4T icmpv6T arpOpc matchDscp"
    ),
    "l3extOut": "name enforceRtctrl targetDscp mplsEnabled isShared useTemplate",
    "l3extInstP": "name matchT prefGrMemb prio targetDscp floodOnEncap",
    "l3extRsEctx": "tDn tnFvCtxName",
    "l3extSubnet": "ip scope aggregate",
    "l3extLNodeP": "name",
    "l3extLIfP": "name prio tag",
    "l3extRsNodeL3OutAtt": "tDn rtrId rtrIdLoopBack",
    "l3extRsPathL3OutAtt": "tDn ifInstT addr encap mode mtu autostate encapScope ipv6Dad llAddr mac",
    "l2extOut": "name targetDscp",
    "l2extInstP": "name matchT prefGrMemb prio targetDscp",
    "l2extRsEBd": "tDn tnFvBDName encap",
    "l2extLNodeP": "name",
    "l2extLIfP": "name prio",
    "l2extRsPathL2OutAtt": "tDn encap mode",
    "l1PhysIf": "id adminSt mtu speed autoNeg duplex layer mode fecMode linkDebounce accessVlan trunkVlans",
}


@dataclass
class Partition:
    """Projected rows and inclusive DN high-water marks of completed pages."""

    attributes: dict[str, dict[str, str]] = field(default_factory=dict)
    pages: list[tuple[str, str]] = field(default_factory=list)

    def add(self, name: str, attrs: dict) -> None:
        self.attributes[attrs["dn"]] = select_attributes(attrs, CONFIG_FIELDS[name])


Scan = dict[str, dict[str, Partition]]
Observations = dict[str, dict[str, list[tuple[str, str]]]]


def _observed_at(observed: dict, name: str, dn: str) -> str | None:
    partitions = observed.get(name)
    if not partitions or isinstance(partitions, str):
        return partitions  # Older captures recorded one time per class.
    # Physical interfaces may be read by pod or by node. Select the exact
    # partition first, then the page containing this DN (or its insertion
    # point, for the side of an addition/deletion where it was absent).
    pages = partitions.get("")
    if not pages:
        parts = dn.split("/", 3)
        pages = partitions.get("/".join(parts[:3])) or partitions.get("/".join(parts[:2]))
    if not pages:
        return None
    index = bisect_left(pages, dn, key=itemgetter(0))
    return pages[min(index, len(pages) - 1)][1]


@dataclass
class Capture:
    previous_check: str | None
    observed: Observations
    count: int
    body: str | None  # None means a successful, unchanged read.
    windows: dict[str, tuple[str, str]]
    audit: dict[str, list[dict]] = field(default_factory=dict)

    @property
    def checked_at(self) -> str:
        return max(pages[-1][1] for partitions in self.observed.values() for pages in partitions.values())

    def attribute(self, rows: list[dict]) -> None:
        """Only exact affected objects between their two page observations."""
        for row in rows:
            dn = row.get("affected", "")
            user = row.get("user", "").strip()
            if dn not in self.windows or not user or len(user) > 256 or not user.isprintable():
                continue
            created = timestamp(row.get("created", ""))
            start, end = self.windows[dn]
            if created and datetime.fromisoformat(start) < created <= datetime.fromisoformat(end):
                self.audit.setdefault(dn, []).append({"user": user, "created": created.isoformat()})


def prepare(raw: dict, previous: dict | None, scan: Scan) -> Capture | None:
    """A failed/unfinished config class is not evidence of object deletion."""
    observed: Observations = {}
    objects: dict[str, dict] = {}
    for name in CONFIG_FIELDS:
        part = raw["parts"].get(name, {})
        partitions = scan.get(name, {})
        if not part.get("complete") or not partitions:
            return None
        observed[name] = {}
        for root, partition in partitions.items():
            observed[name][root] = partition.pages
            for dn, attributes in partition.attributes.items():
                if dn in objects:
                    return None
                tenant = TENANT.match(dn)
                objects[dn] = {
                    "class": name, "tenant": tenant[0].removeprefix("uni/tn-") if tenant else None,
                    "attributes": attributes,
                }

    body = json.dumps(objects, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if not previous:
        return Capture(None, observed, len(objects), body, {})
    if previous["config_json"] == body:
        return Capture(previous["checked_at"], observed, len(objects), None, {})
    prior = json.loads(previous["config_json"])
    times = json.loads(previous["observed_json"])
    windows = {}
    for dn in prior.keys() | objects.keys():
        if prior.get(dn) != objects.get(dn):
            name = (objects.get(dn) or prior[dn])["class"]
            start = _observed_at(times, name, dn)
            end = _observed_at(observed, name, dn)
            if start and end:
                windows[dn] = (start, end)
    return Capture(previous["checked_at"], observed, len(objects), body, windows)


def review(versions: list[dict], compare: bool, query: str, offset: int, limit: int) -> dict:
    """Review one version or the net differences over a range of versions."""
    current = json.loads(versions[-1]["config_json"])
    prior = json.loads(versions[0]["config_json"]) if compare else {}
    audit: dict[str, list[dict]] = {}
    for version in versions[1:] if compare else versions:
        for dn, events in json.loads(version["audit_json"]).items():
            audit.setdefault(dn, []).extend(events)
    matches = []
    total = 0
    term = query.strip().casefold()
    for dn in sorted(prior.keys() | current.keys()):
        old, new = prior.get(dn), current.get(dn)
        if compare and old == new:
            continue
        obj = current[dn] if dn in current else prior[dn]
        item = {
            "dn": dn, "tenant": obj["tenant"], "class": obj["class"],
            "change": ("added" if not old else "removed" if not new else "modified") if compare else None,
            "before": old and old["attributes"], "after": new and new["attributes"],
            "audit": sorted(audit.get(dn, []), key=lambda e: e["created"]),
        }
        if term and term not in json.dumps(item, ensure_ascii=False).casefold():
            continue
        if offset <= total < offset + limit:
            matches.append(item)
        total += 1
    return {"objects": matches, "total": total, "secrets_masked": True}
