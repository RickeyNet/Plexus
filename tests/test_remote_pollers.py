"""Tests for remote polling agents (``netcontrol.remote_pollers``,
``netcontrol.routes.remote_pollers``, ``netcontrol.remote_poller``,
``netcontrol.remote_poller_protocol``; migration 0166). Invented data only.

Covers:
  * token auth      - wrong token, disabled / deleted poller, rotated token,
                      the server API token and a session on the poller API,
                      a poller token on a user route; HTTPS only
  * work            - only the assigned hosts, SNMP settings but never an
                      SSH credential, poll-now requests handed out once
  * results         - a host not assigned is refused and counted; the bounds
                      of a result; the same stored poll and alerts as a
                      central poll of the same data
  * scheduler       - a central sweep skips assigned hosts and a manual poll
                      queues a poll-now request and says so
  * offline         - one alert raised and resolved at the check-in, hosts
                      not reported down meanwhile
  * assignment      - host over group, central override, disabled poller,
                      no inheritance by a sub-group
  * collection      - a remote poll reads no database
  * agent           - due hosts, poll-now, buffering while central is
                      unreachable, the backoff, batches, the client
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import netcontrol.app as app_module
import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import custom_oids, job_channel, job_worker, remote_jobs, remote_poller as rp, remote_pollers
from netcontrol.remote_poller_protocol import (
    MAX_INTERFACES,
    RESULTS_PATH,
    WORK_PATH,
    InvalidResult,
    clean_result,
)
from netcontrol.routes import jobs, remote_pollers as poller_routes
from netcontrol.routes.metrics_engine import _parse_db_time
from netcontrol.routes.monitoring import _track_availability_from_poll

import snmp_health_fakes as fakes
from mcp_helpers import user_client
from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name


def _iface(index: int, status: str) -> dict:
    return {
        "if_index": index,
        "name": f"Gi0/{index}",
        "status": status,
        "speed_mbps": 1000,
        "in_octets": 1000 * index,
        "out_octets": 2000 * index,
        "in_errors": 0,
        "out_errors": 0,
        "in_discards": 0,
        "out_discards": 0,
    }


def _sample(host_id: int, cpu: float = 97.0) -> dict:
    """A poll result in the shape ``_poll_host_monitoring`` returns."""
    return {
        "host_id": host_id,
        "cpu_percent": cpu,
        "memory_percent": 40.0,
        "memory_used_mb": 400.0,
        "memory_total_mb": 1000.0,
        "uptime_seconds": 86400,
        "if_up_count": 1,
        "if_down_count": 1,
        "if_admin_down": 0,
        "if_details": [_iface(1, "up"), _iface(2, "down")],
        "vpn_tunnels_up": 0,
        "vpn_tunnels_down": 0,
        "vpn_details": [],
        "route_count": 0,
        "route_snapshot": "",
        "vpn_read": False,
        "routes_read": False,
        "poll_status": "ok",
        "poll_error": "",
        "response_time_ms": 3.5,
        "packet_loss_pct": 0.0,
        "icmp_alive": True,
        "icmp_rtt_ms": 3.5,
    }


# ── Result bounds ────────────────────────────────────────────────────────────


def test_a_result_is_rebuilt_in_the_central_shape():
    raw = {**_sample(5), "route_snapshot": "S 0.0.0.0/0", "restart": {"x": 1}, "if_rates": {}, "bogus": 1}
    raw["if_details"][0]["name"] = "x" * 1000
    raw["poll_error"] = "e" * 2000
    result, dropped = clean_result(5, raw)
    # Never taken from a poller: the CLI snapshot and what central computes.
    assert result["route_snapshot"] == "" and "restart" not in result and "if_rates" not in result
    assert dropped == 3
    assert len(result["if_details"][0]["name"]) == 128 and len(result["poll_error"]) == 500
    assert result["host_id"] == 5 and result["cpu_percent"] == 97.0


@pytest.mark.parametrize(
    "change",
    [
        {"cpu_percent": 150},
        {"cpu_percent": float("nan")},
        {"cpu_percent": "90"},
        {"if_up_count": -1},
        {"uptime_seconds": True},
        {"poll_status": "maybe"},
        {"icmp_alive": "yes"},
        {"if_details": [{"if_index": 1, "status": "sideways"}]},
        {"if_details": [_iface(1, "up")] * (MAX_INTERFACES + 1)},
        {"if_details": [{**_iface(1, "up"), "in_octets": 2**64}]},
        {"vpn_details": "peer"},
        {"bgp_health": {"a": {"b": {"c": {"d": {"e": {"f": {"g": 1}}}}}}}},
        {"bgp_health": {"items": list(range(5000))}},
        {"ups": "on battery"},
    ],
)
def test_a_result_out_of_bounds_is_refused(change):
    with pytest.raises(InvalidResult):
        clean_result(5, {**_sample(5), **change})


def test_health_entries_are_kept_bounded():
    state_in = {"items": [{"name": "peer " + "p" * 900, "state": "down"}], "read": True}
    result, dropped = clean_result(5, {**_sample(5), "bgp_health": state_in, "custom_unknown_key": {"x": 1}})
    assert dropped == 1
    assert len(result["bgp_health"]["items"][0]["name"]) == 512


def test_custom_oid_values_of_a_poller_are_rebuilt_or_refused():
    raw = {
        **_sample(5),
        "custom_metrics": {"custom_fan_rpm": 4200},
        "custom_values": [["custom_fan_rpm", "fan " + "f" * 300, 4200, None], ["custom_state", "", None, "ok"]],
    }
    result, dropped = clean_result(5, raw)
    assert dropped == 0
    assert result["custom_metrics"] == {"custom_fan_rpm": 4200.0}
    assert len(result["custom_values"][0][1]) == 100 and result["custom_values"][1] == ["custom_state", "", None, "ok"]
    for bad in (
        {"custom_metrics": {"cpu": 1}},
        {"custom_metrics": {"custom_x": float("nan")}},
        {"custom_values": [["custom_x", "", "1", None]]},
        {"custom_values": [["not_custom", "", 1, None]]},
        {"custom_values": "x"},
    ):
        with pytest.raises(InvalidResult):
            clean_result(5, {**_sample(5), **bad})


# ── Assignment ───────────────────────────────────────────────────────────────


def test_the_host_choice_wins_over_the_group_and_a_sub_group_does_not_inherit():
    hosts = [
        {"id": 1, "group_id": 10},  # follows its group
        {"id": 2, "group_id": 10},  # own choice: central
        {"id": 3, "group_id": 10},  # own choice: another poller
        {"id": 4, "group_id": 11},  # a sub-group of 10, nothing of its own
        {"id": 5, "group_id": 11},  # own choice: a poller
        {"id": 6, "group_id": None},
    ]
    groups = {10: 100}
    own = {2: None, 3: 101, 5: 100}
    assert remote_pollers.effective_pollers(hosts, groups, own, [100, 101]) == {1: 100, 3: 101, 5: 100}
    # A disabled poller polls nothing: its hosts are polled centrally.
    assert remote_pollers.effective_pollers(hosts, groups, own, [101]) == {3: 101}


def test_the_poller_state_and_the_offline_threshold(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 60)
    monkeypatch.setitem(state.MONITORING_CONFIG, "poller_offline_after_intervals", 3)
    assert remote_pollers.offline_after_seconds() == remote_pollers.MIN_OFFLINE_SECONDS
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 600)
    assert remote_pollers.offline_after_seconds() == 1800
    poller = {"enabled": True, "last_seen_epoch": 1000.0, "created_epoch": 0.0}
    assert remote_pollers.poller_state(poller, 2000.0, 1800) == "online"
    assert remote_pollers.poller_state(poller, 3000.0, 1800) == "offline"
    assert remote_pollers.poller_state({**poller, "enabled": False}, 2000.0, 1800) == "disabled"
    fresh = {"enabled": True, "last_seen_epoch": None, "created_epoch": 1000.0}
    assert remote_pollers.poller_state(fresh, 2000.0, 1800) == "never"
    assert remote_pollers.poller_state(fresh, 4000.0, 1800) == "offline"
    assert (
        state._sanitize_monitoring_config({"poller_offline_after_intervals": 99})["poller_offline_after_intervals"]
        == 20
    )


# ── Offline ──────────────────────────────────────────────────────────────────


async def _poll_row(host_id: int, status: str) -> None:
    poll_id = await db.create_monitoring_poll(host_id, poll_status=status)
    await _track_availability_from_poll({"host_id": host_id, "poll_status": status, "if_details": []}, poll_id)


async def _open(metric: str) -> list[dict]:
    return [a for a in await db.get_monitoring_alerts(acknowledged=False) if a["metric"] == metric]


async def test_an_offline_poller_raises_one_alert_resolved_at_its_check_in(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    monkeypatch.setitem(state.MONITORING_CONFIG, "poller_offline_after_intervals", 3)
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    group = await db.create_group("site-north")
    first = await db.add_host(group, "edge-01", "192.0.2.11", address_confirmed=True)
    second = await db.add_host(group, "edge-02", "192.0.2.12", address_confirmed=True)
    # Failover none: its hosts wait for it (tests/test_remote_poller_failover.py covers the others).
    poller_id = await db.create_remote_poller(
        "north-poller", "", "hash-north", "plx_poller_abcdef", failover_policy="none"
    )
    await db.set_group_poller(group, poller_id)
    for host_id in (first, second):
        await _poll_row(host_id, "ok")

    later = time.time() + 3600
    is_suppressed = monitoring._suppression_active_local
    assert await remote_pollers.evaluate_offline([], is_suppressed, now=later) == 1
    (alert,) = await _open(remote_pollers.OFFLINE_METRIC)
    assert alert["host_id"] == min(first, second) and alert["severity"] == "critical"
    assert alert["dedup_key"] == f"poller:{poller_id}:poller_offline"
    assert "north-poller" in alert["message"] and "2 hosts it polls have no new poll data" in alert["message"]
    # Raised once, not again at every sweep.
    assert await remote_pollers.evaluate_offline([], is_suppressed, now=later + 600) == 0

    # No data is not down: the hosts are not reported down meanwhile.
    assert await monitoring._evaluate_host_reachability([]) == 0
    assert await _open("host_down") == []
    rows = [{"host_id": first, "group_id": group}, {"host_id": 999_999, "group_id": None}]
    await remote_pollers.annotate_polls(rows, now=later)
    assert rows[0]["poller"]["name"] == "north-poller" and rows[0]["poller"]["state"] == "offline"
    assert rows[1]["poller"] is None

    # The next check-in resolves it.
    await db.record_remote_poller_check_in(poller_id, address="198.51.100.7")
    await remote_pollers.resolve_offline(poller_id)
    assert await _open(remote_pollers.OFFLINE_METRIC) == []
    assert await remote_pollers.evaluate_offline([], is_suppressed, now=time.time()) == 0


async def test_a_suppressed_or_disabled_poller_raises_nothing(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    group = await db.create_group("site-south")
    host = await db.add_host(group, "edge-31", "192.0.2.31", address_confirmed=True)
    poller_id = await db.create_remote_poller("south-poller", "", "hash-south", "plx_poller_south1")
    await db.set_host_poller(host, "poller", poller_id)
    later = time.time() + 7200
    suppressions = [{"host_id": None, "group_id": group, "metric": remote_pollers.OFFLINE_METRIC}]
    assert await remote_pollers.evaluate_offline(suppressions, monitoring._suppression_active_local, now=later) == 0
    assert await remote_pollers.evaluate_offline([], monitoring._suppression_active_local, now=later) == 1
    # Disabled: its host is polled centrally, and its open alert resolves.
    await db.update_remote_poller(poller_id, enabled=False)
    assert await remote_pollers.evaluate_offline([], monitoring._suppression_active_local, now=later) == 0
    assert await _open(remote_pollers.OFFLINE_METRIC) == []


# ── Collection without a database ────────────────────────────────────────────


async def test_a_remote_poll_reads_no_database(monkeypatch):
    def refuse(name):
        async def _refused(*_args, **_kwargs):
            raise AssertionError(f"{name} must not run in a remote poll")

        return _refused

    seen: list[str] = []

    def record(name, value=None):
        async def _recorded(*_args, **_kwargs):
            seen.append(name)
            return value

        return _recorded

    import netcontrol.routes.metrics_engine as metrics_engine

    targets = {
        "resolve_oids": (metrics_engine, "resolve_oids_for_device", {"cpu_oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.8"}),
        "secrets": (monitoring, "_resolve_snmp_secrets", {"enabled": True}),
        "memory_load": (monitoring.health_memory, "ensure_loaded", None),
        "memory_flush": (monitoring.health_memory, "flush", None),
        "hardware": (monitoring.hardware_components, "collect_in_poll", None),
        # The profiles (a remote poll reads the entries its work gave it).
        "custom_oids": (monitoring.custom_oids, "entries_for_host", []),
        "opnsense": (monitoring.opnsense_health_poll, "add_to_poll", None),
    }
    rows = {
        f"{fakes.SYS_UPTIME}.0": 360000,
        "1.3.6.1.4.1.9.9.109.1.1.1.1.8.1": 42,
        "1.3.6.1.2.1.2.2.1.8.1": 1,
        "1.3.6.1.2.1.2.2.1.7.1": 1,
    }
    host = {"id": 7, "hostname": "edge-07", "ip_address": "192.0.2.70", "device_type": "cisco_ios"}

    # Central: every one of them runs.
    for name, (module, attr, value) in targets.items():
        monkeypatch.setattr(module, attr, record(name, value))
    central = await fakes.poll(monkeypatch, dict(host), fakes.Agent(dict(rows)))
    assert {"resolve_oids", "secrets", "memory_load", "memory_flush", "hardware", "custom_oids", "opnsense"} <= set(
        seen
    )

    # A remote poll: none of them, and the same reading.
    for name, (module, attr, _value) in targets.items():
        monkeypatch.setattr(module, attr, refuse(name))
    remote_host = {
        **host,
        monitoring._REMOTE_OID_MAP_KEY: {"cpu_oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.8"},
        monitoring.custom_oids.REMOTE_ENTRIES_KEY: [],
    }
    remote = await fakes.poll(monkeypatch, remote_host, fakes.Agent(dict(rows)))
    assert remote["cpu_percent"] == central["cpu_percent"] == 42.0
    assert remote["uptime_seconds"] == central["uptime_seconds"] == 3600
    assert remote["if_details"] == central["if_details"]


# ── API: tokens, work, results, the central sweep ────────────────────────────


# The test client's own address over HTTPS: the poller API reads the
# connection's scheme, never a client's X-Forwarded-Proto.
HTTPS_BASE = "https://testserver"


def _poller_call(client, token: str, method: str = "get", path: str = WORK_PATH, *, https: bool = True, **kwargs):
    headers = {"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})}
    url = HTTPS_BASE + path if https else path
    return getattr(client._c, method)(url, headers=headers, **kwargs)


def _post_results(client, token: str, entries: list[dict], agent: dict | None = None):
    body = json.dumps({"agent": agent or {"counts": {"polled": len(entries)}}, "results": entries})
    return _poller_call(client, token, "post", RESULTS_PATH, content=body, headers={"Content-Type": "application/json"})


def _setup(client) -> dict:
    """Group north (two hosts, polled by the poller) and group south (one
    host, central); the poller's token."""
    ids: dict = {}
    for name in ("north", "south"):
        made = client.post("/api/inventory", json={"name": f"site-{name}"})
        assert made.status_code == 201, made.text
        ids[name] = made.json()["id"]
    for key, group, octet in (("n1", "north", 21), ("n2", "north", 22), ("s1", "south", 23)):
        host = {"hostname": f"edge-{octet}", "ip_address": f"192.0.2.{octet}", "device_type": "cisco_ios"}
        made = client.post(f"/api/inventory/{ids[group]}/hosts", json=host)
        assert made.status_code == 201, made.text
        ids[key] = made.json()["id"]
    created = client.post("/api/admin/remote-pollers", json={"name": "north-poller", "description": "Building N"})
    assert created.status_code == 201, created.text
    ids["poller"] = created.json()["poller"]["id"]
    ids["token"] = created.json()["token"]
    assert ids["token"].startswith("plx_poller_")
    assigned = client.put(f"/api/inventory/{ids['north']}/poller", json={"poller_id": ids["poller"]})
    assert assigned.status_code == 200, assigned.text
    return ids


@pytest.fixture
def site_job(api, monkeypatch):  # noqa: F811
    """An actual interactive launch. Drive the dispatcher by hand, without sleeps or network SSH."""
    from routes.crypto import encrypt

    ids = _setup(api)
    call = api._c.portal.call

    async def seed():
        admin = await db.get_user_by_username("admin")
        ids["credential"] = await db.create_credential("north login", "operator", encrypt("example-only"),
                                                       owner_id=admin["id"])
        ids["task"] = await db.create_playbook("North template", "template_configurator.py")
        ids["template"] = await db.create_template("north commands", "description example")

    async def no_queue():
        pass

    call(seed)
    monkeypatch.setattr(jobs, "_process_job_queue", no_queue)
    monkeypatch.setattr(jobs, "_shutting_down", False)
    monkeypatch.setattr(poller_routes, "_job_rates", {})
    for key, octet in (("n1", 21), ("n2", 22)):
        assert api.put(f"/api/admin/hosts/{ids[key]}/job-key", json={
            "address": f"192.0.2.{octet}", "port": 2222, "fingerprint": "SHA256:" + ("a" if octet == 21 else "b") * 43,
        }).status_code == 200
    ids["body"] = {"playbook_id": ids["task"], "credential_id": ids["credential"], "template_id": ids["template"],
                   "host_ids": [ids["n1"], ids["n1"], ids["n2"]]}
    ids["policy"] = f"/api/admin/remote-pollers/{ids['poller']}/jobs"
    return api, ids, call


def _pair_site(site_job):
    client, ids, call = site_job
    assert client.put(ids["policy"], json={"generation": 0, "peer": "b" * 64,
                                           **ids.get("grants", {})}).status_code == 200
    peer = call(db.get_remote_poller, ids["poller"])
    assert call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True) is None
    return peer


def _admit_site(site_job):
    client, ids, call = site_job
    peer = _pair_site(site_job)
    client = ids.get("launcher", client)
    preview = client.post("/api/jobs/remote/preview", json=ids["body"])
    assert preview.status_code == 200, preview.text
    assert len(preview.json()["plan"]["targets"]) == 2
    body = {"launch": ids["body"], "confirmation": preview.json()["confirmation"]}
    launched = client.post("/api/jobs/remote/launch", json=body)
    assert launched.status_code == 201, launched.text
    assert client.post("/api/jobs/remote/launch", json=body).status_code == 409
    jid = launched.json()["job_id"]
    assert call(db.admit_remote_job, jid, remote_jobs._epoch)
    return peer, jid


def test_automatic_split_keeps_one_result_and_workflow_device_lists(site_job, monkeypatch):
    client, ids, call = site_job
    monkeypatch.setattr(job_worker, "available", AsyncMock(return_value=True))
    call(db.set_host_poller, ids["n2"], "central")
    ids["body"]["run_from"] = "auto"
    peer, jid = _admit_site(site_job)
    detail = client.get(f"/api/jobs/{jid}").json()
    assert [(h["id"], h["site"]) for h in json.loads(detail["remote_plan"])["targets"]] == [
        (ids["n1"], "north-poller"), (ids["n2"], "Central"),
    ]
    for site, device, result in ((peer, "n1", "success"), (remote_jobs._local, "n2", "failed")):
        attempt = call(db.remote_job_offer, site, remote_jobs._epoch, job_worker.CONTRACT, True)
        payload = call(remote_jobs.exchange, site, "claim", attempt)["payload"]
        assert payload["target"]["id"] == ids[device]
        assert call(remote_jobs.exchange, site, result, attempt) == {"lease": 0}
    assert call(db.settle_remote_job, jid, remote_jobs._epoch) == "partial"
    parent = call(db.get_job, jid)
    assert (parent["hosts_ok"], parent["hosts_failed"]) == (1, 1)
    assert json.loads(parent["outputs_json"]) == {
        "values": {}, "devices_ok": [ids["n1"]], "devices_failed": [ids["n2"]],
    }


def test_manual_central_overrides_saved_automatic_without_editing_it(site_job):
    client, ids, call = site_job
    peer = _pair_site(site_job)
    saved = client.post("/api/saved-jobs", json={**ids["body"], "host_ids": [ids["n1"]],
                                                 "name": "Check north", "run_from": "auto"})
    assert saved.status_code == 201, saved.text
    sid = saved.json()["id"]
    path = f"/api/saved-jobs/{sid}"
    auto = client.post(f"{path}/preview", json={"version": 1}).json()
    assert auto["plan"]["targets"][0]["site"] == "north-poller"
    body = {"version": 1, "run_from": "central"}
    preview = client.post(f"{path}/preview", json=body).json()
    assert preview["plan"]["targets"][0]["site"] == "Central"
    assert client.post(f"{path}/launch", json={**body, "confirmation": auto["confirmation"]}).status_code == 409
    launched = client.post(f"{path}/launch", json={**body, "confirmation": preview["confirmation"]})
    assert launched.status_code == 201, launched.text
    job = call(db.get_job, launched.json()["job_id"])
    assert job["saved_job_id"] == sid and job["remote_plan"] is None
    assert call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True) is None
    assert client.get(path).json()["run_from"] == "auto"
    reader = user_client(client, features=["jobs", "jobs.write"])
    assert reader.post(f"{path}/preview", json=body).status_code == 404


@pytest.mark.parametrize("mode", ["central", "auto"])
def test_reviewed_dynamic_group_rechecks_write_access_without_adding_devices(site_job, mode, monkeypatch):
    from routes.crypto import encrypt

    client, ids, call = site_job
    group = client.post("/api/dynamic-groups", json={"name": "South devices", "filter": {"groups": [ids["south"]]}})
    launcher = user_client(client, "south-user", features=["jobs", "jobs.write"], write_groups=[ids["south"]])
    uid = call(db.get_user_by_username, "south-user")["id"]
    credential = call(db.create_credential, "south login", "operator", encrypt("example-only"), "", uid)
    body = {"playbook_id": ids["task"], "template_id": ids["template"], "credential_id": credential,
            "run_from": mode, "dynamic_group_id": group.json()["id"]}
    review = launcher.post("/api/jobs/remote/preview", json=body).json()
    assert [(h["id"], h["site"]) for h in review["plan"]["targets"]] == [(ids["s1"], "Central")]
    launched = launcher.post("/api/jobs/remote/launch", json={"launch": body, "confirmation": review["confirmation"]})
    assert launched.status_code == 201, launched.text
    jid = launched.json()["job_id"]
    job = call(db.get_job, jid)
    assert job["remote_plan"] is None and job["status"] == "queued"
    call(_site_sql, "UPDATE hosts SET group_id=? WHERE id=?", ids["south"], ids["n1"])
    assert [h["id"] for h in call(jobs._resolve_job_hosts, job)] == [ids["s1"]]
    call(_site_sql, "UPDATE hosts SET group_id=? WHERE id=?", ids["north"], ids["s1"])
    runner = AsyncMock()
    monkeypatch.setattr(jobs, "_run_job", runner)
    assert call(jobs._prepare_and_start, job)
    assert call(db.get_job, jid)["status"] == "failed"
    assert "write access" in call(db.get_job_events, jid)[-1]["message"]
    runner.assert_not_called()


@pytest.mark.parametrize("mode", ["central", "auto"])
def test_saved_central_ansible_keeps_inventory_name_and_reviewed_ids(site_job, mode):
    client, ids, call = site_job
    _site_ansible(site_job)
    body = dict(ids["body"])
    body.pop("host_ids")
    call(_site_sql, "UPDATE playbooks SET content=? WHERE id=?",
         "- hosts: site-south\n  tasks:\n    - debug: {msg: checked}\n", body["playbook_id"])
    saved = client.post("/api/saved-jobs", json={**body, "name": "Read south", "run_from": mode,
                                                "inventory_group_id": ids["south"]})
    assert saved.status_code == 201, saved.text
    path = f"/api/saved-jobs/{saved.json()['id']}"
    review = client.post(f"{path}/preview", json={"version": 1}).json()
    launched = client.post(f"{path}/launch", json={"version": 1, "confirmation": review["confirmation"]})
    assert launched.status_code == 201, launched.text
    job = call(db.get_job, launched.json()["job_id"])
    assert job["remote_plan"] is None and job["group_name"] == "site-south"
    assert job["inventory_group_id"] == ids["south"]
    call(_site_sql, "UPDATE hosts SET group_id=? WHERE id=?", ids["south"], ids["n2"])
    assert [h["id"] for h in call(jobs._resolve_job_hosts, job)] == [ids["s1"]]


def test_automatic_offline_fallback_needs_fresh_confirmation(site_job, monkeypatch):
    client, ids, call = site_job
    monkeypatch.setattr(job_worker, "available", AsyncMock(return_value=True))
    peer = _pair_site(site_job)
    body = {**ids["body"], "run_from": "auto"}
    online = client.post("/api/jobs/remote/preview", json=body).json()
    call(_site_sql, "UPDATE remote_pollers SET job_seen=NULL WHERE id=?", peer["id"])
    assert client.post("/api/jobs/remote/launch", json={
        "launch": body, "confirmation": online["confirmation"],
    }).status_code == 409
    assert client.post("/api/jobs/remote/preview", json=ids["body"]).status_code == 409
    offline = client.post("/api/jobs/remote/preview", json=body).json()
    assert [h["site"] for h in offline["plan"]["targets"]] == ["Central", "Central"]
    launched = client.post("/api/jobs/remote/launch", json={"launch": body, "confirmation": offline["confirmation"]})
    jid = launched.json()["job_id"]
    assert call(db.admit_remote_job, jid, remote_jobs._epoch)
    assert call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True) is None
    key = call(db.remote_job_offer, remote_jobs._local, remote_jobs._epoch, job_worker.CONTRACT, True)
    assert call(remote_jobs.exchange, remote_jobs._local, "claim", key)["payload"]["target"]["port"] == 2222
    assert call(remote_jobs.exchange, remote_jobs._local, "success", key) == {"lease": 0}
    assert call(remote_jobs.cancel, jid, "admin") == "cancelled"


def test_workflow_step_overrides_central_and_consumes_one_review(site_job):
    client, ids, call = site_job
    _pair_site(site_job)
    saved = client.post("/api/saved-jobs", json={**ids["body"], "host_ids": [ids["n1"]], "name": "North check"})
    sid = saved.json()["id"]
    other = client.post("/api/saved-jobs", json={**ids["body"], "host_ids": [ids["n2"]], "name": "Local check",
                                                 "run_from": "auto"})
    graph = {"format": 1, "steps": [
        {"key": "check", "name": "Check", "kind": "job", "saved_job_id": sid, "run_from": "auto"},
        {"key": "local", "name": "Local", "kind": "job", "saved_job_id": other.json()["id"], "run_from": "central"},
    ], "links": [{"from": "check", "to": "local", "on": "success"}]}
    workflow = client.post("/api/workflows", json={"name": "North workflow", "graph": graph})
    assert workflow.status_code == 201, workflow.text
    path = f"/api/workflows/{workflow.json()['id']}"
    body = {"version": 1, "credential_id": ids["credential"]}
    reader = user_client(client, features=["jobs", "jobs.write"])
    assert reader.post(f"{path}/preview", json=body).status_code == 404
    review = client.post(f"{path}/preview", json=body).json()
    assert review["plans"]["check"]["targets"][0]["site"] == "north-poller"
    assert [(h["id"], h["site"]) for h in review["plans"]["local"]["targets"]] == [(ids["n2"], "Central")]
    assert client.post(f"{path}/start", json=body).status_code == 409
    body["confirmation"] = review["confirmation"]
    call(_site_sql, "UPDATE hosts SET hostname=? WHERE id=?", "renamed-local", ids["n2"])
    assert client.post(f"{path}/start", json=body).status_code == 409
    body.pop("confirmation")
    body["confirmation"] = client.post(f"{path}/preview", json=body).json()["confirmation"]
    started = client.post(f"{path}/start", json=body)
    assert started.status_code == 201, started.text
    assert client.post(f"{path}/start", json=body).status_code == 409
    jid = started.json()["steps"][0]["job_id"]
    job = call(db.get_job, jid)
    assert job["workflow_run_id"] == started.json()["id"] and job["saved_job_id"] == sid
    assert [r["poller_id"] for r in call(db.remote_job_results, jid)] == [ids["poller"]]
    assert call(jobs._cancel_job, jid, "admin")
    assert call(db.remote_job_results, jid)[0]["state"] == "cancelled"


def test_central_only_override_lists_devices_and_can_be_scheduled(site_job):
    client, ids, _ = site_job
    saved = client.post("/api/saved-jobs", json={**ids["body"], "host_ids": [ids["n1"]], "name": "Check north",
                                                 "run_from": "auto"})
    graph = {"format": 1, "steps": [{"key": "check", "name": "Check", "kind": "job",
                                     "saved_job_id": saved.json()["id"], "run_from": "central"}], "links": []}
    workflow = client.post("/api/workflows", json={"name": "Central check", "graph": graph})
    wid = workflow.json()["id"]
    review = client.post(f"/api/workflows/{wid}/preview", json={"version": 1, "credential_id": ids["credential"]})
    assert [(h["id"], h["site"]) for h in review.json()["plans"]["check"]["targets"]] == [(ids["n1"], "Central")]
    schedule = client.post("/api/job-schedules", json={
        "name": "Hourly check", "workflow_id": wid, "workflow_version": 1, "credential_id": ids["credential"],
        "time_zone": "UTC", "rule": {"kind": "hourly", "minute": 0},
    })
    assert schedule.status_code == 201, schedule.text


@pytest.mark.parametrize(("last", "status"), [("success", "success"), ("failed", "partial")])
def test_site_job_single_release_and_duplicate_receipts(site_job, last, status):
    _, ids, call = site_job
    peer, jid = _admit_site(site_job)
    epoch = remote_jobs._epoch

    async def race(attempt):
        return await asyncio.gather(*(remote_jobs.exchange(peer, "claim", attempt) for _ in range(2)),
                                    return_exceptions=True)

    for hid, outcome in ((ids["n1"], "success"), (ids["n2"], last)):
        attempt = call(db.remote_job_offer, peer, epoch, job_worker.CONTRACT, True)
        assert attempt == call(db.remote_job_offer, peer, epoch, job_worker.CONTRACT, True)
        claims = call(race, attempt)
        payloads = [c["payload"] for c in claims if isinstance(c, dict) and "payload" in c]
        assert len(payloads) == 1
        payload = payloads[0]
        assert payload["target"]["id"] == hid and payload["target"]["port"] == 2222
        assert payload["login"]["password"] == "example-only"
        assert payload["commands"] == ["description example"]
        assert call(remote_jobs.exchange, peer, "renew", attempt)["lease"] > 0
        for _ in range(2):
            assert call(db.remote_job_transition, peer, attempt, epoch, jid, outcome) == 0
        assert call(db.remote_job_transition, peer, attempt, epoch, jid, "unknown") is None
    assert call(db.settle_remote_job, jid, epoch) == status
    parent = call(db.get_job, jid)
    assert (parent["hosts_ok"], parent["hosts_failed"]) == ((2, 0) if last == "success" else (1, 1))
    events = call(db.get_job_events, jid)
    assert len(events) == 4 and "example-only" not in str((parent, events))


@pytest.mark.parametrize("loss", ["lease", "restart", "rotation"])
def test_lost_poller_keeps_success_and_never_reissues(site_job, loss):
    _, ids, call = site_job
    peer, jid = _admit_site(site_job)
    epoch = remote_jobs._epoch
    first = call(db.remote_job_offer, peer, epoch, job_worker.CONTRACT, True)
    assert call(remote_jobs.exchange, peer, "claim", first)["payload"]
    assert call(db.remote_job_transition, peer, first, epoch, jid, "success") == 0
    second = call(db.remote_job_offer, peer, epoch, job_worker.CONTRACT, True)
    assert call(remote_jobs.exchange, peer, "claim", second)["payload"]

    async def expire():
        conn = await db.get_db()
        try:
            await conn.execute("UPDATE job_attempts SET deadline=0 WHERE attempt=?", (second,))
            await conn.commit()
        finally:
            await conn.close()

    if loss == "restart":
        call(remote_jobs.takeover)
    elif loss == "rotation":
        call(db.set_remote_poller_token, ids["poller"], "replacement", "new")
    else:
        call(expire)
    assert call(db.remote_job_transition, peer, second, epoch, jid, "success") is None
    assert call(db.remote_job_transition, peer, second, epoch, jid, "claim") is None
    assert call(db.settle_remote_job, jid, remote_jobs._epoch) == "failed"
    assert call(db.get_job, jid)["end_reason"] == "interrupted"
    assert [r["state"] for r in call(db.remote_job_results, jid)] == ["success", "unknown"]
    assert "check the device before retrying" in call(db.get_job_events, jid)[-1]["message"]


def test_site_jobs_off_token_only_and_revocation(site_job, monkeypatch):
    client, ids, call = site_job
    assert client.post("/api/jobs/remote/preview", json=ids["body"]).status_code == 409
    message = {"action": "pull", "contract": job_worker.CONTRACT, "attempt": "", "free": True}
    assert _poller_call(client, ids["token"], "post", job_worker.JOB_PATH, json=message,
                        headers={"X-Client-Cert": "b" * 64}).status_code == 403
    transport = client._c._transport
    app = transport.app

    async def verified(scope, receive, send):
        await app({**scope, "plexus.job_peer": "b" * 64}, receive, send)

    monkeypatch.setattr(transport, "app", verified)
    assert _poller_call(client, ids["token"], "post", job_worker.JOB_PATH, json=message).status_code == 403
    peer, jid = _admit_site(site_job)
    reply = _poller_call(client, ids["token"], "post", job_worker.JOB_PATH, json=message)
    assert reply.status_code == 200 and set(reply.json()) == {"attempt"}
    assert reply.headers["cache-control"] == "no-store"
    mismatch = {**message, "action": "claim", "attempt": reply.json()["attempt"], "contract": "old-driver"}
    response = _poller_call(client, ids["token"], "post", job_worker.JOB_PATH, json=mismatch)
    assert response.status_code == 409 and "example-only" not in response.text
    assert call(db.remote_job_results, jid)[0]["state"] == "offered"
    assert client.put(ids["policy"], json={"generation": 1, "peer": ""}).status_code == 200
    message.update(action="claim", attempt=reply.json()["attempt"])
    refused = _poller_call(client, ids["token"], "post", job_worker.JOB_PATH, json=message)
    assert refused.status_code == 403 and "example-only" not in refused.text
    assert call(db.remote_job_transition, peer, message["attempt"], remote_jobs._epoch, jid, "claim") is None
    assert call(db.settle_remote_job, jid, remote_jobs._epoch) == "failed"
    assert call(db.get_job, jid)["end_reason"] == "not_started"
    work = _poller_call(client, ids["token"])
    assert work.status_code == 200 and "example-only" not in work.text


def test_changed_assignment_invalidates_preview(site_job):
    client, ids, _ = site_job
    _pair_site(site_job)
    preview = client.post("/api/jobs/remote/preview", json=ids["body"]).json()
    assert client.put(f"/api/hosts/{ids['n1']}/poller", json={"mode": "central"}).status_code == 200
    response = client.post("/api/jobs/remote/launch",
                           json={"confirmation": preview["confirmation"], "launch": ids["body"]})
    assert response.status_code == 409


def _site_ansible(site_job):
    from netcontrol.ansible_environments import builtin_pins

    _, ids, call = site_job
    content = "- hosts: all\n  tasks:\n    - cisco.ios.ios_command:\n        commands: ['show version']\n"
    task = call(db.create_playbook, "Read version", "read-version.yml", "", [], content, "ansible")
    env, _ = call(db.save_ansible_environment, "Site image", "", {**builtin_pins(), "packages": []})
    ids["body"].pop("template_id")
    ids["body"].update(playbook_id=task, ansible_environment_id=env)
    return env


def test_site_ansible_binds_selection_before_release_and_cancel(site_job):
    client, ids, call = site_job
    env = _site_ansible(site_job)
    reader = user_client(client, "site-reader", features=["jobs", "jobs.write"], write_groups=[ids["north"]])
    assert reader.post("/api/jobs/remote/preview", json=ids["body"]).status_code == 403
    peer, jid = _admit_site(site_job)
    job = client.get(f"/api/jobs/{jid}").json()
    assert job["ansible_environment_id"] == env and job["ansible_environment_version"] == 1
    assert json.loads(job["remote_plan"])["environment"] == {"name": "Site image", "id": env, "version": 1}

    async def release():
        probe = await remote_jobs.exchange(peer, "pull", "", free=True)
        assert probe["preflight"]
        await remote_jobs.exchange(peer, "environment_ready", probe["attempt"],
                                   environment_digest=probe["environment"]["digest"])
        offer = await remote_jobs.exchange(peer, "pull", "", free=True)
        assert set(offer) == {"attempt", "environment", "preflight"} and not offer["preflight"]
        assert "show version" not in json.dumps(offer) and "operator" not in json.dumps(offer)
        attempt = offer["attempt"]
        with pytest.raises(LookupError):
            await remote_jobs.exchange(peer, "claim", attempt, environment_digest="0" * 64)
        claim = await remote_jobs.exchange(peer, "claim", attempt, environment_digest=offer["environment"]["digest"])
        assert claim["payload"]["environment"] == offer["environment"]
        assert claim["payload"]["target"]["port"] == 2222
        assert claim["payload"]["playbook"] == [{"cisco.ios.ios_command": {"commands": ["show version"]}}]
        return attempt

    attempt = call(release)
    assert client.post(f"/api/jobs/{jid}/cancel").json()["status"] == "cancelling"
    assert call(remote_jobs.exchange, peer, "renew", attempt) == {"lease": 0}
    call(remote_jobs.exchange, peer, "cancelled", attempt)
    assert call(db.settle_remote_job, jid, remote_jobs._epoch) == "cancelled"


def test_site_ansible_missing_runner_refuses_before_login(site_job, monkeypatch, tmp_path):
    _, _, call = site_job
    _site_ansible(site_job)
    peer, jid = _admit_site(site_job)
    monkeypatch.setattr(job_channel, "available", AsyncMock(return_value=True))
    monkeypatch.setenv("APP_ANSIBLE_BROKER_SOCKET", str(tmp_path / "absent.sock"))
    monkeypatch.setenv("APP_ANSIBLE_ISOLATION", "auto")
    actions = []

    async def send(action, attempt, **updates):
        actions.append(action)
        return await remote_jobs.exchange(peer, action, attempt, free=True, **updates)

    offer = call(send, "pull", "")
    assert offer["preflight"]

    async def check():
        await job_channel.supervise(offer["attempt"], send, offer["environment"], preflight=offer["preflight"])

    call(check)
    assert actions == ["pull", "runner_unavailable"]
    assert call(db.settle_remote_job, jid, remote_jobs._epoch) == "failed"
    assert call(db.get_job, jid)["end_reason"] == "not_started"
    assert all(not row["issued_at"] for row in call(db.remote_job_results, jid))
    assert any("Ansible runner is unavailable" in e["message"] for e in call(db.get_job_events, jid))


@pytest.mark.parametrize("ready_first", [True, False])
def test_ansible_every_site_must_be_ready_before_release(site_job, monkeypatch, ready_first):
    _, _, call = site_job
    monkeypatch.setenv("APP_PLAYBOOK_HOST_CONCURRENCY", "1")
    _site_ansible(site_job)
    west = _second_site(site_job)
    east, jid = _admit_site(site_job)

    async def check():
        async def pull(peer):
            return await remote_jobs.exchange(peer, "pull", "", free=True)

        if ready_first:
            probe = await pull(east)
            assert probe["preflight"]
            digest = probe["environment"]["digest"]
            with pytest.raises(LookupError):
                await remote_jobs.exchange(east, "environment_ready", probe["attempt"], environment_digest="0" * 64)
            await remote_jobs.exchange(east, "environment_ready", probe["attempt"], environment_digest=digest)
            assert (await pull(east))["attempt"] is None
            assert "payload" not in await remote_jobs.exchange(east, "claim", probe["attempt"], environment_digest=digest)
        missing = await pull(west)
        assert missing["preflight"]
        await remote_jobs.exchange(west, "environment_missing", missing["attempt"])
        assert (await pull(east))["attempt"] is None

    call(check)
    assert call(db.settle_remote_job, jid, remote_jobs._epoch) == "failed"
    assert all(r["state"] == "not_started" and not r["issued_at"] for r in call(db.remote_job_results, jid))
    assert not call(_site_sql, "SELECT * FROM job_release_audit WHERE job_id=?", jid)


@pytest.mark.parametrize(("dry_run", "config_started", "expected"), [(False, True, 2), (True, True, 1), (False, False, 1)])
async def test_ansible_inconclusive_configuration_failure(monkeypatch, dry_run, config_started, expected):
    from netcontrol import job_ansible
    from routes.runner import PlaybookResult

    from routes import ansible_runner_backend

    monkeypatch.setattr(job_ansible, "_known_host", lambda *_: "verified")
    device = object()

    async def failed(play, *args, task_started, pinned, device_socket):
        assert pinned and device_socket is device
        for task in json.loads(play)[0]["tasks"]:
            if "cisco.ios.ios_config" in task and not config_started:
                break
            task_started(task["name"])
        # Ansible can exit normally with a failed/unreachable device after
        # sending configuration, without any runner interruption reason.
        return PlaybookResult(status="failed", hosts_failed=1)

    monkeypatch.setattr(ansible_runner_backend, "_execute_isolated", failed)
    payload = {"job_id": 4, "playbook": [{"cisco.ios.ios_config": {"lines": ["description example"]}}],
               "login": {"username": "operator", "password": "example-only"}, "target": {}, "runner": {},
               "dry_run": dry_run}
    assert await job_ansible.run(payload, lambda _: None, object(), device) == expected


@pytest.mark.parametrize("stop_on", ["progress", "renew"])
async def test_ansible_missing_stop_receipt_expires_unknown(monkeypatch, stop_on):
    monkeypatch.setattr(job_channel, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(job_channel.job_ansible, "prepare", AsyncMock(return_value={"expected_image": "local"}))
    stopped = asyncio.Event()
    pipe = asyncio.StreamReader()
    child = SimpleNamespace(stdout=pipe, stdin=SimpleNamespace(write=lambda _: None), returncode=None)
    selection = {"digest": "a" * 64}
    actions = []

    def terminate():
        child.returncode = 2  # the worker lost its broker while stopping
        stopped.set()
        pipe.feed_eof()

    async def wait():
        if stop_on == "renew" and not stopped.is_set():
            raise TimeoutError
        await stopped.wait()
        return child.returncode

    async def send(action, attempt, **updates):
        actions.append(action)
        if action == "claim":
            return {"payload": {"contract": job_worker.CONTRACT, "environment": selection, "playbook": []}}
        if action == "progress":
            return {"ack": 1, "stop": True}
        return {"lease": 30 if actions.count("renew") == 1 else 0}

    child.terminate, child.wait = terminate, wait
    if stop_on == "progress":
        pipe.feed_data(b'"ansible_task"\n')
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    await job_channel.supervise("attempt", send, selection)
    assert stopped.is_set() and actions == ["claim", "renew", stop_on]


@pytest.mark.parametrize("change", ["version", "playbook", "override"])
def test_site_ansible_preview_freezes_task_and_environment(site_job, change):
    from netcontrol.ansible_environments import builtin_pins

    client, ids, call = site_job
    env = _site_ansible(site_job)
    _pair_site(site_job)
    preview = client.post("/api/jobs/remote/preview", json=ids["body"]).json()
    if change == "version":
        call(db.save_ansible_environment, "Site image", "", builtin_pins(), env, 1)
    elif change == "playbook":
        call(_site_sql, "UPDATE playbooks SET content=? WHERE id=?",
             "- hosts: all\n  tasks:\n    - ansible.builtin.debug: {msg: changed}", ids["body"]["playbook_id"])
    else:
        ids["body"]["ansible_environment_id"] = 0
    response = client.post("/api/jobs/remote/launch",
                           json={"launch": ids["body"], "confirmation": preview["confirmation"]})
    assert response.status_code == 409


def test_cancel_stops_issued_device_and_withdraws_rest(site_job):
    client, _, call = site_job
    peer, jid = _admit_site(site_job)
    epoch = remote_jobs._epoch
    attempt = call(db.remote_job_offer, peer, epoch, job_worker.CONTRACT, True)
    assert call(remote_jobs.exchange, peer, "claim", attempt)["payload"]
    assert client.post(f"/api/jobs/{jid}/cancel").json()["status"] == "cancelling"
    assert call(remote_jobs.exchange, peer, "renew", attempt) == {"lease": 0}
    assert call(db.remote_job_transition, peer, attempt, epoch, jid, "success") is None
    assert call(db.remote_job_transition, peer, attempt, epoch, jid, "cancelled") == 0
    assert call(db.settle_remote_job, jid, epoch) == "cancelled"
    assert call(db.remote_job_offer, peer, epoch, job_worker.CONTRACT, True) is None


def test_site_cancel_before_start_wakes_dependency(site_job, monkeypatch):
    client, ids, call = site_job
    _pair_site(site_job)
    preview = client.post("/api/jobs/remote/preview", json=ids["body"]).json()
    launch = {"launch": ids["body"], "confirmation": preview["confirmation"]}
    jid = client.post("/api/jobs/remote/launch", json=launch).json()["job_id"]
    dependent = call(db.create_job, ids["task"], ids["north"], None, None, True, "admin", 2, [jid])
    dispatched = asyncio.Event()

    async def dispatch():
        await jobs._process_job_queue_inner()
        dispatched.set()

    async def wait_for_dispatch():
        await asyncio.wait_for(dispatched.wait(), timeout=5)

    monkeypatch.setattr(jobs, "_process_job_queue", dispatch)
    assert client.post(f"/api/jobs/{jid}/cancel").json()["status"] == "cancelled"
    call(wait_for_dispatch)
    assert call(db.get_job, dependent)["status"] == "failed"


async def _site_sql(query, *params):
    conn = await db.get_db()
    try:
        rows = await (await conn.execute(query, params)).fetchall()
        await conn.commit()
        return [dict(r) for r in rows]
    finally:
        await conn.close()


def _second_site(site_job):
    client, ids, call = site_job
    pid = client.post("/api/admin/remote-pollers", json={"name": "south-poller"}).json()["poller"]["id"]
    assert client.put(f"/api/admin/remote-pollers/{pid}/jobs",
                      json={"generation": 0, "peer": "c" * 64}).status_code == 200
    peer = call(db.get_remote_poller, pid)
    assert call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True) is None
    call(db.set_host_poller, ids["n2"], "poller", pid)
    return peer


def test_site_key_alias_rejected_across_pollers_and_unresolved_leases(site_job):
    client, ids, call = site_job
    call(db.move_hosts, [ids["n2"]], ids["south"])
    other = _second_site(site_job)
    peer, jid = _admit_site(site_job)
    epoch = remote_jobs._epoch
    # Only the second group receives work before its poller disconnects.
    attempt = call(db.remote_job_offer, other, epoch, job_worker.CONTRACT, True)
    assert call(remote_jobs.exchange, other, "claim", attempt)["payload"]["target"]["id"] == ids["n2"]
    call(remote_jobs.fence, jid)
    call(db.delete_group, ids["north"])
    assert {r["host_id"]: r["state"] for r in call(db.remote_job_results, jid)} == {
        ids["n1"]: "not_started", ids["n2"]: "unknown",
    }
    # A second inventory record reaches the same key through another site.
    call(db.set_job_pin, ids["s1"], "192.0.2.23", 2222, "SHA256:" + "b" * 43)
    call(db.set_host_poller, ids["s1"], "poller", peer["id"])
    body = {**ids["body"], "host_ids": [ids["n2"], ids["s1"]]}
    assert client.post("/api/jobs/remote/preview", json=body).status_code == 409
    body["host_ids"] = [ids["s1"]]
    preview = client.post("/api/jobs/remote/preview", json=body).json()
    assert preview["plan"]["targets"][0]["unknown_job"] == jid
    launch = {"launch": body, "confirmation": preview["confirmation"]}
    assert client.post("/api/jobs/remote/launch", json=launch).status_code == 409
    replacement = client.post("/api/jobs/remote/launch", json={**launch, "inspected": True}).json()["job_id"]
    with pytest.raises(ValueError, match="lease"):
        call(db.admit_remote_job, replacement, epoch)
    call(_site_sql, "UPDATE job_attempts SET deadline=0 WHERE attempt=?", attempt)
    assert call(db.admit_remote_job, replacement, epoch)


@pytest.mark.parametrize("sweep", [True, False])
def test_unstarted_plan_loses_one_site(site_job, sweep):
    _, _, call = site_job
    other = _second_site(site_job)
    peer, jid = _admit_site(site_job)
    epoch = remote_jobs._epoch
    offer = call(db.remote_job_offer, peer, epoch, job_worker.CONTRACT, True)
    call(_site_sql, "UPDATE remote_pollers SET job_seen=NULL WHERE id=?", other["id"])
    if sweep:
        assert call(db.settle_remote_job, jid, epoch) == "failed"
        assert "payload" not in call(remote_jobs.exchange, peer, "claim", offer)
    else:
        with pytest.raises(LookupError):
            call(remote_jobs.exchange, peer, "claim", offer)
    assert {a["state"] for a in call(db.remote_job_results, jid)} == {"not_started"}
    assert not call(_site_sql, "SELECT * FROM job_release_audit WHERE job_id=?", jid)


def test_site_concurrency_is_shared_by_pollers(site_job, monkeypatch):
    _, _, call = site_job
    monkeypatch.setenv("APP_PLAYBOOK_HOST_CONCURRENCY", "1")
    other = _second_site(site_job)
    peer, _ = _admit_site(site_job)
    args = (remote_jobs._epoch, job_worker.CONTRACT, True)
    first = call(db.remote_job_offer, peer, *args)
    assert first and not call(db.remote_job_offer, other, *args)
    assert call(remote_jobs.exchange, peer, "claim", first)["payload"]
    assert not call(db.remote_job_offer, other, *args)
    call(remote_jobs.exchange, peer, "success", first)
    assert call(db.remote_job_offer, other, *args)


def test_launcher_loses_write_scope_during_resolution(site_job, monkeypatch):
    from routes.crypto import encrypt

    client, ids, call = site_job
    ids["launcher"] = user_client(client, "site-owner", features=["jobs", "jobs.write"], write_groups=[ids["north"]])
    uid = call(db.get_user_by_username, "site-owner")["id"]
    ids["grants"] = {"groups": call(db.get_user_group_ids, uid)}
    ids["body"]["credential_id"] = call(db.create_credential, "site-owned", "operator", encrypt("example-only"), "", uid)
    call(db.set_group_poller, ids["south"], ids["poller"])
    peer, jid = _admit_site(site_job)
    resolve = remote_jobs.resolve_secret_bodies

    async def move(*args, **kwargs):
        result = await resolve(*args, **kwargs)
        await _site_sql("UPDATE hosts SET group_id=? WHERE id=?", ids["south"], ids["n2"])
        return result

    monkeypatch.setattr(remote_jobs, "resolve_secret_bodies", move)
    attempt = call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True)
    with pytest.raises(LookupError):
        call(remote_jobs.exchange, peer, "claim", attempt)
    assert not call(_site_sql, "SELECT * FROM job_release_audit WHERE job_id=?", jid)
    assert not any(a["issued_at"] for a in call(db.remote_job_results, jid))


def test_site_release_requires_restricted_audit(site_job, monkeypatch):
    from routes.crypto import encrypt
    from routes.db import remote_jobs as ledger

    _, ids, call = site_job
    sid = call(db.create_secret_variable, "site_value", encrypt("sample-value"))
    ids["grants"] = {"secrets": [sid]}
    ids["body"]["template_id"] = call(db.create_template, "site commands", "description {{secret.site_value}}")
    peer, jid = _admit_site(site_job)
    attempt = call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True)
    with monkeypatch.context() as patch:
        patch.setattr(ledger, "_release_audit", AsyncMock(side_effect=RuntimeError("audit unavailable")))
        with pytest.raises(RuntimeError, match="audit unavailable"):
            call(remote_jobs.exchange, peer, "claim", attempt)
    assert call(db.remote_job_results, jid)[0]["state"] == "offered"
    payload = call(remote_jobs.exchange, peer, "claim", attempt)["payload"]
    assert payload["commands"] == ["description sample-value"]
    assert payload["mask"] == ["sample-value"]
    audit, = call(_site_sql, "SELECT * FROM job_release_audit WHERE job_id=?", jid)
    assert json.loads(audit["secret_ids"]) == [sid] and audit["credential_id"] == ids["credential"]
    assert "sample-value" not in str(audit)


def test_site_history_does_not_share_plan_with_reader(site_job):
    client, ids, _ = site_job
    _, jid = _admit_site(site_job)
    reader = user_client(client, "site-reader", features=["jobs"], read_groups=[ids["north"]])
    for rows in (reader.get("/api/jobs").json(), reader.get("/api/jobs/queue").json()["jobs"]):
        job = next(row for row in rows if row["id"] == jid)
        assert job["assigned_pollers"] and not {"remote_plan", "remote_nonce", "credential_id"}.intersection(job)
        assert "north login" not in str(job)
    assert reader.get(f"/api/jobs/{jid}").status_code in (403, 404)
    assert reader.get(f"/api/jobs/{jid}/events").status_code in (403, 404)
    assert reader.post(f"/api/jobs/{jid}/cancel").status_code in (403, 404)
    detail = client.get(f"/api/jobs/{jid}").json()
    assert "remote_nonce" not in detail
    assert "fingerprint" not in detail["remote_plan"] and "secrets" not in detail["remote_plan"]


def test_site_progress_replay_missing_range_gap_and_final(site_job):
    _, _, call = site_job
    peer, jid = _admit_site(site_job)
    attempt = call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True)
    call(remote_jobs.exchange, peer, "claim", attempt)

    async def progress(start, *codes):
        return await remote_jobs.exchange(peer, "progress", attempt, sequence=start, codes=codes)

    assert call(progress, 2, "connected") == {"ack": 0, "next": 1}
    for _ in range(2):
        assert call(progress, 1, "connecting", "connected")["ack"] == 2
    assert call(progress, 5, "gap", "saving")["ack"] == 6
    for _ in range(2):
        assert call(db.remote_job_transition, peer, attempt, remote_jobs._epoch, jid, "success") is None
        assert call(_finish_site, peer, attempt, 7) == {"lease": 0}
    events = [e["message"] for e in call(db.get_job_events, jid)]
    assert len(events) == 7 and sum("Output incomplete" in line for line in events) == 2
    with pytest.raises(LookupError):
        call(progress, 8, "waiting")


async def test_site_progress_window_replays_after_lost_ack():
    updates = job_channel._Progress()
    reader = asyncio.StreamReader()
    reader.feed_data(b'"waiting"\n' * 264)
    reader.feed_eof()
    await updates.read(reader)
    send = AsyncMock(side_effect=[httpx.ReadTimeout("lost"), *({"ack": n} for n in range(8, 265, 16))])
    with pytest.raises(httpx.ReadTimeout):
        await updates.flush(send, "offer")
    for _ in range(17):
        await updates.flush(send, "offer")
    assert send.await_args_list[0] == send.await_args_list[1]
    assert send.await_args_list[0].kwargs == {"sequence": 8, "codes": ["gap"]}
    assert updates.ack == updates.sequence == 264


def _line(text):
    return {"level": "info", "message": text}


async def test_site_supervisor_drains_offline_lines_before_finish(monkeypatch):
    monkeypatch.setattr(job_channel, "available", AsyncMock(return_value=True))
    pipe = asyncio.StreamReader()
    child = SimpleNamespace(stdout=pipe, stdin=SimpleNamespace(write=lambda _: None), returncode=None)

    async def finish():
        pipe.feed_data(b'{"level":"info","message":"Last line."}\n')
        pipe.feed_eof()
        child.returncode = 0
        return 0

    child.wait = finish
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    deliveries = []

    async def exchange(action, attempt, **updates):
        if action == "claim":
            return {"payload": {"contract": job_worker.CONTRACT}}
        if action == "renew":
            return {"lease": 30}
        deliveries.append((action, updates))
        if len(deliveries) == 1:
            raise httpx.ConnectError("offline")
        return {"ack": 1}

    await job_channel.supervise("attempt", exchange)
    batch = ("progress", {"sequence": 1, "codes": [_line("Last line.")]})
    assert deliveries == [batch, batch, ("success", {"sequence": 1})]


async def test_site_worker_masks_split_before_pipe(monkeypatch):
    from routes.runner import LogEvent

    class Task:
        async def run(self, *_):
            yield LogEvent("info", "Signed in as operator; example-")
            yield LogEvent("info", "only and site-\nvalue!")
            yield LogEvent("info", "Enable: " + b"enable-value".hex() + ".")
            yield LogEvent("info", "Device output:\nunsafe transcript")
            yield LogEvent("info", "  unsafe command")
            yield LogEvent("error", "unsafe exception")

    monkeypatch.setattr(job_worker, "_installed_task", lambda: Task)
    monkeypatch.setattr(job_worker, "_connector", lambda *_: None)
    payload = {"contract": job_worker.CONTRACT, "target": {"device_type": "cisco_ios"}, "relaxed_matching": False,
               "login": {"username": "operator", "password": "example-only", "secret": "enable-value"},
               "mask": ["site-value"], "commands": ["description site-value"], "dry_run": True}
    frames = []
    assert await job_worker.execute(payload, None, [time.monotonic() + 30], output=frames.append) is False
    assert frames == [_line("Signed in as ********; ********"), _line("******** and ********"),
                      _line("********!"), _line("Enable: ********.")]


@pytest.mark.parametrize("username", ["operator", "site-operator"])
async def test_site_worker_holds_overlapping_login_and_stages_before_pipe(monkeypatch, username):
    from routes.runner import LogEvent

    frames = []

    class Task:
        async def run(self, targets, login, commands, dry_run):
            yield LogEvent("info", f"Signed in as {username}")
            login["_job_progress"]("connected")
            assert frames == ["connecting"]
            yield LogEvent("info", "-private!")
            yield LogEvent("info", "operator-private")
            yield LogEvent("info", "-extension!")
            yield LogEvent("info", "Applying template configuration ...")
            login["_job_progress"]("configuring")
            yield LogEvent("info", "Ready!")
            yield LogEvent("info", "Device output:\nfiltered transcript")
            yield LogEvent("info", f"{username}-pri")
            login["_job_progress"]("saving")
            assert frames[-1] == _line("Ready!")
            yield LogEvent("info", "vate!")
            yield LogEvent("info", f"User: {username}")

    monkeypatch.setattr(job_worker, "_installed_task", lambda: Task)
    monkeypatch.setattr(job_worker, "_connector", lambda *_: None)
    payload = {"contract": job_worker.CONTRACT, "target": {"device_type": "cisco_ios"}, "relaxed_matching": False,
               "login": {"username": username, "password": "operator-private", "secret": ".private"},
               "mask": ["private-extension"], "commands": ["description private-extension"], "dry_run": False}
    assert await job_worker.execute(payload, None, [time.monotonic() + 30], frames.append, frames.append)
    assert frames == ["connecting", _line("Signed in as ********"), "connected", _line("********!"),
                      _line("********"), _line("********!"),
                      _line("Applying template configuration ..."), "configuring", _line("Ready!"),
                      _line("********"), "saving", _line("********!"), _line("User: ********")]


@pytest.mark.parametrize("username", ["operator", "site-operator"])
def test_site_history_orders_stages_inside_split_password(site_job, username):
    from routes.crypto import encrypt

    _, ids, call = site_job

    async def credential():
        admin = await db.get_user_by_username("admin")
        return await db.create_credential("overlapping login", username, encrypt("operator-private"),
                                          owner_id=admin["id"])

    ids["body"]["credential_id"] = call(credential)
    peer, jid = _admit_site(site_job)
    attempt = call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True)
    call(remote_jobs.exchange, peer, "claim", attempt)

    async def post(number, *frames):
        return await remote_jobs.exchange(peer, "progress", attempt, sequence=number, codes=frames)

    assert call(post, 1, _line(f"Login: {username}"), "connected")["ack"] == 2
    assert len(call(db.get_job_events, jid)) == 1  # Only the release is safe to show yet.
    for _ in range(2):
        assert call(post, 2, "connected", _line("-private!"))["ack"] == 3
    for _ in range(2):
        assert call(post, 5, "gap", _line(f"{username}-pri"), "configuring")["ack"] == 7
    assert call(db.get_job_events, jid)[-1]["message"] == "Output incomplete. Some job output was lost."
    for _ in range(2):
        assert call(post, 7, "configuring", _line("vate!"), _line(f"User: {username}"), "saving")["ack"] == 10
    call(_finish_site, peer, attempt, 10)
    messages = [row["message"] for row in call(db.get_job_events, jid)]
    assert messages[1:] == ["Login: ********", "SSH connected.", "********!",
                            "Output incomplete. Some job output was lost.",
                            "********", "Applying configuration.", "********!",
                            "User: ********", "Saving configuration.", "Succeeded."]


def test_site_output_replays_disconnect_once_and_live(site_job):
    client, _, call = site_job
    peer, jid = _admit_site(site_job)
    attempt = call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True)
    call(remote_jobs.exchange, peer, "claim", attempt)

    async def reconnect():
        window = job_channel._Progress()

        async def write(*messages):
            pipe = asyncio.StreamReader()
            for text in messages:
                pipe.feed_data((json.dumps(_line(text)) + "\n").encode())
            pipe.feed_eof()
            await window.read(pipe)

        async def send(action, key, **updates):
            return await remote_jobs.exchange(peer, action, key, **updates)

        async def lost_ack(*args, **kwargs):
            await send(*args, **kwargs)
            raise httpx.ReadTimeout("lost response")

        await write("First.")
        await window.flush(send, attempt)
        await write("Second.")
        with pytest.raises(httpx.ConnectError):
            await window.flush(AsyncMock(side_effect=httpx.ConnectError("offline")), attempt)
        await write("Third.", "Fourth.")
        with pytest.raises(httpx.ReadTimeout):
            await window.flush(lost_ack, attempt)
        await window.flush(send, attempt)
        assert window.ack == 4

    with client._c.websocket_connect(f"/ws/jobs/{jid}") as ws:
        assert "Released" in ws.receive_json()["message"]
        assert ws.receive_json()["status"] == "running"
        call(reconnect)
        expected = ["First.", "Second.", "Third.", "Fourth."]
        assert [ws.receive_json()["message"] for _ in expected] == expected
        assert client.post(f"/api/jobs/{jid}/cancel").json()["status"] == "cancelling"
        assert call(_finish_site, peer, attempt, 4) == {"stop": True}

        async def stopped():
            await remote_jobs.exchange(peer, "cancelled", attempt, sequence=4)

        call(stopped)
        assert call(db.settle_remote_job, jid, remote_jobs._epoch) == "cancelled"
        # Both devices were cancelled, but there is only one parent completion.
        for _ in range(3):
            assert "Cancel" in ws.receive_json()["message"]
        assert ws.receive_json() == {"type": "job_complete", "job_id": jid, "status": "cancelled"}
    history = client.get(f"/api/jobs/{jid}/events").json()
    assert [r["message"] for r in history[1:5]] == expected


def test_site_split_across_retried_interleaved_batches(site_job, monkeypatch):
    from routes.db import remote_jobs as ledger

    _, _, call = site_job
    other = _second_site(site_job)
    peer, jid = _admit_site(site_job)
    epoch = remote_jobs._epoch
    first = call(db.remote_job_offer, peer, epoch, job_worker.CONTRACT, True)
    second = call(db.remote_job_offer, other, epoch, job_worker.CONTRACT, True)
    for site, key in ((peer, first), (other, second)):
        call(remote_jobs.exchange, site, "claim", key)

    async def post(site, key, number, *codes):
        return await remote_jobs.exchange(site, "progress", key, sequence=number, codes=codes)

    assert call(post, peer, first, 1, _line("One example-"))["ack"] == 1
    assert call(post, other, second, 1, _line("Two operator."))["ack"] == 1
    with monkeypatch.context() as patch:
        patch.setattr(ledger, "_event", AsyncMock(side_effect=RuntimeError("write failed")))
        with pytest.raises(RuntimeError, match="write failed"):
            call(post, peer, first, 2, _line("only!"), "saving")
    assert call(db.remote_job_attempt, peer, first, epoch)["last_sequence"] == 1
    for _ in range(2):
        assert call(post, peer, first, 2, _line("only!"), "saving")["ack"] == 3
    messages = [e["message"] for e in call(db.get_job_events, jid)]
    assert messages[2:] == ["Two ********.", "One ********", "********!", "Saving configuration."]
    assert "example-" not in str(messages) and "only!" not in str(messages)
    assert call(post, peer, first, 4, _line("Before example-"))["ack"] == 4
    assert call(post, peer, first, 6, "gap", _line("only!"))["ack"] == 7
    tail = [e["message"] for e in call(db.get_job_events, jid)][len(messages):]
    assert any("Output incomplete" in text for text in tail)
    assert "example-" not in str(tail) and "only!" not in str(tail)


@pytest.mark.parametrize("offline", [False, True])
def test_site_cancel_kills_running_worker_after_contact(site_job, monkeypatch, offline):
    _, _, call = site_job
    peer, jid = _admit_site(site_job)
    attempt = call(db.remote_job_offer, peer, remote_jobs._epoch, job_worker.CONTRACT, True)
    monkeypatch.setattr(job_channel, "available", AsyncMock(return_value=True))

    async def run():
        child = SimpleNamespace(stdout=asyncio.StreamReader(), stdin=SimpleNamespace(write=lambda _: None),
                                returncode=None, wait=AsyncMock(side_effect=[TimeoutError, -9]))

        def kill():
            child.returncode = -9
            child.stdout.feed_eof()

        child.kill = kill
        spawn = AsyncMock(return_value=child)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        actions = []

        async def send(action, key, **updates):
            actions.append(action)
            if actions == ["claim", "renew", "renew"]:
                assert await remote_jobs.cancel(jid, "admin") == "cancelling"
                if offline:
                    raise httpx.ConnectError("offline")
            if action == "cancelled":
                assert child.returncode == -9
            return await remote_jobs.exchange(peer, action, key, **updates)

        await job_channel.supervise(attempt, send)
        assert actions == ["claim", "renew", "renew", *(["renew"] if offline else []), "cancelled"]
        spawn.assert_awaited_once()

    call(run)
    assert call(db.settle_remote_job, jid, remote_jobs._epoch) == "cancelled"
    assert [r["state"] for r in call(db.remote_job_results, jid)] == ["cancelled", "cancelled"]


@pytest.mark.parametrize("stop_on", ["progress", "renew"])
async def test_site_cancel_drains_full_resend_window(monkeypatch, stop_on):
    """Six seconds of paced batches exceed one renewal interval, but fit the lease."""
    monkeypatch.setattr(job_channel, "available", AsyncMock(return_value=True))
    pipe = asyncio.StreamReader()
    stopped = asyncio.Event()
    child = SimpleNamespace(stdout=pipe, stdin=SimpleNamespace(write=lambda _: None), returncode=None)
    expected = [_line(f"Line {i}.") for i in range(256)]
    delivered = []
    receipts = []
    renewals = 0

    def kill():
        child.returncode = -9
        stopped.set()
        pipe.feed_eof()

    async def wait():
        if stop_on == "renew" and not stopped.is_set():
            raise TimeoutError
        await stopped.wait()
        return child.returncode

    child.kill, child.wait = kill, wait
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    pipe.feed_data(b"".join((json.dumps(line) + "\n").encode() for line in expected))

    async def send(action, attempt, **updates):
        nonlocal renewals
        if action == "claim":
            return {"payload": {"contract": job_worker.CONTRACT}}
        if action == "renew":
            renewals += 1
            return {"lease": 30 if renewals == 1 else 0}
        if action == "progress":
            if delivered:
                assert stopped.is_set()
            assert updates["sequence"] == len(delivered) + 1
            delivered.extend(updates["codes"])
            return {"ack": len(delivered), "stop": stop_on == "progress"}
        receipts.append((action, updates["sequence"], len(delivered)))
        return {}

    await job_channel.supervise("attempt", send)
    assert stopped.is_set() and delivered == expected
    assert receipts == [("cancelled", 256, 256)]
    assert renewals == (1 if stop_on == "progress" else 2)


def test_site_offline_cancel_without_ack_expires_unknown(site_job):
    client, _, call = site_job
    peer, jid = _admit_site(site_job)
    epoch = remote_jobs._epoch
    attempt = call(db.remote_job_offer, peer, epoch, job_worker.CONTRACT, True)
    call(remote_jobs.exchange, peer, "claim", attempt)
    for _ in range(2):
        assert client.post(f"/api/jobs/{jid}/cancel").json()["status"] == "cancelling"
    call(_site_sql, "UPDATE job_attempts SET deadline=0 WHERE attempt=?", attempt)
    assert call(db.settle_remote_job, jid, epoch) == "cancelled"
    assert call(db.get_job, jid)["end_reason"] == "interrupted"
    assert call(db.remote_job_results, jid)[0]["state"] == "unknown"
    with pytest.raises(LookupError):
        call(remote_jobs.exchange, peer, "cancelled", attempt)


async def _finish_site(peer, attempt, sequence):
    return await remote_jobs.exchange(peer, "success", attempt, sequence=sequence)


async def test_site_readiness_requires_unprivileged_verified_child(monkeypatch):
    child = SimpleNamespace(returncode=0, wait=AsyncMock(return_value=0))
    spawn = AsyncMock(return_value=child)
    monkeypatch.setattr(job_worker, "CONTRACT", "test-revision")
    monkeypatch.setattr(job_worker, "sys", SimpleNamespace(platform="linux", executable="python"))
    monkeypatch.setattr(job_worker, "platform", SimpleNamespace(machine=lambda: "x86_64"))
    monkeypatch.setattr(job_worker, "os", SimpleNamespace(geteuid=lambda: 0))
    monkeypatch.setattr(job_worker, "Path", lambda _: SimpleNamespace(read_text=lambda: "Filename\n"))
    monkeypatch.setattr(job_worker, "ctypes", SimpleNamespace(CDLL=lambda _: SimpleNamespace(syscall=lambda *args: 4)))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    assert not await job_worker.available()
    spawn.assert_not_called()
    monkeypatch.setattr(job_worker.os, "geteuid", lambda: 1001)
    assert await job_worker.available()
    assert spawn.call_args.args[-2:] == ("--check", "test-revision")
    child.wait.return_value = 2
    assert not await job_worker.available()


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_site_supervisor_stops_on_refusal(monkeypatch, status):
    monkeypatch.setattr(job_channel, "available", AsyncMock(return_value=True))
    child = SimpleNamespace(stdout=asyncio.StreamReader(), stdin=SimpleNamespace(write=lambda _: None),
                            returncode=None, wait=AsyncMock(side_effect=[TimeoutError, -9]))
    child.kill = lambda: setattr(child, "returncode", -9)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    actions = []

    async def exchange(action, attempt):
        actions.append(action)
        if action == "claim":
            return {"payload": {"contract": job_worker.CONTRACT}}
        if len(actions) == 2:
            return {"lease": 30}
        httpx.Response(status, request=httpx.Request("POST", "https://example.com")).raise_for_status()

    await job_channel.supervise("attempt", exchange)
    assert actions == ["claim", "renew", "renew"] and child.returncode == -9


@pytest.mark.parametrize(("dry_run", "failure"), [(False, ""), (True, ""), (False, "login"),
                                                  (False, "push"), (False, "save")])
async def test_site_worker_runs_one_template_without_recording(monkeypatch, dry_run, failure):
    from templates.playbooks import _common, template_configurator

    calls = []

    class Session:
        def check_enable_mode(self):
            return True

        def find_prompt(self):
            return "edge#"

        def send_config_set(self, commands, **kwargs):
            calls.append(commands)
            if failure == "push":
                raise ConnectionResetError("after first command")
            return "sensitive device output"

        def save_config(self):
            calls.append("save")
            if failure == "save":
                raise ConnectionResetError("during save")

        def disconnect(self):
            calls.append("disconnect")

    def connect(**kwargs):
        assert "session_log" not in kwargs
        assert kwargs["global_cmd_verify"] is False
        calls.append(kwargs["host"])
        if failure == "login":
            raise ConnectionRefusedError
        return Session()

    monkeypatch.setattr(job_worker, "_connector", lambda *args: connect)
    monkeypatch.setattr(_common, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(template_configurator, "NETMIKO_AVAILABLE", True)
    payload = {"contract": job_worker.CONTRACT, "target": {"hostname": "edge", "ip_address": "192.0.2.21",
               "device_type": "cisco_ios"}, "relaxed_matching": True, "login": {"username": "operator"},
               "dry_run": dry_run, "commands": ["description example"]}
    progress = []
    result = await job_worker.execute(payload, None, [time.monotonic() + 30], progress.append)
    if failure == "login":
        assert result is False and calls == ["192.0.2.21"]
        return
    if failure:
        assert result is None and calls.count(payload["commands"]) == 1
        assert progress[-1] == ("saving" if failure == "save" else "configuring")
        return
    assert result is True
    assert progress == ["connecting", "connected", *([] if dry_run else ["configuring", "saving"])]
    assert calls == ["192.0.2.21", *([] if dry_run else [payload["commands"], "save"]), "disconnect"]
    monkeypatch.setattr(_common, "NETMIKO_AVAILABLE", False)
    assert not await job_worker.execute(payload, None, [time.monotonic() + 30])
    assert calls.count("192.0.2.21") == 1


def test_the_poller_api_takes_only_a_poller_token_over_https(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    ids = _setup(api)
    token = ids["token"]
    listing = api.get("/api/admin/remote-pollers").json()
    assert "token_hash" not in json.dumps(listing) and token not in json.dumps(listing)

    # Plain HTTP: refused before the token is looked at, also when the
    # client claims HTTPS in a header of its own.
    assert _poller_call(api, token, https=False).status_code == 403
    claimed = _poller_call(api, token, https=False, headers={"X-Forwarded-Proto": "https"})
    assert claimed.status_code == 403 and claimed.json()["detail"]["code"] == "https_required"
    monkeypatch.setenv("PLEXUS_POLLER_ALLOW_HTTP", "1")
    assert _poller_call(api, token, https=False).status_code == 200
    monkeypatch.delenv("PLEXUS_POLLER_ALLOW_HTTP")

    assert _poller_call(api, token).status_code == 200
    assert _poller_call(api, token[:-2] + "xx").status_code == 401
    assert _poller_call(api, "plx_mcp_" + token[11:]).status_code == 401
    # The session alone (the client carries one) and the server API token: refused.
    assert api._c.get(HTTPS_BASE + WORK_PATH).status_code == 401
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "server-api-token-invented")
    assert _poller_call(api, "server-api-token-invented").status_code == 401
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    # A poller token on a user route.
    api._c.cookies.clear()
    assert api._c.get("/api/monitoring/polls", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert api._c.get("/api/admin/remote-pollers", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_a_disabled_rotated_or_deleted_poller_is_refused_at_once(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    ids = _setup(api)
    old = ids["token"]
    assert api.put(f"/api/admin/remote-pollers/{ids['poller']}", json={"enabled": False}).status_code == 200
    assert _poller_call(api, old).status_code == 401
    assert api.put(f"/api/admin/remote-pollers/{ids['poller']}", json={"enabled": True}).status_code == 200
    assert _poller_call(api, old).status_code == 200

    rotated = api.post(f"/api/admin/remote-pollers/{ids['poller']}/token")
    assert rotated.status_code == 200
    new = rotated.json()["token"]
    assert new != old and _poller_call(api, old).status_code == 401
    assert _poller_call(api, new).status_code == 200

    assert api.delete(f"/api/admin/remote-pollers/{ids['poller']}").status_code == 200
    assert _poller_call(api, new).status_code == 401
    # Its group is polled centrally again.
    assert api.get(f"/api/inventory/{ids['north']}/poller").json()["poller_id"] is None


def test_work_lists_only_the_assigned_hosts_and_no_ssh_credential(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    ids = _setup(api)
    work = _poller_call(api, ids["token"])
    assert work.status_code == 200 and work.headers["cache-control"] == "no-store"
    body = work.json()
    assert sorted(h["id"] for h in body["hosts"]) == sorted([ids["n1"], ids["n2"]])
    assert body["protocol"] == 1 and body["poller"]["name"] == "north-poller"
    for host in body["hosts"]:
        assert set(host) == {
            "id",
            "hostname",
            "ip_address",
            "device_type",
            "fdm_api_enabled",
            "poll_interval_seconds",
            "snmp",
            "custom_oids",
        }
    text = json.dumps(body)
    assert "password" not in text.replace("auth_password", "").replace("priv_password", "")
    assert "username" not in json.dumps([h["snmp"] for h in body["hosts"] if not h["snmp"].get("v3")])
    assert set(body["settings"]) <= set(rp.clean_settings(body["settings"]))

    # A host of the group choosing central leaves the work.
    assert api.put(f"/api/hosts/{ids['n2']}/poller", json={"mode": "central"}).status_code == 200
    assert [h["id"] for h in _poller_call(api, ids["token"]).json()["hosts"]] == [ids["n1"]]
    own = api.get(f"/api/hosts/{ids['n2']}/poller").json()
    assert own["mode"] == "central" and own["group_poller_id"] == ids["poller"] and own["effective_poller_id"] is None
    # The south host choosing the poller joins it.
    assert (
        api.put(f"/api/hosts/{ids['s1']}/poller", json={"mode": "poller", "poller_id": ids["poller"]}).status_code
        == 200
    )
    assert sorted(h["id"] for h in _poller_call(api, ids["token"]).json()["hosts"]) == sorted([ids["n1"], ids["s1"]])
    assert api.put(f"/api/hosts/{ids['s1']}/poller", json={"mode": "poller"}).status_code == 400
    assert api.put(f"/api/inventory/{ids['south']}/poller", json={"poller_id": 99999}).status_code == 400
    choices = api.get("/api/remote-pollers").json()
    assert choices == [{"id": ids["poller"], "name": "north-poller", "enabled": True}]

    # Monitoring off: no host, no credential.
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    assert _poller_call(api, ids["token"]).json()["hosts"] == []


def test_results_for_a_host_not_assigned_are_refused(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    ids = _setup(api)
    now = time.time()
    entries = [
        {"host_id": ids["s1"], "polled_at": now, "result": _sample(ids["s1"])},
        {"host_id": ids["n1"], "polled_at": now, "result": {**_sample(ids["n1"]), "cpu_percent": 900}},
        {"host_id": ids["n2"], "polled_at": now + 3600, "result": _sample(ids["n2"])},
        {"host_id": ids["n2"], "polled_at": now - 86400, "result": _sample(ids["n2"])},
        {"host_id": "x", "polled_at": now, "result": {}},
    ]
    answer = _post_results(api, ids["token"], entries)
    assert answer.status_code == 200, answer.text
    counts = answer.json()
    assert counts["accepted"] == 0 and counts["rejected"] == 1 and counts["invalid"] == 3 and counts["stale"] == 1
    assert api.get(f"/api/monitoring/polls/{ids['s1']}/history").json() == []
    assert api.get(f"/api/monitoring/polls/{ids['n1']}/history").json() == []

    # Two results of one host are both stored; the same poll sent twice in
    # one request is stored once.
    two = [
        {"host_id": ids["n1"], "polled_at": now - 30, "result": _sample(ids["n1"], cpu=10.0)},
        {"host_id": ids["n1"], "polled_at": now, "result": _sample(ids["n1"], cpu=99.0)},
        {"host_id": ids["n1"], "polled_at": now, "result": _sample(ids["n1"], cpu=20.0)},
    ]
    counts = _post_results(api, ids["token"], two).json()
    assert counts["accepted"] == 2 and counts["superseded"] == 1
    history = api.get(f"/api/monitoring/polls/{ids['n1']}/history").json()
    assert sorted(row["cpu_percent"] for row in history) == [10.0, 20.0]

    # Body and batch limits; JSON only.
    assert _poller_call(api, ids["token"], "post", RESULTS_PATH, content="[]").status_code == 415
    too_many = [{"host_id": ids["n1"], "polled_at": now, "result": {}}] * 201
    assert _post_results(api, ids["token"], too_many).status_code == 413
    listing = api.get("/api/admin/remote-pollers").json()["pollers"][0]
    assert listing["state"] == "online" and listing["host_count"] == 2
    assert listing["last_counts"]["central_accepted"] == 2


async def _rows(sql: str, params: tuple) -> list[dict]:
    conn = await db.get_db(read_only=True)
    try:
        cursor = await conn.execute(sql, params)
        return db.rows_to_list(await cursor.fetchall())
    finally:
        await conn.close()


def _epoch(value) -> float:
    parsed = _parse_db_time(value) if not hasattr(value, "timestamp") else value
    assert parsed is not None, value
    return parsed.timestamp()


async def test_buffered_results_of_a_recently_started_device_show_no_restart(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    group = await db.create_group("backlog-g")
    host_id = await db.add_host(group, "backlog-sw", "192.0.2.77", "cisco_ios")
    host = await db.get_host(host_id)
    start = time.time() - 7200

    for index in range(3):
        result = _sample(host_id, cpu=10.0)
        result["uptime_seconds"] = 600 + 60 * index
        counter = 1000 * (index + 1)
        result["if_details"] = [{**_iface(1, "up"), "in_errors": counter, "out_errors": counter}]
        result["read_at"] = datetime.fromtimestamp(start + 60 * index, UTC).isoformat()
        await monitoring._process_poll_result(host, result, [], backfill=True, evaluate=index == 2)
        assert not result.get("restart"), (index, result.get("restart"))

    rates = result["if_rates"][1]
    assert all(rates[metric] is not None for metric in ("if_in_errors_rate", "if_out_errors_rate")), rates


def test_an_outage_is_backfilled_under_the_pollers_read_times(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "cpu_threshold", 90)
    ids = _setup(api)
    host = ids["n1"]
    call = api._c.portal.call
    now = time.time()
    t0, t1, t2 = now - 900, now - 600, now - 300

    def reading(cpu: float, in_octets: int) -> dict:
        sample = _sample(host, cpu=cpu)
        sample["if_details"] = [{**_iface(1, "up"), "in_octets": in_octets, "out_octets": in_octets}]
        sample["if_up_count"], sample["if_down_count"] = 1, 0
        return json.loads(json.dumps(sample))

    # What the agent buffered while central was unreachable, sent newest
    # first: a failed poll, a CPU spike, then a calm reading 300 s later
    # whose counters grew 37,500 bytes (1,000 bit/s over the poller's interval).
    failed = json.loads(json.dumps(monitoring.failed_poll_result(host, "Poll timed out")))
    entries = [
        {"host_id": host, "polled_at": t2, "result": reading(10.0, 1_037_500)},
        {"host_id": host, "polled_at": t1, "result": reading(97.0, 1_000_000)},
        {"host_id": host, "polled_at": t0, "result": failed},
    ]
    counts = _post_results(api, ids["token"], entries).json()
    assert counts["accepted"] == 3 and counts["superseded"] == 0 and counts["stale"] == 0, counts

    # Every reading is a poll row under its read time, in order.
    polls = call(
        _rows,
        "SELECT id, polled_at, poll_status, cpu_percent FROM monitoring_polls WHERE host_id = ? ORDER BY id",
        (host,),
    )
    assert [p["poll_status"] for p in polls] == ["error", "ok", "ok"]
    for row, at in zip(polls, (t0, t1, t2), strict=True):
        assert abs(_epoch(row["polled_at"]) - at) < 1, row

    # Availability: down at the failed read, up at the next one, not at the POST.
    moves = call(
        _rows,
        "SELECT old_state, new_state, transition_at FROM availability_transitions"
        " WHERE host_id = ? AND entity_type = 'host' ORDER BY id",
        (host,),
    )
    assert [(m["old_state"], m["new_state"]) for m in moves] == [("unknown", "down"), ("down", "up")]
    assert abs(_epoch(moves[0]["transition_at"]) - t0) < 1 and abs(_epoch(moves[1]["transition_at"]) - t1) < 1

    # Rates from the poller's interval; samples under the read times.
    (ts,) = call(
        _rows,
        "SELECT in_rate_bps, sampled_at FROM interface_ts WHERE host_id = ? AND in_rate_bps IS NOT NULL",
        (host,),
    )
    assert ts["in_rate_bps"] == pytest.approx(1000.0, rel=0.01) and abs(_epoch(ts["sampled_at"]) - t2) < 1
    cpu = call(
        _rows,
        "SELECT value, sampled_at FROM metric_samples WHERE host_id = ? AND metric_name = 'cpu_percent' ORDER BY sampled_at",
        (host,),
    )
    assert [(row["value"], round(_epoch(row["sampled_at"]))) for row in cpu] == [(97.0, round(t1)), (10.0, round(t2))]

    # Only the newest reading is evaluated: the spike of 10 minutes ago raises nothing.
    assert "cpu" not in {metric for metric, _severity, _type in _alert_shape(api, host)}

    # Sent again (an answer lost on the way back): nothing is stored twice.
    again = _post_results(api, ids["token"], entries).json()
    assert again["accepted"] == 0 and again["stale"] == 3
    assert len(call(_rows, "SELECT id FROM monitoring_polls WHERE host_id = ?", (host,))) == 3


async def test_host_reachability_runs_once_per_interval_for_poller_batches(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    runs: list[int] = []

    async def current():
        runs.append(1)
        return {}, {}

    async def no_open(_metrics, include_held=False):
        return []

    monkeypatch.setattr(monitoring, "_current_host_reachability", current)
    monkeypatch.setattr(db, "list_open_monitoring_alerts_by_metric", no_open)
    monkeypatch.setattr(monitoring, "_HOST_REACHABILITY_LAST", [0.0])
    # The first batch evaluates; the next ones within the interval do not.
    for _batch in range(3):
        await monitoring.evaluate_host_reachability_if_due([])
    assert len(runs) == 1
    # The scheduled sweep evaluates every time, and counts as the interval's run.
    await monitoring._evaluate_host_reachability([])
    await monitoring.evaluate_host_reachability_if_due([])
    assert len(runs) == 2
    # One interval later a batch evaluates again.
    monitoring._HOST_REACHABILITY_LAST[0] -= 301
    await monitoring.evaluate_host_reachability_if_due([])
    assert len(runs) == 3


def _alert_shape(client, host_id: int) -> set[tuple[str, str, str]]:
    rows = client.get(f"/api/monitoring/alerts?host_id={host_id}&acknowledged=false").json()
    return {(a["metric"], a["severity"], a["alert_type"]) for a in rows}


def test_a_remote_result_is_stored_and_alerted_as_a_central_poll(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "cpu_threshold", 90)
    ids = _setup(api)
    polled: list[int] = []

    async def collect(host, cred, snmp_cfg):
        polled.append(int(host["id"]))
        return _sample(int(host["id"]))

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", collect)
    # A manual sweep polls the central host only and asks the poller for its hosts.
    swept = api.post("/api/admin/monitoring/run-now")
    assert swept.status_code == 200, swept.text
    # (The dev bootstrap's demo hosts are polled centrally too.)
    assert ids["s1"] in polled and ids["n1"] not in polled and ids["n2"] not in polled
    assert swept.json()["remote"] == 2 and "north-poller" in swept.json()["remote_message"]
    assert "requested for its next check-in" in swept.json()["remote_message"]
    work = _poller_call(api, ids["token"]).json()
    assert work["poll_now"] == sorted([ids["n1"], ids["n2"]])
    assert _poller_call(api, ids["token"]).json()["poll_now"] == []

    # The poller sends the same reading for its host (through JSON).
    entry = {"host_id": ids["n1"], "polled_at": time.time(), "result": json.loads(json.dumps(_sample(ids["n1"])))}
    assert _post_results(api, ids["token"], [entry]).json()["accepted"] == 1

    central = api.get(f"/api/monitoring/polls/{ids['s1']}/history").json()[0]
    remote = api.get(f"/api/monitoring/polls/{ids['n1']}/history").json()[0]
    for key in ("cpu_percent", "memory_percent", "uptime_seconds", "if_up_count", "if_down_count", "poll_status"):
        assert central[key] == remote[key], key
    assert _alert_shape(api, ids["s1"]) == _alert_shape(api, ids["n1"])
    assert "cpu" in {metric for metric, _severity, _type in _alert_shape(api, ids["n1"])}

    # The Devices list names the poller of its hosts.
    polls = {p["host_id"]: p for p in api.get("/api/monitoring/polls").json()}
    assert polls[ids["n1"]]["poller"]["name"] == "north-poller" and polls[ids["n1"]]["poller"]["state"] == "online"
    assert polls[ids["s1"]]["poller"] is None


async def test_the_scheduled_sweep_skips_the_hosts_of_an_enabled_poller(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setattr(monitoring.poll_schedule, "SCHEDULE", monitoring.poll_schedule.PollSchedule())
    monkeypatch.setattr(monitoring, "_POLL_BACKOFF", {})
    polled: list[int] = []

    async def collect(host, cred, snmp_cfg):
        polled.append(int(host["id"]))
        return _sample(int(host["id"]), cpu=5.0)

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", collect)
    group = await db.create_group("site-east")
    remote_host = await db.add_host(group, "edge-41", "192.0.2.41", address_confirmed=True)
    central_host = await db.add_host(group, "edge-42", "192.0.2.42", address_confirmed=True)
    poller_id = await db.create_remote_poller("east-poller", "", "hash-east", "plx_poller_east01")
    await db.set_group_poller(group, poller_id)
    await db.set_host_poller(central_host, "central")

    result = await monitoring._run_monitoring_poll_once()
    assert polled == [central_host]
    assert result["remote"] == 1 and "not polled here" in result["remote_message"]
    assert (await db.get_remote_poller(poller_id))["poll_now_host_ids"] == []
    # A disabled poller's hosts are polled centrally.
    await db.update_remote_poller(poller_id, enabled=False)
    polled.clear()
    assert (await monitoring._run_monitoring_poll_once(force=True))["remote"] == 0
    assert sorted(polled) == sorted([remote_host, central_host])


# ── Agent ────────────────────────────────────────────────────────────────────


_WORK = {
    "protocol": 1,
    "settings": {
        "enabled": True,
        "interval_seconds": 300,
        "min_interval_seconds": 60,
        "poll_concurrency": 4,
        "per_host_timeout_seconds": 30,
    },
    "oid_maps": {"cisco_ios": {"cpu_oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.8"}},
    "hosts": [
        {
            "id": 1,
            "hostname": "edge-01",
            "ip_address": "192.0.2.21",
            "device_type": "cisco_ios",
            "poll_interval_seconds": 60,
            "snmp": {"enabled": True, "version": "2c", "community": "invented-community"},
            "custom_oids": [{"oid": "1.3.6.1.2.1.6.9.0", "metric_name": "tcp_estab", "label": "", "type": "gauge"}],
        },
        {
            "id": 2,
            "hostname": "edge-02",
            "ip_address": "192.0.2.22",
            "device_type": "cisco_ios",
            "poll_interval_seconds": 300,
            "snmp": {"enabled": True, "version": "2c", "community": "invented-community"},
        },
        {"id": "bad", "ip_address": "192.0.2.99", "poll_interval_seconds": 60},
    ],
    "poll_now": [],
}


class _FakeCentral:
    base = "https://plexus.example.com"

    def __init__(self) -> None:
        self.work = copy.deepcopy(_WORK)
        self.down = False
        self.gets = 0
        self.posts: list[tuple[list[dict], dict]] = []
        self.extras: list[dict] = []

    async def get_work(self) -> dict:
        self.gets += 1
        if self.down:
            raise rp.CentralError("ConnectError: connection refused")
        return copy.deepcopy(self.work)

    async def post_results(self, entries: list[dict], report: dict, extras: dict | None = None) -> dict:
        if self.down:
            raise rp.CentralError("ConnectError: connection refused")
        self.posts.append((entries, report))
        self.extras.append(extras or {})
        return {}


@pytest.fixture
def agent(monkeypatch):
    monkeypatch.setattr(state, "MONITORING_CONFIG", dict(state.MONITORING_CONFIG))
    monkeypatch.setattr(monitoring, "_POLL_BACKOFF", {})
    monkeypatch.setattr(monitoring, "_HOST_POLLS_RUNNING", {})
    polled: list[int] = []

    async def collect(host, cred, snmp_cfg):
        # Never an SSH credential; always the remote (no database) collection.
        assert cred == {} and monitoring._REMOTE_OID_MAP_KEY in host
        assert snmp_cfg["community"] == "invented-community"
        polled.append(int(host["id"]))
        return _sample(int(host["id"]), cpu=float(len(polled)))

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", collect)
    clock = {"now": 1_000_000.0}
    central = _FakeCentral()
    instance = rp.Agent(central, clock=lambda: clock["now"], jitter=lambda: 0.0)  # type: ignore[arg-type]

    class Harness:
        def __init__(self):
            self.agent, self.central, self.polled, self.clock = instance, central, polled, clock

        async def cycle(self) -> list[int]:
            self.polled.clear()
            self.sleep = await self.agent.run_cycle()
            return sorted(self.polled)

        def advance(self, seconds: float) -> None:
            self.clock["now"] += seconds

    return Harness()


async def test_the_agent_polls_the_hosts_due_on_their_interval(agent):
    assert await agent.cycle() == [1, 2]
    entries, report = agent.central.posts[-1]
    assert sorted(e["host_id"] for e in entries) == [1, 2] and report["counts"]["polled"] == 2
    assert all(e["polled_at"] == 1_000_000.0 for e in entries)
    assert agent.sleep == 60
    agent.advance(61)
    assert await agent.cycle() == [1]
    agent.advance(240)
    assert await agent.cycle() == [1, 2]
    # A poll-now request: polled at once, whatever its schedule.
    agent.central.work["poll_now"] = [2]
    agent.advance(10)
    assert await agent.cycle() == [2]
    agent.central.work["poll_now"] = []
    assert state.MONITORING_CONFIG["interval_seconds"] == 300


async def test_the_agent_buffers_while_central_is_unreachable_and_backs_off(agent):
    assert await agent.cycle() == [1, 2]
    agent.central.down = True
    delays = []
    for _ in range(3):
        agent.advance(61)
        before = agent.central.gets
        assert await agent.cycle() == [1]  # it goes on polling with the last work
        assert agent.central.gets == before + 1
        delays.append(agent.agent.next_contact - agent.clock["now"])
    # Exponential, with the jitter at its lowest (half).
    assert delays == [5.0, 10.0, 20.0]
    # The newest result of each host is kept; the older ones are dropped and counted.
    assert len(agent.agent.buffer) == 1 and agent.agent.buffer.dropped == 2
    # Within the backoff central is not tried.
    agent.advance(1)
    before = agent.central.gets
    await agent.cycle()
    assert agent.central.gets == before

    agent.central.down = False
    agent.advance(120)
    await agent.cycle()
    entries, report = agent.central.posts[-1]
    # This cycle's poll of host 1 pushed out the one buffered while central was away.
    assert report["counts"]["dropped"] == 3 and agent.agent.failures == 0
    host_one = [e for e in entries if e["host_id"] == 1]
    assert len(host_one) == 1 and host_one[0]["polled_at"] == agent.clock["now"]
    assert len(agent.agent.buffer) == 0


async def test_an_agent_without_work_waits_for_central(agent):
    agent.central.down = True
    assert await agent.cycle() == []
    assert agent.sleep == 10.0 and not agent.agent.have_work


def test_the_buffer_and_the_batches():
    buffer = rp.ResultBuffer(per_host=2)
    for at in (3.0, 1.0, 2.0):
        buffer.add({"host_id": 1, "polled_at": at, "result": {}})
    assert buffer.dropped == 1 and [e["polled_at"] for e in buffer.take()] == [2.0, 3.0]
    entries = [{"host_id": i, "polled_at": 1.0, "result": {"x": "y" * 10}} for i in range(5)]
    groups, too_large = rp.batches(entries, max_count=2)
    assert [len(g) for g in groups] == [2, 2, 1] and too_large == 0
    big = {"host_id": 9, "polled_at": 1.0, "result": {"x": "y" * 200_000}}
    groups, too_large = rp.batches([*entries[:1], big], max_bytes=150_000)
    assert [len(g) for g in groups] == [1] and too_large == 1


def test_parse_work_skips_malformed_hosts_and_marks_remote_collection():
    settings, hosts, poll_now = rp.parse_work({**copy.deepcopy(_WORK), "poll_now": [2, "x"]})
    assert [h["id"] for h, _snmp in hosts] == [1, 2] and poll_now == {2}
    host = hosts[0][0]
    assert host[monitoring._EFFECTIVE_INTERVAL_KEY] == 60
    assert host[monitoring._REMOTE_OID_MAP_KEY] == {"cpu_oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.8"}
    assert settings["poll_concurrency"] == 4
    # The custom OID entries central sent (none for a host without; none
    # for entries that do not validate).
    assert [e.metric for e in host[custom_oids.REMOTE_ENTRIES_KEY]] == ["custom_tcp_estab"]
    assert hosts[1][0][custom_oids.REMOTE_ENTRIES_KEY] == []
    work = copy.deepcopy(_WORK)
    work["hosts"][0]["custom_oids"] = [{"oid": "x"}]
    assert rp.parse_work(work)[1][0][0][custom_oids.REMOTE_ENTRIES_KEY] == []


async def test_the_client_never_shows_the_token():
    token = "plx_poller_" + "s" * 43

    async def unreachable(*_args, **kwargs):
        raise httpx.ConnectError(f"failed sending {kwargs['headers']['Authorization']}")

    client = rp.CentralClient("https://plexus.example.com", token, send=unreachable)
    with pytest.raises(rp.CentralError) as failed:
        await client.get_work()
    assert token not in str(failed.value)

    async def refused(*_args, **_kwargs):
        return httpx.Response(401, json={"detail": {"message": "Missing or invalid poller token"}})

    client = rp.CentralClient("https://plexus.example.com", token, send=refused)
    with pytest.raises(rp.CentralRefusedError, match="invalid poller token"):
        await client.get_work()


def test_the_agent_refuses_plain_http_and_a_missing_token():
    with pytest.raises(SystemExit):
        rp.check_url("http://plexus.example.com", allow_http=False)
    assert rp.check_url("http://plexus.example.com", allow_http=True) == "http://plexus.example.com"
    assert rp.check_url("https://plexus.example.com", allow_http=False) == "https://plexus.example.com"
    with pytest.raises(SystemExit):
        rp.read_token("", "not-a-poller-token")


def test_a_remote_result_keeps_the_description_and_whether_it_was_read():
    sent = [("uplink to core", True), ("", True), ("", False)]
    rows = [{**_iface(i, "up"), "alias": alias, "alias_read": read} for i, (alias, read) in enumerate(sent, 1)]
    # Older pollers: an empty text for either case, or no description at all.
    rows += [{**_iface(4, "up"), "alias": ""}, _iface(5, "up")]
    result, _dropped = clean_result(1, {"if_details": rows})
    stored = [(row.get("alias"), row.get("alias_read")) for row in result["if_details"]]
    assert stored == [*sent, ("", None), (None, None)]
