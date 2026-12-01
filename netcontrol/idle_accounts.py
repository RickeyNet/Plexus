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

A stricter limit (a lower number, or the rule switched on) applies
``GRACE_HOURS`` after the change; until then the limit that was in effect
before keeps applying. A mistyped number therefore disables nobody at the
next run, and the security check names the accounts it would disable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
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
# A stricter limit applies this long after the change.
GRACE_HOURS = 24
# The ``auth_settings`` row that holds ``RuleState``.
STATE_KEY = "idle_rule_state"
_FMT = "%Y-%m-%d %H:%M:%S"


@dataclass
class RuleState:
    """What the rule keeps between runs (one row, shared by the app
    processes)."""

    # The limit last seen in the login rules (days, 0 = off); None before
    # the first look.
    limit: int | None = None
    # The limit that was in effect when a stricter one was last set, and
    # when that was seen (UTC): it applies until the grace period is over.
    previous: int = 0
    stricter_at: str = ""
    # The last enabled admins past the limit that were already audited as
    # kept: an account that stays as it is would otherwise write one audit
    # row per run.
    kept_noted: set[int] = field(default_factory=set)

    def stored(self) -> dict:
        """The form kept in the database."""
        return {
            "limit": self.limit,
            "previous": self.previous,
            "stricter_at": self.stricter_at,
            "kept_noted": sorted(self.kept_noted),
        }

    def applies_from(self) -> datetime | None:
        """When the limit last seen starts to apply (aware UTC); None when
        no stricter limit was ever set."""
        seen = db_time(self.stricter_at)
        return seen + timedelta(hours=GRACE_HOURS) if seen else None


async def load_state() -> RuleState:
    """What the last look left. A row that cannot be read counts as none:
    the limit of the login rules then applies as it is."""
    stored = await db.get_auth_setting(STATE_KEY) or {}
    try:
        limit = stored.get("limit")
        return RuleState(
            limit=None if limit is None else max(0, int(limit)),
            previous=max(0, int(stored.get("previous") or 0)),
            stricter_at=str(stored.get("stricter_at") or ""),
            kept_noted={int(user_id) for user_id in stored.get("kept_noted") or []},
        )
    except AttributeError, TypeError, ValueError:
        LOGGER.warning("idle accounts: the stored state of the rule cannot be read; starting over")
        return RuleState()


def _stricter(new: int, old: int) -> bool:
    """Whether the limit ``new`` disables accounts ``old`` leaves (0 = off)."""
    return new != 0 and (old == 0 or new < old)


def limit_in_effect(rule: RuleState, limit: int, now: datetime) -> int:
    """The limit a run applies now, given the ``limit`` of the login rules:
    within ``GRACE_HOURS`` of a change to a stricter limit, the laxer of it
    and the one in effect before (0 = off, the laxest)."""
    applies_from = rule.applies_from()
    if rule.limit != limit or applies_from is None or now >= applies_from:
        return limit
    return 0 if 0 in (limit, rule.previous) else max(limit, rule.previous)


async def note_limit(now: datetime | None = None) -> RuleState:
    """Compare the limit of the login rules with the one last seen and
    store it. A stricter one starts the grace period (audited as ``auth`` /
    ``idle_rule.limit_stricter`` with the number of accounts past it).
    Called when the login rules are saved and by every run, so a limit
    changed another way (a restored database) is seen as well."""
    now = now or datetime.now(UTC)
    limit = idle_days()
    rule = await load_state()
    if rule.limit == limit:
        return rule
    if rule.limit is not None and _stricter(limit, rule.limit):
        rule.previous = limit_in_effect(rule, rule.limit, now)
        rule.stricter_at = now.strftime(_FMT)
        applies = (now + timedelta(hours=GRACE_HOURS)).strftime("%Y-%m-%d %H:%M")
        past = sum(1 for account in await covered_accounts() if idle_since(account, now) >= limit)
        was = f"{rule.previous} days" if rule.previous else "off"
        LOGGER.warning(
            "idle accounts: limit changed from %s to %d days; it applies from %s UTC (%d account(s) past it)",
            was,
            limit,
            applies,
            past,
        )
        await _audit(
            "auth",
            "idle_rule.limit_stricter",
            user=AUDIT_USER,
            detail=f"idle limit was {was}, now {limit} days: applies from {applies} UTC; {past} account(s) are past it",
        )
    rule.limit = limit
    await db.set_auth_setting(STATE_KEY, rule.stored())
    return rule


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
    """One run of the rule. None when it is off (or a limit just set does
    not apply yet and none did before); otherwise the counts ``checked``,
    ``disabled`` and ``kept`` (the last enabled admin, past the limit but
    not disabled)."""
    now = now or datetime.now(UTC)
    rule = await note_limit(now)
    limit = limit_in_effect(rule, idle_days(), now)
    if not limit:
        return None
    checked = disabled = 0
    kept: set[int] = set()
    for account in await covered_accounts():
        checked += 1
        if idle_since(account, now) < limit:
            continue
        user_id = int(account["id"])
        name = str(account["username"])
        provider = str(account.get("auth_provider") or "")
        last = account["last_activity"].strftime("%Y-%m-%d")
        if not await db.update_user_admin(user_id, disabled=True, keep_enabled_admin=True):
            kept.add(user_id)
            if user_id not in rule.kept_noted:
                LOGGER.warning(
                    "idle accounts: '%s' has not been used since %s but is the last enabled admin; not disabled",
                    name,
                    last,
                )
                await _audit(
                    "auth",
                    "user.idle_kept",
                    user=AUDIT_USER,
                    detail=f"user id={user_id} ('{name}') provider={provider} last activity={last} limit={limit} "
                    "days: the last enabled admin is not disabled",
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
    if kept != rule.kept_noted:
        # An account no longer kept is forgotten, so it is audited again if
        # it comes back.
        rule.kept_noted = kept
        await db.set_auth_setting(STATE_KEY, rule.stored())
    return {"checked": checked, "disabled": disabled, "kept": len(kept)}


async def run_scheduled() -> dict | None:
    """The hourly run: done by one app process per interval when several
    share the database."""
    if not idle_days():
        # Seen here too, so the rule switched on again later starts its
        # grace period from "off".
        await note_limit()
        return None
    if not await db.claim_scheduled_run("idle_accounts", INTERVAL_SECONDS // 2):
        return None
    return await run_idle_check()
