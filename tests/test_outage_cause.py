"""The likely cause of a site's lost connectivity, from its WAN record alone."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from netcontrol.outage_cause import DEGRADATION, ISP_LINK, POWER, UNKNOWN, VPN, likely_cause
from netcontrol.wan_facts import PowerSignal, SiteWan, WanSample, WanTunnel, WanUplink

LOST = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
NOW = LOST + timedelta(minutes=10)


def _at(minutes: float) -> str:
    """A time so many minutes after the drop, as the store writes it."""
    return (LOST + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def _link(name="wan1", state="up", **more) -> WanUplink:
    measured = {"loss_pct": 0.0, "latency_ms": 12.0, "measured_at": _at(5)} if state == "up" else {}
    return WanUplink(**({"device": "edge-1", "name": name, "state": state} | measured | more))


def _site(*uplinks, **more) -> SiteWan:
    known = {"tunnels": [], "observed_at": _at(5), "edge_online": True, "other_sites_down": 0}
    return SiteWan(site_id="S1", name="Branch", uplinks=list(uplinks), **(known | more))


def _dark(*uplinks, **more) -> SiteWan:
    return _site(*uplinks, **({"edge_online": False} | more))


def _samples(*last, usual=(0.0, 12.0)) -> list[WanSample]:
    """An hour of usual readings, then ``last``, five minutes apart and
    ending at the drop."""
    steady = [WanSample(_at(-m), *usual) for m in range(35, 95, 5)]
    return steady + [WanSample(_at(-5 * i), *values) for i, values in enumerate(reversed(last))]


LOSSY = _samples((8.0, 12.0), (20.0, 12.0))
SLOW = _samples((0.0, 180.0), (0.0, 240.0))


def _cause(site, now=NOW, lost_at: datetime | None = LOST):
    found = likely_cause(site, now=now, lost_at=lost_at)
    return found.cause, found.confidence, " ".join(found.evidence)


# ── One link down while another works ────────────────────────────────────────


def test_one_link_down_while_another_works():
    cause, confidence, evidence = _cause(_site(_link(), _link("wan2", "down", isp="Example Fibre")))
    assert (cause, confidence) == (ISP_LINK, "high")
    assert "wan2 (Example Fibre) is down." in evidence
    assert "wan1 works." in evidence


def test_link_down_and_tunnels_down_too():
    site = _site(_link(), _link("wan2", "down"), tunnels=[WanTunnel("edge-1", "hub", "down")])
    cause, confidence, evidence = _cause(site)
    assert (cause, confidence) == (ISP_LINK, "medium")
    assert "hub" in evidence


def test_link_that_works_on_the_standby_device_is_not_the_isps_fault():
    site = _site(_link(state="down"), _link(device="edge-2"))
    cause, _, evidence = _cause(site)
    assert cause == UNKNOWN
    assert "wan1 on edge-1 is down, but the same link works on another device." in evidence


def test_link_with_nothing_connected_is_not_down():
    cause, _, evidence = _cause(_site(_link(), _link("wan2", "not_connected")))
    assert cause == UNKNOWN
    assert "wan2 reads as not connected." in evidence


# ── Degradation ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("samples", "words"),
    [(LOSSY, "packet loss rose from 0% to at least 8%"), (SLOW, "latency rose from 12 ms to at least 180 ms")],
)
def test_loss_or_latency_rose_before_the_drop(samples, words):
    cause, confidence, evidence = _cause(_site(_link(), _link("wan2", "down", samples=samples)))
    assert (cause, confidence) == (DEGRADATION, "high")
    assert words in evidence
    assert "wan1 still works." in evidence


def test_only_link_degraded_and_then_the_site_went_dark():
    cause, confidence, _ = _cause(_dark(_link(state="down", samples=LOSSY)))
    assert (cause, confidence) == (DEGRADATION, "medium")


def test_degraded_link_that_still_reads_as_up():
    cause, confidence, evidence = _cause(_site(_link(samples=LOSSY)))
    assert (cause, confidence) == (DEGRADATION, "medium")
    assert "wan1 still reads as up." in evidence


def test_second_link_failed_without_a_rise():
    cause, confidence, evidence = _cause(_dark(_link(state="down", samples=LOSSY), _link("wan2", "down")))
    assert (cause, confidence) == (DEGRADATION, "low")
    assert "wan2 went down too, with no such rise." in evidence


@pytest.mark.parametrize(
    "samples",
    [
        # The drop itself: one part-lost period, then total loss.
        _samples((40.0, 12.0), (100.0, None)),
        # Always like this.
        _samples((8.0, 180.0), (8.0, 180.0), usual=(8.0, 180.0)),
        # Bad for a while, then fine again before the drop.
        _samples((20.0, 300.0), (20.0, 300.0), (0.0, 12.0), (0.0, 12.0)),
        # Nothing to compare with.
        [WanSample(_at(-5), 20.0, 300.0), WanSample(_at(0), 20.0, 300.0)],
        # The rise is long over, or came after the drop.
        [WanSample(_at(m), 0.0, 12.0) for m in (-300, -295)] + [WanSample(_at(m), 20.0, 300.0) for m in (-200, -195)],
        [WanSample(_at(m), 0.0, 12.0) for m in (-60, -10, -5)] + [WanSample(_at(m), 20.0, 300.0) for m in (5, 10)],
        # Not measured, or no usable time.
        [WanSample(_at(-5)), WanSample("", 20.0, 300.0)],
    ],
)
def test_readings_that_are_no_rise_before_the_drop(samples):
    assert _cause(_dark(_link(state="down", samples=samples)))[0] == UNKNOWN


# ── VPN or hub ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("peer_state", "words"), [("down", "hub is down itself."), ("up", "the trouble is in the VPN between them.")]
)
def test_tunnel_down_while_the_link_is_fine(peer_state, words):
    site = _site(_link(), tunnels=[WanTunnel("edge-1", "hub", "down", peer_state=peer_state)])
    cause, confidence, evidence = _cause(site)
    assert (cause, confidence) == (VPN, "high")
    assert "The tunnel to hub is down." in evidence
    assert "wan1 works." in evidence
    assert words in evidence


def test_tunnel_down_on_a_link_that_loses_packets_now():
    site = _site(_link(loss_pct=30.0), tunnels=[WanTunnel("edge-1", "hub", "down")])
    assert _cause(site)[0] == UNKNOWN


def test_tunnels_of_a_dark_site_do_not_blame_the_vpn():
    site = _dark(_link(), tunnels=[WanTunnel("edge-1", "hub", "down")])
    cause, _, evidence = _cause(site)
    assert cause == UNKNOWN
    assert "wan1 last read as up, which an offline device cannot confirm." in evidence


# ── Power ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("state", "at", "confidence"), [("lost", 1, "high"), ("on_battery", -40, "medium")])
def test_power_problem_around_the_drop(state, at, confidence):
    site = _dark(_link(state="down"), power=[PowerSignal("ups-1", state, _at(at))])
    cause, found, evidence = _cause(site)
    assert (cause, found) == (POWER, confidence)
    assert "ups-1" in evidence


@pytest.mark.parametrize(
    "power",
    [
        [PowerSignal("ups-1", "lost", _at(-600))],
        [PowerSignal("ups-1", "on_battery", _at(-40)), PowerSignal("ups-1", "ok", _at(-20))],
        [PowerSignal("ups-1", "lost", _at(60))],
    ],
)
def test_power_signals_that_do_not_belong_to_the_drop(power):
    assert _cause(_dark(_link(state="down"), power=power), now=LOST + timedelta(minutes=65))[0] == UNKNOWN


@pytest.mark.parametrize("back", [0, 5, 20])
@pytest.mark.parametrize(("state", "confidence"), [("lost", "high"), ("on_battery", "medium")])
def test_power_that_came_back_after_the_drop_still_counts(state, confidence, back):
    power = [PowerSignal("ups-1", "ok", _at(back)), PowerSignal("ups-1", state, _at(-1))]
    cause, found, evidence = _cause(_dark(_link(state="down"), power=power), now=LOST + timedelta(minutes=25))
    assert (cause, found) == (POWER, confidence)
    assert "Its power has come back since." in evidence


# ── Unknown ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("state", ["up", "down", "not_connected", None])
def test_single_link_site_dark_alone_is_unknown_and_isolated(state):
    cause, confidence, evidence = _cause(_dark(_link(state=state, isp="Example Fibre")))
    assert (cause, confidence) == (UNKNOWN, "low")
    assert "isolated to this site" in evidence
    assert "The site has one WAN link" in evidence
    assert "Example Fibre" not in evidence


@pytest.mark.parametrize(
    ("others", "words"),
    [(None, "is not known"), (1, "One other site is down too"), (3, "3 other sites are down too")],
)
def test_not_called_isolated_when_other_sites_are_down_or_not_known(others, words):
    cause, _, evidence = _cause(_dark(_link(state="down"), other_sites_down=others))
    assert cause == UNKNOWN
    assert words in evidence
    assert "No other site is down" not in evidence


def test_both_links_of_a_dark_site_down():
    cause, _, evidence = _cause(_dark(_link(state="down"), _link("wan2", "down")))
    assert cause == UNKNOWN
    assert "wan1 and wan2 read as down." in evidence


def test_site_with_no_wan_reading():
    cause, confidence, evidence = _cause(_site(observed_at=None, edge_online=None))
    assert (cause, confidence) == (UNKNOWN, "low")
    assert "There is no WAN reading for this site." in evidence


# ── Conflicting evidence ─────────────────────────────────────────────────────


def test_power_signal_at_a_site_that_is_still_online():
    site = _site(_link(), _link("wan2", "down"), power=[PowerSignal("ups-1", "on_battery", _at(0))])
    cause, confidence, evidence = _cause(site)
    assert (cause, confidence) == (ISP_LINK, "medium")
    assert "ups-1 was running on battery. That speaks for a power problem." in evidence


def test_power_lost_and_the_link_degraded():
    site = _dark(_link(state="down", samples=LOSSY), power=[PowerSignal("ups-1", "lost", _at(0))])
    cause, confidence, evidence = _cause(site)
    assert (cause, confidence) == (POWER, "medium")
    assert "which speaks for the link" in evidence


def test_devices_disagree_about_the_power():
    power = [PowerSignal("ups-1", "lost", _at(0)), PowerSignal("ups-2", "ok", _at(5))]
    cause, confidence, evidence = _cause(_dark(_link(state="down"), power=power))
    assert (cause, confidence) == (POWER, "medium")
    assert "ups-2 reported good power" in evidence


def test_offline_device_whose_other_link_reads_as_up():
    cause, _, evidence = _cause(_dark(_link(), _link("wan2", "down")))
    assert cause == UNKNOWN
    assert "wan1 last read as up" in evidence


@pytest.mark.parametrize("state", ["up", "degraded"])
@pytest.mark.parametrize(
    ("other", "samples"), [("up", []), ("down", []), ("up", LOSSY), (None, [])], ids=["up", "down", "rise", "unread"]
)
def test_offline_device_beside_an_online_one(state, other, samples):
    stale = _link("wan1", state, device="edge-2", device_offline=True, samples=samples)
    site = _site(_link("wan1", other), stale, tunnels=[WanTunnel("edge-1", "hub", "down")])
    _, _, evidence = _cause(site)
    assert "works on another device" not in evidence
    for sentence in evidence.split(". "):
        if "wan1 on edge-2" in sentence and "cannot confirm" not in sentence:
            assert not re.search(r"\b(works?|still|reads? as (up|working))\b", sentence)


def test_offline_device_does_not_make_a_down_link_the_isps_fault():
    stale = _link("wan2", device="edge-2", device_offline=True)
    cause, _, evidence = _cause(_site(_link(state="down"), stale))
    assert cause == UNKNOWN
    assert "wan2 on edge-2 last read as up, which an offline device cannot confirm." in evidence
    assert "no link reads as up" not in evidence


def test_tunnel_down_and_one_of_two_links_degraded():
    site = _site(_link(), _link("wan2", samples=LOSSY), tunnels=[WanTunnel("edge-1", "hub", "down")])
    cause, confidence, evidence = _cause(site)
    assert (cause, confidence) == (VPN, "medium")
    assert "On wan2, packet loss rose from 0% to at least 8%" in evidence


@pytest.mark.parametrize(
    ("trouble", "words"),
    [
        ({"samples": LOSSY}, "On wan1, packet loss rose from 0% to at least 8%"),
        ({"samples": SLOW}, "On wan1, latency rose from 12 ms to at least 180 ms"),
        ({"loss_pct": 30.0}, "wan1 loses 30% of its packets now."),
        ({"state": "degraded"}, "wan1 reads as degraded."),
    ],
)
def test_surviving_link_is_in_trouble_itself(trouble, words):
    cause, confidence, evidence = _cause(_site(_link(**trouble), _link("wan2", "down")))
    assert (cause, confidence) == (ISP_LINK, "medium")
    assert words in evidence
    assert "wan1 works." not in evidence
    # The same when the link that went down had degraded first.
    cause, confidence, evidence = _cause(_site(_link(**trouble), _link("wan2", "down", samples=LOSSY)))
    assert (cause, confidence) == (DEGRADATION, "medium")
    assert words in evidence


# ── Stale and missing readings ───────────────────────────────────────────────


def _link_down(**more):
    return _site(_link(), _link("wan2", "down"), **more)


def _tunnel_down(**more):
    return _site(_link(), tunnels=[WanTunnel("edge-1", "hub", "down")], **more)


def _degraded(**more):
    return _site(_link(), _link("wan2", "down", samples=LOSSY), **more)


@pytest.mark.parametrize(("build", "cause"), [(_link_down, ISP_LINK), (_tunnel_down, VPN), (_degraded, DEGRADATION)])
def test_stale_reading_gives_low_confidence(build, cause):
    before = _cause(build(observed_at=_at(-20)))
    assert before[:2] == (cause, "low")
    assert "from before the connection was lost" in before[2]
    old = _cause(build(), now=LOST + timedelta(hours=5))
    assert old[:2] == (cause, "low")
    assert "The WAN reading is old" in old[2]


@pytest.mark.parametrize("build", [_link_down, _tunnel_down, _degraded])
def test_reading_without_a_time_lowers_the_confidence(build):
    assert _cause(build())[1] == "high"
    assert _cause(build(observed_at=None))[1] == "medium"


def test_unknown_time_of_the_drop_lowers_the_confidence():
    assert _cause(_link_down(), lost_at=None)[:2] == (ISP_LINK, "medium")
    # Without it nothing is known to have risen "before the drop".
    assert _cause(_degraded(), lost_at=None)[:2] == (ISP_LINK, "medium")


def test_unknown_device_state_lowers_the_confidence():
    assert _cause(_link_down(edge_online=None))[:2] == (ISP_LINK, "medium")


@pytest.mark.parametrize("more", [{"loss_pct": None}, {"measured_at": None}, {"measured_at": _at(-300)}])
def test_missing_or_old_loss_reading_lowers_the_confidence(more):
    site = _site(_link(**more), tunnels=[WanTunnel("edge-1", "hub", "down")])
    cause, confidence, evidence = _cause(site)
    assert (cause, confidence) == (VPN, "medium")
    assert "There is no recent loss reading for the working link." in evidence


def test_stale_wan_reading_does_not_overrule_a_power_signal():
    site = _site(_link(), observed_at=_at(-20), power=[PowerSignal("ups-1", "lost", _at(0))])
    assert _cause(site)[:2] == (POWER, "medium")


def test_power_signal_without_a_time():
    site = _dark(_link(state="down"), power=[PowerSignal("ups-1", "lost")])
    assert _cause(site)[:2] == (POWER, "medium")


@pytest.mark.parametrize("days", [1, 90])
def test_old_power_signal_when_the_time_of_the_drop_is_unknown(days):
    site = _dark(_link(state="down"), power=[PowerSignal("ups-1", "lost", _at(-days * 24 * 60))])
    cause, _, evidence = _cause(site, lost_at=None)
    assert cause == UNKNOWN
    assert "A power problem at ups-1 is too long ago to count." in evidence


def test_recent_power_signal_when_the_time_of_the_drop_is_unknown():
    lost = PowerSignal("ups-1", "lost", _at(-20))
    assert _cause(_dark(_link(state="down"), power=[lost]), lost_at=None)[:2] == (POWER, "medium")
    site = _dark(_link(state="down"), power=[lost, PowerSignal("ups-1", "ok", _at(-10))])
    assert _cause(site, lost_at=None)[:2] == (POWER, "low")


def test_surviving_link_without_a_loss_reading_lowers_the_confidence():
    site = _site(_link(loss_pct=None), _link("wan2", "down"))
    assert _cause(site)[:2] == (ISP_LINK, "medium")
