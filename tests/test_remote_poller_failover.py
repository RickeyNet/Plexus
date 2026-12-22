"""Tests for the failover of remote pollers (``netcontrol.remote_pollers``
``plan_pollers`` / ``failover_routes``, ``netcontrol.routes.remote_pollers``;
migration 0170). Invented data only.

Covers:
  * policies      - central, a backup poller, none; a backup that is offline,
                    disabled, recovering or the poller itself falls to
                    central; two pollers backing each other up do not loop
  * hysteresis    - the hosts go back only after the poller checked in over
                    one full interval since it returned; ``returned_at`` is
                    set by the check-in after a gap only
  * scheduler     - central polls the failed-over hosts and stops when they
                    go back; never central and a poller in one pass
  * alert / UI    - the offline alert says where the hosts went; the Devices
                    rows and the host poller say "failover"
  * API           - the policy is validated (a backup exists and is not the
                    poller itself), stored, listed and reset when the backup
                    is deleted; a late post of the failed poller is accepted
"""

from __future__ import annotations

import json
import time

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.remote_pollers as poller_routes
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import remote_pollers as rp
from netcontrol.remote_poller_protocol import RESULTS_PATH, WORK_PATH

import pg_raw
from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name
from test_remote_pollers import _sample

NOW = 1_000_000.0
THRESHOLD = 900.0
INTERVAL = 300.0


def _poller(pid: int, *, seen_ago: float | None = 10.0, policy: str = "central", backup: int | None = None, **kw):
    return {
        "id": pid,
        "name": f"poller-{pid}",
        "enabled": True,
        "last_seen_epoch": NOW - seen_ago if seen_ago is not None else None,
        "created_epoch": NOW - 86400,
        "returned_epoch": None,
        "failover_policy": policy,
        "backup_poller_id": backup,
        **kw,
    }


def _plan(pollers: list[dict], now: float = NOW) -> rp.PollerPlan:
    hosts = [{"id": 1, "group_id": 10}, {"id": 2, "group_id": 20}, {"id": 3, "group_id": None}]
    groups = {10: 100, 20: 200}
    return rp.plan_pollers(hosts, groups, {}, {p["id"]: p for p in pollers}, now, THRESHOLD, INTERVAL)


# ── Policies ─────────────────────────────────────────────────────────────────


def test_central_is_the_default_policy():
    plan = _plan([_poller(100, seen_ago=3600), _poller(200)])
    assert plan.assigned == {1: 100, 2: 200}
    # Host 1 is polled centrally (left out of effective); host 2 stays remote.
    assert plan.effective == {2: 200}
    assert plan.failover == {1: (100, None)}


def test_a_backup_poller_takes_the_hosts_over():
    plan = _plan([_poller(100, seen_ago=3600, policy="poller", backup=200), _poller(200)])
    assert plan.effective == {1: 200, 2: 200}
    assert plan.failover == {1: (100, 200)}
    assert rp.failover_info(200, plan.pollers) == {"to": "poller", "poller_id": 200, "poller_name": "poller-200"}


def test_policy_none_keeps_todays_behaviour():
    plan = _plan([_poller(100, seen_ago=3600, policy="none"), _poller(200)])
    assert plan.effective == {1: 100, 2: 200} and plan.failover == {}


@pytest.mark.parametrize(
    "backup",
    [
        {"seen_ago": 3600.0},  # offline
        {"enabled": False},  # disabled
        {"seen_ago": None, "created_epoch": NOW - 60},  # never checked in yet
        {"seen_ago": 10.0, "returned_epoch": NOW - 60},  # back, not yet stable
    ],
)
def test_a_backup_that_cannot_poll_falls_to_central(backup):
    plan = _plan([_poller(100, seen_ago=3600, policy="poller", backup=200), _poller(200, **backup)])
    assert plan.failover[1] == (100, None) and 1 not in plan.effective


def test_a_poller_is_never_its_own_backup_and_a_missing_backup_is_central():
    assert rp.failover_routes(
        {100: _poller(100, seen_ago=3600, policy="poller", backup=100)}, NOW, THRESHOLD, INTERVAL
    ) == {100: None}
    assert rp.failover_routes(
        {100: _poller(100, seen_ago=3600, policy="poller", backup=None)}, NOW, THRESHOLD, INTERVAL
    ) == {100: None}


def test_two_pollers_backing_each_other_up_do_not_loop():
    plan = _plan(
        [
            _poller(100, seen_ago=3600, policy="poller", backup=200),
            _poller(200, seen_ago=3600, policy="poller", backup=100),
        ]
    )
    assert plan.failover == {1: (100, None), 2: (200, None)} and plan.effective == {}
    # Only one down: the other takes its hosts, and its own are not chained on.
    plan = _plan([_poller(100, seen_ago=3600, policy="poller", backup=200), _poller(200, policy="poller", backup=100)])
    assert plan.effective == {1: 200, 2: 200}


def test_a_disabled_or_new_poller_does_not_fail_over():
    # Disabled: its hosts are polled centrally as before (not "failover").
    plan = _plan([_poller(100, enabled=False), _poller(200)])
    assert plan.assigned == {2: 200} and plan.failover == {}
    # Created a moment ago and not yet checked in: not offline yet.
    plan = _plan([_poller(100, seen_ago=None, created_epoch=NOW - 60), _poller(200)])
    assert plan.failover == {} and plan.effective[1] == 100


# ── Hysteresis ───────────────────────────────────────────────────────────────


def test_the_hosts_go_back_after_one_full_interval_of_check_ins():
    back = NOW - 30
    # Checked in again 30 s ago after a gap: still failed over.
    poller = _poller(100, seen_ago=0.0, returned_epoch=back)
    assert rp.recovering(poller, NOW, THRESHOLD, INTERVAL)
    assert _plan([poller, _poller(200)]).failover == {1: (100, None)}
    # Checked in again one interval after its return: its hosts go back.
    later = back + INTERVAL
    poller = {**poller, "last_seen_epoch": later}
    assert not rp.recovering(poller, later, THRESHOLD, INTERVAL)
    assert _plan([poller, _poller(200, seen_ago=-INTERVAL)], now=later).effective == {1: 100, 2: 200}
    # One check-in at its return and nothing since: never handed back.
    poller = {**poller, "last_seen_epoch": back}
    assert rp.is_failed(poller, back + INTERVAL, THRESHOLD, INTERVAL)


async def _set_ago(poller_id: int, column: str, seconds: float | None) -> None:
    assert column in {"last_seen_at", "returned_at", "created_at"}
    conn = await db.get_db()
    try:
        if seconds is None:
            await conn.execute(f"UPDATE remote_pollers SET {column} = NULL WHERE id = ?", (poller_id,))  # noqa: S608
        else:
            await conn.execute(
                f"UPDATE remote_pollers SET {column} = NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION)) "  # noqa: S608
                "WHERE id = ?",
                (float(seconds), poller_id),
            )
        await conn.commit()
    finally:
        await conn.close()


async def test_returned_at_is_set_by_the_check_in_after_a_gap_only():
    poller_id = await db.create_remote_poller("gap-poller", "", "hash-gap", "plx_poller_gap001")
    # A new poller's first check-in is not a return.
    await db.record_remote_poller_check_in(poller_id, address="192.0.2.5", offline_after=900)
    assert (await db.get_remote_poller(poller_id))["returned_epoch"] is None
    # After a gap longer than the threshold it is.
    await _set_ago(poller_id, "last_seen_at", 3600)
    await db.record_remote_poller_check_in(poller_id, address="192.0.2.5", offline_after=900)
    row = await db.get_remote_poller(poller_id)
    assert row["returned_epoch"] is not None and abs(row["returned_epoch"] - time.time()) < 60
    first = row["returned_epoch"]
    # The next check-ins keep it.
    await db.record_remote_poller_check_in(poller_id, address="192.0.2.5", offline_after=900)
    assert (await db.get_remote_poller(poller_id))["returned_epoch"] == first
    # Created long ago and never checked in: its first check-in is a return.
    other = await db.create_remote_poller("late-poller", "", "hash-late", "plx_poller_late01")
    await _set_ago(other, "created_at", 3600)
    await db.record_remote_poller_check_in(other, address="192.0.2.6", offline_after=900)
    assert (await db.get_remote_poller(other))["returned_epoch"] is not None


# ── Scheduler, alert, Devices rows ───────────────────────────────────────────


@pytest.fixture
def sweep(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    monkeypatch.setitem(state.MONITORING_CONFIG, "poller_offline_after_intervals", 3)
    monkeypatch.setattr(monitoring, "_POLL_BACKOFF", {})
    polled: list[int] = []

    async def collect(host, cred, snmp_cfg):
        polled.append(int(host["id"]))
        return {"host_id": int(host["id"]), "poll_status": "ok", "if_details": [], "cpu_percent": 5.0}

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", collect)

    async def run() -> tuple[list[int], dict]:
        # A fresh schedule: every host is due at this pass (an interval
        # later, so no poll claim of the last pass holds either).
        monkeypatch.setattr(monitoring.poll_schedule, "SCHEDULE", monitoring.poll_schedule.PollSchedule())
        await pg_raw.execute("DELETE FROM monitoring_poll_claims")
        polled.clear()
        result = await monitoring._run_monitoring_poll_once()
        return sorted(polled), result

    return run


async def _ids(poller_id: int, **kwargs) -> list[int]:
    return sorted(int(h["id"]) for h, _c, _s in await poller_routes._poller_targets(poller_id, **kwargs))


async def test_central_polls_the_hosts_of_an_offline_poller_until_it_is_stable(sweep):
    group = await db.create_group("site-west")
    host = await db.add_host(group, "edge-51", "192.0.2.51", address_confirmed=True)
    poller_id = await db.create_remote_poller("west-poller", "", "hash-west", "plx_poller_west01")
    await db.set_group_poller(group, poller_id)
    await db.record_remote_poller_check_in(poller_id, address="192.0.2.50", offline_after=900)

    # Online: the poller polls it, central does not.
    polled, result = await sweep()
    assert host not in polled and result["remote"] == 1 and await _ids(poller_id) == [host]

    # Offline: central polls it at the next pass; the poller's work no longer has it.
    await _set_ago(poller_id, "last_seen_at", 3600)
    polled, result = await sweep()
    assert host in polled and result["remote"] == 0
    assert await _ids(poller_id) == [] and await _ids(poller_id, own_failed_over=True) == [host]

    # The offline alert (raised by the sweep) says where its hosts went.
    (alert,) = [a for a in await db.get_monitoring_alerts(acknowledged=False) if a["metric"] == rp.OFFLINE_METRIC]
    assert "failover: 1 host it polls is polled centrally" in alert["message"]

    # Back: one check-in is not enough (no flapping), and never both in one pass.
    await db.record_remote_poller_check_in(poller_id, address="192.0.2.50", offline_after=900)
    polled, result = await sweep()
    assert host in polled and result["remote"] == 0 and await _ids(poller_id) == []
    rows = [{"host_id": host, "group_id": group}]
    await rp.annotate_polls(rows)
    assert rows[0]["poller"]["state"] == "online"
    assert rows[0]["poller"]["failover"] == {"to": "central", "poller_id": None, "poller_name": None}

    # Checked in over a full interval since its return: it gets its host back.
    await _set_ago(poller_id, "returned_at", 400)
    polled, result = await sweep()
    assert host not in polled and result["remote"] == 1 and await _ids(poller_id) == [host]
    rows = [{"host_id": host, "group_id": group}]
    await rp.annotate_polls(rows)
    assert rows[0]["poller"]["failover"] is None
    # The stored assignment never changed.
    assert (await db.get_poller_assignment_rows())[0][group] == poller_id


async def test_a_backup_poller_takes_over_and_central_does_not_poll(sweep):
    group = await db.create_group("site-harbor")
    host = await db.add_host(group, "edge-61", "192.0.2.61", address_confirmed=True)
    backup = await db.create_remote_poller("harbor-backup", "", "hash-hb", "plx_poller_hb0001")
    primary = await db.create_remote_poller(
        "harbor-poller", "", "hash-hp", "plx_poller_hp0001", failover_policy="poller", backup_poller_id=backup
    )
    await db.set_group_poller(group, primary)
    await db.record_remote_poller_check_in(backup, address="192.0.2.60", offline_after=900)
    await _set_ago(primary, "last_seen_at", 3600)

    polled, result = await sweep()
    assert host not in polled and result["remote"] == 1 and "harbor-backup" in result["remote_message"]
    assert await _ids(backup) == [host] and await _ids(primary) == []
    (alert,) = [a for a in await db.get_monitoring_alerts(acknowledged=False) if a["metric"] == rp.OFFLINE_METRIC]
    assert "polled by backup poller 'harbor-backup'" in alert["message"]
    rows = [{"host_id": host, "group_id": group}]
    await rp.annotate_polls(rows)
    assert rows[0]["poller"]["name"] == "harbor-poller"
    assert rows[0]["poller"]["failover"] == {"to": "poller", "poller_id": backup, "poller_name": "harbor-backup"}

    # The backup goes offline too: central, not a chain.
    await _set_ago(backup, "last_seen_at", 3600)
    polled, result = await sweep()
    assert host in polled and result["remote"] == 0
    assert await _ids(backup) == [] and await _ids(primary) == []


# ── API ──────────────────────────────────────────────────────────────────────


def _create(client, name: str, **failover) -> dict:
    made = client.post("/api/admin/remote-pollers", json={"name": name, **failover})
    assert made.status_code == 201, made.text
    return made.json()


def test_the_policy_is_validated_stored_and_reset_with_its_backup(api):  # noqa: F811
    backup = _create(api, "backup-poller")["poller"]
    assert backup["failover_policy"] == "central" and backup["backup_poller_id"] is None
    assert backup["failover"] is None

    refused = [
        {"failover_policy": "poller"},  # no backup
        {"failover_policy": "poller", "backup_poller_id": 999_999},  # not found
        {"failover_policy": "elsewhere"},
    ]
    for body in refused:
        answer = api.post("/api/admin/remote-pollers", json={"name": "refused-poller", **body})
        assert answer.status_code in (400, 422), body
    made = _create(api, "main-poller", failover_policy="poller", backup_poller_id=backup["id"])["poller"]
    assert made["failover_policy"] == "poller" and made["backup_poller_id"] == backup["id"]

    url = f"/api/admin/remote-pollers/{made['id']}"
    assert api.put(url, json={"failover_policy": "poller", "backup_poller_id": made["id"]}).status_code == 400
    assert api.put(url, json={"failover_policy": "poller"}).status_code == 400
    changed = api.put(url, json={"failover_policy": "none", "backup_poller_id": backup["id"]})
    assert changed.status_code == 200
    assert (
        changed.json()["poller"]["failover_policy"] == "none" and changed.json()["poller"]["backup_poller_id"] is None
    )
    # A backup id alone means the poller policy.
    changed = api.put(url, json={"backup_poller_id": backup["id"]}).json()["poller"]
    assert changed["failover_policy"] == "poller" and changed["backup_poller_id"] == backup["id"]
    # A rename leaves the policy alone.
    assert api.put(url, json={"name": "main-poller-2"}).json()["poller"]["backup_poller_id"] == backup["id"]

    # Deleting the backup returns the poller to central failover.
    assert api.delete(f"/api/admin/remote-pollers/{backup['id']}").status_code == 200
    (row,) = [p for p in api.get("/api/admin/remote-pollers").json()["pollers"] if p["id"] == made["id"]]
    assert row["failover_policy"] == "central" and row["backup_poller_id"] is None


def test_a_failed_pollers_late_post_is_accepted_and_its_work_is_empty(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    group = api.post("/api/inventory", json={"name": "site-ridge"}).json()["id"]
    made = api.post(
        f"/api/inventory/{group}/hosts",
        json={"hostname": "edge-71", "ip_address": "192.0.2.71", "device_type": "cisco_ios"},
    )
    assert made.status_code == 201, made.text
    host = made.json()["id"]
    created = _create(api, "ridge-poller")
    poller, token = created["poller"]["id"], created["token"]
    other = _create(api, "other-poller")["token"]
    assert api.put(f"/api/inventory/{group}/poller", json={"poller_id": poller}).status_code == 200

    # Every poller not seen within no time is offline: the ridge poller has failed over.
    monkeypatch.setattr(rp, "offline_after_seconds", lambda config=None: 0.0)
    headers = {"Content-Type": "application/json"}
    results, work_url = "https://testserver" + RESULTS_PATH, "https://testserver" + WORK_PATH
    entry = {"host_id": host, "polled_at": time.time(), "result": _sample(host)}
    body = json.dumps({"agent": {"counts": {}}, "results": [entry]})
    late = api._c.post(results, content=body, headers={**headers, "Authorization": f"Bearer {token}"})
    assert late.status_code == 200, late.text
    assert late.json()["accepted"] == 1
    # Another poller's post for the host is refused.
    refused = api._c.post(results, content=body, headers={**headers, "Authorization": f"Bearer {other}"})
    assert refused.json()["rejected"] == 1
    # Its work is empty while it is failed: no double polling.
    work = api._c.get(work_url, headers={"Authorization": f"Bearer {token}"})
    assert work.status_code == 200 and work.json()["hosts"] == []
    listed = {p["id"]: p for p in api.get("/api/admin/remote-pollers").json()["pollers"]}
    assert listed[poller]["failover"] == {"to": "central", "poller_id": None, "poller_name": None}
    own = api.get(f"/api/hosts/{host}/poller").json()
    assert own["effective_poller_id"] is None and own["failover_from_poller_id"] == poller
