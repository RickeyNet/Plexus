"""Public Manager settings, private identity binding and safe access diagnostics."""

from __future__ import annotations

from netcontrol.integrations import fabric_source
from netcontrol.integrations.fabric_source import (
    DEFAULT_OPTIONS as DEFAULT_OPTIONS,
    bound_options as bound_options,
    sanitize_options as sanitize_options,
)

from .client import BUCKETS, CiscoSdwanApiError

PROVIDER = "cisco_sdwan"
_PERMISSIONS = {
    "controllers": "Device Inventory: Controller read",
    "edges": "Device Inventory: Edge read",
    "devices": "Device Monitoring read",
    **dict.fromkeys(BUCKETS, "RBAC VPN read for site connectivity"),
    "transports": "Device Monitoring read for transports",
    "tunnels": "Device Monitoring read for BFD sessions",
    "quality": "Device Monitoring read for application-aware routing statistics",
    "routes": "Routing read for WAN edge routes",
    "policies": "Policy Configuration read for centralized policies and lists",
    "alarms": "Alarms read",
}
_MESSAGES = {
    "login": ("password", "Manager rejected the user name or password. Check the local account and password."),
    "expired": ("password", "Manager refused the session. Check the local user name and password."),
    "certificate": (
        "certificate",
        "The Manager certificate is not trusted. Check the host name and expiry or supply the issuing CA certificate.",
    ),
    "refused": ("permission", "The Manager account lacks read permission. Check its read-only group and device scope."),
    "invisible": ("permission", "No Manager is visible. Check Controller read permission and inventory scope."),
    "binding": ("identity", "The saved Manager identity could not be confirmed. Check the address and tenant."),
    "version": ("version", "This source requires Cisco Catalyst SD-WAN Manager 20.18.1."),
    "tenancy": ("request", "Check that Manager is in single-tenant mode and the tenant has not changed."),
    "guard": ("address", "The Manager address is blocked. Check the outbound access settings."),
    "changed": ("changed", "The Manager source changed. Reopen it and try again."),
    "busy": ("request", "Manager is busy. Try again when the current collection finishes."),
    "timeout": ("timeout", "Manager did not respond in time."),
    "rate_limit": ("rate_limit", "Manager reached its request limit. Try again later."),
    "connection": ("connection", "Could not reach Manager. Check its HTTPS address and port."),
}


def failure(exc: CiscoSdwanApiError) -> tuple[str, str]:
    return _MESSAGES.get(exc.kind, ("request", ""))[0], read_message(exc.read, exc.kind)


def binding(options: dict) -> dict | None:
    """Only a successful server-side check can set or change a binding."""
    try:
        return fabric_source.binding(options, "server", "managers")
    except ValueError:
        raise CiscoSdwanApiError("Invalid saved Manager identity", "binding") from None


def require_inventory(result: dict) -> None:
    """A failed required read must never replace the last working device list."""
    if result.get("ok", result.get("inventory_complete")):
        return
    for name, part in result["parts"].items():
        if not part["complete"] and part["reason"] != "not_tried":
            raise CiscoSdwanApiError("Manager read failed", part["reason"], read=name)
    raise CiscoSdwanApiError("No confirmed Manager", "invisible")


def read_message(name: str, reason: str) -> str:
    if name == "routes" and reason == "partial":
        return "Some WAN edge route tables were incomplete, stale or beyond the collection limit."
    if reason == "refused" and name in _PERMISSIONS:
        return f"Manager denied permission to read {name}. Check {_PERMISSIONS[name]}."
    return _MESSAGES.get(reason, ("request", "Could not read the Manager API. Check the server and API access."))[1]
