"""APIC health scores for alert rules and history, independent of availability."""

from netcontrol.integrations.vsphere.metrics import Metric

from . import PROVIDER
from .model import EPG, TENANT

FABRIC = "aci_fabric_health"
TENANT_SCORE = "aci_tenant_health"
EPG_SCORE = "aci_epg_health"
METRICS = {
    FABRIC: Metric("ACI fabric health", "score"),
    TENANT_SCORE: Metric("ACI tenant health", "score"),
    EPG_SCORE: Metric("ACI endpoint group health", "score"),
}


def is_metric(metric: object) -> bool:
    return metric in METRICS


def entity_values(raw: dict) -> list[dict]:
    """Only the score directly below the object, never a descendant's health."""
    result = []
    for family in ("fabricHealthTotal", "healthInst"):
        for row in raw.get(family) or []:
            parent, _, name = row["dn"].rpartition("/")
            if name != "health":
                continue
            if family == "fabricHealthTotal":
                if parent != "topology":
                    continue
                metric, label = FABRIC, raw.get("name") or raw["binding"]["domain"]
            elif TENANT.fullmatch(parent):
                metric, label = TENANT_SCORE, parent.removeprefix("uni/tn-")
            elif EPG.fullmatch(parent):
                metric, label = EPG_SCORE, parent.removeprefix("uni/")
            else:
                continue
            score = str(row.get("cur", ""))
            value = int(score) if score.isascii() and score.isdecimal() and len(score) <= 3 else None
            if value is not None and value > 100:
                value = None
            result.append({
                "entity_type": "health", "entity_id": parent, "name": f"{METRICS[metric].label}: {label}",
                "state": "unknown", "meta": {"metric": metric, "updated": row.get("updTs", "")},
                "values": {metric: value},
            })
    return result
