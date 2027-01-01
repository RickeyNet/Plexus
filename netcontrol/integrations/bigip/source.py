"""Settings, read access and safe messages for an F5 BIG-IP source."""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.bigip import client as api
from netcontrol.integrations.bigip.collector import (
    DEVICES_READ,
    EXTRA_READS,
    MIN_VERSION,
    READS,
    Read,
    is_true,
    reporting_device,
    version_tuple,
)
from netcontrol.integrations.http_common import clean_ca_pem

PROVIDER = "bigip"
DEFAULT_OPTIONS = {"username": "", "ca_pem": "", "login_provider": api.DEFAULT_LOGIN_PROVIDER}
NO_USERNAME = "Enter the BIG-IP user name"
NO_PASSWORD = "Enter the BIG-IP password"
PERMISSION = "The BIG-IP account lacks permission to read the inventory. Check its role and partition access."
_MESSAGES = {
    api.KIND_CREDENTIALS: ("password", "BIG-IP rejected the user name or password. Check both and the login provider."),
    api.KIND_CERTIFICATE: (
        "certificate",
        "The BIG-IP certificate is not trusted. Check the host name and expiry, or supply the issuing CA certificate.",
    ),
    api.KIND_FORBIDDEN: ("permission", PERMISSION),
    api.KIND_TOKEN_LIMIT: ("token_limit", "BIG-IP has no free tokens for this account. Wait for a token to expire."),
    api.KIND_SIGN_IN_LIMIT: ("sign_in_limit", "Too many BIG-IP sign-ins. Wait a minute before trying again."),
    api.KIND_GUARD: ("address", "The BIG-IP management address is blocked. Check the outbound access settings."),
    api.KIND_TIMEOUT: ("timeout", "BIG-IP did not respond in time."),
    api.KIND_UNREACHABLE: ("connection", "Could not reach BIG-IP. Check the management address and port."),
    api.KIND_RATE_LIMITED: ("rate_limit", "BIG-IP refused more requests. Try again later."),
    api.KIND_REDIRECT: ("address", "BIG-IP redirected the request. Enter the direct HTTPS management address."),
    "unsupported": ("version", "This BIG-IP release is too old. Plexus requires BIG-IP 13.1 or later."),
    "identity": ("identity", "A different BIG-IP answered. Check the address or clear the chassis ID after replacement."),
    "changed": ("changed", "The BIG-IP source changed. Try again with its current settings."),
}


def failure(kind: str) -> tuple[str, str]:
    """Never put device-supplied exception details in a response or snapshot."""
    return _MESSAGES.get(kind, ("request", "Could not read the BIG-IP API. Check the address and API access."))


def sanitize_options(raw: object) -> dict[str, Any]:
    values = raw if isinstance(raw, dict) else {}
    return {
        "username": str(values.get("username") or "").strip()[:120],
        "login_provider": str(values.get("login_provider") or "").strip()[:120] or api.DEFAULT_LOGIN_PROVIDER,
        "ca_pem": clean_ca_pem(values.get("ca_pem")),
    }


def check_device(device: dict, expected: str) -> str:
    """Refuse an empty inventory or a different appliance before publishing."""
    # A software volume may have supplied a version even when the account
    # could not see the appliance itself.
    if not is_true(device.get("selfDevice")):
        raise api.BigIpApiError(PERMISSION, kind=api.KIND_FORBIDDEN)
    version = version_tuple(str(device.get("version") or ""))
    if version and version < MIN_VERSION:
        raise api.BigIpApiError("Unsupported BIG-IP release", kind="unsupported")
    chassis = str(device.get("chassisId") or "").strip()
    if expected and expected != chassis:
        raise api.BigIpApiError("BIG-IP chassis changed", kind="identity")
    return chassis


async def check_access(client: api.BigIpClient, expected: str) -> dict:
    """Read the reporting appliance and probe the rights used by a full pass."""
    async def read_config(read: Read) -> list[dict]:
        params = {"$select": ",".join(read.select)} if read.select else {}
        items, _ = await client.get_collection(read.paths[0], params=params)
        return items

    device = await reporting_device(read_config)
    check_device(device, expected)
    for read in (*READS, *EXTRA_READS):
        if read is DEVICES_READ:
            continue
        for path in read.paths:
            try:
                await client.check_read(path, select=read.select)
                break
            except api.BigIpApiError as exc:
                # Some releases lack a status call. A collection reports that
                # as a section warning rather than refusing the account.
                if exc.kind != api.KIND_NOT_FOUND:
                    raise
    return device
