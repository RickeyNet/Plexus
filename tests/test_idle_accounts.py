"""External accounts not used for ``external_idle_days`` are disabled
(``netcontrol.idle_accounts``): what counts as activity, who is exempt, the
last-admin guard, the security-check warnings and the setting. Every name
is invented.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta

import netcontrol.app as app_module
import netcontrol.routes.admin as admin_module
import netcontrol.routes.state as state
import pytest
import routes.database as db_module
from netcontrol import idle_accounts
from netcontrol.mcp import auth as mcp_auth
from starlette.testclient import TestClient

from mcp_helpers import admin_client, create_user

_FMT = "%Y-%m-%d %H:%M:%S"
LOGIN_RULES = "/api/admin/login-rules"


@pytest.fixture(autouse=True)
def _limit_90(monkeypatch):
    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 90)


def _days_ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime(_FMT)


async def _sql(sql: str, params: tuple) -> None:
    conn = await db_module.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


async def _account(
    name: str, provider: str = "ldap", *, idle_days: float = 100, role: str = "user", kiosk: bool = False
) -> int:
    """An account whose creation and last sign-in lie ``idle_days`` back."""
    user_id = await db_module.create_user(name, "hash", "salt", role=role, auth_provider=provider)
    if kiosk:
        await db_module.update_user_admin(user_id, session_never_expires=True)
    stamp = _days_ago(idle_days)
    await _sql("UPDATE users SET created_at = ?, last_active_at = ? WHERE id = ?", (stamp, stamp, user_id))
    return user_id


async def _token(owner: int, *, used_days_ago: float, name: str = "bot") -> int:
    _, token_hash, prefix = mcp_auth.generate_token()
    token_id = await db_module.create_mcp_token(
        name=name,
        token_hash=token_hash,
        token_prefix=prefix,
        owner_user_id=owner,
        categories=["inventory"],
        expires_at="",
        created_by="admin",
    )
    await _sql("UPDATE mcp_tokens SET last_used_at = ? WHERE id = ?", (_days_ago(used_days_ago), token_id))
    return token_id


async def _row(user_id: int) -> dict:
    user = await db_module.get_user_by_id(user_id)
    assert user is not None
    return dict(await db_module.get_user_by_username(user["username"]) or {})


async def _events(action: str) -> list[dict]:
    return [e for e in await db_module.get_audit_events(500) if e["action"] == action]


async def _idle_events() -> list[dict]:
    return await _events("user.idle_disabled")


async def _only_enabled_admin() -> None:
    """Disable every admin there is, so the next one created is the last
    enabled admin."""
    for user in await db_module.get_all_users():
        if user["role"] == "admin" and not user["disabled"]:
            await db_module.update_user_admin(int(user["id"]), disabled=True)


# ── activity ─────────────────────────────────────────────────────────────────


def test_a_password_sign_in_records_activity(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    user_id = create_user(admin, "nadia")
    admin.raw.portal.call(_sql, "UPDATE users SET last_active_at = '' WHERE id = ?", (user_id,))
    before = datetime.now(UTC).replace(microsecond=0)

    browser = TestClient(app_module.app, raise_server_exceptions=False)
    assert browser.post("/api/auth/login", json={"username": "nadia", "password": "password123"}).status_code == 200

    stamp = admin.raw.portal.call(_row, user_id)["last_active_at"]
    assert datetime.strptime(stamp, _FMT).replace(tzinfo=UTC) >= before


# ── the run ──────────────────────────────────────────────────────────────────


async def test_an_idle_external_account_is_disabled_and_audited():
    user_id = await _account("lars", "ldap", idle_days=100)
    epoch = int((await _row(user_id))["session_epoch"])

    outcome = await idle_accounts.run_idle_check()

    assert outcome is not None and outcome["disabled"] == 1 and outcome["kept"] == 0
    row = await _row(user_id)
    assert row["disabled"] and int(row["session_epoch"]) == epoch + 1
    (event,) = await _idle_events()
    assert event["category"] == "auth" and event["user"] == "scheduler"
    assert event["detail"] == (
        f"user id={user_id} ('lars') provider=ldap last activity={_days_ago(100)[:10]} limit=90 days"
    )
    # A second run finds nothing more to do.
    assert (await idle_accounts.run_idle_check())["disabled"] == 0
    assert len(await _idle_events()) == 1


async def test_an_account_used_within_the_limit_is_kept():
    user_id = await _account("rita", "radius", idle_days=30)
    assert (await idle_accounts.run_idle_check())["disabled"] == 0
    assert not (await _row(user_id))["disabled"]


async def test_local_and_kiosk_accounts_are_left():
    local = await _account("lena", "", idle_days=400)
    kiosk = await _account("lobby-board", "oidc", idle_days=400, kiosk=True)

    assert (await idle_accounts.run_idle_check())["disabled"] == 0
    assert not (await _row(local))["disabled"]
    assert not (await _row(kiosk))["disabled"]
    assert await _idle_events() == []


async def test_recent_token_use_keeps_an_account():
    user_id = await _account("tess", "tacacs", idle_days=200)
    await _token(user_id, used_days_ago=2)
    assert (await idle_accounts.run_idle_check())["disabled"] == 0
    assert not (await _row(user_id))["disabled"]


async def test_the_use_of_a_revoked_token_does_not_count():
    user_id = await _account("sam", "saml", idle_days=200)
    token_id = await _token(user_id, used_days_ago=2)
    await db_module.revoke_mcp_token(token_id)
    assert (await idle_accounts.run_idle_check())["disabled"] == 1
    assert (await _row(user_id))["disabled"]


async def test_a_new_account_counts_from_its_creation():
    user_id = await _account("olga", "oidc", idle_days=100)
    await _sql("UPDATE users SET last_active_at = '', created_at = ? WHERE id = ?", (_days_ago(5), user_id))
    assert (await idle_accounts.run_idle_check())["disabled"] == 0

    await _sql("UPDATE users SET created_at = ? WHERE id = ?", (_days_ago(95), user_id))
    assert (await idle_accounts.run_idle_check())["disabled"] == 1


async def test_the_last_enabled_admin_is_kept():
    await _only_enabled_admin()
    user_id = await _account("ada", "ldap", idle_days=100, role="admin")

    outcome = await idle_accounts.run_idle_check()

    assert outcome == {"checked": 1, "disabled": 0, "kept": 1, "held": 0}
    assert not (await _row(user_id))["disabled"]
    assert await _idle_events() == []
    # Audited when it starts, not once per run.
    assert (await idle_accounts.run_idle_check())["kept"] == 1
    (event,) = await _events("user.idle_kept")
    assert event["user"] == "scheduler" and f"user id={user_id} ('ada')" in event["detail"]

    # Kept no longer, then kept again: audited again.
    await _sql("UPDATE users SET last_active_at = ? WHERE id = ?", (_days_ago(1), user_id))
    assert (await idle_accounts.run_idle_check())["kept"] == 0
    await _sql("UPDATE users SET last_active_at = ? WHERE id = ?", (_days_ago(100), user_id))
    assert (await idle_accounts.run_idle_check())["kept"] == 1
    assert len(await _events("user.idle_kept")) == 2


async def test_the_rule_off_disables_nobody(monkeypatch):
    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 0)
    user_id = await _account("lars", "ldap", idle_days=4000)
    assert await idle_accounts.run_idle_check() is None
    assert await idle_accounts.run_scheduled() is None
    assert not (await _row(user_id))["disabled"]


def test_re_enabling_restarts_the_clock(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    call = admin.raw.portal.call
    user_id = call(_account, "ravi", "radius")
    assert call(idle_accounts.run_idle_check)["disabled"] == 1

    resp = admin.put(f"/api/admin/users/{user_id}", json={"disabled": False})
    assert resp.status_code == 200, resp.text

    assert call(idle_accounts.run_idle_check)["disabled"] == 0
    assert not call(_row, user_id)["disabled"]


def test_a_provider_change_restarts_the_clock(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    call = admin.raw.portal.call
    user_id = call(_account, "otto", "oidc")

    resp = admin.put(f"/api/admin/users/{user_id}", json={"auth_provider": "ldap"})
    assert resp.status_code == 200, resp.text

    assert call(idle_accounts.run_idle_check)["disabled"] == 0


# ── a stricter limit applies after the grace period ──────────────────────────


def _later(hours: float) -> datetime:
    return datetime.now(UTC) + timedelta(hours=hours)


async def test_a_lowered_limit_applies_after_the_grace_period(monkeypatch):
    between = await _account("rita", "radius", idle_days=50)
    old = await _account("lars", "ldap", idle_days=100)
    await idle_accounts.note_limit()  # the rule has run with 90 days before

    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 30)
    outcome = await idle_accounts.run_idle_check()

    # The limit from before still applies: only the account past 90 days.
    assert outcome == {"checked": 2, "disabled": 1, "kept": 0, "held": 0}
    assert (await _row(old))["disabled"] and not (await _row(between))["disabled"]
    (event,) = await _events("idle_rule.limit_stricter")
    assert event["category"] == "auth" and event["user"] == "scheduler"
    assert event["detail"].startswith("idle limit was 90 days, now 30 days: applies from ")
    assert event["detail"].endswith("UTC; 2 account(s) are past it")

    assert (await idle_accounts.run_idle_check(_later(idle_accounts.GRACE_HOURS - 1)))["disabled"] == 0
    assert (await idle_accounts.run_idle_check(_later(idle_accounts.GRACE_HOURS + 1)))["disabled"] == 1
    assert (await _row(between))["disabled"]
    assert len(await _events("idle_rule.limit_stricter")) == 1


async def test_the_rule_switched_on_applies_after_the_grace_period(monkeypatch):
    user_id = await _account("olga", "oidc", idle_days=400)
    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 0)
    assert await idle_accounts.run_scheduled() is None  # seen as off

    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 90)
    assert await idle_accounts.run_idle_check() is None
    (event,) = await _events("idle_rule.limit_stricter")
    assert event["detail"].startswith("idle limit was off, now 90 days")
    assert not (await _row(user_id))["disabled"]

    assert (await idle_accounts.run_idle_check(_later(idle_accounts.GRACE_HOURS + 1)))["disabled"] == 1


async def test_a_raised_limit_applies_at_once_and_ends_the_wait(monkeypatch):
    user_id = await _account("tess", "tacacs", idle_days=50)
    await idle_accounts.note_limit()
    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 30)
    assert (await idle_accounts.run_idle_check())["disabled"] == 0

    # The admin sees the warning and takes the number back.
    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 60)
    assert (await idle_accounts.run_idle_check(_later(idle_accounts.GRACE_HOURS + 1)))["disabled"] == 0
    assert not (await _row(user_id))["disabled"]
    assert len(await _events("idle_rule.limit_stricter")) == 1


async def test_a_first_look_starts_no_grace_period():
    # A new install, or the first run after an upgrade: the limit applies.
    await _account("lars", "ldap", idle_days=100)
    assert (await idle_accounts.run_idle_check())["disabled"] == 1
    assert await _events("idle_rule.limit_stricter") == []


async def test_a_state_that_cannot_be_read_applies_the_limit_as_it_is():
    await db_module.set_auth_setting(idle_accounts.STATE_KEY, {"limit": "many", "kept_noted": "x"})
    rule = await idle_accounts.load_state()
    assert rule == idle_accounts.RuleState()
    assert idle_accounts.limit_in_effect(rule, 90, datetime.now(UTC)) == 90


def test_saving_a_lower_limit_starts_the_grace_period(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    call = admin.raw.portal.call
    monkeypatch.setattr(state, "LOGIN_RULES", dict(state.LOGIN_RULES))
    call(lambda: _account("sam", "saml", idle_days=50))
    rules = admin.get(LOGIN_RULES).json()
    assert admin.put(LOGIN_RULES, json=rules).status_code == 200  # 90 days, seen

    assert admin.put(LOGIN_RULES, json={**rules, "external_idle_days": 30}).status_code == 200

    rule = call(idle_accounts.load_state)
    assert (rule.limit, rule.previous) == (30, 90) and rule.applies_from() is not None
    assert call(idle_accounts.run_idle_check)["disabled"] == 0
    warnings = admin.get("/api/admin/security-check").json()["warnings"]
    (waiting,) = [w for w in warnings if w.startswith("The idle limit for external accounts was set to 30 days")]
    assert "1 account(s) not used for that long are disabled then: sam (SAML)." in waiting
    # Not also named as past the limit in effect, which is still 90 days.
    assert not any("are still enabled" in w for w in warnings)


# ── a run that would disable many accounts waits ─────────────────────────────


async def _six_accounts(idle_days: float) -> list[int]:
    """One more than a run disables (``ldap_recheck.breaker_limit``)."""
    return [await _account(f"user{n}", "ldap", idle_days=idle_days) for n in range(6)]


async def _disabled(user_ids: list[int]) -> int:
    # A list, not a generator: ``await`` in a generator makes it asynchronous.
    return len([user_id for user_id in user_ids if (await _row(user_id))["disabled"]])


async def test_a_run_that_would_disable_many_accounts_waits():
    # A database restored from an old backup, or a clock that jumped.
    user_ids = await _six_accounts(100)

    assert await idle_accounts.run_idle_check() == {"checked": 6, "disabled": 0, "kept": 0, "held": 6}
    assert await _disabled(user_ids) == 0
    (event,) = await _events("idle_rule.run_held")
    assert event["category"] == "auth" and event["user"] == "scheduler"
    assert event["detail"].startswith(
        "6 of 6 accounts are past the idle limit of 90 days, more than the 5 one run disables: they are disabled from "
    )
    (warning,) = await admin_module._idle_account_warnings()
    assert "That is more than the 5 one hourly check disables, so they are disabled from " in warning

    assert (await idle_accounts.run_idle_check(_later(idle_accounts.GRACE_HOURS - 1)))["held"] == 6
    assert await _disabled(user_ids) == 0
    assert len(await _events("idle_rule.run_held")) == 1

    outcome = await idle_accounts.run_idle_check(_later(idle_accounts.GRACE_HOURS + 1))
    assert outcome == {"checked": 6, "disabled": 6, "kept": 0, "held": 0}
    assert (await idle_accounts.load_state()).held_at == ""


async def test_a_raised_limit_ends_the_wait_of_a_run(monkeypatch):
    user_ids = await _six_accounts(100)
    assert (await idle_accounts.run_idle_check())["held"] == 6

    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 120)
    assert (await idle_accounts.run_idle_check())["held"] == 0
    assert (await idle_accounts.load_state()).held_at == ""
    assert await _disabled(user_ids) == 0


async def test_the_change_of_the_limit_announces_the_number(monkeypatch):
    user_ids = await _six_accounts(50)
    await idle_accounts.note_limit()  # the rule has run with 90 days before

    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 30)
    assert (await idle_accounts.run_idle_check())["disabled"] == 0
    rule = await idle_accounts.load_state()
    assert rule.held_at == rule.stricter_at != ""

    # The grace period was the wait: no second one after it.
    assert (await idle_accounts.run_idle_check(_later(idle_accounts.GRACE_HOURS + 1)))["disabled"] == 6
    assert await _disabled(user_ids) == 6
    assert await _events("idle_rule.run_held") == []


# ── security check ───────────────────────────────────────────────────────────


async def test_the_security_check_warns_while_the_rule_is_off(monkeypatch):
    monkeypatch.setitem(state.LOGIN_RULES, "external_idle_days", 0)
    await _account("lobby-board", "oidc", kiosk=True)
    await _account("lena", "")
    # Only exempt accounts: nothing to warn about.
    assert await admin_module._idle_account_warnings() == []

    await _account("lars", "ldap", idle_days=1)
    (warning,) = await admin_module._idle_account_warnings()
    assert warning.startswith("External accounts are never disabled for inactivity")
    assert "1 enabled LDAP, RADIUS, TACACS+, OIDC or SAML account(s)" in warning


async def test_the_security_check_names_accounts_disabled_soon():
    await _account("sam", "saml", idle_days=80)
    await _account("rita", "radius", idle_days=10)
    await _account("lobby-board", "oidc", idle_days=85, kiosk=True)

    (warning,) = await admin_module._idle_account_warnings()
    assert warning.startswith("1 external account(s) will be disabled for inactivity within 14 days: sam (SAML).")


def test_a_short_limit_names_accounts_in_its_second_half():
    assert idle_accounts.warn_from_days(90) == 90 - idle_accounts.WARN_WITHIN_DAYS
    assert idle_accounts.warn_from_days(10) == 5


async def test_the_security_check_names_accounts_past_the_limit():
    await _only_enabled_admin()
    await _account("ada", "ldap", idle_days=100, role="admin")
    assert (await idle_accounts.run_idle_check())["kept"] == 1

    (warning,) = await admin_module._idle_account_warnings()
    assert warning.startswith(
        "1 external account(s) have not been used for 90 days or more and are still enabled: ada (LDAP)."
    )


def test_the_security_check_endpoint_carries_the_warnings(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    admin.raw.portal.call(lambda: _account("sam", "saml", idle_days=80))
    warnings = admin.get("/api/admin/security-check").json()["warnings"]
    assert any(w.startswith("1 external account(s) will be disabled for inactivity") for w in warnings)


# ── setting ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("stored", "expected"), [(None, 90), (0, 0), (-5, 0), (30, 30), (99999, 3650)])
def test_the_setting_is_clamped(stored, expected):
    data = {} if stored is None else {"external_idle_days": stored}
    assert state._sanitize_login_rules(data)["external_idle_days"] == expected


def test_the_login_rules_route_saves_and_keeps_the_setting(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    # The route rebinds it; put the original back afterwards.
    monkeypatch.setattr(state, "LOGIN_RULES", dict(state.LOGIN_RULES))
    rules = admin.get(LOGIN_RULES).json()

    saved = admin.put(LOGIN_RULES, json={**rules, "external_idle_days": 5000})
    assert saved.status_code == 200, saved.text
    assert saved.json()["external_idle_days"] == 3650

    # A client that does not send the field keeps the saved value.
    rules.pop("external_idle_days")
    assert admin.put(LOGIN_RULES, json=rules).json()["external_idle_days"] == 3650


# ── migration ────────────────────────────────────────────────────────────────


async def test_migration_0149_starts_the_clock_at_the_upgrade():
    migration = importlib.import_module("routes.migrations.0149_add_user_last_active")
    fresh = await db_module.create_user("lars", "hash", "salt", auth_provider="ldap")
    await _sql("UPDATE users SET last_active_at = '' WHERE id = ?", (fresh,))
    signed_in = await _account("rita", "radius", idle_days=3)
    kept = (await _row(signed_in))["last_active_at"]

    before = datetime.now(UTC).replace(microsecond=0)
    conn = await db_module.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # re-running is a no-op
    finally:
        await conn.close()
    after = datetime.now(UTC)
    assert migration.VERSION == 149

    stamp = datetime.strptime((await _row(fresh))["last_active_at"], _FMT).replace(tzinfo=UTC)
    assert before <= stamp <= after
    assert (await _row(signed_in))["last_active_at"] == kept
