"""Disable external accounts that have not been used for a while.

An account of an external sign-in (LDAP, RADIUS, TACACS+, OIDC, SAML) is
asked about at its provider only when it signs in. A person who left keeps
an enabled Plexus account, and the AI access tokens it owns keep working.
The idle rule closes that for every provider: an enabled external account
without activity for ``external_idle_days`` (login rules, 0 = off) is
disabled, its sessions end, and the change is audited.

Activity is the latest of: the last sign-in or the time an admin re-enabled
the account (``users.last_active_at``), the last use of one of its AI
access tokens that is not revoked, and the creation of the account.
Accounts whose session never expires (display accounts) are left out, and
the last enabled admin is never disabled.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import routes.database as db

import netcontrol.routes.state as state
from netcontrol.ldap_recheck import AUDIT_USER
from netcontrol.mcp.tools._common import db_time
from netcontrol.routes.shared import _audit
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.idle_accounts")

# How often the check runs.
INTERVAL_SECONDS = 3600
# The security check names the accounts that are disabled within this many days.
WARN_WITHIN_DAYS = 14


def warn_from_days(limit: int) -> float:
    """The days of inactivity from which the security check names an
    account as disabled soon: ``WARN_WITHIN_DAYS`` before ``limit``, and
    not before half of it, so a short limit does not name every account."""
    return max(limit - WARN_WITHIN_DAYS, limit / 2)


def idle_days() -> int:
    """The idle limit in days from the login rules; 0 = the rule is off."""
    try:
        return max(0, int(state.LOGIN_RULES.get("external_idle_days", 0) or 0))
    except TypeError, ValueError:
        return 0


def last_activity(account: dict) -> datetime | None:
    """The latest of the account's sign-in, token use and creation time
    (aware UTC); None when none of them can be read."""
    stamps = [db_time(account.get(key)) for key in ("last_active_at", "last_token_use", "created_at")]
    known = [stamp for stamp in stamps if stamp is not None]
    return max(known) if known else None


async def covered_accounts() -> list[dict]:
    """The accounts the rule covers (enabled, external, session that
    expires), each with ``last_activity`` (aware UTC datetime or None)."""
    accounts = await db.get_idle_rule_accounts()
    for account in accounts:
        account["last_activity"] = last_activity(account)
    return accounts


def idle_since(account: dict, now: datetime) -> float:
    """Whole and part days since the account's last activity; 0 when it
    cannot be read (such an account is never disabled)."""
    stamp = account.get("last_activity")
    if stamp is None:
        return 0.0
    return (now - stamp) / timedelta(days=1)


async def run_idle_check(now: datetime | None = None) -> dict | None:
    """One run of the rule. None when it is off; otherwise the counts
    ``checked``, ``disabled`` and ``kept`` (the last enabled admin, past
    the limit but not disabled)."""
    limit = idle_days()
    if not limit:
        return None
    now = now or datetime.now(UTC)
    checked = disabled = kept = 0
    for account in await covered_accounts():
        checked += 1
        if idle_since(account, now) < limit:
            continue
        user_id = int(account["id"])
        name = str(account["username"])
        provider = str(account.get("auth_provider") or "")
        last = account["last_activity"].strftime("%Y-%m-%d")
        if not await db.update_user_admin(user_id, disabled=True, keep_enabled_admin=True):
            kept += 1
            LOGGER.warning(
                "idle accounts: '%s' has not been used since %s but is the last enabled admin; not disabled",
                name,
                last,
            )
            continue
        # Ends the open sessions; re-enabling later does not bring them back.
        await db.bump_user_session_epoch(user_id)
        disabled += 1
        LOGGER.warning("idle accounts: disabled '%s' (%s), not used since %s", name, provider, last)
        await _audit(
            "auth",
            "user.idle_disabled",
            user=AUDIT_USER,
            detail=f"user id={user_id} ('{name}') provider={provider} last activity={last} limit={limit} days",
        )
    return {"checked": checked, "disabled": disabled, "kept": kept}


async def run_scheduled() -> dict | None:
    """The hourly run: done by one app process per interval when several
    share the database."""
    if not idle_days():
        return None
    if not await db.claim_scheduled_run("idle_accounts", INTERVAL_SECONDS // 2):
        return None
    return await run_idle_check()
