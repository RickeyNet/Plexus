"""What the Windows agents of Hyper-V servers put in the virtualization
records (``netcontrol.integrations.hyperv`` and
``netcontrol.routes.hyperv_virtualization.sync_hyperv_host``).

Every report is an invented one of ``netcontrol.integrations.hyperv.sample``,
changed by the test where it says so; no server is asked.

  * the report      - what is accepted, what is refused
  * the mapping     - status, sizes, addresses, interfaces
  * a single server - its own cluster record, its machines, its switches
  * a cluster       - two nodes, one cluster record, each machine once
  * a move          - in either order of arrival; a node that is down; a
                      holder that went silent; a copy on two servers
  * a stopped machine, a machine that is gone, a read that failed
  * a server without the role
  * the rules       - a second sync changes nothing; a person's edit is
                      kept; a server cannot name itself into a cluster
  * the route       - a report is stored at once and synced by the next
                      pass, also after a restart; a revoked agent
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import routes.database as db
from netcontrol import server_agent_protocol as protocol
from netcontrol.integrations.hyperv import records, sample
from netcontrol.integrations.hyperv.report import VirtualizationReport
from netcontrol.mcp.auth import generate_token
from netcontrol.routes import hyperv_virtualization as sync, server_agents as endpoints
from pydantic import ValidationError
from routes.db import hyperv as store, server_agents as agents
from starlette.testclient import TestClient

# The report the Windows agent's own tests (tests/windows_agent, Pester) prove it builds.
AGENT_REPORT = Path(__file__).parent / "windows_agent" / "virtualization-report.json"


async def _server(name: str) -> tuple[int, str, str]:
    """An inventory host with an enrolled agent: its id, token and digest."""
    host = int(await db.add_host(await db.create_group(f"grp-{name}"), name, sample.ADDRESSES.get(name, "203.0.113.9")))
    token, digest, _ = generate_token(protocol.TOKEN_PREFIX)
    assert await agents.enroll(host, digest)
    return host, token, digest


async def _reported(digest: str, report: dict) -> dict[str, int]:
    """Take a report as the route does (no pause between two reports) and
    sync it; the sync's counts."""
    body = VirtualizationReport.model_validate_json(json.dumps(report)).model_dump(mode="json", exclude_none=True)
    uids, complete = records.sighted(body["hyperv"])
    host = await store.ingest(digest, body, uids, complete, 0)
    assert host is not None
    return await sync.sync_hyperv_host(host)


async def _cluster_nodes() -> tuple[tuple[int, str, str], tuple[int, str, str]]:
    """Both nodes of the invented failover cluster, each having reported once."""
    one, two = await _server(sample.NODE_1), await _server(sample.NODE_2)
    await _reported(one[2], sample.report(sample.NODE_1))
    await _reported(two[2], sample.report(sample.NODE_2))
    return one, two


async def _machines() -> dict[str, dict]:
    """Every stored virtual machine, by name."""
    return {str(v["name"]): v for v in await db.list_virtual_machines()}


async def _clusters() -> dict[str, dict]:
    return {str(c["name"]): c for c in await db.list_clusters()}


async def _members(cluster_id: int) -> dict[int, str]:
    return {int(h["id"]): str(h["added_by"]) for h in await db.list_cluster_hosts(cluster_id)}


async def _holder(uid: str) -> int | None:
    return (await store.bindings(0, [uid]))[uid]["holder_id"]


async def _aged(host: int, seconds: int) -> None:
    """Make the server's last complete report and its sightings ``seconds`` old."""
    async with agents.connection() as conn:
        await conn.execute(
            """UPDATE hyperv_reports SET received_at = stamp, complete_at = stamp, synced_at = stamp
               FROM (SELECT NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION)) AS stamp) aged
               WHERE host_id = ?""",
            (seconds, host),
        )
        await conn.execute(
            """UPDATE hyperv_sightings SET seen_at = NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION))
               WHERE host_id = ?""",
            (seconds, host),
        )
        await conn.commit()


def _with(report: dict, **hyperv) -> dict:
    changed = copy.deepcopy(report)
    changed["hyperv"].update(hyperv)
    return changed


# ── The report ───────────────────────────────────────────────────────────────


def test_the_sample_reports_are_accepted_as_sent():
    for server in (sample.NODE_1, sample.NODE_2, sample.LAB):
        VirtualizationReport.model_validate_json(json.dumps(sample.report(server)))
    VirtualizationReport.model_validate_json(json.dumps(sample.without_role()))


async def test_the_report_the_windows_agent_builds_is_accepted_and_mirrored():
    report = json.loads(AGENT_REPORT.read_text(encoding="utf-8"))
    accepted = VirtualizationReport.model_validate_json(AGENT_REPORT.read_bytes()).model_dump(mode="json")
    assert [row["id"] for row in accepted["hyperv"]["machines"]["rows"]] == [sample.WEB.upper(), sample.FILES.upper()]

    host, _, digest = await _server(sample.NODE_1)
    summary = await _reported(digest, report)
    assert (summary["clusters_created"], summary["created"]) == (1, 2)
    machines = await _machines()
    web, files = machines["web-01"], machines["files-01"]
    assert (web["cluster_name"], web["status"], web["vcpus"], web["memory_mb"], web["disk_gb"]) == (
        sample.CLUSTER,
        "active",
        4,
        8192,
        80,
    )
    # The agent could not size the disk of files-01: unknown, not zero.
    assert (files["status"], files["vcpus"], files["disk_gb"]) == ("offline", 2, None)
    (interface,) = await db.list_vm_interfaces(int(web["id"]))
    assert interface["mac_address"] == "00:15:5d:00:01:01"
    assert sorted(interface["addresses"]) == ["192.0.2.121/24", "2001:db8:20::121/64"]
    shown = await endpoints.agent_virtualization(host)
    assert shown["storage"] == {"virtual_disks": 2, "provisioned_bytes": None}
    assert [node["state"] for node in shown["cluster"]["nodes"]] == ["up", "down"]


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(host_id=7),
        lambda r: r.update(distro="ubuntu"),
        lambda r: r["hyperv"].update(received_at="2026-01-01T00:00:00Z"),
        lambda r: r["hyperv"]["machines"]["rows"][0].update(id="web-01"),
        lambda r: r["hyperv"]["machines"]["rows"][0].update(state="deleted"),
        lambda r: r["hyperv"]["machines"]["rows"][0].update(vcpus="4"),
        lambda r: r["hyperv"]["machines"]["rows"][0].update(script="Get-VM"),
        lambda r: r["hyperv"]["machines"].update(status="failed"),
        lambda r: r["hyperv"].pop("switches"),
        lambda r: r["hyperv"].update(status="absent"),
        lambda r: r["hyperv"]["cluster"].update(name=None),
        lambda r: r["hyperv"]["machines"].update(
            rows=[sample.machine(sample.WEB)] * (protocol.MAX_VIRTUAL_MACHINES + 1)
        ),
    ],
)
def test_a_report_with_an_unknown_wrong_or_oversized_part_is_refused_whole(change):
    report = sample.report(sample.NODE_1)
    change(report)
    with pytest.raises(ValidationError):
        VirtualizationReport.model_validate_json(json.dumps(report))


# ── The mapping ──────────────────────────────────────────────────────────────


def test_a_running_machine_gives_its_sizes_and_interfaces_and_no_primary_address():
    record = records.vm_record(sample.machine(sample.WEB))
    assert record["name"] == "web-01" and record["status"] == "active"
    # 140 GiB exactly; Hyper-V names no primary address and no guest system.
    assert record["values"] == {"vcpus": 4, "memory_mb": 8192, "disk_gb": 140}
    first, second = record["interfaces"]
    assert first["mac_address"] == "00:15:5d:00:01:01" and first["description"] == "Network Adapter"
    assert first["addresses"] == ["192.0.2.121/24", "2001:db8:20::121/64"]
    # Two adapters with one label are two interfaces; a guest that reports nothing is unknown.
    assert first["name"] != second["name"] and second["addresses"] is None
    assert first["name"] == records.interface_name(sample.machine(sample.WEB)["adapters"][0]["id"])
    # One byte over 500 GiB is rounded up once.
    assert records.vm_record(sample.machine(sample.DB))["values"]["disk_gb"] == 501


def test_the_saved_status_follows_the_state_and_a_machine_between_states_is_unknown():
    assert records.vm_status({"state": "running"}) == "active"
    for resting in ("off", "saved", "paused"):
        assert records.vm_status({"state": resting}) == "offline"
    assert records.vm_status({"state": "other"}) is None
    assert records.vm_uid({"id": sample.WEB.upper()}) == sample.WEB


def test_what_was_not_read_is_unknown_and_never_a_zero_or_an_empty_value():
    off = records.vm_record(sample.machine(sample.FILES))
    assert off["status"] == "offline" and off["interfaces"][0]["addresses"] is None

    bare = records.vm_record({"id": sample.WEB.upper(), "name": " ", "state": "other"})
    assert bare == {"name": sample.WEB, "status": None, "values": {}, "interfaces": None}

    unpaired = sample.machine(sample.WEB)
    unpaired["adapters"][0]["subnets"] = ["255.255.255.0"]
    assert records.vm_interfaces(unpaired)[0]["addresses"] is None
    wrong_mask = sample.machine(sample.DB)
    wrong_mask["adapters"][0]["subnets"] = ["255.0.255.0"]
    assert records.vm_interfaces(wrong_mask)[0]["addresses"] is None
    stopped = sample.machine(sample.WEB)
    stopped["state"] = "off"
    assert [i["addresses"] for i in records.vm_interfaces(stopped)] == [None, None]

    twice = sample.machine(sample.WEB)
    twice["adapters"][1]["id"] = twice["adapters"][0]["id"]
    assert records.vm_interfaces(twice) is None

    unknown_disk = sample.machine(sample.WEB)
    unknown_disk["disk_bytes"] = None
    assert "disk_gb" not in records.vm_record(unknown_disk)["values"]


def test_only_a_complete_list_says_which_machines_are_not_there():
    report = sample.report(sample.NODE_1)["hyperv"]
    assert records.sighted(report) == (sorted([sample.WEB, sample.FILES]), True)
    assert records.sighted({**report, "machines": {**report["machines"], "status": "partial"}})[1] is False
    assert records.sighted({**report, "machines": {"status": "failed"}}) == (None, False)
    assert records.sighted({"status": "failed"}) == (None, False)
    # A server without the role runs no machine, and that is known.
    assert records.sighted(sample.without_role()["hyperv"]) == ([], True)


def test_a_server_claims_the_cluster_it_names_or_stands_alone():
    assert records.claimed_cluster(7, sample.report(sample.NODE_1)["hyperv"]) == ("cluster:hv-prod", "hv-prod")
    assert records.claimed_cluster(7, sample.report(sample.LAB)["hyperv"]) == ("host:7", "")
    # A cluster that could not be read is not a server on its own.
    assert records.claimed_cluster(7, {"status": "ok", "cluster": {"status": "failed"}}) is None
    node_2 = {"id": 2, "hostname": f"{sample.NODE_2}.example.com", "ip_address": sample.ADDRESSES[sample.NODE_2]}
    assert records.names_host(sample.report(sample.NODE_1)["hyperv"], node_2)
    assert not records.names_host(sample.report(sample.NODE_1)["hyperv"], {"id": 3, "hostname": "other-01"})
    assert not records.names_host(sample.report(sample.LAB)["hyperv"], node_2)


# ── A single server ──────────────────────────────────────────────────────────


async def test_a_single_server_appears_as_its_own_cluster_with_its_machines():
    host, _, digest = await _server(sample.LAB)
    summary = await _reported(digest, sample.report(sample.LAB))
    assert (summary["clusters_created"], summary["hosts_linked"], summary["created"]) == (1, 1, 1)

    clusters = await _clusters()
    assert list(clusters) == [sample.LAB]
    cluster = clusters[sample.LAB]
    assert cluster["origin"] == "discovered" and cluster["cluster_type_name"] == records.CLUSTER_TYPE
    # Bound by the Hyper-V tables alone: the vSphere and the cloud columns stay empty.
    assert (cluster["source_id"], cluster["source_uid"], cluster["cloud_key"]) == (None, "", "")
    assert await _members(int(cluster["id"])) == {host: sync.HYPERV_SYNC_USER}

    machines = await _machines()
    assert list(machines) == ["build-01"]
    build = machines["build-01"]
    assert (build["cluster_id"], build["status"], build["origin"]) == (cluster["id"], "active", "discovered")
    assert (build["vcpus"], build["memory_mb"], build["disk_gb"]) == (2, 2048, 40)
    assert (build["source_id"], build["source_uid"], build["cloud_resource_uid"]) == (None, "", "")
    assert (build["primary_ip4"], build["primary_ip6"]) == ("", "")
    (interface,) = await db.list_vm_interfaces(int(build["id"]))
    assert interface["mac_address"] == "00:15:5d:00:04:01" and interface["addresses"] == ["198.51.100.21/24"]
    assert await _holder(sample.BUILD) == host

    shown = await endpoints.agent_virtualization(host)
    assert shown["status"] == "ok" and shown["machines"] == {"status": "ok", "total": 1, "running": 1, "complete": True}
    assert [switch["name"] for switch in shown["switches"]["rows"]] == ["External"]
    assert shown["storage"] == {"virtual_disks": 1, "provisioned_bytes": 40 * 2**30}
    assert shown["cluster"]["status"] == "absent" and shown["sync"]["created"] == 1


async def test_a_second_report_with_nothing_new_changes_nothing():
    _, _, digest = await _server(sample.LAB)
    await _reported(digest, sample.report(sample.LAB))
    before = (await _clusters(), await _machines(), await db.list_cluster_host_links())
    summary = await _reported(digest, sample.report(sample.LAB))
    assert {key: count for key, count in summary.items() if count} == {"unchanged": 1}
    assert (await _clusters(), await _machines(), await db.list_cluster_host_links()) == before


# ── A cluster ────────────────────────────────────────────────────────────────


async def test_a_cluster_whose_nodes_all_report_shows_each_machine_once():
    (one, _, _), (two, _, _) = await _cluster_nodes()
    clusters = await _clusters()
    assert list(clusters) == [sample.CLUSTER]
    cluster_id = int(clusters[sample.CLUSTER]["id"])
    assert await _members(cluster_id) == {one: sync.HYPERV_SYNC_USER, two: sync.HYPERV_SYNC_USER}
    machines = await _machines()
    assert sorted(machines) == ["db-01", "files-01", "web-01"]
    assert {v["cluster_id"] for v in machines.values()} == {cluster_id}
    assert (await _holder(sample.WEB), await _holder(sample.DB)) == (one, two)


async def test_a_member_a_person_removed_is_not_put_back():
    (one, _, digest), _ = await _cluster_nodes()
    cluster_id = int((await _clusters())[sample.CLUSTER]["id"])
    assert await db.remove_cluster_host(cluster_id, one)
    summary = await _reported(digest, sample.report(sample.NODE_1))
    assert summary["hosts_linked"] == 0 and one not in await _members(cluster_id)


async def test_a_server_cannot_name_itself_into_a_cluster_whose_nodes_do_not_name_it():
    await _cluster_nodes()
    intruder, _, digest = await _server("hv-other-01")
    claim = sample.report(sample.NODE_1, machines=())
    claim["hyperv"]["cluster"]["nodes"].append({"name": "HV-OTHER-01", "state": "up"})
    summary = await _reported(digest, claim)
    assert summary["unconfirmed_cluster"] == 1
    clusters = await _clusters()
    assert sorted(clusters) == ["hv-other-01", sample.CLUSTER]
    assert intruder not in await _members(int(clusters[sample.CLUSTER]["id"]))
    assert await _members(int(clusters["hv-other-01"]["id"])) == {intruder: sync.HYPERV_SYNC_USER}


# ── A move ───────────────────────────────────────────────────────────────────


async def test_a_machine_that_moves_stays_one_record_when_the_destination_reports_first():
    (one, _, digest_1), (two, _, digest_2) = await _cluster_nodes()
    web_id = (await _machines())["web-01"]["id"]

    # The destination lists it while the last word of the source still does: nothing changes.
    arriving = await _reported(digest_2, sample.report(sample.NODE_2, machines=(sample.DB, sample.WEB)))
    assert (arriving["held"], arriving["created"], arriving["moved"]) == (1, 0, 0)
    assert sorted(await _machines()) == ["db-01", "files-01", "web-01"] and await _holder(sample.WEB) == one

    # The source read its machines in full and no longer lists it: it is the destination's now.
    leaving = await _reported(digest_1, sample.report(sample.NODE_1, machines=(sample.FILES,)))
    assert (leaving["moved"], leaving["offline"]) == (1, 0)
    machines = await _machines()
    assert sorted(machines) == ["db-01", "files-01", "web-01"]
    assert (machines["web-01"]["id"], machines["web-01"]["status"]) == (web_id, "active")
    assert await _holder(sample.WEB) == two

    # A late word of the old server cannot take it back or switch it off.
    late = sample.report(sample.NODE_1)
    late["hyperv"]["machines"]["rows"][0]["state"] = "off"
    assert (await _reported(digest_1, late))["held"] == 1
    assert (await _machines())["web-01"]["status"] == "active" and await _holder(sample.WEB) == two


async def test_a_machine_that_moves_stays_one_record_when_the_source_reports_first():
    (_, _, digest_1), (two, _, digest_2) = await _cluster_nodes()
    web_id = (await _machines())["web-01"]["id"]

    # Nobody lists it for a moment: that is not an outage.
    leaving = await _reported(digest_1, sample.report(sample.NODE_1, machines=(sample.FILES,)))
    assert (leaving["offline"], leaving["moved"]) == (0, 0)
    assert (await _machines())["web-01"]["status"] == "active"

    arriving = await _reported(digest_2, sample.report(sample.NODE_2, machines=(sample.DB, sample.WEB)))
    assert (arriving["moved"], arriving["created"]) == (1, 0)
    machines = await _machines()
    assert sorted(machines) == ["db-01", "files-01", "web-01"] and machines["web-01"]["id"] == web_id
    assert await _holder(sample.WEB) == two


async def test_a_machine_that_moves_to_a_server_on_its_own_changes_cluster_and_stays_one_record():
    (_, _, digest_1), _ = await _cluster_nodes()
    lab, _, digest_lab = await _server(sample.LAB)
    await _reported(digest_lab, sample.report(sample.LAB))
    web_id = (await _machines())["web-01"]["id"]

    await _reported(digest_lab, sample.report(sample.LAB, machines=(sample.BUILD, sample.WEB)))
    await _reported(digest_1, sample.report(sample.NODE_1, machines=(sample.FILES,)))
    web = (await _machines())["web-01"]
    assert (web["id"], web["cluster_name"]) == (web_id, sample.LAB) and await _holder(sample.WEB) == lab
    assert len(await _machines()) == 4


async def test_a_holder_that_went_silent_keeps_its_machine_until_its_cluster_has_it_down():
    (one, _, _), (two, _, digest_2) = await _cluster_nodes()
    takeover = sample.report(sample.NODE_2, machines=(sample.DB, sample.WEB))

    # The first node says nothing more. Its last word still lists the machine.
    assert (await _reported(digest_2, takeover))["held"] == 1
    assert await _holder(sample.WEB) == one

    # The cluster has the first node down: it cannot say so itself.
    takeover["hyperv"]["cluster"]["nodes"][0]["state"] = "down"
    assert (await _reported(digest_2, takeover))["moved"] == 1
    assert await _holder(sample.WEB) == two and len(await _machines()) == 3


@pytest.mark.parametrize("source", [sample.NODE_1, sample.LAB])
async def test_a_fresh_complete_report_takes_a_machine_from_a_stale_holder(source):
    holder, _, digest = await _server(source)
    destination, _, incoming = await _server(sample.NODE_2)
    await _reported(digest, sample.report(source, machines=(sample.WEB,)))
    web = (await _machines())["web-01"]
    claim = sample.report(sample.NODE_2, machines=(sample.WEB,))
    claim["hyperv"]["machines"]["rows"][0]["state"] = "off"

    # The cluster still reports both nodes up. A brief gap is not a move.
    await _aged(holder, protocol.VIRTUALIZATION_INTERVAL)
    assert (await _reported(incoming, claim))["held"] == 1
    assert await _holder(sample.WEB) == holder
    assert (await _machines())["web-01"]["status"] == "active"

    await _aged(holder, protocol.VIRTUALIZATION_STALE_SECONDS + 60)
    summary = await _reported(incoming, claim)
    assert (summary["moved"], summary["created"], summary["held"]) == (1, 0, 0)
    assert await _holder(sample.WEB) == destination
    moved = (await _machines())["web-01"]
    assert (moved["id"], moved["cluster_name"], moved["status"]) == (web["id"], sample.CLUSTER, "offline")


async def test_an_old_or_partial_report_cannot_take_a_machine_from_a_stale_holder():
    (one, _, _), (two, _, digest) = await _cluster_nodes()
    claim = sample.report(sample.NODE_2, machines=(sample.DB, sample.WEB))
    await _reported(digest, claim)
    await _aged(one, protocol.VIRTUALIZATION_STALE_SECONDS + 120)
    await _aged(two, protocol.VIRTUALIZATION_STALE_SECONDS + 60)
    assert (await sync.sync_hyperv_host(two))["held"] == 1

    claim["hyperv"]["machines"]["status"] = "partial"
    assert (await _reported(digest, claim))["held"] == 1
    assert await _holder(sample.WEB) == one


async def test_a_server_outside_the_cluster_is_not_believed_that_a_node_is_down():
    (one, _, _), _ = await _cluster_nodes()
    _, _, digest = await _server("hv-other-01")
    claim = sample.report(sample.NODE_1, machines=(sample.WEB,))
    claim["hyperv"]["cluster"]["nodes"] = [
        {"name": sample.NODE_1.upper(), "state": "down"},
        {"name": "HV-OTHER-01", "state": "up"},
    ]
    summary = await _reported(digest, claim)
    assert (summary["held"], summary["moved"], summary["created"]) == (1, 0, 0)
    assert await _holder(sample.WEB) == one and len(await _machines()) == 3


async def test_a_copy_on_two_servers_is_one_record_that_stays_with_its_holder():
    (one, _, digest_1), (_, _, digest_2) = await _cluster_nodes()
    both = sample.report(sample.NODE_2, machines=(sample.DB, sample.WEB))
    for _ in range(3):
        assert (await _reported(digest_2, both))["held"] == 1
        assert (await _reported(digest_1, sample.report(sample.NODE_1)))["held"] == 0
    assert sorted(await _machines()) == ["db-01", "files-01", "web-01"] and await _holder(sample.WEB) == one


# ── A stopped machine, a machine that is gone, a read that failed ────────────


async def test_a_stopped_machine_is_offline_and_keeps_its_place_and_its_addresses():
    (one, _, digest), _ = await _cluster_nodes()
    machines = await _machines()
    # files-01 was off from the first report on: it is listed, once, in its cluster.
    assert (machines["files-01"]["status"], machines["files-01"]["cluster_name"]) == ("offline", sample.CLUSTER)

    stopped = sample.report(sample.NODE_1)
    stopped["hyperv"]["machines"]["rows"][0]["state"] = "off"
    for adapter in stopped["hyperv"]["machines"]["rows"][0]["adapters"]:
        adapter.pop("ip_addresses", None)
        adapter.pop("subnets", None)
    summary = await _reported(digest, stopped)
    assert (summary["updated"], summary["offline"]) == (1, 0)
    web = (await _machines())["web-01"]
    assert (web["status"], web["id"]) == ("offline", machines["web-01"]["id"])
    assert await _holder(sample.WEB) == one
    # Its guest reports nothing while it is off: the addresses it had stay.
    addresses = [sorted(i["addresses"]) for i in await db.list_vm_interfaces(int(web["id"]))]
    assert ["192.0.2.121/24", "2001:db8:20::121/64"] in addresses

    # Between two states it keeps the status it had; started again it is active.
    starting = copy.deepcopy(stopped)
    starting["hyperv"]["machines"]["rows"][0]["state"] = "other"
    assert (await _reported(digest, starting))["unchanged"] == 2
    assert (await _reported(digest, sample.report(sample.NODE_1)))["updated"] == 1
    assert (await _machines())["web-01"]["status"] == "active"


async def test_a_machine_that_is_gone_is_set_offline_after_three_complete_reads_and_never_deleted():
    _, (_, _, digest) = await _cluster_nodes()
    without = sample.report(sample.NODE_2, machines=())
    for _ in range(protocol.VIRTUALIZATION_MISSES - 1):
        assert (await _reported(digest, without))["offline"] == 0
    assert (await _machines())["db-01"]["status"] == "active"
    assert (await _reported(digest, without))["offline"] == 1
    assert (await _machines())["db-01"]["status"] == "offline"
    # Listed again, it is the same record, active.
    assert (await _reported(digest, sample.report(sample.NODE_2)))["updated"] == 1
    assert (await _machines())["db-01"]["status"] == "active"


async def test_a_read_that_failed_or_was_cut_short_proves_no_machine_gone():
    (_, _, digest_1), (two, _, digest_2) = await _cluster_nodes()
    before = await _machines()
    failed = _with(sample.report(sample.NODE_2), machines={"status": "failed"})
    cut = sample.report(sample.NODE_2, machines=())
    cut["hyperv"]["machines"]["status"] = "partial"
    unread = {**sample.without_role(), "hyperv": {"status": "failed"}}
    for report in (failed, cut, unread) * protocol.VIRTUALIZATION_MISSES:
        summary = await _reported(digest_2, report)
        assert (summary["offline"], summary["moved"]) == (0, 0)
    assert await _machines() == before and await _holder(sample.DB) == two
    # Nor does it let another server take the machine: the holder never said it let go.
    claim = await _reported(digest_1, sample.report(sample.NODE_1, machines=(sample.WEB, sample.FILES, sample.DB)))
    assert claim["held"] == 1
    shown = await endpoints.agent_virtualization(two)
    assert shown["status"] == "failed" and shown["machines"]["total"] is None


async def test_two_rows_with_one_identity_are_not_written_and_not_gone():
    (_, _, digest), _ = await _cluster_nodes()
    doubled = sample.report(sample.NODE_1)
    doubled["hyperv"]["machines"]["rows"].append({**sample.machine(sample.WEB), "name": "web-copy"})
    summary = await _reported(digest, doubled)
    assert (summary["skipped"], summary["offline"], summary["created"]) == (2, 0, 0)
    assert sorted(await _machines()) == ["db-01", "files-01", "web-01"]


# ── A server without the role ────────────────────────────────────────────────


async def test_a_server_without_the_role_gets_no_cluster_and_no_machine():
    host, _, digest = await _server("files-01")
    summary = await _reported(digest, sample.without_role())
    assert not any(summary.values())
    assert await _clusters() == {} and await _machines() == {} and await db.list_cluster_host_links() == []
    shown = await endpoints.agent_virtualization(host)
    assert (shown["status"], shown["switches"], shown["cluster"]) == ("absent", None, None)
    # A server that never sent such a report shows none.
    other, _, _ = await _server("print-01")
    assert await endpoints.agent_virtualization(other) is None


async def test_a_server_that_lost_the_role_keeps_its_cluster_and_its_machines_go_offline():
    host, _, digest = await _server(sample.LAB)
    await _reported(digest, sample.report(sample.LAB))
    for _ in range(protocol.VIRTUALIZATION_MISSES):
        await _reported(digest, sample.without_role())
    assert list(await _clusters()) == [sample.LAB]
    assert (await _machines())["build-01"]["status"] == "offline"
    assert host in await _members(int((await _clusters())[sample.LAB]["id"]))


# ── The rules of the records ─────────────────────────────────────────────────


async def test_a_machine_a_person_edited_keeps_its_values_and_is_still_followed():
    (_, _, digest_1), (two, _, digest_2) = await _cluster_nodes()
    web = (await _machines())["web-01"]
    await db.update_virtual_machine(int(web["id"]), {"origin": "manual", "vcpus": 16, "status": "planned"}, "alex")

    changed = sample.report(sample.NODE_1)
    changed["hyperv"]["machines"]["rows"][0].update(vcpus=2, state="off")
    assert (await _reported(digest_1, changed))["kept_manual"] == 1
    kept = (await _machines())["web-01"]
    assert (kept["vcpus"], kept["status"], kept["origin"]) == (16, "planned", "manual")

    # It moves: the record is neither doubled nor rewritten, and the new server holds it.
    await _reported(digest_2, sample.report(sample.NODE_2, machines=(sample.DB, sample.WEB)))
    await _reported(digest_1, sample.report(sample.NODE_1, machines=(sample.FILES,)))
    after = await _machines()
    assert len(after) == 3 and (after["web-01"]["vcpus"], after["web-01"]["status"]) == (16, "planned")
    assert await _holder(sample.WEB) == two


async def test_a_cluster_a_person_renamed_is_found_again_and_left_alone():
    (_, _, digest), _ = await _cluster_nodes()
    cluster = (await _clusters())[sample.CLUSTER]
    await db.update_cluster(int(cluster["id"]), {"name": "Production", "description": "Ours"}, "alex")
    summary = await _reported(digest, sample.report(sample.NODE_1))
    assert summary["clusters_created"] == 0
    assert {name: c["description"] for name, c in (await _clusters()).items()} == {"Production": "Ours"}


async def test_a_name_a_person_already_uses_is_told_apart_not_taken_over():
    type_id = int((await db.create_cluster_type(name="Manual", description="", user="alex"))["id"])
    mine = await db.create_cluster({"name": sample.CLUSTER, "cluster_type_id": type_id}, user="alex")
    await _cluster_nodes()
    clusters = await _clusters()
    assert sorted(clusters) == [sample.CLUSTER, f"{sample.CLUSTER} (Hyper-V)"]
    assert clusters[sample.CLUSTER]["id"] == mine["id"] and clusters[sample.CLUSTER]["vm_count"] == 0
    assert clusters[f"{sample.CLUSTER} (Hyper-V)"]["vm_count"] == 3


# ── The route ────────────────────────────────────────────────────────────────


def _post(client: TestClient, token: str, report: dict) -> int:
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    return client.post(protocol.REPORT_PATH, content=json.dumps(report).encode(), headers=headers).status_code


async def test_a_report_is_stored_at_once_and_synced_by_the_next_pass_also_after_a_restart():
    import netcontrol.app as app_module

    host, token, _ = await _server(sample.LAB)
    client = TestClient(app_module.app, base_url="https://testserver")
    assert _post(client, token, sample.report(sample.LAB)) == 204
    # Stored, not yet mirrored: the report waits, whatever happens to the process meanwhile.
    assert await _machines() == {} and await store.pending() == [host]
    # It is no check-in and replaces neither a health nor a posture report.
    detail = await agents.detail(host)
    assert (detail["last_seen_at"], detail["health"], detail["posture"]) == (None, None, None)

    assert await sync.sync_pending() == 1
    assert list(await _machines()) == ["build-01"] and await store.pending() == []
    assert await sync.sync_pending() == 0

    # The next one within a minute is refused and changes nothing; a wrong one is no report.
    assert _post(client, token, sample.report(sample.LAB, machines=())) == 429
    assert _post(client, token, {**sample.report(sample.LAB), "host_id": 1}) == 422
    assert _post(client, "plx_srv_" + "a" * 43, sample.report(sample.LAB)) == 401
    assert await store.pending() == [] and (await _machines())["build-01"]["status"] == "active"


async def test_a_revoked_agent_no_longer_reports_and_its_machines_are_kept_offline():
    (one, token, digest_1), (two, _, digest_2) = await _cluster_nodes()
    assert await agents.revoke(one)
    assert await sync.retire_unreported_machines() == 1  # web-01; files-01 was offline already
    machines = await _machines()
    assert sorted(machines) == ["db-01", "files-01", "web-01"]
    assert (machines["web-01"]["status"], machines["db-01"]["status"]) == ("offline", "active")
    assert await endpoints.agent_virtualization(one) is None
    assert await store.ingest(digest_1, sample.report(sample.NODE_1), [sample.WEB], True, 0) is None

    # The other node lists it: nobody holds it in place any more, so it is that node's.
    summary = await _reported(digest_2, sample.report(sample.NODE_2, machines=(sample.DB, sample.WEB)))
    assert summary["moved"] == 1 and await _holder(sample.WEB) == two
    assert (await _machines())["web-01"]["status"] == "active"


async def test_a_listing_that_is_too_old_does_not_take_a_machine_over():
    (_, _, digest_1), (two, _, digest_2) = await _cluster_nodes()
    await _reported(digest_2, sample.report(sample.NODE_2, machines=(sample.DB, sample.WEB)))
    await _aged(two, protocol.VIRTUALIZATION_STALE_SECONDS + 60)
    summary = await _reported(digest_1, sample.report(sample.NODE_1, machines=(sample.FILES,)))
    assert (summary["moved"], summary["offline"]) == (0, 0)
    assert (await _machines())["web-01"]["status"] == "active"
