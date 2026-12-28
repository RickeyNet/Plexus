"""The likely outage cause on the host down alert of an inventory host
(``netcontrol.host_outage_cause``, ``netcontrol.inventory_sites``). Invented
sites, circuits and hosts.
"""

from __future__ import annotations

import json

import netcontrol.routes.state as state
import pytest
import routes.database as db_module
from netcontrol.routes import monitoring
from netcontrol.routes.monitoring import _track_availability_from_poll

_ISP = "Example Cable"


@pytest.fixture
def sweep(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 15)


async def _poll(host_id: int, status: str) -> None:
    poll_id = await db_module.create_monitoring_poll(host_id, poll_status=status)
    await _track_availability_from_poll({"host_id": host_id, "poll_status": status, "if_details": []}, poll_id)


async def _fail(*host_ids: int) -> None:
    for _ in range(2):
        for host_id in host_ids:
            await _poll(host_id, "error")


async def _host(group: int, name: str, octet: int) -> int:
    host_id = await db_module.add_host(group, name, f"192.0.2.{octet}", address_confirmed=True)
    await _poll(host_id, "ok")
    return host_id


async def _site(name: str, lat: float, *host_ids: int) -> int:
    site = await db_module.create_geo_site(name, lat=lat, lng=-75.0)
    floor = await db_module.create_geo_floor(site["id"], "1")
    for host_id in host_ids:
        await db_module.upsert_geo_placement(floor["id"], host_id, 0.5, 0.5)
    return site["id"]


class _Circuits:
    """Circuits of one provider, each ending on a host at its site."""

    async def create(self) -> _Circuits:
        self.provider = (await db_module.create_circuit_provider({"name": _ISP}))["id"]
        self.type = (await db_module.create_circuit_type({"name": "Internet"}))["id"]
        return self

    async def add(self, cid: str, site_id: int, host_id: int | None) -> None:
        circuit = await db_module.create_circuit(
            {"cid": cid, "provider_id": self.provider, "circuit_type_id": self.type, "status": "active"}
        )
        await db_module.create_circuit_termination(
            circuit["id"], "A", {"site_id": site_id, "host_id": host_id, "interface_name": "Gi0/0"}
        )


async def _causes() -> dict[int, dict | None]:
    """The stored cause of each open host down or unreachable alert."""
    return {
        a["host_id"]: json.loads(a["outage_cause"]) if a["outage_cause"] else None
        for a in await db_module.get_monitoring_alerts(acknowledged=False)
        if a["metric"] in ("host_down", "host_unreachable")
    }


async def _four_sites(group: int) -> list[int]:
    """One router at each of three neighbouring sites and at one far away,
    each with a circuit of the same ISP."""
    circuits = await _Circuits().create()
    hosts = []
    for number, lat in enumerate((40.0, 40.05, 40.1, 45.0), start=1):
        host_id = await _host(group, f"site{number}-rtr-01", number)
        await circuits.add(f"C-{number}", await _site(f"Site {number}", lat, host_id), host_id)
        hosts.append(host_id)
    return hosts


async def test_isp_down_at_neighboring_sites(sweep):
    await db_module.init_db()
    hosts = await _four_sites(await db_module.create_group("outage-regional"))
    await _fail(*hosts[:3])
    await monitoring._evaluate_host_reachability([])

    causes = await _causes()
    assert set(causes) == set(hosts[:3])
    for cause in causes.values():
        assert cause["cause"] == "regional_isp_outage"
        assert (cause["regional"]["isp"], cause["regional"]["affected"], cause["regional"]["comparable"]) == (
            _ISP,
            3,
            3,
        )


async def test_sites_that_go_down_later_update_the_open_alerts(sweep):
    await db_module.init_db()
    hosts = await _four_sites(await db_module.create_group("outage-joins"))
    await _fail(hosts[0])
    await monitoring._evaluate_host_reachability([])
    assert (await _causes())[hosts[0]]["cause"] == "unknown"

    await _fail(*hosts[1:3])
    await monitoring._evaluate_host_reachability([])
    assert {c["cause"] for c in (await _causes()).values()} == {"regional_isp_outage"}


async def test_host_without_a_site_gets_no_cause(sweep):
    await db_module.init_db()
    host_id = await _host(await db_module.create_group("outage-no-site"), "loose-sw-01", 11)
    await _fail(host_id)
    await monitoring._evaluate_host_reachability([])
    assert await _causes() == {host_id: None}


async def test_host_behind_another_gets_no_cause(sweep):
    await db_module.init_db()
    group = await db_module.create_group("outage-behind")
    router = await _host(group, "branch-rtr-01", 21)
    switch = await _host(group, "branch-sw-01", 22)
    await db_module.set_host_dependencies(switch, [router])
    circuits = await _Circuits().create()
    await circuits.add("C-21", await _site("Branch", 40.0, router, switch), router)
    await _fail(router, switch)
    await monitoring._evaluate_host_reachability([])

    causes = await _causes()
    assert causes[switch] is None
    assert causes[router]["cause"] == "unknown"


async def test_a_site_that_still_has_a_host_up_gets_no_cause(sweep):
    await db_module.init_db()
    group = await db_module.create_group("outage-partial")
    one = await _host(group, "hq-sw-01", 31)
    two = await _host(group, "hq-sw-02", 32)
    await _site("Headquarters", 40.0, one, two)
    await _fail(one)
    await monitoring._evaluate_host_reachability([])
    assert await _causes() == {one: None}


async def test_a_host_with_only_its_site_set_gets_the_cause(sweep):
    await db_module.init_db()
    group = await db_module.create_group("outage-own-site")
    circuits = await _Circuits().create()
    hosts = []
    for number, lat in enumerate((40.0, 40.05, 40.1, 45.0), start=1):
        host_id = await _host(group, f"own{number}-rtr-01", 40 + number)
        site = (await db_module.create_geo_site(f"Own {number}", lat=lat, lng=-75.0))["id"]
        await db_module.set_host_device_fields(host_id, {"site_id": site})
        # The circuit names the site only, no host.
        await circuits.add(f"C-4{number}", site, None)
        hosts.append(host_id)
    await _fail(*hosts[:3])
    await monitoring._evaluate_host_reachability([])
    assert {c["cause"] for c in (await _causes()).values()} == {"regional_isp_outage"}


async def test_an_unpinned_host_of_the_site_that_answers_keeps_it_up(sweep):
    await db_module.init_db()
    group = await db_module.create_group("outage-unpinned")
    pinned = await _host(group, "depot-sw-01", 51)
    unpinned = await _host(group, "depot-sw-02", 52)
    site = await _site("Depot", 40.0, pinned)
    await db_module.set_host_device_fields(unpinned, {"site_id": site})
    await _fail(pinned)
    await monitoring._evaluate_host_reachability([])
    assert await _causes() == {pinned: None}


async def test_a_long_dead_host_does_not_hide_the_time_of_the_loss(sweep):
    await db_module.init_db()
    group = await db_module.create_group("outage-long-dead")
    hosts = await _four_sites(group)
    # Down with no poll that worked, as after its polls were deleted.
    dead = await db_module.add_host(group, "site1-old-01", "192.0.2.61", address_confirmed=True)
    site = (await db_module.get_host(hosts[0]))["site_id"]
    await db_module.set_host_device_fields(dead, {"site_id": site})
    await _fail(dead)
    await _fail(*hosts[:3])
    await monitoring._evaluate_host_reachability([])

    causes = await _causes()
    assert [causes[h]["cause"] for h in hosts[:3]] == ["regional_isp_outage"] * 3
