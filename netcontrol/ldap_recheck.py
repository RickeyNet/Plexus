"""Periodic re-check of signed-in LDAP accounts against the directory.

An LDAP account is otherwise asked about only at sign-in: a person removed
or disabled in the directory would keep their open sessions and AI access
tokens, and an admin removed from the admin group would keep the role
until the next sign-in. ``run_recheck`` closes that between sign-ins.

Each run binds once as the service account and, for every enabled LDAP
account bound to a directory entry (``users.external_id``, see
``auth.upsert_ldap_user``), searches for the entry with that id that still
passes the sign-in's own user search. An account is disabled only after its
entry was missing (or marked disabled) in two runs in a row, and a run that
would disable many accounts at once disables nobody. A run that cannot ask
the directory changes nothing. An admin that left the admin group is
demoted; a promotion waits for the next sign-in.

A run acts only on what the same run shows the search can still see. When
it finds no entry at all, nothing tells a directory without these people
from a search that finds nobody any more (a changed base DN or filter, an
access rule on the service account), so no miss of that run counts. The
same holds for the admin group: nobody is demoted in a run that found no
account in it.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass

import routes.database as db

import netcontrol.routes.auth as auth
import netcontrol.routes.state as state
from netcontrol.routes.shared import _audit
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.ldap_recheck")

# What the audit rows of a run are attributed to, as for other scheduled work.
AUDIT_USER = "scheduler"

# Attributes that mark an entry disabled: Active Directory's
# ``userAccountControl`` (bit 0x2, ACCOUNTDISABLE) and the ``nsAccountLock``
# of 389 DS / Red Hat Directory Server / FreeIPA.
_DISABLED_ATTRS = ("userAccountControl", "nsAccountLock")
_UAC_ACCOUNTDISABLE = 0x2

# The breaker: a run that would disable more than this many accounts, or
# this share of the accounts it checked if that is more, disables nobody.
BREAKER_MIN_ACCOUNTS = 5
BREAKER_SHARE = 0.25

# How long the loop waits before it looks at the settings again while the
# re-check is off.
IDLE_SLEEP_SECONDS = 300

REASON_NOT_FOUND = "LDAP entry not found"
REASON_DISABLED = "LDAP entry is disabled in the directory"

# User id -> the reason of the miss in the last run. In memory only: a
# restart forgets it, so the first run after a restart disables nobody.
_PENDING_MISSES: dict[int, str] = {}

# The outcome of the last run that refused to act on its misses (too many
# of them, or no entry found at all), until a later run completes without
# refusing (shown by the security check).
_BREAKER_TRIPPED: dict | None = None

# The refusals of the last-admin guard already logged and audited, as
# ``(what, user id)``: an account that stays as it is would otherwise write
# one audit row per run. Forgotten when the entry is found in order again.
_GUARD_REFUSALS_NOTED: set[tuple[str, int]] = set()


class RecheckError(Exception):
    """The directory could not be asked; the run changes nothing."""


@dataclass
class EntryCheck:
    """What the directory says about one account's entry."""

    found: bool
    marked_disabled: bool = False
    # The role the entry's groups give, or None when it is not known (no
    # entry, or the group search failed).
    role: str | None = None


def off_reason(auth_config: dict) -> str:
    """Why accounts are not re-checked while LDAP is the sign-in in use
    ("" when they are). Only the settings are judged here."""
    ldap_cfg = auth_config.get("ldap") or {}
    if str(ldap_cfg.get("user_dn_template") or "").strip():
        return "a User DN Template is set, so there is no service account to search with"
    if not (
        str(ldap_cfg.get("bind_dn") or "").strip()
        and ldap_cfg.get("bind_password")
        and str(ldap_cfg.get("base_dn") or "").strip()
    ):
        return "no service account is set (Bind DN, Bind Password and Base DN)"
    if not interval_minutes(auth_config):
        return "the re-check interval is 0"
    return ""


def interval_minutes(auth_config: dict) -> int:
    return int((auth_config.get("ldap") or {}).get("recheck_interval_minutes") or 0)


def active(auth_config: dict) -> bool:
    """Whether a run does anything with these settings."""
    return auth.LDAP_AVAILABLE and auth.ldap_sign_in_in_use(auth_config) and not off_reason(auth_config)


def sleep_seconds(auth_config: dict) -> int:
    """How long the loop waits before the next run."""
    minutes = interval_minutes(auth_config)
    return minutes * 60 if minutes else IDLE_SLEEP_SECONDS


def breaker_outcome() -> dict | None:
    """The last run that refused to act on its misses (``checked``,
    ``would_disable``, ``none_found``, ``at``) while no later run has
    completed without refusing."""
    return dict(_BREAKER_TRIPPED) if _BREAKER_TRIPPED else None


async def _refuse_run(checked: int, would_disable: int, *, none_found: bool, why: str) -> None:
    """Remember that this run disabled nobody. Logged every time, audited
    when the refusal starts or changes its kind (not once per run)."""
    global _BREAKER_TRIPPED
    before = _BREAKER_TRIPPED
    _BREAKER_TRIPPED = {
        "checked": checked,
        "would_disable": would_disable,
        "none_found": none_found,
        "at": time.time(),
    }
    LOGGER.warning("ldap recheck: %s; nobody is disabled. Check the LDAP settings and the directory.", why)
    if before is None or bool(before.get("none_found")) != none_found:
        await _audit(
            "auth",
            "ldap.recheck_refused",
            user=AUDIT_USER,
            detail=f"checked={checked} would_disable={would_disable} {why}; nobody was disabled",
        )


def entry_id_clause(external_id: str) -> str:
    """The filter clause that finds the entry an account is bound to, or ""
    when the stored id is not in a known form (nothing stored is ever put
    into a filter unchecked)."""
    kind, _, value = external_id.partition(":")
    if kind == "objectGUID":
        if len(value) != 32:
            return ""
        try:
            raw = bytes.fromhex(value)
        except ValueError:
            return ""
        return "(objectGUID=" + "".join(f"\\{b:02x}" for b in raw) + ")"
    if kind == "entryUUID":
        try:
            canonical = str(uuid.UUID(value))
        except ValueError:
            return ""
        if canonical != value:
            return ""
        return f"(entryUUID={auth._escape_filter_chars(canonical)})"
    return ""


def entry_filter(id_clause: str, ldap_cfg: dict) -> str:
    """The entry with this id that passes the sign-in's user search for
    some name."""
    user_filter = str(ldap_cfg.get("user_search_filter") or "(sAMAccountName={username})").strip()
    if not user_filter.startswith("("):
        user_filter = f"({user_filter})"
    return f"(&{id_clause}{user_filter.replace('{username}', '*')})"


def _first_attr(raw_attrs: dict, name: str) -> str:
    by_lower = {str(key).lower(): key for key in raw_attrs}
    return auth._ldap_first_str(raw_attrs, by_lower.get(name.lower(), name)).strip()


def marked_disabled(raw_attrs: dict) -> bool:
    """Whether the directory marks the entry disabled."""
    uac = _first_attr(raw_attrs, "userAccountControl")
    try:
        if uac and int(uac) & _UAC_ACCOUNTDISABLE:
            return True
    except ValueError:
        pass
    return _first_attr(raw_attrs, "nsAccountLock").lower() == "true"


def check_entries_sync(accounts: list[tuple[int, str, str]], ldap_cfg: dict) -> dict[int, EntryCheck]:
    """Blocking: ask the directory about ``(user_id, username, id_clause)``
    over one service-account connection. Raises ``RecheckError`` (or what
    the library raises) when the directory cannot be asked; a missing entry
    is an answer, not an error."""
    python_ldap = auth.python_ldap
    assert python_ldap is not None
    server = str(ldap_cfg.get("server") or "").strip()
    if not server or auth._aaa_server_refused("ldap", server):
        raise RecheckError("no LDAP server, or the server is refused by the outbound address guard")
    base_dn = str(ldap_cfg.get("base_dn") or "").strip()
    attr_names = [*auth._ldap_user_attr_names(ldap_cfg), *_DISABLED_ATTRS]
    conn = auth._ldap_open_connection(auth._ldap_uri(ldap_cfg), ldap_cfg, timeout=int(ldap_cfg.get("timeout", 10)))
    try:
        conn.simple_bind_s(str(ldap_cfg.get("bind_dn") or "").strip(), ldap_cfg.get("bind_password") or "")
        out: dict[int, EntryCheck] = {}
        for user_id, username, id_clause in accounts:
            flt = entry_filter(id_clause, ldap_cfg)
            entries = auth._ldap_entries(conn.search_s(base_dn, python_ldap.SCOPE_SUBTREE, flt, attr_names))
            if len(entries) > 1:
                # An id names one entry; several mean the answer cannot be read.
                LOGGER.warning("ldap recheck: %d entries carry the id of '%s'; leaving it", len(entries), username)
                continue
            if not entries:
                out[user_id] = EntryCheck(found=False)
                continue
            entry_dn, raw_attrs = entries[0]
            if marked_disabled(raw_attrs):
                out[user_id] = EntryCheck(found=True, marked_disabled=True)
                continue
            role = None
            try:
                groups = auth._ldap_entry_attrs(raw_attrs, username)["groups"]
                groups += auth._ldap_group_dns(conn, ldap_cfg, entry_dn, username)
                role = auth.ldap_role_for_groups(groups, ldap_cfg)
            except Exception as exc:
                LOGGER.warning("ldap recheck: group search failed for '%s': %s", username, exc)
            out[user_id] = EntryCheck(found=True, role=role)
        return out
    finally:
        auth._safe_unbind(conn)


async def _disable(user: dict, reason: str) -> bool:
    """Disable the account through the guarded admin path; False when the
    last-admin guard refused it."""
    user_id = int(user["id"])
    name = str(user["username"])
    if not await db.update_user_admin(user_id, disabled=True, keep_enabled_admin=True):
        if ("disable", user_id) not in _GUARD_REFUSALS_NOTED:
            _GUARD_REFUSALS_NOTED.add(("disable", user_id))
            LOGGER.warning("ldap recheck: '%s' is the last enabled admin and is not disabled (%s)", name, reason)
            await _audit(
                "auth",
                "user.directory_disable_refused",
                user=AUDIT_USER,
                detail=f"user id={user_id} ('{name}') reason={reason}; the last enabled admin is not disabled",
            )
        return False
    # Ends the open sessions; re-enabling later does not bring them back.
    await db.bump_user_session_epoch(user_id)
    _PENDING_MISSES.pop(user_id, None)
    LOGGER.warning("ldap recheck: disabled '%s': %s", name, reason)
    await _audit(
        "auth",
        "user.directory_disabled",
        user=AUDIT_USER,
        detail=f"user id={user_id} ('{name}') reason={reason}",
    )
    return True


async def _demote(user: dict, role: str) -> bool:
    """Demote through the sign-in's re-sync, keeping the last enabled
    admin; True when the role changed."""
    user_id = int(user["id"])
    name = str(user["username"])
    outcome = await auth.resync_external_account(user, "ldap", role, keep_enabled_admin=True)
    if outcome == "refused":
        if ("demote", user_id) not in _GUARD_REFUSALS_NOTED:
            _GUARD_REFUSALS_NOTED.add(("demote", user_id))
            LOGGER.warning("ldap recheck: '%s' left the admin group but is the last enabled admin; kept", name)
            await _audit(
                "auth",
                "user.directory_demote_refused",
                user=AUDIT_USER,
                detail=f"user id={user_id} ('{name}') is not in the LDAP admin group; the last enabled admin is kept",
            )
        return False
    if outcome == "updated":
        await _audit(
            "auth",
            "user.directory_demoted",
            user=AUDIT_USER,
            detail=f"user id={user_id} ('{name}') role admin -> {role}: no longer in the LDAP admin group",
        )
    return outcome == "updated"


async def run_recheck() -> dict | None:
    """One re-check run. Returns its counts, or None when nothing was asked
    (the re-check is off, or the directory could not be asked)."""
    global _BREAKER_TRIPPED
    auth_config: dict = state.AUTH_CONFIG
    if not active(auth_config):
        return None
    ldap_cfg = dict(auth_config.get("ldap") or {})
    users: dict[int, dict] = {}
    accounts: list[tuple[int, str, str]] = []
    for user in await db.get_enabled_bound_users("ldap"):
        clause = entry_id_clause(str(user.get("external_id") or ""))
        if not clause:
            continue
        users[int(user["id"])] = user
        accounts.append((int(user["id"]), str(user["username"]), clause))
    if not accounts:
        _PENDING_MISSES.clear()
        _GUARD_REFUSALS_NOTED.clear()
        _BREAKER_TRIPPED = None
        return {"checked": 0, "missed": 0, "disabled": 0, "demoted": 0}
    try:
        checks = await asyncio.to_thread(check_entries_sync, accounts, ldap_cfg)
    except Exception as exc:
        LOGGER.warning("ldap recheck: the directory could not be asked; nothing changed: %s", exc)
        return None

    # Pending misses of accounts no longer checked (deleted, disabled,
    # unbound) are dropped.
    for user_id in [uid for uid in _PENDING_MISSES if uid not in users]:
        del _PENDING_MISSES[user_id]
    _GUARD_REFUSALS_NOTED.intersection_update({(what, uid) for what in ("disable", "demote") for uid in users})
    if checks and not any(check.found for check in checks.values()):
        # Not one entry was found, so this run does not show that the
        # search still finds anybody: none of its misses counts, now or as
        # the first of two.
        _PENDING_MISSES.clear()
        await _refuse_run(len(checks), 0, none_found=True, why=f"none of the {len(checks)} accounts checked was found")
        return {"checked": len(checks), "missed": len(checks), "disabled": 0, "demoted": 0}
    # Whether this run saw the admin group at all (a service account that
    # cannot read group membership sees nobody in it).
    admin_seen = any(c.found and not c.marked_disabled and c.role == "admin" for c in checks.values())
    to_disable: list[tuple[dict, str]] = []
    to_demote: list[tuple[dict, str]] = []
    missed = 0
    for user_id, check in checks.items():
        user = users[user_id]
        if check.found and not check.marked_disabled:
            _PENDING_MISSES.pop(user_id, None)
            _GUARD_REFUSALS_NOTED.discard(("disable", user_id))
            if (user.get("role") or "") == "admin" and check.role is not None and check.role != "admin":
                to_demote.append((user, check.role))
            else:
                _GUARD_REFUSALS_NOTED.discard(("demote", user_id))
            continue
        missed += 1
        reason = REASON_DISABLED if check.marked_disabled else REASON_NOT_FOUND
        if user_id in _PENDING_MISSES:
            to_disable.append((user, reason))
        _PENDING_MISSES[user_id] = reason

    limit = max(BREAKER_MIN_ACCOUNTS, int(len(checks) * BREAKER_SHARE))
    disabled = 0
    if len(to_disable) > limit:
        await _refuse_run(
            len(checks),
            len(to_disable),
            none_found=False,
            why=f"{len(to_disable)} of {len(checks)} accounts would be disabled, more than the limit of {limit}",
        )
    else:
        _BREAKER_TRIPPED = None
        for user, reason in to_disable:
            if await _disable(user, reason):
                disabled += 1
    demoted = 0
    if to_demote and not admin_seen:
        LOGGER.warning(
            "ldap recheck: %d admin account(s) are not in the LDAP admin group, but this check found no account "
            "in it; nobody is demoted (can the service account read group membership?)",
            len(to_demote),
        )
        to_demote = []
    for user, role in to_demote:
        if await _demote(user, role):
            demoted += 1
    return {"checked": len(checks), "missed": missed, "disabled": disabled, "demoted": demoted}
