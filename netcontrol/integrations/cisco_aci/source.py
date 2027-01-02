"""APIC fabric identity and safe diagnostics for Sources."""

from __future__ import annotations

from netcontrol.integrations import fabric_source

from .client import CiscoAciApiError


def binding(options: dict) -> dict | None:
    try:
        return fabric_source.binding(options, "domain", "controllers")
    except ValueError:
        raise CiscoAciApiError("binding", stop=True) from None


def failure(kind: str, read: str = "") -> tuple[str, str]:
    """Use only local labels and allow-listed class names, never APIC response bodies."""
    if kind == "login":
        return "password", "APIC rejected the user name or password. Check the local account and password."
    if kind == "tls":
        return "certificate", "The APIC certificate is not trusted. Check the host name, expiry and issuing CA certificate."
    if kind in ("restricted", "unsupported_or_restricted"):
        subject = read or "the fabric inventory"
        detail = "APIC denied permission to read" if kind == "restricted" else "APIC cannot find or allow access to"
        return "permission", f"{detail} {subject}. Check read permission in security domain all."
    if kind == "identity":
        return "permission", "Cannot identify the fabric. Check read access to fabricNode and infraCont in domain all."
    if kind == "binding":
        return "identity", "The saved APIC fabric could not be confirmed. Add a separate source for another fabric."
    if kind == "changed":
        return "changed", "The Cisco ACI source changed. Reopen it and try again."
    if kind == "guard":
        return "address", "The APIC address is blocked. Check outbound access settings."
    if kind in ("busy", "lease_lost", "rate_limit"):
        return "request", "APIC is busy. Try again after the current collection or request limit clears."
    if kind in ("budget", "timeout"):
        return "timeout", "APIC did not finish responding in time."
    return "request", f"Could not read {read or 'the APIC API'}. Check the HTTPS address and API access."


def require_inventory(result: dict) -> None:
    if result.get("stopped") or not result.get("ok", True):
        error = result["errors"][-1]
        raise CiscoAciApiError(error["reason"], read=error["class"], stop=True)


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
