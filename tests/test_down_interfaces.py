"""The list of down interfaces across devices and the choices set on many
(netcontrol/down_interfaces.py, /api/monitoring/interfaces/down)."""

from __future__ import annotations

import asyncio

import netcontrol.routes.state as state
import routes.database as db
from netcontrol import interface_choices, port_links
from netcontrol.routes import monitoring

from mcp_helpers import admin_client, user_client
from query_counter import statements_counted

URL = "/api/monitoring/interfaces/down"


def _iface(idx: int, name: str, status: str = "down", alias: str = "") -> dict:
    return {"if_index": idx, "name": name, "status": status, "alias": alias, "if_type": 6, "speed_mbps": 1000}


async def _store_poll(host_id: int, details: list[dict]) -> None:
    res = monitoring._blank_poll_result(host_id)
    res["if_details"] = [dict(d) for d in details]
    res["if_up_count"] = sum(1 for d in details if d["status"] == "up")
    res["if_down_count"] = sum(1 for d in details if d["status"] == "down")
    await monitoring._process_poll_result(await db.get_host(host_id), res, [])


DETAILS = [
    _iface(1, "Gi1/0/1", alias="uplink to core"),
    _iface(2, "Gi1/0/2"),
    _iface(3, "Gi1/0/3"),
    _iface(4, "Gi1/0/4", "up"),
    _iface(5, "Gi1/0/5", "admin_down"),
]


def _setup(monkeypatch, request):
    interface_choices.clear_settings_cache()
    interface_choices.forget_skipped()
    port_links.clear()
    monitoring.clear_critical_interface_cache()
    client = admin_client(monkeypatch, request)
    for key, value in (
        ("interface_skip_types", []),
        ("interface_skip_name_pattern", ""),
        ("interface_down_alert_scope", "network_links"),
        ("critical_links_auto", False),
    ):
        monkeypatch.setitem(state.MONITORING_CONFIG, key, value)

    async def _data() -> tuple[int, int, int, int]:
        first, second = await db.create_group("down-a"), await db.create_group("down-b")
        sw_a = await db.add_host(first, "sw-a", "192.0.2.11", "cisco_ios")
        sw_b = await db.add_host(second, "sw-b", "192.0.2.12", "cisco_ios")
        await port_links.record_neighbors(
            sw_a,
            [
                {
                    "protocol": "cdp",
                    "local_interface": "Gi1/0/1",
                    "remote_device_name": "core",
                    "remote_capabilities": "Switch",
                },
                {
                    "protocol": "cdp",
                    "local_interface": "Gi1/0/2",
                    "remote_device_name": "phone",
                    "remote_platform": "IP Phone",
                },
            ],
        )
        for host_id in (sw_a, sw_b):
            await _store_poll(host_id, DETAILS)
        return first, second, sw_a, sw_b

    return client, *asyncio.run(_data())


def _list(client, **params) -> dict:
    resp = client.get(URL, params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _keys(data: dict) -> list[tuple[str, str]]:
    return [(r["hostname"], r["if_name"]) for r in data["interfaces"]]


def test_the_list_filters_and_pages(monkeypatch, request):
    client, first, _second, _sw_a, _sw_b = _setup(monkeypatch, request)
    data = _list(client)
    assert data["total"] == 6
    assert all(r["since"] for r in data["interfaces"])
    kinds = {r["if_name"]: r["kind"] for r in data["interfaces"] if r["hostname"] == "sw-a"}
    assert kinds == {"Gi1/0/1": "network", "Gi1/0/2": "end_device", "Gi1/0/3": "unclassified"}
    assert _keys(_list(client, kind="network")) == [("sw-a", "Gi1/0/1")]
    assert _keys(_list(client, counted=True)) == [("sw-a", "Gi1/0/1")]
    assert _list(client, group_id=first)["total"] == 3
    assert _keys(_list(client, q="UPLINK", group_id=first)) == [("sw-a", "Gi1/0/1")]
    assert _list(client, q="sw-b")["total"] == 3
    pages = [_keys(_list(client, limit=4, offset=offset)) for offset in (0, 4)]
    assert [len(p) for p in pages] == [4, 2]
    assert pages[0] + pages[1] == _keys(data)


def test_all_matching_over_pages_and_undo(monkeypatch, request):
    client, _first, _second, sw_a, _sw_b = _setup(monkeypatch, request)
    asyncio.run(
        db.set_interface_setting(sw_a, "Gi1/0/3", monitored=True, in_bandwidth_mbps=50, out_bandwidth_mbps=None)
    )
    asyncio.run(db.replace_critical_interfaces(sw_a, ["Gi1/0/2", "Gi1/0/4"]))
    total = _list(client, limit=2)["total"]
    body = {"action": "never", "all_matching": {"expected": total}}
    refused = client.post(f"{URL}/choice", json={**body, "all_matching": {"expected": total - 1}})
    assert refused.status_code == 409
    done = client.post(f"{URL}/choice", json=body)
    assert done.status_code == 200, done.text
    assert done.json()["changed"] == 6
    assert _list(client)["total"] == 0
    assert _list(client, show="never")["total"] == 6
    # A flag on an interface outside the selection stays.
    assert asyncio.run(db.list_critical_interfaces(sw_a)) == [(sw_a, "Gi1/0/4")]
    # The next poll leaves them out; the never view still lists them.
    interface_choices.clear_settings_cache()
    asyncio.run(_store_poll(sw_a, DETAILS))
    assert _list(client, show="never")["total"] == 6

    # One changed again since is left as it is by the undo.
    again = client.post(
        f"{URL}/choice", json={"action": "critical", "interfaces": [{"host_id": sw_a, "if_name": "Gi1/0/1"}]}
    )
    assert again.json()["changed"] == 1
    undone = client.post(f"{URL}/undo", json={"changes": done.json()["undo"]})
    assert undone.status_code == 200, undone.text
    assert undone.json() == {"restored": 5, "left": 1}
    stored = asyncio.run(db.get_interface_settings(sw_a))
    assert stored["Gi1/0/3"]["monitored"] == 1 and stored["Gi1/0/3"]["in_bandwidth_mbps"] == 50
    assert "Gi1/0/2" not in stored
    assert asyncio.run(db.list_critical_interfaces(sw_a)) == [(sw_a, "Gi1/0/1"), (sw_a, "Gi1/0/2"), (sw_a, "Gi1/0/4")]


def test_never_monitored_shows_no_old_down_since(monkeypatch, request):
    client, _first, _second, sw_a, _sw_b = _setup(monkeypatch, request)
    target = [{"host_id": sw_a, "if_name": "Gi1/0/3"}]
    assert client.post(f"{URL}/choice", json={"action": "never", "interfaces": target}).json()["changed"] == 1
    # It comes up and goes down again while the polls leave it out.
    for status in ("up", "down"):
        interface_choices.clear_settings_cache()
        details = [_iface(3, "Gi1/0/3", status) if d["name"] == "Gi1/0/3" else d for d in DETAILS]
        asyncio.run(_store_poll(sw_a, details))
    data = _list(client, show="never")
    assert _keys(data) == [("sw-a", "Gi1/0/3")]
    assert data["interfaces"][0]["since"] is None
    assert all(r["since"] for r in _list(client)["interfaces"])


def test_back_to_rules_and_critical(monkeypatch, request):
    client, _first, _second, sw_a, _sw_b = _setup(monkeypatch, request)
    target = [{"host_id": sw_a, "if_name": "Gi1/0/3"}]
    assert client.post(f"{URL}/choice", json={"action": "critical", "interfaces": target}).json()["changed"] == 1
    assert _keys(_list(client, kind="critical")) == [("sw-a", "Gi1/0/3")]
    assert client.post(f"{URL}/choice", json={"action": "never", "interfaces": target}).json()["changed"] == 1
    assert client.post(f"{URL}/choice", json={"action": "rules", "interfaces": target}).json()["changed"] == 1
    assert asyncio.run(db.list_critical_interfaces(sw_a)) == []
    assert "Gi1/0/3" not in asyncio.run(db.get_interface_settings(sw_a))
    assert ("sw-a", "Gi1/0/3") in _keys(_list(client))


def test_a_read_only_user_and_object_scope(monkeypatch, request):
    client, first, second, sw_a, sw_b = _setup(monkeypatch, request)
    one = {"action": "never", "interfaces": [{"host_id": sw_a, "if_name": "Gi1/0/1"}]}

    reader = user_client(client, "down-reader", features=["monitoring"])
    assert _list(reader)["total"] == 6
    assert reader.post(f"{URL}/choice", json=one).status_code == 403
    assert reader.post(f"{URL}/undo", json={"changes": []}).status_code == 403

    scoped = user_client(
        client, "down-scoped", features=["monitoring", "monitoring.write"], read_groups=[first], write_groups=[second]
    )
    assert _list(scoped)["total"] == 6
    assert scoped.post(f"{URL}/choice", json=one).status_code == 403
    done = scoped.post(f"{URL}/choice", json={"action": "never", "all_matching": {"expected": 6}})
    assert done.json()["changed"] == 3 and done.json()["skipped"] == 3
    assert asyncio.run(db.get_interface_settings(sw_a)) == {}

    outsider = user_client(client, "down-outsider", features=["monitoring", "monitoring.write"], read_groups=[first])
    assert {r["hostname"] for r in _list(outsider)["interfaces"]} == {"sw-a"}
    hidden = {"action": "rules", "interfaces": [{"host_id": sw_b, "if_name": "Gi1/0/1"}]}
    assert outsider.post(f"{URL}/choice", json=hidden).status_code == 404


def test_a_bulk_choice_runs_the_same_statements_however_many_interfaces(monkeypatch, request):
    client, first, _second, _sw_a, _sw_b = _setup(monkeypatch, request)

    async def _hosts(start: int) -> list[int]:
        return [await db.add_host(first, f"bulk-{n}", f"198.51.100.{n}", "cisco_ios") for n in range(start, start + 4)]

    def run(hosts: list[int], per_host: int) -> list[int]:
        targets = [{"host_id": h, "if_name": f"Gi1/0/{n}"} for h in hosts for n in range(per_host)]
        counts = []
        # From nothing stored, then from never, then from critical.
        for action in ("never", "critical", "rules"):
            with statements_counted(
                monkeypatch,
                executemany=True,
                only=lambda q: "interface_settings" in q or "critical_interfaces" in q,
            ) as seen:
                done = client.post(f"{URL}/choice", json={"action": action, "interfaces": targets})
            assert done.status_code == 200, done.text
            assert done.json()["changed"] == len(targets)
            counts.append(len(seen))
            for host_id in hosts:
                stored = asyncio.run(db.get_interface_settings(host_id))
                wanted = {"never": 0, "critical": 1, "rules": None}[action]
                assert len(stored) == (0 if wanted is None else per_host)
                assert {row["monitored"] for row in stored.values()} == (set() if wanted is None else {wanted})
                flagged = asyncio.run(db.list_critical_interfaces(host_id))
                assert len(flagged) == (per_host if action == "critical" else 0)
        return counts

    few = run(asyncio.run(_hosts(1)), 1)
    many = run(asyncio.run(_hosts(5)), 250)  # 1000 interfaces
    assert many == few


def test_of_two_changes_for_one_interface_the_later_wins(monkeypatch, request):
    _client, _first, _second, sw_a, _sw_b = _setup(monkeypatch, request)
    change = {"host_id": sw_a, "if_name": "Gi1/0/3"}
    asyncio.run(
        db.apply_interface_choices(
            [
                {**change, "monitored": False, "add_flags": ["Gi1/0/3"]},
                {**change, "monitored": True, "remove_flags": ["Gi1/0/3"]},
            ]
        )
    )
    assert asyncio.run(db.get_interface_settings(sw_a))["Gi1/0/3"]["monitored"] == 1
    assert asyncio.run(db.list_critical_interfaces(sw_a)) == []


def test_always_keeps_the_bandwidth_and_flag_and_names_the_rule(monkeypatch, request):
    client, _first, _second, sw_a, _sw_b = _setup(monkeypatch, request)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_skip_name_pattern", "^Gi1/0/3$")
    asyncio.run(
        db.set_interface_setting(sw_a, "Gi1/0/3", monitored=False, in_bandwidth_mbps=50, out_bandwidth_mbps=None)
    )
    asyncio.run(db.replace_critical_interfaces(sw_a, ["Gi1/0/3"]))
    listed = asyncio.run(interface_choices.host_interfaces(sw_a, DETAILS))["interfaces"]
    assert {r["name"]: r["rule_reason"] for r in listed if r["rule_reason"]} == {"Gi1/0/3": "name"}
    body = {"action": "always", "interfaces": [{"host_id": sw_a, "if_name": "Gi1/0/3"}]}
    done = client.post(f"{URL}/choice", json=body)
    assert done.status_code == 200, done.text
    stored = asyncio.run(db.get_interface_settings(sw_a))["Gi1/0/3"]
    assert stored["monitored"] == 1
    assert stored["in_bandwidth_mbps"] == 50
    assert asyncio.run(db.list_critical_interfaces(sw_a)) == [(sw_a, "Gi1/0/3")]
    assert client.post(f"{URL}/undo", json={"changes": done.json()["undo"]}).json() == {"restored": 1, "left": 0}
    assert asyncio.run(db.get_interface_settings(sw_a))["Gi1/0/3"]["monitored"] == 0
