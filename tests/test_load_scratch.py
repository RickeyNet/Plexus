"""tools/load_scratch.py: the invented company it makes, and the databases it refuses."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import time
from pathlib import Path

import pytest
import routes.database as db
from netcontrol import syslog_rules

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("load_scratch", REPO_ROOT / "tools" / "load_scratch.py")
assert _spec is not None and _spec.loader is not None
load = importlib.util.module_from_spec(_spec)
sys.modules["load_scratch"] = load  # its dataclasses look their module up
_spec.loader.exec_module(load)

PLAN = {
    "switches": 3,
    "routers": 2,
    "firewalls": 1,
    "access_points": 2,
    "ping_only": 2,
    "api_devices": 23,
    "cloud_resources": 12,
}


async def _rows(sql: str) -> list[tuple]:
    conn = await db.get_db(read_only=True)
    try:
        return [tuple(row) for row in await (await conn.execute(sql)).fetchall()]
    finally:
        await conn.close()


# ── Which database ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["plexus_scratch", "scratch", "plexus-scratch-2", "Plexus_Scratch"])
def test_a_scratch_name_is_accepted(name):
    load.check_name(name)


@pytest.mark.parametrize("name", ["plexus", "", "plexus_test", "scratchpad", "plexusscratch"])
def test_any_other_name_is_refused(name):
    with pytest.raises(load.LoadError, match="scratch"):
        load.check_name(name)


def test_the_app_database_is_never_used_instead(monkeypatch, capsys):
    monkeypatch.delenv(load.URL_VARIABLE, raising=False)
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql://plexus@192.0.2.1/plexus_scratch")
    assert load.main(["--switches", "1"]) == 2
    assert load.URL_VARIABLE in capsys.readouterr().err


def test_a_database_not_named_scratch_is_refused_before_connecting(monkeypatch, capsys):
    monkeypatch.setenv(load.URL_VARIABLE, "postgresql://plexus@192.0.2.1/plexus?application_name=scratch")
    started = time.monotonic()
    assert load.main(["--switches", "1"]) == 2
    assert time.monotonic() - started < 5
    assert "refusing to run against database 'plexus'" in capsys.readouterr().err


async def test_the_server_is_asked_for_the_name_too():
    # The test database is not named scratch; only the server's answer says so here.
    with pytest.raises(load.LoadError, match="refusing to run"):
        async with load.scratch_lock(os.environ["APP_DATABASE_URL"]):
            pytest.fail("entered")


async def test_a_second_run_on_the_same_database_is_refused(monkeypatch):
    monkeypatch.setattr(load, "check_name", lambda name: None)
    url = os.environ["APP_DATABASE_URL"]
    async with load.scratch_lock(url):
        with pytest.raises(load.LoadError, match="another run"):
            async with load.scratch_lock(url):
                pytest.fail("entered")
    async with load.scratch_lock(url):
        pass


async def test_a_server_that_is_not_running_or_a_missing_database_is_said():
    with pytest.raises(load.LoadError, match="is the server running"):
        async with load.scratch_lock("postgresql://plexus@127.0.0.1:1/plexus_scratch"):
            pytest.fail("entered")
    base = os.environ["APP_DATABASE_URL"].rsplit("/", 1)[0]
    with pytest.raises(load.LoadError, match="does not exist"):
        async with load.scratch_lock(f"{base}/no_such_scratch"):
            pytest.fail("entered")


async def test_a_database_with_other_hosts_is_refused():
    group = await db.create_group("Branch")
    await db.add_host(group, "core-sw1.example.com", "192.0.2.10")
    with pytest.raises(load.LoadError, match="1 host"):
        await load.run_load(load.Plan(switches=1, duration=0))
    assert len(await db.get_all_hosts()) == 1


async def test_a_copy_with_notification_channels_or_foreign_sources_is_refused_even_without_hosts():
    await db.set_auth_setting("notification_channels", {"channels": [{"id": "c1", "name": "Ops", "type": "slack"}]})
    with pytest.raises(load.LoadError, match=r"1 notification channel\(s\)"):
        await load.run_load(load.Plan(switches=1, duration=0))
    await db.set_auth_setting("notification_channels", {"channels": []})
    await db.create_meraki_org("Example Org", org_id="1", auto_collect=False, created_by="someone")
    with pytest.raises(load.LoadError, match=r"1 vendor source\(s\)"):
        await load.run_load(load.Plan(switches=1, duration=0))
    assert await db.get_all_hosts() == []


async def test_log_sinks_webhooks_and_foreign_cloud_accounts_are_refused_too():
    await db.set_auth_setting("siem_sinks", {"sinks": [{"id": "s1", "type": "syslog"}]})
    with pytest.raises(load.LoadError, match=r"1 log forwarding sink\(s\)"):
        await load.run_load(load.Plan(switches=1, duration=0))
    await db.set_auth_setting("siem_sinks", {"sinks": []})
    await db.create_webhook({"name": "hook", "url": "https://example.com/hook"})
    with pytest.raises(load.LoadError, match=r"1 webhook\(s\)"):
        await load.run_load(load.Plan(switches=1, duration=0))
    await db.delete_webhook((await db.list_webhooks())[0]["id"])
    await db.create_cloud_account("aws", "Example", created_by="someone")
    with pytest.raises(load.LoadError, match=r"1 cloud account\(s\)"):
        await load.run_load(load.Plan(switches=1, duration=0))


async def test_a_simulated_clock_stamps_rows_over_the_simulated_time_and_rolls_them_up():
    started = time.time()
    report = await load.run_load(
        load.Plan(switches=2, simulate=2 * 3600, poll_interval=300, collect_interval=3600, duration=0)
    )

    assert len(report["sweeps"]) == 24 and report["polls_stored"] == 48
    # Rows are stamped over the two simulated hours, which ended when the run did.
    span, last = (
        await _rows(
            "SELECT EXTRACT(EPOCH FROM MAX(polled_at::timestamptz) - MIN(polled_at::timestamptz)), "
            "EXTRACT(EPOCH FROM MAX(polled_at::timestamptz)) FROM monitoring_polls"
        )
    )[0]
    assert float(span) == pytest.approx(23 * 300, abs=60) and abs(float(last) - started) < 300
    # What the roll-up and SLA passes make from them is there too.
    assert (await _rows("SELECT COUNT(*) FROM metric_rollups WHERE time_window = 'hourly'"))[0][0] > 0
    assert (await _rows("SELECT COUNT(*) FROM interface_ts_rollups"))[0][0] > 0
    assert (await _rows("SELECT COUNT(*) FROM sla_metrics"))[0][0] > 0
    # The sizes are read at the start and the end, per table, with the growth per day.
    assert len(next(iter(report["growth"]["kib_readings"].values()))) == 2
    assert report["growth"]["kib_growth_per_day"]["monitoring_polls"] > 0
    # The real clock and search path are back.
    assert abs(time.time() - started) < 600
    assert await _rows("SHOW search_path") != [("public, simclock, pg_catalog",)]
    assert (await _rows("SELECT now() > clock_timestamp() - interval '1 minute'")) == [(True,)]


@pytest.mark.parametrize(
    "plan",
    [
        {"switches": -1},
        {"switches": load.MAX_HOSTS + 1},
        {"ping_only": 1, "syslog_rate": 1},
        {"switches": 1, "flow_rate": 1},
        {"duration": float("nan")},
        {"poll_interval": 0},
    ],
)
def test_a_plan_that_cannot_run_is_refused(plan):
    with pytest.raises(load.LoadError):
        load.Plan(**plan).check()


# ── The company ──────────────────────────────────────────────────────────────


async def test_the_counts_asked_for_are_the_counts_stored():
    report = await load.run_load(load.Plan(**PLAN, syslog_rate=40, flow_rate=100, duration=1.5, poll_interval=1))

    assert report["devices"] == PLAN
    by_type = dict(await _rows("SELECT device_type, COUNT(*) FROM hosts WHERE source_org_ref IS NULL GROUP BY 1"))
    assert by_type == {"cisco_ios": 5, "cisco_xe": 2, "cisco_ftd": 1, "icmp_only": 2}
    assert await _rows("SELECT COUNT(*), COUNT(DISTINCT ip_address) FROM hosts") == [(33, 33)]
    # An imported device is linked to its source and not polled; the rest are polled by each sweep.
    assert await _rows("SELECT COUNT(DISTINCT source_device_id) FROM hosts WHERE source_provider = 'meraki'") == [(23,)]
    assert await _rows("SELECT COUNT(*) FROM cloud_resources") == [(12,)]
    assert [(s["hosts_polled"], s["errors"]) for s in report["sweeps"]] == [(10, 0)] * 2
    assert report["polls_stored"] == 20
    assert report["syslog"] == {"sent": 60, "stored": 60, "lost": 0}
    assert report["flows"] == {"sent": 150, "stored": 150, "lost": 0}
    # What the storing code derives from them is there too.
    assert (await _rows("SELECT COUNT(*) FROM trap_syslog_events WHERE host_id IS NULL")) == [(0,)]
    assert (await _rows("SELECT COUNT(*) FROM flow_records WHERE host_id IS NULL")) == [(0,)]
    assert (await _rows("SELECT COUNT(*) FROM metric_samples"))[0][0] > 0
    assert (await _rows("SELECT COUNT(*) FROM topology_entity_state WHERE provider = 'meraki'"))[0][0] >= 23


async def test_a_stopped_run_continues_and_a_larger_one_adds_the_difference(monkeypatch):
    real_add, added = db.add_host, []

    async def stops(*args, **kwargs):
        if len(added) == 6:
            raise RuntimeError("stopped")
        added.append(args[1])
        return await real_add(*args, **kwargs)

    monkeypatch.setattr(db, "add_host", stops)
    with pytest.raises(BaseExceptionGroup):
        await load.run_load(load.Plan(**PLAN, duration=0))
    monkeypatch.setattr(db, "add_host", real_add)

    assert (await load.run_load(load.Plan(**PLAN, duration=0)))["devices"] == PLAN
    first = {h["hostname"]: h["id"] for h in await db.get_all_hosts()}
    larger = {**PLAN, "switches": 5, "api_devices": 25, "cloud_resources": 15}
    assert (await load.run_load(load.Plan(**larger, duration=0)))["devices"] == larger
    after = {h["hostname"]: h["id"] for h in await db.get_all_hosts()}
    assert first.items() <= after.items() and len(after) == len(first) + 4
    assert await _rows("SELECT COUNT(*) - COUNT(DISTINCT ip_address) FROM hosts") == [(0,)]

    with pytest.raises(load.LoadError, match=r"5 sw48 \(asked for 3\)"):
        await load.run_load(load.Plan(**PLAN, duration=0))


def test_large_counts_are_split_into_organizations_accounts_and_sites():
    raw = load.meraki_raw(2, 45)
    assert len(raw["devices"]) == 45 and len(raw["networks"]) == 3
    assert raw["devices"][0]["name"] == "load-api-001001"
    resources, _ = load.cloud_discovery(3, 1000)
    assert len({r["resource_uid"] for r in resources}) == 1000
    addresses = [r["metadata"]["private_ip"] for r in resources if r["resource_type"] == "instance"]
    assert len(addresses) == len(set(addresses)) == 940
    assert not {r["resource_uid"] for r in resources} & {r["resource_uid"] for r in load.cloud_discovery(4, 1000)[0]}


# ── The readings and messages ────────────────────────────────────────────────


def test_a_reading_has_the_ports_of_its_device_and_counters_that_only_rise():
    host = {"id": 7, "hostname": "load-sw48-000003"}
    now = float(load.COUNTERS_SINCE + 86_400 * 300)
    readings = [r for hour in range(48) if (r := load.poll_reading(host, now + hour * 3600))["poll_status"] == "ok"]
    assert len(readings) > 40
    assert all(len(r["if_details"]) == 52 for r in readings)
    assert {r["if_up_count"] + r["if_down_count"] + r["if_admin_down"] for r in readings} == {52}
    assert all(0 < r["cpu_percent"] < 90 for r in readings)
    for before, after in zip(readings, readings[1:], strict=False):
        assert after["uptime_seconds"] > before["uptime_seconds"]
        for old, new in zip(before["if_details"], after["if_details"], strict=True):
            assert new["in_octets"] >= old["in_octets"] and new["out_octets"] >= old["out_octets"]
            # Never more than the port can carry.
            assert new["in_octets"] - old["in_octets"] <= new["speed_mbps"] * 1_000_000 / 8 * 3600


@pytest.mark.parametrize("host", ["load-sw48-000001", "load-rtr-000001", "load-fw-000001", "load-ap-000001"])
def test_no_message_makes_plexus_contact_the_device(host):
    for sequence in range(6):
        text = load.syslog_datagram(host, sequence).decode().split(">", 1)[1]
        parsed = syslog_rules.parse_syslog_message(text)
        assert parsed.tag
        assert not syslog_rules.is_config_change(parsed)
        assert not syslog_rules.repoll_reason(parsed)
        assert not syslog_rules.recollect_reason(parsed)


def test_a_flow_datagram_reads_back_as_its_records():
    from netcontrol.routes.flow_collector import parse_netflow_v5

    records = parse_netflow_v5(load.flow_datagram(0, 30), ("198.18.0.1", 2055))
    assert len(records) == 30
    assert {r["dst_port"] for r in records} == {22, 53, 443, 445}
    assert all(r["src_ip"].startswith("10.") and r["dst_ip"].startswith("203.0.113.") for r in records)


async def test_a_feed_sends_its_whole_total_at_any_rate():
    for rate in (7, 1000):
        sent: list[int] = []
        assert await asyncio.wait_for(
            load._feed(rate, 0.5, lambda first, count, out=sent: out.append(count)), 5
        ) == sum(sent)
        assert sum(sent) == round(rate * 0.5)
