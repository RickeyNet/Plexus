"""The public base URL: the address people open Plexus at.

An admin setting (``public_url`` under ``auth_settings``, through
``netcontrol/admin_settings.py``; ``GET/PUT /api/admin/public-url``) used
to turn an in-app path into a link a person can click in an alert email or
chat message. Empty (the default) means unset: messages keep the in-app
path.

- ``normalize``: checks a value and returns ``scheme://host[:port]``:
  ``http`` or ``https`` only, a host name or IP address, no user name or
  password, no path (the app is served from ``/`` only: the frontend's
  build base and router have no prefix), query or fragment, no spaces or
  control characters, at most ``MAX_LENGTH`` characters; a trailing ``/``
  is dropped. Raises ``ValueError`` with a message a person can act on.
- ``load_base_url`` / ``save_base_url``: the stored setting (a stored
  value that no longer passes ``normalize`` reads as unset).
- ``absolute_url``: ``<base><path>``, or the path when the base is unset.

The value comes from this setting only, never from a request's ``Host`` or
forwarded headers (those would let a caller choose the links in outbound
mail). It is only ever written into message text; nothing fetches it.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit

from netcontrol import admin_settings

SETTING_KEY = "public_url"
DEFAULTS: dict[str, Any] = {"base_url": ""}
MAX_LENGTH = 255
_SCHEMES = ("http", "https")
_HOST_NAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
_EXAMPLE = "for example https://plexus.example.com"


def _host(host: str) -> str:
    """The host as it goes into the URL: a name of letters, digits, dots and
    hyphens, an IPv4 address, or an IPv6 address in brackets."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not _HOST_NAME.fullmatch(host) or ".." in host:
            raise ValueError(
                "The host name of the public base URL may hold only letters, digits, dots and hyphens "
                "(write an international name in its xn-- form)"
            ) from None
        return host
    if isinstance(address, ipaddress.IPv4Address):
        return address.compressed
    if address.scope_id:
        raise ValueError("The public base URL must not name an IPv6 zone (%)")
    return f"[{address.compressed}]"


def normalize(value: Any) -> str:
    """``value`` as ``scheme://host[:port]``, or ``""`` for empty (unset).
    Raises ``ValueError`` naming what is wrong."""
    if not isinstance(value, str):
        raise ValueError("The public base URL must be text")
    text = value.strip()
    if not text:
        return ""
    if len(text) > MAX_LENGTH:
        raise ValueError(f"The public base URL must be at most {MAX_LENGTH} characters")
    if any(ch.isspace() or not ch.isprintable() for ch in text):
        raise ValueError("The public base URL must not contain spaces or control characters")
    if "\\" in text:
        raise ValueError("The public base URL must not contain a backslash")
    if "?" in text or "#" in text:
        raise ValueError("The public base URL must not contain a query (?) or a fragment (#)")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ValueError(f"The public base URL is not a valid address, {_EXAMPLE}") from None
    if parts.scheme.lower() not in _SCHEMES or not text.lower().startswith(f"{parts.scheme.lower()}://"):
        raise ValueError(f"The public base URL must start with http:// or https://, {_EXAMPLE}")
    if "@" in parts.netloc:
        raise ValueError("The public base URL must not contain a user name or password")
    if not parts.hostname:
        raise ValueError(f"The public base URL must include a host name, {_EXAMPLE}")
    if parts.path.strip("/"):
        raise ValueError("The public base URL must be the site address without a path: Plexus is served from / only")
    if port == 0:
        raise ValueError("The public base URL has an invalid port")
    origin = f"{parts.scheme.lower()}://{_host(parts.hostname)}"
    return f"{origin}:{port}" if port is not None else origin


_CHECKS = {"base_url": normalize}


def absolute_url(base: str, path: str) -> str:
    """The in-app ``path`` (``/network-tools/...``) under ``base`` (a value
    of ``normalize``); the path as it is when ``base`` is empty."""
    if not base:
        return path
    return f"{base.rstrip('/')}/{path.lstrip('/')}"


async def load_base_url() -> str:
    """The stored public base URL, ``""`` when unset."""
    stored = await admin_settings.load(SETTING_KEY, DEFAULTS, bool_keys=(), bounds={}, checks=_CHECKS)
    return str(stored["base_url"])


async def save_base_url(value: Any) -> str:
    """Check and store ``value`` (empty unsets it); returns the stored form.
    Raises ``ValueError`` as ``normalize`` does."""
    saved = await admin_settings.save(
        SETTING_KEY, DEFAULTS, {"base_url": value}, bool_keys=(), bounds={}, checks=_CHECKS
    )
    return str(saved["base_url"])
