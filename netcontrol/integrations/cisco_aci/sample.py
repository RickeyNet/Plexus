"""Invented attributes from a single-pod APIC inventory, for offline collection."""

from datetime import UTC, datetime

from . import config
from .model import FIELDS, project
from .source import verify_identity

APIC_URL = "https://apic.example.com"
POD = "topology/pod-1"
CONTROLLER = POD + "/node-1"
LEAF = POD + "/node-101"
SPINE = POD + "/node-201"
PATH = POD + "/paths-101/pathep-[eth1/5]"
PAIR = POD + "/protpaths-101-102/pathep-[outside]"
ROUTED = "uni/tn-Sample/out-Transit"
BRIDGED = "uni/tn-Sample/l2out-Exchange"
TENANT = "uni/tn-Sample"
EPG = TENANT + "/ap-Store/epg-Web"
BACKEND = TENANT + "/ap-Store/epg-Backend"
ACCESS = POD + "/paths-101/pathep-[eth1/6]"
WEB_IP = "192.0.2.101"
BACKEND_IP = "192.0.2.102"


def sample_change(dn: str, created: str, user: str = "policy-editor") -> dict:
    return {
        "dn": f"uni/tn-Sample/mod-{user}", "affected": dn, "user": user, "created": created,
        "changeSet": "Example private APIC change text", "descr": "Example private APIC audit description",
    }


def sample_fault(parent: str = LEAF) -> dict:
    return {
        "dn": parent + "/fault-F1543", "code": "F1543", "cause": "node-down", "severity": "major",
        "lc": "raised", "created": "2026-12-01T00:00:00.001+00:00", "lastTransition": "2026-12-01T00:00:01.002Z",
        "occur": "1", "ack": "no", "descr": "Example private APIC description",
    }


def build_sample_raw(*, scan: config.Scan | None = None) -> dict:
    """Apply the same field projection and fabric identity checks as a live read."""
    data = sample_data()
    raw = {name: [project(name, {name: {"attributes": row}}, "") for row in data[name]] for name in FIELDS}
    if scan is not None:
        now = datetime.now(UTC).isoformat()
        for name in config.CONFIG_FIELDS:
            partition = config.Partition()
            for attrs in data[name]:
                partition.add(name, attrs)
            partition.pages.append((max(partition.attributes, default=""), now))
            scan[name] = {"": partition}
    return {
        **raw, "binding": verify_identity(APIC_URL, raw["fabricNode"], raw["infraCont"], None),
        "complete": True, "stopped": False, "errors": [], "stats": {},
        "parts": {
            name: {"complete": True, "reason": "complete" if rows else "empty", "items": len(rows)}
            for name, rows in raw.items()
        },
    }


def sample_data() -> dict[str, list[dict]]:
    ports = [(LEAF, "eth1/5"), (LEAF, "eth1/49"), (SPINE, "eth1/2"), (LEAF, "eth1/6")]
    l3node = ROUTED + "/lnodep-Border"
    l3if = l3node + "/lifp-Uplink"
    l2node = BRIDGED + "/lnodep-Bridge"
    l2if = l2node + "/lifp-Trunk"
    devices = [
        {"dn": CONTROLLER, "id": "1", "role": "controller", "name": "controller-one", "serial": "SAMPLE-C1",
         "address": "192.0.2.1", "model": "APIC", "version": "6.1(2a)"},
        {"dn": LEAF, "id": "101", "role": "leaf", "name": "border-leaf", "serial": "SAMPLE-L1",
         "address": "192.0.2.11", "model": "N9K", "version": "16.1(2a)", "fabricSt": "active"},
        {"dn": SPINE, "id": "201", "role": "spine", "name": "spine-one", "serial": "SAMPLE-S1",
         "address": "192.0.2.21", "model": "N9K", "version": "16.1(2a)", "fabricSt": "active"},
    ]
    ctx, bd = TENANT + "/ctx-Blue", TENANT + "/BD-Store"
    contract, filt = TENANT + "/brc-WebAccess", TENANT + "/flt-HTTPS"
    subject = contract + "/subj-Secure"
    clients = [
        {"dn": f"{group}/cep-02:00:00:00:00:0{i}", "mac": f"02:00:00:00:00:0{i}",
         "bdDn": bd, "vrfDn": ctx, "encap": f"vlan-10{i}"}
        for i, group in enumerate((EPG, BACKEND), 1)
    ]
    return {
        "fabricNode": devices,
        "fabricPod": [{"dn": POD, "id": "1"}],
        "infraCont": [{"dn": CONTROLLER + "/av", "fbDmNm": "ExampleFabric", "healthy": "yes"}],
        "infraWiNode": [{"dn": CONTROLLER + "/av/node-1", "podId": "1", "id": "1", "apicMode": "active",
                         "adminSt": "in-service", "operSt": "available", "health": "fully-fit"}],
        "topSystem": [{**node, "dn": node["dn"] + "/sys", "podId": "1", "state": "in-service"} for node in devices],
        "firmwareCtrlrRunning": [{"dn": CONTROLLER + "/sys/ctrlrfwstatuscont/ctrlrrunning", "version": "6.1(2a)"}],
        "firmwareRunning": [{"dn": dn + "/sys/fwstatuscont/running", "version": "16.1(2a)"} for dn in (LEAF, SPINE)],
        "fabricLink": [{"dn": POD + "/lnkcnt-101/lnk-101-1-49-to-201-1-2",
                        "n1": "101", "s1": "1", "p1": "49", "sp1": "0",
                        "n2": "201", "s2": "1", "p2": "2", "sp2": "0", "linkState": "ok", "wiringIssues": "none"}],
        "fabricPathEp": [{"dn": PATH, "name": "eth1/5"}, {"dn": PAIR, "name": "outside"},
                         {"dn": ACCESS, "name": "eth1/6"}],
        "l1PhysIf": [{"dn": f"{node}/sys/phys-[{port}]", "id": port, "adminSt": "up"} for node, port in ports],
        "ethpmPhysIf": [{"dn": f"{node}/sys/phys-[{port}]/phys", "operSt": "up", "operStQual": "none"}
                        for node, port in ports],
        "tunnelIf": [{"dn": LEAF + "/sys/tunnel-[tunnel1]", "id": "tunnel1", "src": "192.0.2.11",
                      "dest": "192.0.2.21", "adminSt": "up", "operSt": "up"}],
        "bgpPeerEntry": [{"dn": LEAF + "/sys/bgp/inst/dom-Sample:Blue/peer-[198.51.100.2/32]/ent-[198.51.100.2]",
                          "addr": "198.51.100.2", "localIp": "198.51.100.1", "operSt": "established"}],
        "ospfAdjEp": [{"dn": LEAF + "/sys/ospf/inst-default/dom-Sample:Blue/if-[eth1/5]/adj-192.0.2.25",
                       "id": "192.0.2.25", "peerIp": "198.51.100.2", "operSt": "full"}],
        "l3extOut": [{"dn": ROUTED, "name": "Transit"}],
        "l3extInstP": [{"dn": ROUTED + "/instP-Outside", "name": "Outside", "matchT": "AtleastOne"}],
        "l3extSubnet": [{"dn": ROUTED + "/instP-Outside/extsubnet-[203.0.113.0/24]",
                         "ip": "203.0.113.0/24", "scope": "import-security"}],
        "l3extRsEctx": [{"dn": ROUTED + "/rsectx", "tDn": "uni/tn-Sample/ctx-Blue", "state": "formed"}],
        "l3extLNodeP": [{"dn": l3node, "name": "Border"}],
        "l3extLIfP": [{"dn": l3if, "name": "Uplink"}],
        "l3extRsNodeL3OutAtt": [{"dn": f"{l3node}/rsnodeL3OutAtt-[{LEAF}]", "tDn": LEAF,
                                "rtrId": "192.0.2.11", "state": "formed"}],
        "l3extRsPathL3OutAtt": [{"dn": f"{l3if}/rspathL3OutAtt-[{PATH}]", "tDn": PATH, "addr": "198.51.100.1/30",
                                "ifInstT": "l3-port", "state": "formed"}],
        "l2extOut": [{"dn": BRIDGED, "name": "Exchange"}],
        "l2extInstP": [{"dn": BRIDGED + "/instP-Partners", "name": "Partners"}],
        "l2extRsEBd": [{"dn": BRIDGED + "/rseBd", "tDn": "uni/tn-Sample/BD-Exchange",
                       "encap": "vlan-100", "state": "formed"}],
        "l2extLNodeP": [{"dn": l2node, "name": "Bridge"}],
        "l2extLIfP": [{"dn": l2if, "name": "Trunk"}],
        "l2extRsPathL2OutAtt": [{"dn": f"{l2if}/rspathL2OutAtt-[{PAIR}]", "tDn": PAIR, "state": "formed"}],
        "fabricHealthTotal": [{"dn": "topology/health", "cur": "99", "updTs": "2026-12-01T12:00:00Z"}],
        "healthInst": [{"dn": TENANT + "/health", "cur": "95"}, {"dn": EPG + "/health", "cur": "94"}],
        "fvTenant": [{"dn": TENANT, "name": "Sample"}],
        "fvAp": [{"dn": TENANT + "/ap-Store", "name": "Store"}],
        "fvCtx": [{"dn": ctx, "name": "Blue", "pcEnfPref": "enforced"}],
        "fvBD": [{"dn": bd, "name": "Store", "unicastRoute": "yes", "arpFlood": "no"}],
        "fvRsCtx": [{"dn": bd + "/rsctx", "tDn": ctx, "state": "formed"}],
        "fvSubnet": [{"dn": bd + "/subnet-[192.0.2.97/27]", "ip": "192.0.2.97/27", "scope": "private", "ctrl": "nd"}],
        "fvAEPg": [{"dn": group, "name": group.split("epg-")[-1], "prefGrMemb": "exclude",
                    "pcEnfPref": "unenforced", "matchT": "AtleastOne"}
                    for group in (EPG, BACKEND)],
        "fvRsBd": [{"dn": group + "/rsbd", "tDn": bd, "state": "formed"} for group in (EPG, BACKEND)],
        "fvRsPathAtt": [{"dn": f"{EPG}/rspathAtt-[{ACCESS}]", "tDn": ACCESS, "state": "formed", "encap": "vlan-101"}],
        "fvCEp": clients,
        "fvIp": [{"dn": f"{client['dn']}/ip-[{addr}]", "addr": addr}
                 for client, addr in zip(clients, (WEB_IP, BACKEND_IP), strict=True)],
        "fvRsCEpToPathEp": [{"dn": f"{client['dn']}/rscEpToPathEp-[{ACCESS}]", "tDn": ACCESS, "state": "formed"}
                            for client in clients],
        "fvRsCons": [{"dn": EPG + "/rscons-WebAccess", "tDn": contract, "state": "formed"}],
        "fvRsProv": [{"dn": group + "/rsprov-WebAccess", "tDn": contract, "state": "formed", "matchT": "AtleastOne"}
                     for group in (BACKEND, ROUTED + "/instP-Outside")],
        "vzBrCP": [{"dn": contract, "name": "WebAccess", "scope": "context"}],
        "vzSubj": [{"dn": subject, "name": "Secure", "revFltPorts": "yes",
                    "consMatchT": "AtleastOne", "provMatchT": "AtleastOne"}],
        "vzConsLbl": [], "vzProvLbl": [], "vzConsCtrctLbl": [], "vzProvCtrctLbl": [],
        "vzConsSubjLbl": [], "vzProvSubjLbl": [],
        "vzRsSubjFiltAtt": [{"dn": subject + "/rssubjFiltAtt-HTTPS", "tDn": filt,
                             "state": "formed", "action": "permit"}],
        "vzFilter": [{"dn": filt, "name": "HTTPS"}],
        "vzEntry": [{"dn": filt + "/e-TLS", "name": "TLS", "etherT": "ip", "prot": "tcp",
                     "sFromPort": "unspecified", "sToPort": "unspecified", "dFromPort": "443", "dToPort": "443",
                     "tcpRules": "", "stateful": "no", "applyToFrag": "no"}],
        "vzRsFiltAtt": [], "vzRsSubjGraphAtt": [], "fvRsConsIf": [], "fvRsSecInherited": [],
        "fvRsProtBy": [], "vzRsAnyToProv": [], "vzRsAnyToCons": [],
    }
