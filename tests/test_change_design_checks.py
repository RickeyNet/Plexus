"""Design checks before and after a change: what newly fails, what failed
before too, what is fixed and what is not read, for a deployment and for an
upgrade campaign device, and whether a new failure fails the verification.
The read of the devices is a fake. Every name and address is invented."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import routes.database as db
from netcontrol import design_change as change
from netcontrol.routes import change_checks, deployments, inventory_collection, upgrades
from routes.crypto import encrypt

from mcp_helpers import admin_client
from pg_raw import execute as pg_execute

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
OFF = change.DesignCheckRule(enabled=True)
FAILS = change.DesignCheckRule(enabled=True, fail_on_new=True)
COUNTS = {"newly_failed": 1, "not_read": 1, "already_failed": 1, "fixed": 1, "passed": 0}


# ── What a change makes of each subject ──────────────────────────────────────


def _run(at: datetime = NOW, revision: int = 1, **results: str | None) -> dict:
    """A run of one check, ``Uplinks agree``: subject -> result."""
    subjects = {
        key: {"result": result, "summary": f"{key} {result}", "host_ids": [1, 2]}
        for key, result in results.items()
        if result is not None
    }
    return change.snapshot({7: {"name": "Uplinks agree", "revision": revision, "subjects": subjects}}, at)


def _outcomes(result: dict) -> dict[str, str]:
    return {row["subject_key"]: row["outcome"] for row in result["rows"]}


def test_newly_failed_already_failed_fixed_and_not_read():
    before = _run(new="pass", old="fail", fixed="fail", unread="pass", same="pass")
    after = _run(new="fail", old="fail", fixed="pass", unread="not_read", same="pass")
    result = change.compare(before, after, OFF)
    assert _outcomes(result) == {
        "new": "newly_failed",
        "old": "already_failed",
        "fixed": "fixed",
        "unread": "not_read",
    }
    assert result["counts"] == {**COUNTS, "passed": 1}
    # Listed with what newly fails first, and not blamed on the change.
    assert [row["outcome"] for row in result["rows"]] == ["newly_failed", "not_read", "already_failed", "fixed"]
    assert result["compared"] and not result["failed"] and change.reasons(result) == []


def test_only_a_new_failure_fails_the_verification_and_only_when_asked():
    before = _run(new="pass", old="fail", unread="pass")
    after = _run(new="fail", old="fail", unread="not_read")
    failed = change.compare(before, after, FAILS)
    assert failed["failed"] and change.reasons(failed) == ["Design check Uplinks agree newly fails: new fail"]
    # What failed before and what is not read never fail it.
    quiet = change.compare(_run(old="fail", unread="pass"), _run(old="fail", unread="not_read"), FAILS)
    assert not quiet["failed"] and change.reasons(quiet) == []
    assert quiet["counts"]["already_failed"] == 1 and quiet["counts"]["not_read"] == 1


@pytest.mark.parametrize(
    ("was", "now", "outcome"),
    [
        ("pass", "fail", "newly_failed"),
        (None, "fail", "newly_failed"),  # a subject the run before did not find
        ("fail", "fail", "already_failed"),
        ("excepted", "fail", "already_failed"),  # it differed before: its exception ran out
        ("not_read", "fail", "not_read"),  # nobody knows what it was before
        ("fail", "pass", "fixed"),
        ("fail", "not_read", "not_read"),
        ("pass", "not_read", "not_read"),
        ("pass", None, "not_read"),  # no longer found after the change
        ("pass", "pass", "passed"),
        ("not_read", "pass", "passed"),
        ("pass", "excepted", "passed"),  # an accepted failure is not the change's
        ("excepted", "pass", "passed"),
    ],
)
def test_every_pair_of_results(was, now, outcome):
    result = change.compare(_run(s=was, other="pass"), _run(s=now, other="pass"), FAILS)
    assert result["counts"][outcome] == (2 if outcome == "passed" else 1)
    assert result["failed"] is (outcome == "newly_failed")
    if now is None:
        assert result["rows"][0]["summary"] == change.NO_LONGER_FOUND
    if (was, now) == ("not_read", "fail"):
        assert result["rows"][0]["summary"].startswith(change.UNREAD_BEFORE)


def test_without_a_run_before_nothing_is_compared_or_blamed():
    result = change.compare(None, _run(new="fail"), FAILS)
    assert not result["compared"] and not result["failed"] and result["rows"] == []
    assert result["note"] == change.NOT_RUN_BEFORE == change.said(result)


def test_a_check_changed_or_first_run_after_the_change_is_not_compared():
    changed = change.compare(_run(s="pass"), _run(revision=2, s="fail"), FAILS)
    assert changed["not_compared"] == ["Uplinks agree"] and changed["rows"] == [] and not changed["failed"]
    added = change.compare(change.snapshot({}, NOW), _run(s="fail"), FAILS)
    assert added["not_compared"] == ["Uplinks agree"] and not added["failed"]
    gone = change.compare(_run(s="pass"), change.snapshot({}, NOW), FAILS)
    assert gone["not_compared"] == ["Uplinks agree"] and not gone["failed"]


def _evaluated(result: str, read_at: dict[int, datetime | None], difference: str = "") -> dict:
    ends = [{"host_id": host, "read_at": at and at.strftime("%Y-%m-%dT%H:%M:%SZ")} for host, at in read_at.items()]
    return {
        "subject_key": "s",
        "result": result,
        "summary": "as read",
        "difference": difference,
        "host_ids": sorted(read_at),
        "values": {"ends": ends},
    }


def test_a_reading_of_a_changed_device_from_before_the_run_is_not_read():
    earlier, later = NOW - timedelta(minutes=5), NOW + timedelta(seconds=30)
    names = {1: "dist-01"}
    for result in ("pass", "fail"):
        stale = change.subject(_evaluated(result, {1: earlier, 2: later}), changed=[1], since=NOW, names=names)
        assert stale == {"result": "not_read", "summary": "Not read at this time: dist-01", "host_ids": [1, 2]}
    # The other end was not changed: its reading is as old as the check accepts.
    fresh = change.subject(_evaluated("fail", {1: later, 2: earlier}), changed=[1], since=NOW)
    assert fresh["result"] == "fail" and fresh["summary"] == "as read"
    # Stored times are whole seconds: the second the run began in is the run's.
    same = change.subject(_evaluated("pass", {1: NOW}), changed=[1], since=NOW + timedelta(milliseconds=700))
    assert same["result"] == "pass"
    # An end that holds no time is not judged by its age.
    assert change.subject(_evaluated("pass", {1: None}), changed=[1], since=NOW)["result"] == "pass"


def test_a_failure_an_exception_accepts_is_not_a_failure_of_the_change():
    accepted = change.subject(_evaluated("fail", {1: NOW}, "speed:1|2"), accepted={("s", "speed:1|2")})
    assert accepted["result"] == "excepted"
    other = change.subject(_evaluated("fail", {1: NOW}, "speed:1|3"), accepted={("s", "speed:1|2")})
    assert other["result"] == "fail"


def test_a_run_keeps_a_limit_of_subjects():
    many = {f"s{n:05d}": {"result": "pass", "summary": "", "host_ids": [1]} for n in range(change.SUBJECTS_MAX + 5)}
    kept = change.snapshot({1: {"name": "a", "revision": 1, "subjects": many}}, NOW)
    assert len(kept["checks"]["1"]["subjects"]) == change.SUBJECTS_MAX and kept["cut"]
    assert change.compare(kept, kept, OFF)["truncated"]


def test_who_reads_what_of_a_comparison():
    before = _run(new="pass", old="fail")
    after = _run(new="fail", old="fail")
    result = change.compare(before, after, FAILS)
    result["rows"][1]["host_ids"] = [1, 9]  # the second subject names a device of another group
    result["not_compared"] = ["Another check"]
    everyone = change.visible(result)
    assert len(everyone["rows"]) == 2 and everyone["details"] and everyone["not_compared"] == ["Another check"]
    limited = change.visible(result, readable=[1, 2])
    assert _outcomes(limited) == {"new": "newly_failed"} and limited["not_compared"] == []
    assert limited["counts"] == {"newly_failed": 1, "not_read": 0, "already_failed": 0, "fixed": 0, "passed": None}
    # Without the right to the design checks: the counts, and no check.
    counts_only = change.visible(result, details=False)
    assert counts_only["rows"] == [] and counts_only["not_compared"] == [] and not counts_only["details"]
    assert counts_only["counts"] == result["counts"] and counts_only["failed"]
    assert change.visible(None) is None


def test_the_stored_choice_of_a_change():
    assert change.stored_rule("") == change.stored_rule(None) == change.DesignCheckRule()
    assert change.stored_rule('{"enabled": true, "fail_on_new": true}') == FAILS
    assert change.stored_rule({"enabled": True}) == OFF
    # One the form could not have saved runs no check.
    assert change.stored_rule('{"enabled": true, "blame": 1}') == change.DesignCheckRule()
    assert change.stored_rule("not json") == change.DesignCheckRule()


# ── A network of one changed switch and four neighbors ───────────────────────

SPEEDS_BEFORE = {1: 1000, 2: 100, 3: 100, 4: 1000}
SPEEDS_AFTER = {1: 100, 2: 100, 3: 1000, 4: 1000}
_STAMP = "to_char(now() AT TIME ZONE 'utc', 'YYYY-MM-DD HH24:MI:SS')"


class Network:
    """``core-sw1`` with four uplinks, each to one neighbor whose port runs
    at 1000 Mb/s, and one check that both ends of a link run at one speed.
    ``read`` is the fake read of the changed switch: it stores the speed of
    each of its ports as the switch has it now, but for ``unread`` ports."""

    def __init__(self, admin) -> None:
        self.admin = admin
        self.speeds = dict(SPEEDS_BEFORE)
        self.unread: set[int] = set()
        self.reads = 0
        asyncio.run(self._build())
        made = admin.post(
            "/api/monitoring/design-checks",
            json={"name": "Uplinks agree", "kind": "link_speed_duplex", "selection": {"all": True}},
        )
        assert made.status_code == 201, made.text
        self.check = made.json()

    async def _build(self) -> None:
        await pg_execute("DELETE FROM hosts")
        self.group = await db.create_group("core", "")
        self.switch = await db.add_host(self.group, "core-sw1", "192.0.2.51", "cisco_xe", address_confirmed=True)
        edge = self.edge = await db.create_group("edge-links", "")
        self.neighbors = {}
        for n in SPEEDS_BEFORE:
            far = await db.add_host(edge, f"edge-sw{n}", f"192.0.2.{60 + n}", "cisco_xe", address_confirmed=True)
            self.neighbors[n] = far
            await pg_execute(
                """INSERT INTO topology_links
                       (source_host_id, source_ip, source_interface, target_host_id, target_device_name,
                        target_interface)
                   VALUES ($1, '192.0.2.51', $2, $3, $4, 'Te1/0/9')""",
                self.switch,
                f"TenGigabitEthernet1/0/{n}",
                far,
                f"edge-sw{n}",
            )
            for host, index, name, mbps in ((self.switch, -n, f"Te1/0/{n}", 1), (far, -1, "Te1/0/9", 1000)):
                await pg_execute(
                    """INSERT INTO interface_inventory (host_id, if_index, name, speed_mbps, duplex)
                       VALUES ($1, $2, $3, $4, 'full')""",
                    host,
                    index,
                    name,
                    mbps,
                )

    def key(self, n: int) -> str:
        ends = sorted([(self.switch, f"te1/0/{n}"), (self.neighbors[n], "te1/0/9")])
        return "link:" + "|".join(f"{host}:{port}" for host, port in ends)

    async def read(self) -> None:
        self.reads += 1
        for n, speed in self.speeds.items():
            if n not in self.unread:
                await pg_execute(
                    f"UPDATE interface_inventory SET speed_mbps = $3, collected_at = {_STAMP} "  # noqa: S608 - a constant
                    "WHERE host_id = $1 AND name = $2",
                    self.switch,
                    f"Te1/0/{n}",
                    speed,
                )

    async def a_minute_passes(self) -> None:
        """What was read of the switch so far was read a minute ago."""
        await pg_execute(
            "UPDATE interface_inventory SET collected_at = to_char("
            "(now() AT TIME ZONE 'utc') - interval '1 minute', 'YYYY-MM-DD HH24:MI:SS') WHERE host_id = $1",
            self.switch,
        )

    async def change_the_switch(self) -> None:
        """The change: uplink 1 drops to 100 Mb/s, uplink 3 comes up to
        1000 Mb/s, and uplink 4 is not read afterwards."""
        self.speeds = dict(SPEEDS_AFTER)
        self.unread = {4}
        await self.a_minute_passes()

    def outcomes(self, result: dict) -> dict[str, str]:
        by_key = _outcomes(result)
        return {f"uplink {n}": by_key.get(self.key(n), "passed") for n in SPEEDS_BEFORE}


EXPECTED = {"uplink 1": "newly_failed", "uplink 2": "already_failed", "uplink 3": "fixed", "uplink 4": "not_read"}


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


@pytest.fixture
def network(admin, monkeypatch) -> Network:
    net = Network(admin)

    async def read_hosts(host_ids, _credential, *, deferred):
        assert host_ids == [net.switch]
        await net.read()
        return {net.switch: None}

    async def read_on_session(host_id, _conn, _device_type):
        assert host_id == net.switch
        await net.read()
        return None

    monkeypatch.setattr(change_checks, "refresh_hosts", read_hosts)
    monkeypatch.setattr(change_checks, "refresh_on_session", read_on_session)
    return net


def test_a_run_around_a_change_leaves_the_check_itself_alone(network):
    """Nothing of the check is stored: its results, history and alert are the schedule's."""

    async def run() -> dict:
        since = datetime.now(UTC)
        await network.read()
        return await change_checks.run([network.switch], since)

    before = asyncio.run(run())
    subjects = before["checks"][str(network.check["id"])]["subjects"]
    assert {key: s["result"] for key, s in subjects.items()} == {
        network.key(1): "pass",
        network.key(2): "fail",
        network.key(3): "fail",
        network.key(4): "pass",
    }
    path = f"/api/monitoring/design-checks/{network.check['id']}"
    stored = network.admin.get(f"{path}/results").json()
    assert stored["results"] == [] and stored["last_run_at"] is None


def test_a_check_that_covers_none_of_the_changed_devices_is_not_run(network):
    elsewhere = network.admin.post(
        "/api/monitoring/design-checks",
        json={"name": "Edge only", "kind": "link_speed_duplex", "selection": {"groups": [network.edge]}},
    )
    assert elsewhere.status_code == 201, elsewhere.text
    off = network.admin.post(
        "/api/monitoring/design-checks",
        json={"name": "Switched off", "kind": "link_speed_duplex", "selection": {"all": True}, "enabled": False},
    )
    assert off.status_code == 201, off.text
    before = asyncio.run(change_checks.run([network.switch], datetime.now(UTC) - timedelta(hours=1)))
    assert list(before["checks"]) == [str(network.check["id"])]


# ── A deployment ─────────────────────────────────────────────────────────────


@pytest.fixture
def deploy(network, monkeypatch):
    """Run a deployment on ``core-sw1`` to the end of its verification; the
    push changes the switch."""

    async def config(*_a, **_k):
        return SimpleNamespace(config_text="hostname core-sw1\n")

    async def push(*_a, **_k):
        await network.change_the_switch()
        return ""

    monkeypatch.setattr(deployments, "get_device_config", config)
    monkeypatch.setattr(deployments, "_push_config_to_device", push)
    monkeypatch.setattr(deployments, "VERIFICATION_DELAY_SECONDS", 0)

    async def credential() -> int:
        user = await db.get_user_by_username("admin")
        return await db.create_credential("admin login", "netops", encrypt("pw"), encrypt(""), owner_id=user["id"])

    login = asyncio.run(credential())
    admin = network.admin

    def run(**body) -> dict:
        made = admin.post(
            "/api/deployments",
            json={
                "name": "change",
                "group_id": network.group,
                "credential_id": login,
                "proposed_commands": ["interface Te1/0/1", " speed 100"],
                "state_checks": {"enabled": False},
                **body,
            },
        )
        assert made.status_code == 200, made.text
        deployment = made.json()["id"]
        assert admin.post(f"/api/deployments/{deployment}/execute").status_code == 200
        for _ in range(300):
            detail = admin.get(f"/api/deployments/{deployment}").json()
            if detail["status"] in ("verified", "verification_failed", "failed"):
                detail["state"] = admin.get(f"/api/deployments/{deployment}/state").json()
                return detail
            time.sleep(0.05)
        raise AssertionError(f"not verified: {detail['status']}")

    return run


def _checkpoint(detail: dict) -> tuple[str, dict] | None:
    found = [c for c in detail["checkpoints"] if c["check_type"] == "design_checks"]
    return (found[0]["status"], json.loads(found[0]["result"])) if found else None


def test_a_deployment_shows_what_newly_fails_and_is_still_verified(network, deploy):
    detail = deploy(design_checks={"enabled": True})
    assert detail["status"] == "verified"
    design = detail["state"]["design_checks"]
    assert design["rule"] == detail["design_checks"] == {"enabled": True, "fail_on_new": False}
    result = design["result"]
    assert network.outcomes(result) == EXPECTED
    assert result["counts"] == COUNTS and result["compared"] and not result["failed"] and result["details"]
    rows = {row["subject_key"]: row for row in result["rows"]}
    assert rows[network.key(1)]["summary"] == "Speed differs: 100 and 1000 Mb/s"
    assert rows[network.key(1)]["check"] == "Uplinks agree"
    assert rows[network.key(4)]["summary"] == "Not read at this time: core-sw1"
    assert rows[network.key(3)]["before_summary"] == "Speed differs: 100 and 1000 Mb/s"
    assert _checkpoint(detail) == ("passed", {"counts": COUNTS, "fail_on_new": False})
    # The switch was read once before the push and once in the verification.
    assert network.reads == 2


def test_a_new_failure_fails_the_verification_when_the_deployment_asks_for_it(network, deploy):
    detail = deploy(design_checks={"enabled": True, "fail_on_new": True})
    assert detail["status"] == "verification_failed"
    result = detail["state"]["design_checks"]["result"]
    assert network.outcomes(result) == EXPECTED and result["failed"]
    assert _checkpoint(detail) == ("failed", {"counts": COUNTS, "fail_on_new": True})


def test_a_check_that_failed_before_or_is_not_read_does_not_fail_the_verification(network, deploy, monkeypatch):
    """The change alters nothing: uplinks 2 and 3 failed before, uplink 4 is not read after."""

    async def nothing_changes() -> None:
        network.unread = {4}
        await network.a_minute_passes()

    monkeypatch.setattr(network, "change_the_switch", nothing_changes)
    detail = deploy(design_checks={"enabled": True, "fail_on_new": True})
    assert detail["status"] == "verified"
    result = detail["state"]["design_checks"]["result"]
    assert network.outcomes(result) == {
        "uplink 1": "passed",
        "uplink 2": "already_failed",
        "uplink 3": "already_failed",
        "uplink 4": "not_read",
    }
    assert not result["failed"]


def test_a_deployment_runs_no_design_check_unless_asked(network, deploy):
    detail = deploy()
    assert detail["status"] == "verified" and network.reads == 0
    assert detail["design_checks"] == {"enabled": False, "fail_on_new": False}
    assert detail["state"]["design_checks"] == {"rule": {"enabled": False, "fail_on_new": False}, "result": None}
    assert _checkpoint(detail) is None


def test_a_run_before_the_change_that_fails_does_not_stop_the_deployment(network, deploy, monkeypatch):
    real = change_checks.run
    calls: list[int] = []

    async def fails_first(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("no answer")
        return await real(*args, **kwargs)

    monkeypatch.setattr(change_checks, "run", fails_first)
    detail = deploy(design_checks={"enabled": True, "fail_on_new": True})
    # Nothing to compare with: nothing is blamed on the change.
    assert detail["status"] == "verified"
    result = detail["state"]["design_checks"]["result"]
    assert not result["compared"] and result["note"] == change.NOT_RUN_BEFORE and result["rows"] == []
    assert _checkpoint(detail) == ("skipped", {"note": change.NOT_RUN_BEFORE})


def test_a_bad_choice_is_refused(admin):
    body = {"name": "x", "group_id": 1, "credential_id": 1, "proposed_commands": ["a"]}
    for rule in ({"enabled": "maybe"}, {"unknown": 1}):
        assert admin.post("/api/deployments", json={**body, "design_checks": rule}).status_code == 422, rule


# ── An upgrade campaign device ───────────────────────────────────────────────


@pytest.fixture
def campaign(network, monkeypatch):
    """A campaign on ``core-sw1`` with the design checks on; ``network.said``
    holds the events of its devices."""
    admin = network.admin
    network.said = []

    async def emit(_campaign_id, _device_id, level, message, host=""):
        network.said.append((level, message))

    monkeypatch.setattr(upgrades, "_emit", emit)

    async def credential() -> int:
        user = await db.get_user_by_username("admin")
        return await db.create_credential("admin ssh", "netops", encrypt("pw"), owner_id=user["id"])

    login = asyncio.run(credential())

    def make(**rule) -> SimpleNamespace:
        made = admin.post(
            "/api/upgrades/campaigns",
            json={
                "name": f"upgrade {rule}",
                "host_ids": [network.switch],
                "image_map": {},
                "credential_id": login,
                "options": {"design_checks": {"enabled": True, **rule}},
            },
        )
        assert made.status_code == 200, made.text
        campaign_id = int(made.json()["id"])
        device = admin.get(f"/api/upgrades/campaigns/{campaign_id}").json()["devices"][0]
        return SimpleNamespace(
            id=campaign_id,
            device=device,
            options={"design_checks": {"enabled": True, **rule}, "state_settle_wait": 0},
            state=f"/api/upgrades/campaigns/{campaign_id}/devices/{device['id']}/state",
        )

    return make


def _around_the_reload(network, made) -> list[str]:
    """The design checks before Activate, the reload, and after it."""

    async def run() -> list[str]:
        args = (made.id, made.device, object(), "cisco_xe", "192.0.2.51")
        await upgrades._design_checks_before(*args)
        await network.change_the_switch()
        return await upgrades._design_checks_after(*args, made.options)

    return asyncio.run(run())


def test_an_upgrade_shows_what_newly_fails_without_failing_the_comparison(network, campaign):
    made = campaign()
    assert _around_the_reload(network, made) == []
    result = network.admin.get(made.state).json()["design_checks"]
    assert network.outcomes(result) == EXPECTED
    assert result["counts"] == COUNTS and not result["failed"] and not result["fail_on_new"]
    said = "Design checks: 1 newly failed, 1 failed before too, 1 fixed, 1 not read, 0 passed"
    assert ("warn", said) in network.said


def test_a_new_failure_fails_an_upgrades_comparison_when_the_campaign_asks_for_it(network, campaign):
    made = campaign(fail_on_new=True)
    reasons = _around_the_reload(network, made)
    assert reasons == ["Design check Uplinks agree newly fails: Speed differs: 100 and 1000 Mb/s"]
    result = network.admin.get(made.state).json()["design_checks"]
    assert network.outcomes(result) == EXPECTED and result["failed"]


def test_an_upgrade_reads_a_newly_failing_check_again_like_a_difference(network, campaign, monkeypatch):
    """The reasons of the design checks join those of the state comparison:
    a failing one is read again until the settle time is over."""
    made = campaign(fail_on_new=True)
    asyncio.run(upgrades._design_checks_before(made.id, made.device, object(), "cisco_xe", "192.0.2.51"))
    network.speeds, network.unread = dict(SPEEDS_AFTER), set()
    asyncio.run(network.a_minute_passes())
    real_sleep = asyncio.sleep
    slept: list[float] = []

    async def no_timer(*_a, **_k):
        return None, ""

    async def snapshot(*_a, **_k):
        return {"capture_id": None, "status": "ok", "error": None, "state": {}}, None

    async def settles(seconds):
        # The uplink comes back while the upgrade waits.
        if seconds == 1:
            slept.append(seconds)
            network.speeds[1] = 1000
        await real_sleep(0)

    monkeypatch.setattr(upgrades, "_read_install_state", no_timer)
    monkeypatch.setattr(upgrades, "_take_state_snapshot", snapshot)
    monkeypatch.setattr(upgrades, "_judge_upgrade_state", lambda *_a: ([], []))
    monkeypatch.setattr(upgrades.asyncio, "sleep", settles)
    options = {**made.options, "state_settle_wait": 600, "state_settle_interval": 1}

    async def run():
        return await upgrades._state_after_reload(made.id, made.device, object(), "cisco_xe", "192.0.2.51", {}, options)

    _capture, _rows, reasons = asyncio.run(run())
    assert reasons == [] and slept == [1]
    result = network.admin.get(made.state).json()["design_checks"]
    assert network.outcomes(result) == {
        "uplink 1": "passed",
        "uplink 2": "already_failed",
        "uplink 3": "fixed",
        "uplink 4": "passed",
    }


def test_an_upgrade_verified_again_after_a_restart_compares_with_the_run_before_the_reload(network, campaign):
    """The run before the reload is stored: nothing of it is kept in memory."""
    made = campaign(fail_on_new=True)
    asyncio.run(upgrades._design_checks_before(made.id, made.device, object(), "cisco_xe", "192.0.2.51"))
    stored = asyncio.run(db.get_change_design_checks(upgrade_device_id=made.device["id"]))
    assert stored["before"]["checks"] and stored["result"] is None
    assert network.admin.get(made.state).json()["design_checks"] is None
    asyncio.run(network.change_the_switch())

    async def verify_again() -> list[str]:
        return await upgrades._design_checks_after(
            made.id, made.device, object(), "cisco_xe", "192.0.2.51", made.options
        )

    first, second = asyncio.run(verify_again()), asyncio.run(verify_again())
    assert first == second and len(first) == 1
    assert network.outcomes(network.admin.get(made.state).json()["design_checks"]) == EXPECTED
    # A new Activate replaces the run before it and the comparison with it.
    asyncio.run(upgrades._design_checks_before(made.id, made.device, object(), "cisco_xe", "192.0.2.51"))
    assert network.admin.get(made.state).json()["design_checks"] is None


def test_an_upgrade_runs_no_design_check_unless_asked_or_for_a_device_outside_the_inventory(network, campaign):
    made = campaign()
    args = (made.id, made.device, object(), "cisco_xe", "192.0.2.51")
    assert asyncio.run(upgrades._design_checks_after(*args, {})) == []
    by_address = {**made.device, "host_id": None}
    assert asyncio.run(upgrades._design_checks_after(made.id, by_address, *args[2:], made.options)) == []
    asyncio.run(upgrades._design_checks_before(made.id, by_address, *args[2:]))
    assert network.reads == 0 and network.admin.get(made.state).json()["design_checks"] is None


def test_a_campaign_refuses_a_bad_choice(network):
    refused = network.admin.post(
        "/api/upgrades/campaigns",
        json={
            "name": "x",
            "host_ids": [network.switch],
            "image_map": {},
            "options": {"design_checks": {"enabled": True, "blame": 1}},
        },
    )
    assert refused.status_code == 400
    assert "design_checks" in refused.json()["error"]["message"]


def test_commit_asks_the_design_checks_again(network, campaign, monkeypatch):
    """A device held because a check newly failed is not committed without a
    reason while the check still fails, though its state matches."""
    made = campaign(fail_on_new=True)
    asyncio.run(upgrades._design_checks_before(made.id, made.device, object(), "cisco_xe", "192.0.2.51"))
    asyncio.run(network.change_the_switch())

    async def snapshot(*_a, **_k):
        return {"capture_id": None, "status": "ok", "error": None, "state": {}}, None

    monkeypatch.setattr(upgrades, "_take_state_snapshot", snapshot)
    monkeypatch.setattr(upgrades, "_judge_upgrade_state", lambda *_a: ([], []))

    def at_commit(options: dict) -> tuple[str, list[str]]:
        args = (made.id, made.device, object(), "cisco_xe", "192.0.2.51", {}, options)
        return asyncio.run(upgrades._judge_state_at_commit(*args))

    new = "Design check Uplinks agree newly fails: Speed differs: 100 and 1000 Mb/s"
    assert at_commit(made.options) == ("failed", [new])
    # The uplink is back: nothing is new any more, and the commit needs no reason.
    network.speeds[1] = 1000
    assert at_commit(made.options) == ("passed", [])
    # A campaign that only shows what newly fails commits on the state alone.
    network.speeds[1] = 100
    assert at_commit({"design_checks": {"enabled": True}}) == ("passed", [])


# ── The read on a session an upgrade holds ───────────────────────────────────


class _Session:
    """A held session: it prints a configuration and rejects every other
    command. ``clock`` moves on by ``takes`` seconds with each command."""

    def __init__(self, takes: float = 0.0) -> None:
        self.sent: list[str] = []
        self.takes = takes
        self.clock = 1000.0

    def send_command(self, command: str, **_options) -> str:
        self.sent.append(command)
        self.clock += self.takes
        if "running-config" in command:
            return "hostname core-new\n!\ninterface Vlan10\n ip address 192.0.2.77 255.255.255.0\n"
        return "% Invalid input detected"


def test_the_read_on_a_held_session_keeps_the_inventory_hosts_type(admin):
    """The read may rename a device that still has its discovery name; it
    is given the inventory row, so nothing else of the device is lost."""

    async def run() -> tuple[str | None, dict]:
        group = await db.create_group("found", "")
        host_id = await db.add_host(group, "discovered-192-0-2-77", "192.0.2.77", "cisco_xe", address_confirmed=True)
        problem = await change_checks.refresh_on_session(host_id, _Session(), "cisco_xe")
        (host,) = await db.get_hosts_by_ids([host_id])
        return problem, host

    problem, host = asyncio.run(run())
    assert problem is None
    assert host["device_type"] == "cisco_xe" and host["ip_address"] == "192.0.2.77"
    assert host["hostname"] in ("core-new", "discovered-192-0-2-77")


def test_a_device_no_longer_in_the_inventory_is_not_read(admin):
    session = _Session()
    assert asyncio.run(change_checks.refresh_on_session(987654, session, "cisco_xe")) is not None
    assert session.sent == []


def test_the_read_on_a_held_session_ends_within_its_time(monkeypatch):
    """Nothing is sent once the time is over: the upgrade sends its own
    commands on the session as soon as the read returns."""
    session = _Session(takes=100.0)
    monkeypatch.setattr(inventory_collection.time, "monotonic", lambda: session.clock)
    outcome = inventory_collection._read_session(session, "cisco_xe", budget_seconds=150.0)
    sent = len(session.sent)
    assert session.clock - 1000.0 >= 150.0 and sent >= 1
    over = [error for error in outcome["errors"] if error.endswith("the time for this read was over")]
    assert "Routing state not read: the time for this read was over" in over
    assert outcome.get("routing_state") is None and outcome["macs"] is None
    # No timeout stands around the thread: the read is the only bound.
    unbounded = _Session()
    monkeypatch.setattr(inventory_collection.time, "monotonic", lambda: unbounded.clock)
    assert "the time for this read was over" not in " ".join(
        inventory_collection._read_session(unbounded, "cisco_xe")["errors"]
    )
