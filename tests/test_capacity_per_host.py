"""Capacity planning groups the daily rollups per host, not per hostname."""

from netcontrol.routes.metrics_engine import _rollups_by_host


def _row(host_id, hostname, day, value):
    return {"host_id": host_id, "hostname": hostname, "period_start": f"2026-01-{day:02d} 00:00:00", "val_avg": value}


def test_two_hosts_that_share_a_hostname_keep_their_own_rows():
    data = [
        _row(4, "edge-a", 1, 10.0),
        _row(9, "edge-a", 1, 80.0),
        _row(4, "edge-a", 2, 11.0),
        _row(9, "edge-a", 2, 82.0),
    ]

    groups = _rollups_by_host(data)

    assert [(host_id, name) for host_id, name, _rows in groups] == [(4, "edge-a"), (9, "edge-a")]
    assert [[r["val_avg"] for r in rows] for _id, _name, rows in groups] == [[10.0, 11.0], [80.0, 82.0]]


def test_a_host_with_no_hostname_is_named_by_its_id():
    groups = _rollups_by_host([_row(7, None, 1, 5.0), _row(7, "", 2, 6.0)])

    assert [(host_id, name, len(rows)) for host_id, name, rows in groups] == [(7, "host-7", 2)]


def test_rows_with_no_host_id_are_grouped_by_name():
    groups = _rollups_by_host([_row(None, "edge-b", 1, 5.0), _row(None, "edge-b", 2, 6.0), _row(None, None, 1, 1.0)])

    assert [(host_id, name, len(rows)) for host_id, name, rows in groups] == [(None, "edge-b", 2), (None, "host-?", 1)]
