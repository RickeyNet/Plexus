"""Tests for maintenance window time logic and the change gate.

Covers:
  * window_is_active for one-shot, daily, weekly, monthly and disabled windows
  * a window that silences alerts (a suppression of its groups while in
    force) or is left out of SLA (uptime skips its time); repeating
    alert suppressions
  * evaluate_change_gate precedence rules (allow > active block > inactive
    block > inactive warn > default allow)
  * scope filtering: a window scoped to group A does not block changes
    targeting group B
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db_module
from netcontrol.maintenance_schedule import occurrences, suppression_matches
from netcontrol.routes.maintenance_windows import (
    evaluate_change_gate,
    window_is_active,
)

# ── Pure time logic (no DB) ──────────────────────────────────────────────────


def _window(**overrides) -> dict:
    base = {
        "enabled": 1,
        "start_at": "2026-05-14T10:00:00+00:00",
        "end_at": "2026-05-14T12:00:00+00:00",
        "recurrence": "none",
        "weekday_mask": 0,
        "policy": "block_outside_window",
    }
    base.update(overrides)
    return base


def test_one_shot_window_is_active_inside():
    w = _window()
    now = datetime(2026, 5, 14, 11, 0, tzinfo=UTC)
    assert window_is_active(w, now) is True


def test_one_shot_window_is_inactive_before():
    w = _window()
    now = datetime(2026, 5, 14, 9, 59, tzinfo=UTC)
    assert window_is_active(w, now) is False


def test_one_shot_window_is_inactive_after():
    w = _window()
    now = datetime(2026, 5, 14, 12, 1, tzinfo=UTC)
    assert window_is_active(w, now) is False


def test_disabled_window_is_never_active():
    w = _window(enabled=0)
    now = datetime(2026, 5, 14, 11, 0, tzinfo=UTC)
    assert window_is_active(w, now) is False


def test_null_enabled_column_means_enabled():
    # A NULL enabled column (None) must not be treated as disabled.
    w = _window(enabled=None)
    now = datetime(2026, 5, 14, 11, 0, tzinfo=UTC)
    assert window_is_active(w, now) is True


def test_daily_recurrence_active_each_day():
    w = _window(recurrence="daily")
    # Tomorrow at 11:00 -- should still be inside the daily band.
    now = datetime(2026, 5, 15, 11, 0, tzinfo=UTC)
    assert window_is_active(w, now) is True
    # Tomorrow at 09:00 -- before the band.
    now = datetime(2026, 5, 15, 9, 0, tzinfo=UTC)
    assert window_is_active(w, now) is False


def test_daily_recurrence_not_yet_started():
    """Daily windows still respect the original start_at as the
    earliest activation date."""
    w = _window(
        recurrence="daily",
        start_at="2030-01-01T10:00:00+00:00",
        end_at="2030-01-01T12:00:00+00:00",
    )
    now = datetime(2026, 5, 14, 11, 0, tzinfo=UTC)
    assert window_is_active(w, now) is False


def test_weekly_recurrence_only_on_chosen_weekdays():
    # 2026-05-14 is a Thursday (weekday=3 -> bit 3 = 8).
    w = _window(recurrence="weekly", weekday_mask=1 << 3)
    thursday_in_band = datetime(2026, 5, 14, 11, 0, tzinfo=UTC)
    friday_in_band = datetime(2026, 5, 15, 11, 0, tzinfo=UTC)
    assert window_is_active(w, thursday_in_band) is True
    assert window_is_active(w, friday_in_band) is False


def test_window_crossing_midnight():
    """A window like 22:00..02:00 should treat duration as 4h and
    activate during the wrapped band."""
    w = _window(
        recurrence="daily",
        start_at="2026-05-14T22:00:00+00:00",
        end_at="2026-05-14T02:00:00+00:00",
    )
    # 23:00 same day -- inside.
    assert window_is_active(w, datetime(2026, 5, 14, 23, 0, tzinfo=UTC)) is True
    # 01:00 next day -- still inside (wrapped band from previous day).
    assert window_is_active(w, datetime(2026, 5, 15, 1, 0, tzinfo=UTC)) is True
    # 03:00 next day -- outside.
    assert window_is_active(w, datetime(2026, 5, 15, 3, 0, tzinfo=UTC)) is False


# ── DB-backed gate evaluation ────────────────────────────────────────────────


async def _init_clean_db():
    await db_module.init_db()


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


async def test_gate_allows_when_no_windows():
    await _init_clean_db()
    verdict = await evaluate_change_gate([1])
    assert verdict["allowed"] is True
    assert verdict["window"] is None


async def test_gate_blocks_outside_window_for_scoped_group():
    await _init_clean_db()
    group_id = await db_module.create_group("prod-edge")
    # Window opens in 1h, lasts 1h, only covers our group.
    future_start = datetime.now(UTC) + timedelta(hours=1)
    future_end = future_start + timedelta(hours=1)
    await db_module.create_maintenance_window(
        name="weekly-prod",
        start_at=_iso(future_start),
        end_at=_iso(future_end),
        policy="block_outside_window",
        group_ids=[group_id],
    )
    verdict = await evaluate_change_gate([group_id])
    assert verdict["allowed"] is False
    assert "weekly-prod" in verdict["reason"]


async def test_gate_ignores_window_scoped_to_other_group():
    await _init_clean_db()
    prod_group = await db_module.create_group("prod-edge")
    lab_group = await db_module.create_group("lab")
    future_start = datetime.now(UTC) + timedelta(hours=1)
    future_end = future_start + timedelta(hours=1)
    await db_module.create_maintenance_window(
        name="prod-only",
        start_at=_iso(future_start),
        end_at=_iso(future_end),
        policy="block_outside_window",
        group_ids=[prod_group],
    )
    # Targeting only the lab group -- the prod-only window must not apply.
    verdict = await evaluate_change_gate([lab_group])
    assert verdict["allowed"] is True


async def test_gate_allows_when_inside_block_window():
    """A block_outside_window that is currently active means we ARE in
    maintenance and should be allowed to change."""
    await _init_clean_db()
    group_id = await db_module.create_group("prod")
    start = datetime.now(UTC) - timedelta(minutes=10)
    end = datetime.now(UTC) + timedelta(minutes=10)
    await db_module.create_maintenance_window(
        name="now",
        start_at=_iso(start),
        end_at=_iso(end),
        policy="block_outside_window",
        group_ids=[group_id],
    )
    verdict = await evaluate_change_gate([group_id])
    assert verdict["allowed"] is True


async def test_gate_warns_when_outside_warn_window():
    await _init_clean_db()
    group_id = await db_module.create_group("prod")
    future_start = datetime.now(UTC) + timedelta(hours=1)
    future_end = future_start + timedelta(hours=1)
    await db_module.create_maintenance_window(
        name="advisory",
        start_at=_iso(future_start),
        end_at=_iso(future_end),
        policy="warn_outside_window",
        group_ids=[group_id],
    )
    verdict = await evaluate_change_gate([group_id])
    assert verdict["allowed"] is True
    assert verdict["warning"]
    assert "advisory" in verdict["warning"]


async def test_global_window_blocks_any_group():
    """A window with no scope rows applies globally."""
    await _init_clean_db()
    group_id = await db_module.create_group("anything")
    future_start = datetime.now(UTC) + timedelta(hours=1)
    future_end = future_start + timedelta(hours=1)
    await db_module.create_maintenance_window(
        name="global-freeze",
        start_at=_iso(future_start),
        end_at=_iso(future_end),
        policy="block_outside_window",
        group_ids=[],
    )
    verdict = await evaluate_change_gate([group_id])
    assert verdict["allowed"] is False
    assert "global-freeze" in verdict["reason"]


async def test_disabled_window_does_not_block():
    await _init_clean_db()
    group_id = await db_module.create_group("prod")
    future_start = datetime.now(UTC) + timedelta(hours=1)
    future_end = future_start + timedelta(hours=1)
    await db_module.create_maintenance_window(
        name="off",
        start_at=_iso(future_start),
        end_at=_iso(future_end),
        policy="block_outside_window",
        enabled=False,
        group_ids=[group_id],
    )
    verdict = await evaluate_change_gate([group_id])
    assert verdict["allowed"] is True


# ── Monthly repeats and occurrences (no DB) ──────────────────────────────────


def test_monthly_recurrence_repeats_on_the_day_of_the_month():
    w = _window(recurrence="monthly")  # the 14th, 10:00-12:00
    assert window_is_active(w, datetime(2026, 6, 14, 11, 0, tzinfo=UTC)) is True
    assert window_is_active(w, datetime(2026, 6, 15, 11, 0, tzinfo=UTC)) is False
    assert window_is_active(w, datetime(2026, 6, 14, 13, 0, tzinfo=UTC)) is False


def test_monthly_recurrence_skips_months_without_the_day():
    w = _window(recurrence="monthly", start_at="2026-01-31T01:00:00+00:00", end_at="2026-01-31T03:00:00+00:00")
    assert window_is_active(w, datetime(2026, 3, 31, 2, 0, tzinfo=UTC)) is True
    # February has no 31st: no occurrence, and none spills into March.
    assert window_is_active(w, datetime(2026, 3, 1, 2, 0, tzinfo=UTC)) is False
    spans = occurrences(
        w["start_at"],
        w["end_at"],
        "monthly",
        range_start=datetime(2026, 1, 1, tzinfo=UTC),
        range_end=datetime(2026, 5, 1, tzinfo=UTC),
    )
    assert [a.date().isoformat() for a, _b in spans] == ["2026-01-31", "2026-03-31"]


def test_occurrences_clip_to_the_range_and_follow_weekdays():
    # Mondays and Wednesdays (bits 0 and 2), 22:00 to 02:00.
    spans = occurrences(
        "2026-05-11T22:00:00+00:00",
        "2026-05-11T02:00:00+00:00",
        "weekly",
        0b101,
        range_start=datetime(2026, 5, 12, 0, 0, tzinfo=UTC),
        range_end=datetime(2026, 5, 18, 23, 0, tzinfo=UTC),
    )
    assert spans == [
        (datetime(2026, 5, 12, 0, 0, tzinfo=UTC), datetime(2026, 5, 12, 2, 0, tzinfo=UTC)),
        (datetime(2026, 5, 13, 22, 0, tzinfo=UTC), datetime(2026, 5, 14, 2, 0, tzinfo=UTC)),
        (datetime(2026, 5, 18, 22, 0, tzinfo=UTC), datetime(2026, 5, 18, 23, 0, tzinfo=UTC)),
    ]


def test_repeating_band_uses_its_utc_time_of_day():
    # 10:00 at +02:00 is 08:00 UTC, every day.
    w = _window(recurrence="daily", start_at="2026-05-14T10:00:00+02:00", end_at="2026-05-14T11:00:00+02:00")
    assert window_is_active(w, datetime(2026, 5, 16, 8, 30, tzinfo=UTC)) is True
    assert window_is_active(w, datetime(2026, 5, 16, 10, 30, tzinfo=UTC)) is False


# ── Silence alerts, leave SLA, repeating suppressions (DB) ───────────────────


def _stored(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


async def test_silencing_window_suppresses_alerts_of_its_groups_only_while_active():
    await _init_clean_db()
    covered = await db_module.create_group("mw-covered")
    other = await db_module.create_group("mw-other")
    host = await db_module.add_host(covered, "mw-a.example.com", "192.0.2.40")
    now = datetime.now(UTC)
    await db_module.create_maintenance_window(
        name="core swap",
        start_at=_iso(now - timedelta(minutes=5)),
        end_at=_iso(now + timedelta(minutes=30)),
        policy="allow_changes",
        silence_alerts=True,
        group_ids=[covered],
    )
    # A window that only gates changes silences nothing.
    await db_module.create_maintenance_window(
        name="gate only",
        start_at=_iso(now - timedelta(minutes=5)),
        end_at=_iso(now + timedelta(minutes=30)),
        group_ids=[other],
    )
    rows = await db_module.get_active_alert_suppressions()
    assert suppression_matches(rows, host, "cpu", covered) is True
    assert suppression_matches(rows, 999_999, "cpu", other) is False
    assert await db_module.is_alert_suppressed(host, "host_down", covered) is True
    assert await db_module.is_alert_suppressed(host, "host_down", other) is False

    # Not in force yet: silences nothing.
    await _init_clean_db()
    later = await db_module.create_group("mw-later")
    await db_module.create_maintenance_window(
        name="tonight",
        start_at=_iso(now + timedelta(hours=2)),
        end_at=_iso(now + timedelta(hours=3)),
        silence_alerts=True,
        group_ids=[later],
    )
    assert await db_module.is_alert_suppressed(1, "cpu", later) is False


async def test_host_health_shows_a_silencing_window_in_force():
    from netcontrol import host_health

    await _init_clean_db()
    gid = await db_module.create_group("mw-health")
    host_id = await db_module.add_host(gid, "mw-health.example.com", "192.0.2.41")
    now = datetime.now(UTC)
    await db_module.create_maintenance_window(
        name="line card swap",
        start_at=_iso(now - timedelta(minutes=5)),
        end_at=_iso(now + timedelta(minutes=30)),
        silence_alerts=True,
        group_ids=[gid],
    )
    health = await host_health.host_health(await db_module.get_host(host_id), {}, None)
    assert health["suppressed"] is True
    assert health["maintenance"] == ["line card swap"]


async def test_window_left_out_of_sla_is_not_counted_in_uptime():
    await _init_clean_db()
    gid = await db_module.create_group("mw-sla")
    other = await db_module.create_group("mw-sla-other")
    host = await db_module.add_host(gid, "mw-sla.example.com", "192.0.2.42")
    bystander = await db_module.add_host(other, "mw-sla-b.example.com", "192.0.2.43")
    end = datetime.now(UTC).replace(microsecond=0, tzinfo=None)
    start = end - timedelta(days=10)
    outage_at = end - timedelta(days=2)
    db = await db_module.get_db()
    try:
        for h in (host, bystander):
            await db.execute(
                "INSERT INTO availability_transitions (host_id, entity_type, entity_id, old_state, new_state, transition_at)"
                " VALUES (?, 'host', '', 'unknown', 'up', ?)",
                (h, _stored(start - timedelta(days=1))),
            )
            # Down for 4 hours.
            await db.execute(
                "INSERT INTO availability_transitions (host_id, entity_type, entity_id, old_state, new_state, transition_at)"
                " VALUES (?, 'host', '', 'up', 'down', ?)",
                (h, _stored(outage_at)),
            )
            await db.execute(
                "INSERT INTO availability_transitions (host_id, entity_type, entity_id, old_state, new_state, transition_at)"
                " VALUES (?, 'host', '', 'down', 'up', ?)",
                (h, _stored(outage_at + timedelta(hours=4))),
            )
        await db.commit()
    finally:
        await db.close()
    # The planned work covered the outage and an hour on either side.
    await db_module.create_maintenance_window(
        name="planned reload",
        start_at=_stored(outage_at - timedelta(hours=1)),
        end_at=_stored(outage_at + timedelta(hours=5)),
        exclude_from_sla=True,
        group_ids=[gid],
    )
    uptime = await db_module.get_host_uptime(_stored(start), _stored(end), [host, bystander])
    assert uptime[host]["down_seconds"] == 0
    assert uptime[host]["maintenance_seconds"] == 6 * 3600
    assert uptime[host]["uptime_pct"] == 100.0
    # The outage is still listed.
    assert len(uptime[host]["outages"]) == 1
    # A host of another group counts its outage.
    assert uptime[bystander]["down_seconds"] == 4 * 3600
    assert uptime[bystander]["maintenance_seconds"] == 0
    assert uptime[bystander]["uptime_pct"] < 100.0
    # The Availability summary reads the same figure.
    summary = await db_module.get_availability_summary(gid, 10, now=end.replace(tzinfo=UTC))
    row = next(h for h in summary["hosts"] if h["host_id"] == host)
    assert row["uptime_pct"] == 100.0
    assert row["maintenance_seconds"] == 6 * 3600


async def test_repeating_suppression_is_in_force_on_each_occurrence_and_kept():
    await _init_clean_db()
    gid = await db_module.create_group("mw-repeat")
    now = datetime.now(UTC).replace(microsecond=0)
    # First occurrence a week ago, around this time of day: daily, so in
    # force now.
    first = now - timedelta(days=7, minutes=10)
    sup_id = await db_module.create_alert_suppression(
        name="nightly backup",
        starts_at=_stored(first),
        ends_at=_stored(first + timedelta(minutes=30)),
        group_id=gid,
        recurrence="daily",
    )
    assert suppression_matches(await db_module.get_active_alert_suppressions(), 1, "cpu", gid) is True
    listed = {s["id"]: s for s in await db_module.get_alert_suppressions(active_only=True)}
    assert listed[sup_id]["is_active"] is True
    # A repeating suppression whose first occurrence is long over is kept.
    assert await db_module.delete_expired_suppressions() == 0
    assert sup_id in {s["id"] for s in await db_module.get_alert_suppressions()}

    # Weekly on a weekday other than today's: not in force.
    await _init_clean_db()
    gid = await db_module.create_group("mw-repeat-weekly")
    other_day = 1 << ((now.weekday() + 3) % 7)
    await db_module.create_alert_suppression(
        name="weekly window",
        starts_at=_stored(first),
        ends_at=_stored(first + timedelta(minutes=30)),
        group_id=gid,
        recurrence="weekly",
        weekday_mask=other_day,
    )
    assert suppression_matches(await db_module.get_active_alert_suppressions(), 1, "cpu", gid) is False
    with pytest.raises(ValueError):
        await db_module.create_alert_suppression(name="bad", ends_at=_stored(now), recurrence="yearly")
