"""Public certificate logins and server-only fabric identities for controller sources."""

from __future__ import annotations

import json
from typing import Any

from netcontrol.integrations.http_common import clean_ca_pem

DEFAULT_OPTIONS = {"username": "", "ca_pem": ""}


def sanitize_options(raw: object) -> dict[str, Any]:
    values = raw if isinstance(raw, dict) else {}
    return {"username": str(values.get("username") or "").strip(), "ca_pem": clean_ca_pem(values.get("ca_pem"))}


def binding(options: dict, *fields: str) -> dict | None:
    """A damaged pin must not be mistaken for a new source."""
    from routes.crypto import decrypt

    if "_binding" not in options:
        return None
    try:
        saved = json.loads(decrypt(options["_binding"]))
        if isinstance(saved, dict) and saved.get("address") and all(saved.get(key) for key in fields):
            return saved
    except (RuntimeError, ValueError, TypeError):
        pass
    raise ValueError("Invalid saved fabric identity")


def bound_options(options: dict, confirmed: dict) -> dict:
    from routes.crypto import encrypt

    return {**sanitize_options(options), "_binding": encrypt(json.dumps(confirmed))}
