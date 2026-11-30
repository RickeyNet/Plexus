"""The periodic re-check of LDAP accounts against the directory
(netcontrol/ldap_recheck.py), against a fake directory: no network."""

from __future__ import annotations

import asyncio
import re

import netcontrol.app as app_module
import netcontrol.ldap_recheck as ldap_recheck
import netcontrol.routes.admin as admin_module
import netcontrol.routes.state as state
import pytest
import routes.database as db_module

from ldap_fakes import FakeLdapModule, install_fake_ldap

ADMIN_GROUP = "CN=Plexus Admins,OU=Groups,DC=example,DC=com"
GROUP_BASE = "OU=Groups,DC=example,DC=com"
UUID_A = "6f9619ff-8b86-d011-b42d-00c04fc964ff"


def _guid(n: int) -> bytes:
    return bytes((n + i) % 256 for i in range(16))


def _guid_id(n: int) -> str:
    return "objectGUID:" + _guid(n).hex()


def _set_config(monkeypatch, provider: str = "ldap", **ldap) -> dict:
    cfg = dict(state.AUTH_CONFIG_DEFAULTS)
    cfg["provider"] = provider
    cfg["ldap"] = {
        **state.AUTH_CONFIG_DEFAULTS["ldap"],
        "enabled": True,
        "server": "ldap.example.com",
        "port": 389,
        "allow_cleartext": True,
        "use_ssl": False,
        "bind_dn": "CN=svc,DC=example,DC=com",
        "bind_password": "svc-pass",
        "base_dn": "DC=example,DC=com",
        "user_search_filter": "(sAMAccountName={username})",
        "admin_group_dn": ADMIN_GROUP,
        "group_search_base": "",
        "recheck_interval_minutes": 60,
        **ldap,
    }
    monkeypatch.setattr(state, "AUTH_CONFIG", cfg)
    return cfg


class Directory:
    """Entries by the id clause a search asks for; ``down`` makes every
    search fail as an unreachable server does."""

    def __init__(self):
        self.entries: dict[str, tuple[str, dict]] = {}
        self.groups: list[tuple[str, dict]] = []
        self.down = False
        self.groups_fail = False

    def add(self, name: str, guid: int, groups=(), **attrs):
        dn = f"CN={name},OU=Users,DC=example,DC=com"
        raw = {"sAMAccountName": [name.encode()], "memberOf": [g.encode() for g in groups], **attrs}
        self.entries[_guid(guid).hex()] = (dn, raw)

    def remove(self, guid: int):
        del self.entries[_guid(guid).hex()]

    def search(self, base, flt):
        if self.down:
            raise FakeLdapModule.SERVER_DOWN("unreachable")
        if base == GROUP_BASE:
            if self.groups_fail:
                raise RuntimeError("group search failed")
            return list(self.groups)
        found = re.search(r"\(objectGUID=((?:\\[0-9a-f]{2}){16})\)", flt)
        if not found:
            return []
        entry = self.entries.get(found.group(1).replace("\\", ""))
        return [entry, (None, ["ldap://referral.example.com"])] if entry else [(None, ["ldap://x.example.com"])]


@pytest.fixture
def directory(monkeypatch):
    directory = Directory()
    fake = FakeLdapModule(search_hook=directory.search)
    install_fake_ldap(monkeypatch, fake)
    directory.fake = fake
    return directory


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(ldap_recheck, "_PENDING_MISSES", {})
    monkeypatch.setattr(ldap_recheck, "_BREAKER_TRIPPED", None)
    monkeypatch.setattr(ldap_recheck, "_GUARD_REFUSALS_NOTED", set())


@pytest.fixture
def audits(monkeypatch):
    events: list[tuple[str, str, str]] = []

    async def fake_audit(category, action, user="", detail="", correlation_id=""):
        events.append((action, user, detail))

    monkeypatch.setattr(ldap_recheck, "_audit", fake_audit)
    return events


async def _account(name: str, external_id: str = "", role: str = "user", provider: str = "ldap") -> int:
    user_id = await db_module.create_user(name, "hash", "salt", role=role, auth_provider=provider)
    if external_id:
        await db_module.set_user_external_id(user_id, external_id)
    return user_id


async def _row(user_id: int) -> dict:
    return await db_module.get_user_by_id(user_id)


async def _witness(directory, guid: int = 200) -> int:
    """An account whose entry the directory still has. A run that finds no
    entry at all acts on nothing, so tests of a missing entry need one."""
    directory.add("present", guid)
    return await _account("present", _guid_id(guid))


@pytest.fixture
async def db():
    await db_module.init_db()


# ── outcomes ─────────────────────────────────────────────────────────────────


async def test_an_entry_that_is_found_leaves_the_account_alone(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    user_id = await _account("jdoe", _guid_id(1))
    directory.add("jdoe", 1, userAccountControl=[b"512"])

    for _ in range(2):
        assert (await ldap_recheck.run_recheck())["checked"] == 1
    row = await _row(user_id)
    assert not row["disabled"] and row["session_epoch"] == 0
    assert audits == [] and ldap_recheck._PENDING_MISSES == {}
    (conn,) = directory.fake.connections[:1]
    assert conn.binds[0] == ("CN=svc,DC=example,DC=com", "svc-pass") and conn.unbound


async def test_a_second_miss_in_a_row_disables_the_account(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    user_id = await _account("jdoe", _guid_id(1))
    await _witness(directory)

    first = await ldap_recheck.run_recheck()
    assert first["missed"] == 1 and first["disabled"] == 0
    assert not (await _row(user_id))["disabled"] and audits == []

    second = await ldap_recheck.run_recheck()
    assert second["disabled"] == 1
    row = await _row(user_id)
    assert row["disabled"] and row["session_epoch"] == 1
    ((action, user, detail),) = audits
    assert (action, user) == ("user.directory_disabled", ldap_recheck.AUDIT_USER)
    assert "'jdoe'" in detail and ldap_recheck.REASON_NOT_FOUND in detail
    # A disabled account is not checked again.
    assert (await ldap_recheck.run_recheck())["checked"] == 1


async def test_an_account_found_again_starts_over(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    user_id = await _account("jdoe", _guid_id(1))
    await _witness(directory)

    await ldap_recheck.run_recheck()
    directory.add("jdoe", 1)
    await ldap_recheck.run_recheck()
    directory.remove(1)
    await ldap_recheck.run_recheck()
    assert not (await _row(user_id))["disabled"] and audits == []


@pytest.mark.parametrize("marker", [{"userAccountControl": [b"514"]}, {"nsAccountLock": [b"TRUE"]}])
async def test_an_entry_disabled_in_the_directory_is_a_miss(monkeypatch, db, directory, audits, marker):
    _set_config(monkeypatch)
    user_id = await _account("jdoe", _guid_id(1))
    directory.add("jdoe", 1, **marker)

    await ldap_recheck.run_recheck()
    await ldap_recheck.run_recheck()
    assert (await _row(user_id))["disabled"]
    ((action, _user, detail),) = audits
    assert action == "user.directory_disabled" and ldap_recheck.REASON_DISABLED in detail


@pytest.mark.parametrize("failure", ["search", "bind"])
async def test_a_directory_that_cannot_be_asked_changes_nothing(monkeypatch, db, directory, audits, failure):
    _set_config(monkeypatch)
    user_id = await _account("jdoe", _guid_id(1))
    await _witness(directory)
    await ldap_recheck.run_recheck()
    pending = dict(ldap_recheck._PENDING_MISSES)
    assert pending

    if failure == "search":
        directory.down = True
    else:

        def refuse(dn, password):
            raise FakeLdapModule.INVALID_CREDENTIALS()

        directory.fake.bind_hook = refuse
    assert await ldap_recheck.run_recheck() is None
    assert ldap_recheck._PENDING_MISSES == pending
    assert not (await _row(user_id))["disabled"] and audits == []
    assert all(conn.unbound for conn in directory.fake.connections)


async def test_the_breaker_disables_nobody_when_many_accounts_are_missing(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    ids = [await _account(f"user{n}", _guid_id(n)) for n in range(6)]
    await _witness(directory)

    await ldap_recheck.run_recheck()
    result = await ldap_recheck.run_recheck()
    assert result["disabled"] == 0
    assert [bool((await _row(uid))["disabled"]) for uid in ids] == [False] * 6
    ((action, user, detail),) = audits
    assert (action, user) == ("ldap.recheck_refused", ldap_recheck.AUDIT_USER)
    assert "checked=7 would_disable=6" in detail
    assert ldap_recheck.breaker_outcome()["would_disable"] == 6
    # The refusal is audited when it starts, not once per run.
    await ldap_recheck.run_recheck()
    assert len(audits) == 1

    # A later run that completes without tripping clears it.
    for n in range(6):
        directory.add(f"user{n}", n)
    await ldap_recheck.run_recheck()
    assert ldap_recheck.breaker_outcome() is None


async def test_the_breaker_lets_a_few_misses_through(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    ids = [await _account(f"user{n}", _guid_id(n)) for n in range(8)]
    for n in range(3, 8):
        directory.add(f"user{n}", n)

    await ldap_recheck.run_recheck()
    assert (await ldap_recheck.run_recheck())["disabled"] == 3
    assert [bool((await _row(uid))["disabled"]) for uid in ids] == [True] * 3 + [False] * 5
    assert ldap_recheck.breaker_outcome() is None


async def test_unbound_local_and_disabled_accounts_are_skipped(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    await _account("unbound")
    await _account("local", _guid_id(2), provider="")
    off = await _account("off", _guid_id(3))
    await db_module.update_user_admin(off, disabled=True)
    await _account("checked", _guid_id(4))

    assert (await ldap_recheck.run_recheck())["checked"] == 1
    (search,) = directory.fake.search_calls
    assert _guid(4).hex() in search[2].replace("\\", "")


async def test_the_last_enabled_admin_is_not_disabled(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    user_id = await _account("boss", _guid_id(1), role="admin")
    await _witness(directory)

    await ldap_recheck.run_recheck()
    assert (await ldap_recheck.run_recheck())["disabled"] == 0
    row = await _row(user_id)
    assert not row["disabled"] and row["role"] == "admin" and row["session_epoch"] == 0
    ((action, _user, detail),) = audits
    assert action == "user.directory_disable_refused" and "'boss'" in detail
    # Said once, not on every run.
    await ldap_recheck.run_recheck()
    assert len(audits) == 1


async def test_a_run_that_finds_no_entry_at_all_disables_nobody(monkeypatch, db, directory, audits):
    """Nothing shows the search still finds anybody (a changed base DN or
    filter, an access rule on the service account)."""
    _set_config(monkeypatch)
    ids = [await _account(f"user{n}", _guid_id(n)) for n in range(3)]

    for _ in range(3):
        result = await ldap_recheck.run_recheck()
        assert result["disabled"] == 0 and ldap_recheck._PENDING_MISSES == {}
    assert [bool((await _row(uid))["disabled"]) for uid in ids] == [False] * 3
    ((action, _user, detail),) = audits
    assert action == "ldap.recheck_refused" and "none of the 3 accounts" in detail
    assert ldap_recheck.breaker_outcome()["none_found"] is True

    # Its misses do not count as the first of two either.
    await _witness(directory)
    assert (await ldap_recheck.run_recheck())["disabled"] == 0
    assert ldap_recheck.breaker_outcome() is None
    assert (await ldap_recheck.run_recheck())["disabled"] == 3


# ── admin role ───────────────────────────────────────────────────────────────


async def test_an_admin_who_left_the_admin_group_is_demoted(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    await _account("breakglass", role="admin", provider="")
    demoted = await _account("former", _guid_id(1), role="admin")
    kept = await _account("current", _guid_id(2), role="admin")
    not_promoted = await _account("member", _guid_id(3))
    directory.add("former", 1, groups=["CN=Team,DC=example,DC=com"])
    directory.add("current", 2, groups=["CN=Plexus Admins, OU=Groups, DC=example, DC=com"])
    directory.add("member", 3, groups=[ADMIN_GROUP])

    assert (await ldap_recheck.run_recheck())["demoted"] == 1
    assert [(await _row(uid))["role"] for uid in (demoted, kept, not_promoted)] == ["user", "admin", "user"]
    ((action, _user, detail),) = audits
    assert action == "user.directory_demoted" and "'former'" in detail


async def test_the_group_search_also_decides_the_role(monkeypatch, db, directory, audits):
    _set_config(monkeypatch, group_search_base=GROUP_BASE)
    await _account("breakglass", role="admin", provider="")
    nested = await _account("nested", _guid_id(1), role="admin")
    await _account("peer", _guid_id(2), role="admin")
    directory.add("nested", 1)
    directory.add("peer", 2, groups=[ADMIN_GROUP])
    directory.groups = [(ADMIN_GROUP, {})]

    await ldap_recheck.run_recheck()
    assert (await _row(nested))["role"] == "admin"

    # A failed group search makes no role decision.
    directory.groups_fail = True
    await ldap_recheck.run_recheck()
    assert (await _row(nested))["role"] == "admin" and audits == []

    directory.groups_fail = False
    directory.groups = []
    await ldap_recheck.run_recheck()
    assert (await _row(nested))["role"] == "user"


async def test_the_last_enabled_admin_is_not_demoted(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    user_id = await _account("boss", _guid_id(1), role="admin")
    # In the admin group at the directory, but a promotion waits for a sign-in.
    await _account("member", _guid_id(2))
    directory.add("boss", 1)
    directory.add("member", 2, groups=[ADMIN_GROUP])

    for _ in range(2):
        assert (await ldap_recheck.run_recheck())["demoted"] == 0
    assert (await _row(user_id))["role"] == "admin"
    ((action, _user, _detail),) = audits
    assert action == "user.directory_demote_refused"


async def test_nobody_is_demoted_in_a_run_that_saw_nobody_in_the_admin_group(monkeypatch, db, directory, audits):
    """A service account that cannot read group membership sees every admin
    outside the admin group."""
    _set_config(monkeypatch)
    await _account("breakglass", role="admin", provider="")
    admins = [await _account(f"admin{n}", _guid_id(n), role="admin") for n in range(2)]
    for n in range(2):
        directory.add(f"admin{n}", n)

    assert (await ldap_recheck.run_recheck())["demoted"] == 0
    assert [(await _row(uid))["role"] for uid in admins] == ["admin", "admin"]
    assert audits == []


# ── when it runs ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("provider", "ldap"),
    [
        ("ldap", {"user_dn_template": "CN={username},OU=Users,DC=example,DC=com"}),
        ("ldap", {"bind_dn": ""}),
        ("ldap", {"bind_password": ""}),
        ("ldap", {"base_dn": ""}),
        ("ldap", {"recheck_interval_minutes": 0}),
        ("ldap", {"enabled": False}),
        ("local", {}),
    ],
)
async def test_no_run_without_a_service_account_search(monkeypatch, db, directory, audits, provider, ldap):
    _set_config(monkeypatch, provider=provider, **ldap)
    await _account("jdoe", _guid_id(1))

    assert await ldap_recheck.run_recheck() is None
    assert directory.fake.connections == [] and ldap_recheck._PENDING_MISSES == {}


async def test_no_run_without_python_ldap(monkeypatch, db, directory):
    _set_config(monkeypatch)
    monkeypatch.setattr(ldap_recheck.auth, "LDAP_AVAILABLE", False)
    assert await ldap_recheck.run_recheck() is None


def test_the_interval_is_clamped():
    def saved(value):
        return state._sanitize_auth_config({"ldap": {"recheck_interval_minutes": value}})["ldap"][
            "recheck_interval_minutes"
        ]

    assert [saved(v) for v in (0, 1, -3, 30, 99999)] == [0, 5, 5, 30, 1440]
    assert state._sanitize_auth_config({"ldap": {}})["ldap"]["recheck_interval_minutes"] == 60
    assert ldap_recheck.sleep_seconds({"ldap": {"recheck_interval_minutes": 30}}) == 1800
    assert ldap_recheck.sleep_seconds({"ldap": {"recheck_interval_minutes": 0}}) == ldap_recheck.IDLE_SLEEP_SECONDS


async def test_the_loop_keeps_running_after_a_run_that_failed(monkeypatch):
    runs: list[int] = []

    async def run():
        runs.append(1)
        if len(runs) == 1:
            raise RuntimeError("the run failed")
        raise asyncio.CancelledError

    monkeypatch.setattr(ldap_recheck, "sleep_seconds", lambda auth_config: 0)
    monkeypatch.setattr(ldap_recheck, "run_recheck", run)
    with pytest.raises(asyncio.CancelledError):
        await app_module._ldap_recheck_loop()
    assert len(runs) == 2


# ── the filter ───────────────────────────────────────────────────────────────


def test_the_filter_for_an_object_guid():
    clause = ldap_recheck.entry_id_clause("objectGUID:" + bytes(range(16)).hex())
    assert clause == "(objectGUID=" + "".join(f"\\{b:02x}" for b in range(16)) + ")"
    cfg = {"user_search_filter": "(&(objectClass=user)(sAMAccountName={username}))"}
    assert ldap_recheck.entry_filter(clause, cfg) == f"(&{clause}(&(objectClass=user)(sAMAccountName=*)))"
    assert ldap_recheck.entry_filter(clause, {"user_search_filter": "uid={username}"}) == f"(&{clause}(uid=*))"


def test_the_filter_for_an_entry_uuid(directory):
    assert ldap_recheck.entry_id_clause("entryUUID:" + UUID_A) == f"(entryUUID={UUID_A})"


@pytest.mark.parametrize(
    "stored",
    [
        "objectGUID:zz" + "00" * 15,
        "objectGUID:" + "00" * 15,
        "objectGUID:" + "00" * 17,
        "entryUUID:not-a-uuid",
        "entryUUID:" + UUID_A.upper(),
        "entryUUID:" + UUID_A + ")(uid=*",
        "sub:" + UUID_A,
        UUID_A,
    ],
)
def test_a_malformed_stored_id_gives_no_filter(stored):
    assert ldap_recheck.entry_id_clause(stored) == ""


async def test_a_malformed_stored_id_is_skipped_without_a_search(monkeypatch, db, directory, audits):
    _set_config(monkeypatch)
    await _account("odd", "objectGUID:*)(objectClass=*")

    assert (await ldap_recheck.run_recheck())["checked"] == 0
    assert directory.fake.search_calls == []


async def test_the_search_asks_for_the_sign_in_attributes_and_the_disabled_markers(monkeypatch, db, directory):
    _set_config(monkeypatch, username_attribute="uid")
    await _account("jdoe", "entryUUID:" + UUID_A)

    await ldap_recheck.run_recheck()
    ((base, scope, flt, attrs),) = directory.fake.search_calls
    assert (base, scope) == ("DC=example,DC=com", FakeLdapModule.SCOPE_SUBTREE)
    assert flt == f"(&(entryUUID={UUID_A})(sAMAccountName=*))"
    assert {"memberOf", "objectGUID", "entryUUID", "uid", "userAccountControl", "nsAccountLock"} <= set(attrs)


# ── security check ───────────────────────────────────────────────────────────


def test_the_security_check_says_when_accounts_are_not_re_checked(monkeypatch):
    def warnings(**ldap) -> str:
        _set_config(monkeypatch, use_ssl=True, **ldap)
        return "\n".join(app_module._security_check_payload()["warnings"])

    assert "re-checked" not in warnings()
    assert "re-check interval is 0" in warnings(recheck_interval_minutes=0)
    assert "User DN Template" in warnings(user_dn_template="CN={username},DC=example,DC=com")
    assert "no service account" in warnings(bind_password="")
    _set_config(monkeypatch, provider="local", recheck_interval_minutes=0)
    assert admin_module._ldap_recheck_warnings(state.AUTH_CONFIG) == []


def test_the_security_check_shows_a_tripped_breaker(monkeypatch):
    _set_config(monkeypatch, use_ssl=True)
    monkeypatch.setattr(ldap_recheck, "_BREAKER_TRIPPED", {"checked": 40, "would_disable": 30, "at": 0.0})
    (warning,) = admin_module._ldap_recheck_warnings(state.AUTH_CONFIG)
    assert "30 of 40" in warning and "disabled none" in warning
    monkeypatch.setattr(
        ldap_recheck, "_BREAKER_TRIPPED", {"checked": 4, "would_disable": 0, "none_found": True, "at": 0.0}
    )
    (warning,) = admin_module._ldap_recheck_warnings(state.AUTH_CONFIG)
    assert "found none of the 4 accounts" in warning and "disabled none" in warning
