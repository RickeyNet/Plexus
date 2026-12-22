"""The Top lists page's flapping interfaces and devices with the most alerts
(``GET /api/dashboard/top-interface-flaps`` and ``top-device-alerts``,
``routes.db.monitoring.get_top_flapping_interfaces`` and
``get_top_hosts_by_alert_count``): counted over the chosen window, cut to the
chosen count and limited to the caller's inventory groups."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db

from mcp_helpers import CsrfClient, admin_client, user_client


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _stamp(minutes: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def _start(hours: int) -> str:
    return _stamp(hours * 60)


async def _hosts() -> tuple[int, int, int, int, int]:
    group_a = await db.create_group("flap-site-a")
    group_b = await db.create_group("flap-site-b")
    a = await db.add_host(group_a, "flap-a.example.com", "192.0.2.61")
    b = await db.add_host(group_b, "flap-b.example.com", "198.51.100.62")
    c = await db.add_host(group_a, "flap-c.example.com", "203.0.113.63")
    return group_a, group_b, a, b, c


async def _transitions(rows: list[tuple]) -> None:
    """``rows``: (host_id, entity_type, entity_id, old, new, minutes ago)."""
    for host_id, kind, entity, old, new, minutes in rows:
        await db.record_availability_transitions_batch(
            [(host_id, kind, entity, old, new, None)], transition_at=_stamp(minutes)
        )


async def _alerts(rows: list[tuple]) -> None:
    """``rows``: (host_id or None, severity, state, minutes ago)."""
    conn = await db.get_db()
    try:
        for i, (host_id, severity, state, minutes) in enumerate(rows):
            await conn.execute(
                "INSERT INTO monitoring_alerts (host_id, alert_type, metric, message, severity, state, dedup_key, created_at, "
                "subject_kind, subject_ref, subject_name) VALUES (?, 'threshold', 'cpu', 'x', ?, ?, ?, ?, ?, ?, ?)",
                (
                    host_id,
                    severity,
                    state,
                    f"rank-{i}",
                    _stamp(minutes),
                    *(("", "", "") if host_id else ("probe", "1", "probe 1")),
                ),
            )
        await conn.commit()
    finally:
        await conn.close()


async def _name_samples(host_id: int, if_index: int, if_name: str, minutes_ago: int = 5) -> None:
    conn = await db.get_db()
    try:
        await conn.execute(
            "INSERT INTO interface_ts (host_id, if_index, if_name, if_speed_mbps, in_octets, out_octets, sampled_at) "
            "VALUES (?, ?, ?, 1000, 0, 0, ?)",
            (host_id, if_index, if_name, datetime.now(UTC) - timedelta(minutes=minutes_ago)),
        )
        await conn.commit()
    finally:
        await conn.close()


def _flaps(a: int, b: int, c: int) -> list[tuple]:
    return [
        # a if 1: the first sighting (unknown) is not a flap, then three changes in the hour.
        (a, "interface", "1", "unknown", "up", 50),
        (a, "interface", "1", "up", "down", 40),
        (a, "interface", "1", "down", "up", 30),
        (a, "interface", "1", "up", "down", 20),
        # a if 2: one change.
        (a, "interface", "2", "up", "down", 10),
        # b if 7: two changes in the hour and two more three hours ago: 2 in 1h, 4 in 6h.
        (b, "interface", "7", "up", "down", 15),
        (b, "interface", "7", "down", "up", 12),
        (b, "interface", "7", "up", "down", 190),
        (b, "interface", "7", "down", "up", 185),
        # a host's own up/down is not an interface flap.
        (c, "host", "", "up", "down", 5),
        (c, "host", "", "down", "up", 4),
    ]


async def test_flaps_count_changes_in_the_window_and_skip_the_first_sighting() -> None:
    _ga, _gb, a, b, c = await _hosts()
    await _transitions(_flaps(a, b, c))
    await _name_samples(a, 1, "Gi0/1")

    hour = await db.get_top_flapping_interfaces(start=_start(1))
    assert [(r["host_id"], r["if_index"], r["flap_count"]) for r in hour] == [(a, 1, 3), (b, 7, 2), (a, 2, 1)]
    assert hour[0]["if_name"] == "Gi0/1"
    assert hour[0]["hostname"] == "flap-a.example.com"
    assert hour[1]["if_name"] == ""  # no sample names it
    assert hour[0]["last_change_at"]

    six = await db.get_top_flapping_interfaces(start=_start(6))
    assert [(r["host_id"], r["flap_count"]) for r in six] == [(b, 4), (a, 3), (a, 1)]
    assert [r["host_id"] for r in await db.get_top_flapping_interfaces(start=_start(6), limit=1)] == [b]


async def test_flaps_name_falls_back_to_the_newest_sample_before_the_window() -> None:
    _ga, _gb, a, _b, _c = await _hosts()
    await _transitions([(a, "interface", "3", "up", "down", 10)])
    await _name_samples(a, 3, "Gi0/old", minutes_ago=300)
    await _name_samples(a, 3, "Gi0/3", minutes_ago=200)
    rows = await db.get_top_flapping_interfaces(start=_start(1))
    assert rows[0]["if_name"] == "Gi0/3"


async def test_flaps_equal_counts_order_by_latest_change_then_host() -> None:
    _ga, _gb, a, b, _c = await _hosts()
    await _transitions([(a, "interface", "1", "up", "down", 30), (b, "interface", "1", "up", "down", 10)])
    assert [r["host_id"] for r in await db.get_top_flapping_interfaces(start=_start(1))] == [b, a]


async def test_flaps_respect_the_group_scope() -> None:
    group_a, _gb, a, b, c = await _hosts()
    await _transitions(_flaps(a, b, c))
    assert {r["host_id"] for r in await db.get_top_flapping_interfaces(start=_start(6), group_ids=[group_a])} == {a}
    assert await db.get_top_flapping_interfaces(start=_start(6), group_ids=[]) == []


async def test_alerts_count_every_state_in_the_window_and_skip_hostless() -> None:
    _ga, _gb, a, b, c = await _hosts()
    await _alerts(
        [
            (a, "critical", "open", 10),
            (a, "warning", "resolved", 20),
            (a, "warning", "acknowledged", 30),
            (b, "critical", "open", 5),
            (b, "critical", "open", 200),  # outside 1h
            (None, "critical", "open", 5),  # no host
            (c, "warning", "open", 400),  # outside 6h
        ]
    )
    hour = await db.get_top_hosts_by_alert_count(start=_start(1))
    assert [(r["host_id"], r["alert_count"], r["open_count"], r["critical_count"]) for r in hour] == [
        (a, 3, 1, 1),
        (b, 1, 1, 1),
    ]
    assert hour[0]["hostname"] == "flap-a.example.com"
    assert hour[0]["ip_address"] == "192.0.2.61"
    six = await db.get_top_hosts_by_alert_count(start=_start(6))
    assert [(r["host_id"], r["alert_count"]) for r in six] == [(a, 3), (b, 2)]
    assert [r["host_id"] for r in await db.get_top_hosts_by_alert_count(start=_start(6), limit=1)] == [a]
    assert await db.get_top_hosts_by_alert_count(start=_start(6), group_ids=[]) == []


async def test_alert_ties_order_by_open_then_host() -> None:
    _ga, _gb, a, b, _c = await _hosts()
    await _alerts([(a, "warning", "resolved", 5), (b, "warning", "open", 5)])
    assert [r["host_id"] for r in await db.get_top_hosts_by_alert_count(start=_start(1))] == [b, a]


async def test_nothing_recorded_gives_empty_lists() -> None:
    await _hosts()
    assert await db.get_top_flapping_interfaces(start=_start(24)) == []
    assert await db.get_top_hosts_by_alert_count(start=_start(24)) == []


def test_the_api_lists_only_the_callers_groups_and_checks_the_range(admin) -> None:
    group_a, _group_b, a, b, c = admin.raw.portal.call(_hosts)
    admin.raw.portal.call(_transitions, _flaps(a, b, c))
    admin.raw.portal.call(
        _alerts,
        [
            (a, "critical", "open", 10),
            (a, "warning", "open", 20),
            (b, "warning", "open", 5),
            (b, "warning", "open", 190),
        ],
    )

    flaps = admin.get("/api/dashboard/top-interface-flaps?range=6h&limit=5")
    assert flaps.status_code == 200, flaps.text
    assert flaps.json()["range"] == "6h"
    assert [(r["host_id"], r["flap_count"]) for r in flaps.json()["interfaces"]] == [(b, 4), (a, 3), (a, 1)]
    alerts = admin.get("/api/dashboard/top-device-alerts?range=1h&limit=1").json()
    assert alerts["range"] == "1h"
    assert [(d["host_id"], d["alert_count"]) for d in alerts["devices"]] == [(a, 2)]
    for path in ("top-interface-flaps", "top-device-alerts"):
        assert admin.get(f"/api/dashboard/{path}?range=7d").json()["range"] == "6h"
        assert admin.get(f"/api/dashboard/{path}?limit=101").status_code == 422
        assert admin.get(f"/api/dashboard/{path}?limit=0").status_code == 422

    scoped = user_client(admin, "flap-reader", features=["dashboard"], read_groups=[group_a])
    mine = scoped.get("/api/dashboard/top-interface-flaps?range=24h").json()["interfaces"]
    assert {r["host_id"] for r in mine} == {a}
    mine = scoped.get("/api/dashboard/top-device-alerts?range=24h").json()["devices"]
    assert {d["host_id"] for d in mine} == {a}
    outsider = user_client(admin, "flap-outsider", features=["inventory"])
    assert outsider.get("/api/dashboard/top-interface-flaps").status_code == 403
    assert outsider.get("/api/dashboard/top-device-alerts").status_code == 403
