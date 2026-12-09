"""MCP bearer tokens: generation, hashing, and resolving one into a context.

A token is ``plx_mcp_`` plus 32 random bytes (URL-safe). Only its SHA-256 is
stored (``routes.db.mcp_tokens``). ``resolve_token`` reads the token row, its
owner and the owner's current features on every call, so revoking a token or
narrowing its owner's access takes effect on the next request.

A new token always gets an expiry date (``new_token_expiry``), and an
admin can change the date of an active token within the same limits. A row
with none is from before that rule and never expires; migration 0148 gave
every active one a date.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import routes.database as db

from netcontrol.object_scope import ObjectScope, scope_for_user
from netcontrol.routes.auth import _get_user_features
from netcontrol.routes.shared import unattended_refusal

TOKEN_PREFIX = "plx_mcp_"  # nosec B105 - a public prefix, not a credential
CATEGORIES = ("inventory", "configs", "compliance", "monitoring", "topology", "software", "traffic", "ipam", "audit")

# Lifetime of a new token in days: what a token created without an expiry
# date gets, and the latest expiry date that is accepted.
TOKEN_DEFAULT_DAYS = 90
TOKEN_MAX_DAYS = 365
# How many days before its end the security check starts to name a token.
TOKEN_ENDS_SOON_DAYS = 14

_DISPLAY_PREFIX_LEN = 12


@dataclass(frozen=True)
class McpContext:
    """Who is calling: the token and the user it acts as."""

    token_id: int
    token_name: str
    owner_id: int
    owner_username: str
    owner_is_admin: bool
    categories: frozenset[str]  # as stored on the token
    features: frozenset[str]  # the owner's current features
    # The owner is limited to selected inventory groups (object-level
    # permissions): such tokens are refused, since MCP tools do not enforce it.
    object_scoped: bool = False


async def owner_scope(ctx: McpContext) -> ObjectScope:
    """The object scope of the caller's owner as it is now
    (``scope_for_user``), for a tool that reads records with an object
    scope (an IPAM aggregate): it passes this where a route passes its
    request (``require_row``, ``filter_rows``). A token of a scoped owner is
    refused before any tool runs (``object_scoped``); the tool applies the
    scope all the same, so it never shows more than the route would. An
    owner that no longer exists gets ``NO_ACCESS``."""
    return await scope_for_user(await db.get_user_by_id(ctx.owner_id))


def hash_token(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def generate_token(prefix: str = TOKEN_PREFIX) -> tuple[str, str, str]:
    """A new token as ``(plaintext, sha256 hex, display prefix)``. ``prefix``:
    another kind of token (a remote poller's, ``netcontrol.remote_poller_protocol``)."""
    plaintext = prefix + secrets.token_urlsafe(32)
    return plaintext, hash_token(plaintext), plaintext[:_DISPLAY_PREFIX_LEN]


def extract_bearer(authorization_header: str) -> str:
    """The token from an ``Authorization: Bearer <token>`` value, or ``""``."""
    parts = (authorization_header or "").split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1]
    return ""


def new_token_expiry(requested: str, today: date | None = None) -> str:
    """The expiry date (``YYYY-MM-DD``, UTC) to store for a new token, or
    for an active token whose expiry an admin changes.

    An empty ``requested`` gets ``TOKEN_DEFAULT_DAYS`` from ``today``. A
    date is accepted from ``today`` up to ``TOKEN_MAX_DAYS`` ahead.

    Raises ``ValueError`` with a message for the admin otherwise.
    """
    today = today or datetime.now(UTC).date()
    requested = (requested or "").strip()
    if not requested:
        return (today + timedelta(days=TOKEN_DEFAULT_DAYS)).isoformat()
    try:
        chosen = datetime.strptime(requested, "%Y-%m-%d").date()
    except ValueError:
        chosen = None
    if chosen is None or chosen.isoformat() != requested:
        raise ValueError("Expiry must be a date in the form YYYY-MM-DD.")
    if chosen < today:
        raise ValueError("The expiry date is in the past. Choose today or a later date.")
    if chosen > today + timedelta(days=TOKEN_MAX_DAYS):
        raise ValueError(f"The expiry date can be at most {TOKEN_MAX_DAYS} days from today.")
    return requested


def is_expired(expires_at: str, now: datetime | None = None) -> bool:
    """``expires_at`` is ``""`` (never: a token created before an expiry
    date was required), ``YYYY-MM-DD`` (valid through that day, UTC) or
    ``YYYY-MM-DD HH:MM:SS``."""
    expires_at = (expires_at or "").strip()
    if not expires_at:
        return False
    now = now or datetime.now(UTC)
    current = now.strftime("%Y-%m-%d" if len(expires_at) <= 10 else "%Y-%m-%d %H:%M:%S")
    return current > expires_at


def ends_soon(expires_at: str, now: datetime | None = None) -> bool:
    """Whether a token with this ``expires_at`` still works and ends within
    ``TOKEN_ENDS_SOON_DAYS``. One without an expiry date never ends."""
    expires_at = (expires_at or "").strip()
    now = now or datetime.now(UTC)
    if not expires_at or is_expired(expires_at, now):
        return False
    return expires_at[:10] <= (now + timedelta(days=TOKEN_ENDS_SOON_DAYS)).strftime("%Y-%m-%d")


async def resolve_token(plaintext: str) -> McpContext | None:
    """The call context for a token, or ``None`` when it must be refused:
    wrong prefix, unknown, revoked, expired, or its owner no longer exists,
    is disabled (``users.disabled``: the token stops working with its
    owner's sign-in) or belongs to an external sign-in that is not in use
    (nobody can sign in to the account and nothing checks it against its
    provider; the token works again when the sign-in is used again)."""
    if not plaintext or not plaintext.startswith(TOKEN_PREFIX):
        return None
    token_hash = hash_token(plaintext)
    row = await db.get_mcp_token_by_hash(token_hash)
    if row is None or not secrets.compare_digest(str(row.get("token_hash") or ""), token_hash):
        return None
    if row.get("revoked_at") or is_expired(str(row.get("expires_at") or "")):
        return None
    owner = await db.get_user_by_id(int(row["owner_user_id"]))
    if owner is None or unattended_refusal(owner):
        return None
    return McpContext(
        token_id=int(row["id"]),
        token_name=str(row["name"]),
        owner_id=int(owner["id"]),
        owner_username=str(owner["username"]),
        owner_is_admin=owner.get("role") == "admin",
        categories=frozenset(row["categories"]) & frozenset(CATEGORIES),
        features=frozenset(await _get_user_features(owner)),
        object_scoped=(await scope_for_user(owner)).restricted,
    )
