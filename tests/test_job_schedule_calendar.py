"""The calendar of a job schedule (``netcontrol/job_schedule_calendar.py``).

Uses no database. Every repeat kind, the end of a month, both clock changes
of a year in a zone that has them, and the expressions that are refused.
The dates are fixed, so the answers do not depend on when the tests run.
"""

from __future__ import annotations

import zoneinfo
from datetime import UTC, datetime

import pytest
from netcontrol.job_schedule_calendar import (
    CRON_MAX_LENGTH,
    ScheduleRuleError,
    compile_rule,
    latest_occurrence,
    next_occurrences,
    once_refusal,
)

NEW_YORK = "America/New_York"


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def _runs(rule: dict, zone: str, after: str, count: int, skipped: list | None = None) -> list[dict]:
    found = next_occurrences(compile_rule(rule), zoneinfo.ZoneInfo(zone), _at(after), count, skipped=skipped)
    return [run.as_dict() for run in found]


def _utc(rule: dict, zone: str, after: str, count: int) -> list[str]:
    return [run["utc"] for run in _runs(rule, zone, after, count)]


def _local(rule: dict, zone: str, after: str, count: int) -> list[str]:
    return [run["local"] for run in _runs(rule, zone, after, count)]


def _cron(expression: str) -> dict:
    return {"kind": "cron", "expression": expression}


# ── Every repeat kind ────────────────────────────────────────────────────────


def test_once_runs_one_time_at_its_local_minute():
    rule = {"kind": "once", "date": "2027-04-05", "time": "09:15"}
    assert _runs(rule, NEW_YORK, "2027-01-01T00:00:00", 5) == [
        {"local": "2027-04-05T09:15", "offset": "-04:00", "utc": "2027-04-05T13:15:00Z"}
    ]
    # Strictly after: at its own instant it has no start left.
    assert _runs(rule, NEW_YORK, "2027-04-05T13:15:00", 5) == []


@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Etc/GMT-14"])
def test_first_calendar_day_is_refused_as_past(zone):
    # Kiritimati's offset has changed; fixed UTC+14 puts midnight before year 1 in UTC.
    compiled = compile_rule({"kind": "once", "date": "0001-01-01", "time": "00:00"})
    refusal = once_refusal(compiled, zoneinfo.ZoneInfo(zone), _at("2027-01-01T00:00:00"))
    assert refusal == {"date": "Choose a date and time in the future."}


def test_hourly_runs_at_its_minute_strictly_after_the_start():
    rule = {"kind": "hourly", "minute": 15}
    assert _utc(rule, "UTC", "2027-01-01T00:14:59", 2) == ["2027-01-01T00:15:00Z", "2027-01-01T01:15:00Z"]
    assert _utc(rule, "UTC", "2027-01-01T00:15:00", 2) == ["2027-01-01T01:15:00Z", "2027-01-01T02:15:00Z"]


def test_daily_runs_at_the_local_time_of_its_zone():
    rule = {"kind": "daily", "time": "09:15"}
    assert _utc(rule, NEW_YORK, "2027-01-01T00:00:00", 2) == ["2027-01-01T14:15:00Z", "2027-01-02T14:15:00Z"]
    # The same wall time in another zone is another instant.
    assert _utc(rule, "Europe/Amsterdam", "2027-01-01T00:00:00", 1) == ["2027-01-01T08:15:00Z"]
    assert _runs(rule, "Asia/Kolkata", "2027-01-01T00:00:00", 1) == [
        {"local": "2027-01-01T09:15", "offset": "+05:30", "utc": "2027-01-01T03:45:00Z"}
    ]


def test_weekly_runs_on_each_chosen_weekday():
    # 1 January 2027 is a Friday. Weekdays count from Sunday, 0.
    rule = {"kind": "weekly", "weekdays": [4, 1], "time": "09:15"}
    assert _local(rule, NEW_YORK, "2027-01-01T00:00:00", 3) == [
        "2027-01-04T09:15",
        "2027-01-07T09:15",
        "2027-01-11T09:15",
    ]
    assert compile_rule(rule).rule["weekdays"] == [1, 4]
    sunday = {"kind": "weekly", "weekdays": [0], "time": "09:15"}
    assert _local(sunday, NEW_YORK, "2027-01-01T00:00:00", 1) == ["2027-01-03T09:15"]


def test_monthly_skips_a_month_without_the_day():
    rule = {"kind": "monthly", "day": 31, "time": "09:15"}
    # Never moved to the 28th or the 30th: February, April and June have no start.
    assert _utc(rule, "UTC", "2027-01-31T09:15:00", 4) == [
        "2027-03-31T09:15:00Z",
        "2027-05-31T09:15:00Z",
        "2027-07-31T09:15:00Z",
        "2027-08-31T09:15:00Z",
    ]


def test_monthly_on_the_29th_runs_in_february_of_a_leap_year_only():
    rule = {"kind": "monthly", "day": 29, "time": "09:15"}
    assert _utc(rule, "UTC", "2027-01-30T00:00:00", 1) == ["2027-03-29T09:15:00Z"]
    assert _utc(rule, "UTC", "2028-01-30T00:00:00", 1) == ["2028-02-29T09:15:00Z"]


def test_cron_weekdays():
    # From Friday 10:00 in New York, past that day's 09:15.
    assert _local(_cron("15 9 * * 1-5"), NEW_YORK, "2027-01-01T15:00:00", 3) == [
        "2027-01-04T09:15",
        "2027-01-05T09:15",
        "2027-01-06T09:15",
    ]


def test_cron_lists_ranges_and_steps():
    assert _utc(_cron("*/20 8-9 * * *"), "UTC", "2027-01-01T08:30:00", 5) == [
        "2027-01-01T08:40:00Z",
        "2027-01-01T09:00:00Z",
        "2027-01-01T09:20:00Z",
        "2027-01-01T09:40:00Z",
        "2027-01-02T08:00:00Z",
    ]
    assert _utc(_cron("0 6,18 1-3/2 * *"), "UTC", "2027-01-01T06:00:00", 3) == [
        "2027-01-01T18:00:00Z",
        "2027-01-03T06:00:00Z",
        "2027-01-03T18:00:00Z",
    ]


def test_cron_day_of_month_and_weekday_both_given_either_matches():
    # Friday or the 13th (a Wednesday in January 2027).
    assert _utc(_cron("0 0 13 * 5"), "UTC", "2027-01-01T00:00:00", 3) == [
        "2027-01-08T00:00:00Z",
        "2027-01-13T00:00:00Z",
        "2027-01-15T00:00:00Z",
    ]
    # With a star for the weekday only the day of the month decides.
    assert _utc(_cron("0 0 13 * *"), "UTC", "2027-01-01T00:00:00", 2) == [
        "2027-01-13T00:00:00Z",
        "2027-02-13T00:00:00Z",
    ]


def test_cron_on_29_february_waits_for_a_leap_year():
    assert _utc(_cron("0 9 29 2 *"), "UTC", "2027-01-01T00:00:00", 2) == [
        "2028-02-29T09:00:00Z",
        "2032-02-29T09:00:00Z",
    ]


def test_cron_text_is_stored_with_single_spaces():
    assert compile_rule(_cron("  15   9 * *  1-5 ")).rule == {"kind": "cron", "expression": "15 9 * * 1-5"}


# ── The clock moves forward (14 March 2027 in New York: 02:00 becomes 03:00) ─


@pytest.mark.parametrize("rule", [{"kind": "daily", "time": "02:30"}, _cron("30 2 * * *")])
def test_a_time_the_clock_skips_does_not_run_that_day(rule):
    skipped: list[dict] = []
    runs = _runs(rule, NEW_YORK, "2027-03-12T12:00:00", 2, skipped)
    assert runs == [
        {"local": "2027-03-13T02:30", "offset": "-05:00", "utc": "2027-03-13T07:30:00Z"},
        {"local": "2027-03-15T02:30", "offset": "-04:00", "utc": "2027-03-15T06:30:00Z"},
    ]
    assert [skip["local"] for skip in skipped] == ["2027-03-14T02:30"]
    assert "forward" in skipped[0]["reason"]


def test_hourly_across_the_skipped_hour():
    skipped: list[dict] = []
    runs = _runs({"kind": "hourly", "minute": 30}, NEW_YORK, "2027-03-14T05:30:00", 2, skipped)
    assert [(run["local"], run["utc"]) for run in runs] == [
        ("2027-03-14T01:30", "2027-03-14T06:30:00Z"),
        ("2027-03-14T03:30", "2027-03-14T07:30:00Z"),
    ]
    assert [skip["local"] for skip in skipped] == ["2027-03-14T02:30"]


def test_a_one_time_schedule_in_the_skipped_hour_is_refused():
    compiled = compile_rule({"kind": "once", "date": "2027-03-14", "time": "02:30"})
    zone = zoneinfo.ZoneInfo(NEW_YORK)
    refusal = once_refusal(compiled, zone, _at("2027-01-01T00:00:00"))
    assert list(refusal) == ["time"]
    assert "does not exist" in refusal["time"]
    assert next_occurrences(compiled, zone, _at("2027-01-01T00:00:00"), 1) == []


# ── The clock moves back (7 November 2027 in New York: 01:00-02:00 twice) ────


@pytest.mark.parametrize("rule", [{"kind": "daily", "time": "01:30"}, _cron("30 1 * * *")])
def test_a_repeated_time_runs_once_at_the_first(rule):
    runs = _runs(rule, NEW_YORK, "2027-11-06T12:00:00", 2)
    assert [(run["local"], run["offset"], run["utc"]) for run in runs] == [
        ("2027-11-07T01:30", "-04:00", "2027-11-07T05:30:00Z"),
        ("2027-11-08T01:30", "-05:00", "2027-11-08T06:30:00Z"),
    ]
    assert "twice" in runs[0]["note"]
    assert "note" not in runs[1]


def test_hourly_across_the_repeated_hour_does_not_run_it_twice():
    rule = {"kind": "hourly", "minute": 30}
    assert _utc(rule, NEW_YORK, "2027-11-07T04:00:00", 3) == [
        "2027-11-07T04:30:00Z",
        "2027-11-07T05:30:00Z",
        "2027-11-07T07:30:00Z",
    ]
    # Counted from inside the second pass of the hour: the first pass is not run again.
    assert _utc(rule, NEW_YORK, "2027-11-07T06:10:00", 1) == ["2027-11-07T07:30:00Z"]
    # In UTC every elapsed hour runs.
    assert _utc(rule, "UTC", "2027-11-07T04:30:00", 3) == [
        "2027-11-07T05:30:00Z",
        "2027-11-07T06:30:00Z",
        "2027-11-07T07:30:00Z",
    ]


def test_a_one_time_schedule_in_the_repeated_hour():
    compiled = compile_rule({"kind": "once", "date": "2027-11-07", "time": "01:30"})
    zone = zoneinfo.ZoneInfo(NEW_YORK)
    assert once_refusal(compiled, zone, _at("2027-11-07T05:00:00")) == {}
    # Its first instant (05:30 UTC) has passed, its second (06:30 UTC) has not.
    refusal = once_refusal(compiled, zone, _at("2027-11-07T06:00:00"))
    assert list(refusal) == ["date"] and "twice" in refusal["date"]
    assert once_refusal(compiled, zone, _at("2027-11-07T07:00:00")) == {"date": "Choose a date and time in the future."}


def test_a_repeating_rule_has_no_one_time_refusal():
    compiled = compile_rule({"kind": "daily", "time": "02:30"})
    assert once_refusal(compiled, zoneinfo.ZoneInfo(NEW_YORK), _at("2027-03-14T00:00:00")) == {}


# ── What is refused ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "0 9 * *",
        "0 0 9 * * *",
        "@daily",
        "0 9 * * MON",
        "0 9 * JAN *",
        "60 * * * *",
        "0 24 * * *",
        "0 9 0 * *",
        "0 9 32 * *",
        "0 9 * 13 *",
        "0 9 * * 7",
        "-1 * * * *",
        "0 9 10-5 * *",
        "0 9 1-2-3 * *",
        "0 9 1,,2 * *",
        "*/0 * * * *",
        "*/x * * * *",
        "5/2 * * * *",
        "0 9 * * 1-5/",
        "0 9 31 2 *",
        "0 9 30,31 2 *",
        "0 9 31 4,6,9,11 *",
        "0 " * CRON_MAX_LENGTH,
    ],
)
def test_an_invalid_cron_expression_is_refused_with_the_reason(expression):
    with pytest.raises(ScheduleRuleError) as refused:
        compile_rule(_cron(expression))
    assert list(refused.value.fields) == ["expression"]
    assert refused.value.fields["expression"]


def test_a_date_that_never_comes_says_so():
    with pytest.raises(ScheduleRuleError) as refused:
        compile_rule(_cron("0 9 31 2 *"))
    assert "never run" in refused.value.fields["expression"]
    assert "February" in refused.value.fields["expression"]
    # With a weekday as well, either may match, so it does run.
    assert _utc(_cron("0 9 31 2 1"), "UTC", "2027-01-31T00:00:00", 1) == ["2027-02-01T09:00:00Z"]


@pytest.mark.parametrize(
    ("rule", "field"),
    [
        ({"kind": "yearly"}, "kind"),
        ({}, "kind"),
        ({"kind": "daily", "time": "24:00"}, "time"),
        ({"kind": "daily", "time": "9:15"}, "time"),
        ({"kind": "daily"}, "time"),
        ({"kind": "daily", "time": "09:15", "expression": "* * * * *"}, "expression"),
        ({"kind": "hourly", "minute": 60}, "minute"),
        ({"kind": "hourly", "minute": True}, "minute"),
        ({"kind": "weekly", "weekdays": [], "time": "09:15"}, "weekdays"),
        ({"kind": "weekly", "weekdays": [7], "time": "09:15"}, "weekdays"),
        ({"kind": "monthly", "day": 0, "time": "09:15"}, "day"),
        ({"kind": "monthly", "day": 32, "time": "09:15"}, "day"),
        ({"kind": "once", "date": "2027-02-30", "time": "09:15"}, "date"),
        ({"kind": "once", "date": "05/04/2027", "time": "09:15"}, "date"),
    ],
)
def test_an_invalid_rule_names_the_field(rule, field):
    with pytest.raises(ScheduleRuleError) as refused:
        compile_rule(rule)
    assert list(refused.value.fields) == [field]


def test_the_start_must_carry_a_zone():
    compiled = compile_rule({"kind": "daily", "time": "09:15"})
    with pytest.raises(ValueError, match="timezone-aware"):
        next_occurrences(compiled, zoneinfo.ZoneInfo("UTC"), datetime(2027, 1, 1), 1)


# ── The latest start that is due ─────────────────────────────────────────────


def _latest(rule: dict, zone: str, at_or_before: str, not_before: str) -> str | None:
    found = latest_occurrence(compile_rule(rule), zoneinfo.ZoneInfo(zone), _at(at_or_before), _at(not_before))
    return found.utc.strftime("%Y-%m-%dT%H:%M") if found else None


def test_the_latest_start_is_the_last_one_at_or_before_an_instant():
    hourly = {"kind": "hourly", "minute": 0}
    assert _latest(hourly, "UTC", "2027-03-01T11:03", "2027-03-01T09:00") == "2027-03-01T11:00"
    # The instant itself counts, and so does the earliest instant allowed.
    assert _latest(hourly, "UTC", "2027-03-01T11:00", "2027-03-01T09:00") == "2027-03-01T11:00"
    assert _latest(hourly, "UTC", "2027-03-01T09:59", "2027-03-01T09:00") == "2027-03-01T09:00"
    assert _latest(hourly, "UTC", "2027-03-01T08:59", "2027-03-01T08:30") is None
    # Days without a start are walked over: the 31st, seen from the middle of April.
    monthly = {"kind": "monthly", "day": 31, "time": "09:15"}
    assert _latest(monthly, "UTC", "2027-04-15T00:00", "2027-01-01T00:00") == "2027-03-31T09:15"


def test_the_latest_start_follows_both_clock_changes_and_a_one_time_rule():
    # 02:30 does not exist on 14 March 2027 in New York: the day before is the latest.
    assert _latest({"kind": "daily", "time": "02:30"}, NEW_YORK, "2027-03-14T12:00", "2027-03-01T00:00") == (
        "2027-03-13T07:30"
    )
    # 01:30 comes twice on 7 November 2027: the earlier instant only.
    assert _latest({"kind": "daily", "time": "01:30"}, NEW_YORK, "2027-11-07T07:00", "2027-11-01T00:00") == (
        "2027-11-07T05:30"
    )
    once = {"kind": "once", "date": "2027-03-01", "time": "09:15"}
    assert _latest(once, "UTC", "2027-03-01T09:16", "2027-03-01T09:15") == "2027-03-01T09:15"
    assert _latest(once, "UTC", "2027-03-01T09:14", "2027-03-01T00:00") is None
