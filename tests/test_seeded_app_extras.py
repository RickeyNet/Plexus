"""The extra per-device rows of ``.claude/skills/verify-plexus/seeded_app.py`` (its ``extras`` step)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import routes.database as db

SCRIPT = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "verify-plexus" / "seeded_app.py"
_spec = importlib.util.spec_from_file_location("seeded_app", SCRIPT)
assert _spec is not None and _spec.loader is not None
seeded = importlib.util.module_from_spec(_spec)
sys.modules["seeded_app"] = seeded
_spec.loader.exec_module(seeded)


async def _two_devices() -> None:
    group_id = await db.create_group("Invented group")
    for name, ip, kind in (
        ("inv-rtr-1", "192.0.2.11", "cisco_xe"),
        ("inv-sw-1", "192.0.2.12", "cisco_ios"),
        ("inv-ping-1", "192.0.2.13", "icmp_only"),
    ):
        await db.add_host(group_id, name, ip, kind)


@pytest.mark.asyncio
async def test_extras_give_two_devices_routes_hardware_backups_drift_and_compliance():
    from netcontrol import route_monitor

    await _two_devices()
    assert (await seeded.add_extras())["hosts"] == ["inv-rtr-1", "inv-sw-1"]  # not the ping-only device
    by_name = {h["hostname"]: h for h in await db.get_all_hosts()}
    for name in ("inv-rtr-1", "inv-sw-1"):
        host = by_name[name]
        hid = host["id"]
        snapshot = await db.get_latest_route_snapshot(hid)
        table = route_monitor.read_table(snapshot["routes_text"], host["device_type"])
        assert table is not None and table.complete
        assert len(await db.list_host_hardware(hid)) == 3
        assert len(await db.get_config_backups(host_id=hid)) == 2
        assert len(await db.get_config_drift_events(host_id=hid)) == 1
        results = await db.get_compliance_scan_results(host_id=hid)
        assert len(results) == 1 and results[0]["failed_rules"] == 1
    assert (await db.get_host_vendor_status(by_name["inv-rtr-1"]["id"]))["kind"] == "apc_ups"
    assert (await db.get_host_vendor_status(by_name["inv-sw-1"]["id"]))["kind"] == "synology_dsm"
    assert await db.get_host_vendor_status(by_name["inv-ping-1"]["id"]) is None
    assert len(await db.get_compliance_assignments()) == 1


@pytest.mark.asyncio
async def test_extras_refuse_a_second_run_and_a_database_without_devices():
    with pytest.raises(seeded.Refused, match="fewer than two"):
        await seeded.add_extras()
    await _two_devices()
    await seeded.add_extras()
    with pytest.raises(seeded.Refused, match="already"):
        await seeded.add_extras()
    assert len(await db.get_compliance_profiles()) == 1


@pytest.mark.asyncio
async def test_extras_fill_the_ipam_software_sync_changes_delegator_and_lab_pages():
    from routes.db import sync as sync_db

    await _two_devices()
    assert (await seeded.add_extras())["pages"] == seeded.PAGE_ROWS
    assert len(await db.list_dhcp_pools()) == 1
    subnets = {p["subnet"] for p in await db.list_ipam_known_subnets(None)}
    assert {"198.51.100.0/24", "203.0.113.0/24"} <= subnets
    from netcontrol.routes.software import refresh_software

    await refresh_software(notify=False)  # the app's own refresh must keep the row and its match
    versions = await db.list_software_versions()
    assert len(versions) == 1
    assert versions[0]["name"] == "inv-rtr-1"  # the first routed host, as new-ui.md says
    assert len(await db.list_software_alerts(include_resolved=False)) == 1
    assert len(await sync_db.list_jobs()) == 1
    assert len(await db.get_deployments()) == 1
    assert len(await db.get_risk_analyses()) == 1
    assert len(await db.get_all_jobs()) == 1
    environments = await db.list_lab_environments(is_admin=True)
    assert len(environments) == 1
    assert len(await db.list_lab_devices(environments[0]["id"])) == 1
