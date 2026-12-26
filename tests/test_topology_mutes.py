"""Tests for the mutes of topology (API-collected) entities.

Covers, with no network access: the ``topology_mutes`` CRUD (upsert on the
unique key, list, get, delete; several at once, in one transaction) and
``TopologyMuteIndex`` matching (an entity mute, a device mute covering its
uplinks and tunnels, a site mute covering every entity at the site and the
edges whose far end is there, scoping to one source).

All names, serials and sites are invented.
"""

from __future__ import annotations

import asyncpg
import pytest
import routes.database as db_module

DEVICE = {
    "entity_type": "device",
    "entity_id": "d:Q2XX-AAAA-0001",
    "name": "Branch-12 MX",
    "state": "down",
    "site": "Branch-12",
}
UPLINK = {
    "entity_type": "uplink",
    "entity_id": "uplink:w1>d:Q2XX-AAAA-0001:wan1",
    "name": "Branch-12 MX wan1",
    "state": "down",
    "site": "Branch-12",
    "meta": {"kind": "uplink", "a": "w1", "b": "d:Q2XX-AAAA-0001"},
}
HUB = {"entity_type": "device", "entity_id": "d:Q2XX-AAAA-0002", "name": "Hub MX", "state": "up", "site": "Hub"}
TUNNEL = {
    "entity_type": "tunnel",
    "entity_id": "vpn:d:Q2XX-AAAA-0002>d:Q2XX-AAAA-0001",
    "name": "Hub MX - Branch-12 MX",
    "state": "down",
    "site": "Hub",
    "meta": {"kind": "vpn", "a": "d:Q2XX-AAAA-0002", "b": "d:Q2XX-AAAA-0001"},
}


def _as(entity: dict, provider: str = "meraki", org_ref: int = 7) -> dict:
    return {"provider": provider, "org_ref": org_ref, "meta": {}, **entity}


async def _seed() -> None:
    await db_module.apply_topology_entity_states("meraki", 7, [DEVICE, UPLINK, HUB, TUNNEL], org_name="Example Org")


async def _mute_device(reason: str = "not installed") -> dict:
    return await db_module.create_topology_mute(
        "meraki", 7, "entity", entity_type="device", entity_id=DEVICE["entity_id"], reason=reason, created_by="admin"
    )


async def test_entity_mute_matches_only_that_entity():
    await _seed()
    mute = await _mute_device()
    index = await db_module.load_topology_mute_index()
    assert index.match(_as(DEVICE))["id"] == mute["id"]
    assert index.match(_as(HUB)) is None


async def test_device_mute_covers_its_uplinks_and_tunnels():
    await _seed()
    mute = await _mute_device()
    index = await db_module.load_topology_mute_index("meraki", 7)
    assert index.match(_as(UPLINK))["id"] == mute["id"]
    assert index.match(_as(TUNNEL))["id"] == mute["id"]


async def test_site_mute_covers_every_entity_at_site():
    await _seed()
    mute = await db_module.create_topology_mute("meraki", 7, "site", site="Branch-12", reason="r", created_by="admin")
    index = await db_module.load_topology_mute_index()
    assert index.match(_as(DEVICE))["id"] == mute["id"]
    assert index.match(_as(UPLINK))["id"] == mute["id"]
    assert index.match(_as(HUB)) is None
    assert index.match_site("meraki", 7, "Branch-12")["id"] == mute["id"]
    assert index.match_site("meraki", 7, "Hub") is None


async def test_site_mute_covers_edge_with_far_end_at_site():
    await _seed()
    mute = await db_module.create_topology_mute("meraki", 7, "site", site="Branch-12", reason="r", created_by="admin")
    index = await db_module.load_topology_mute_index()
    # The tunnel is stored under the hub's site; its branch end is muted.
    assert TUNNEL["site"] == "Hub"
    assert index.match(_as(TUNNEL))["id"] == mute["id"]
    # A state row as read from the database (meta as JSON text) matches too.
    (row,) = [r for r in await db_module.list_topology_entity_states("meraki", 7, "tunnel")]
    stored = {**row, "meta_json": '{"a": "d:Q2XX-AAAA-0002", "b": "d:Q2XX-AAAA-0001"}'}
    stored.pop("meta")
    assert index.match(stored)["id"] == mute["id"]


async def test_mute_is_scoped_to_its_source():
    await _seed()
    await _mute_device()
    await db_module.create_topology_mute("meraki", 7, "site", site="Branch-12", reason="r", created_by="admin")
    index = await db_module.load_topology_mute_index()
    assert index.match(_as(DEVICE, org_ref=8)) is None
    assert index.match(_as(DEVICE, provider="cato")) is None
    assert index.match(_as(UPLINK, org_ref=8)) is None
    assert index.match_site("cato", 7, "Branch-12") is None


async def test_duplicate_mute_updates_reason():
    await _seed()
    first = await _mute_device("first")
    second = await db_module.create_topology_mute(
        "meraki", 7, "entity", entity_type="device", entity_id=DEVICE["entity_id"], reason="second", created_by="ops"
    )
    assert second["id"] == first["id"] and second["created_at"] == first["created_at"]
    assert second["reason"] == "second" and second["created_by"] == "ops"
    listed = await db_module.list_topology_mutes()
    assert [(m["id"], m["reason"]) for m in listed] == [(first["id"], "second")]
    assert await db_module.list_topology_mutes("meraki", 7) == listed
    assert await db_module.list_topology_mutes("cato") == []


async def test_delete_mute():
    await _seed()
    mute = await _mute_device()
    assert (await db_module.get_topology_mute(mute["id"]))["scope"] == "entity"
    assert await db_module.delete_topology_mute(mute["id"]) is True
    assert await db_module.delete_topology_mute(mute["id"]) is False
    assert await db_module.get_topology_mute(mute["id"]) is None


def _target(scope: str = "entity", provider: str = "meraki", org_ref: int = 7, **fields) -> dict:
    return {"provider": provider, "org_ref": org_ref, "scope": scope, **fields}


async def test_create_several_mutes_dedupes_and_updates_existing():
    await _seed()
    first = await _mute_device("first")
    tunnel = _target(entity_type="tunnel", entity_id=TUNNEL["entity_id"])
    mutes = await db_module.create_topology_mutes(
        [
            tunnel,
            _target(entity_type="device", entity_id=DEVICE["entity_id"], site="ignored for an entity"),
            _target("site", site="Hub", entity_id="ignored for a site"),
            tunnel,
            _target(provider="cato", org_ref=3, entity_type="site", entity_id="s1"),
        ],
        reason="bulk",
        created_by="ops",
    )
    assert [(m["provider"], m["scope"], m["entity_id"], m["site"]) for m in mutes] == [
        ("meraki", "entity", TUNNEL["entity_id"], ""),
        ("meraki", "entity", DEVICE["entity_id"], ""),
        ("meraki", "site", "", "Hub"),
        ("cato", "entity", "s1", ""),
    ]
    assert mutes[1]["id"] == first["id"] and mutes[1]["created_at"] == first["created_at"]
    assert {(m["reason"], m["created_by"]) for m in mutes} == {("bulk", "ops")}
    assert len(await db_module.list_topology_mutes()) == 4
    assert await db_module.create_topology_mutes([], reason="r", created_by="a") == []


async def test_create_several_mutes_stores_none_when_one_fails():
    await _seed()
    with pytest.raises(ValueError):
        await db_module.create_topology_mutes(
            [_target(entity_type="device", entity_id=DEVICE["entity_id"]), _target("org")],
            reason="r",
            created_by="a",
        )
    # The database refuses the last one (org_ref beyond its integer column).
    with pytest.raises(asyncpg.DataError, match="int32"):
        await db_module.create_topology_mutes(
            [_target(entity_type="device", entity_id=DEVICE["entity_id"]), _target("site", org_ref=2**31, site="Hub")],
            reason="r",
            created_by="a",
        )
    assert await db_module.list_topology_mutes() == []


async def test_list_and_delete_several_mutes_by_id():
    await _seed()
    device = await _mute_device()
    site = await db_module.create_topology_mute("meraki", 7, "site", site="Hub", reason="r", created_by="a")
    listed = await db_module.list_topology_mutes(ids=[site["id"], 999999, device["id"], site["id"]])
    assert [m["id"] for m in listed] == [device["id"], site["id"]]
    assert await db_module.list_topology_mutes(ids=[]) == []
    assert await db_module.list_topology_mutes("cato", ids=[device["id"]]) == []
    deleted = await db_module.delete_topology_mutes([site["id"], 999999, device["id"], site["id"]])
    assert deleted == [site["id"], device["id"]]
    assert await db_module.delete_topology_mutes([device["id"]]) == []
    assert await db_module.delete_topology_mutes([]) == []
    assert await db_module.list_topology_mutes() == []


async def test_empty_index_is_falsy_and_matches_nothing():
    await _seed()
    for rule in await db_module.list_topology_monitoring_rules():  # the built-in one
        await db_module.delete_topology_monitoring_rule(rule["id"])
    index = await db_module.load_topology_mute_index()
    assert not index
    assert index.match(_as(DEVICE)) is None and index.match(_as(TUNNEL)) is None
    assert index.match_site("meraki", 7, "Branch-12") is None
    await _mute_device()
    assert await db_module.load_topology_mute_index()


async def test_keep_existing_counts_one_creation_for_concurrent_requests():
    import asyncio

    await _seed()
    target = _target(entity_type="device", entity_id=DEVICE["entity_id"])
    results = await asyncio.gather(
        *(
            db_module.create_topology_mutes([target], reason=f"r{i}", created_by="ops", keep_existing=True)
            for i in range(4)
        )
    )
    assert sorted(r[0]["created"] for r in results) == [False, False, False, True]
    assert len(await db_module.list_topology_mutes()) == 1


async def test_keep_existing_leaves_a_muted_item_as_it_was():
    await _seed()
    first = await _mute_device("first")
    device = _target(entity_type="device", entity_id=DEVICE["entity_id"])
    tunnel = _target(entity_type="tunnel", entity_id=TUNNEL["entity_id"])
    mutes = await db_module.create_topology_mutes(
        [device, tunnel, tunnel], reason="bulk", created_by="ops", keep_existing=True
    )
    assert [m["created"] for m in mutes] == [False, True]
    kept, new = mutes
    assert (kept["id"], kept["reason"], kept["created_by"], kept["created_at"]) == (
        first["id"],
        "first",
        "admin",
        first["created_at"],
    )
    assert (new["reason"], new["created_by"]) == ("bulk", "ops")
    # A repeat changes nothing and creates nothing.
    again = await db_module.create_topology_mutes([device, tunnel], reason="x", created_by="y", keep_existing=True)
    assert [m["created"] for m in again] == [False, False]
    assert [(m["reason"], m["created_by"]) for m in again] == [("first", "admin"), ("bulk", "ops")]
    assert len(await db_module.list_topology_mutes()) == 2
