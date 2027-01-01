"""Private APIC fabric identity: the domain name alone is not unique."""

from __future__ import annotations

from .client import CiscoAciApiError


def verify_identity(address: str, nodes: list[dict], observers: list[dict], saved: dict | None) -> dict:
    controllers = {row["dn"]: row.get("serial", "").strip() for row in nodes if row["role"] == "controller"}
    serials = set(controllers.values())
    domains = {row.get("fbDmNm", "").strip() for row in observers}
    if (
        not controllers or len(serials) != len(controllers) or "" in serials
        or len(domains) != 1 or "" in domains
        or any(row["dn"].removesuffix("/av") not in controllers for row in observers)
    ):
        raise CiscoAciApiError("identity", stop=True)
    domain = domains.pop()
    if saved is not None:
        pinned = saved.get("controllers")
        if (
            saved.get("address") != address or saved.get("domain") != domain
            or not isinstance(pinned, list) or not all(isinstance(s, str) for s in pinned)
            or serials.isdisjoint(pinned)
        ):
            raise CiscoAciApiError("binding", stop=True)
    return {"address": address, "domain": domain, "controllers": sorted(serials)}
