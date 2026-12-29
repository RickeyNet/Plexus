"""The likely cause of one site's lost connectivity, from its WAN record.

``likely_cause`` reads a ``netcontrol.wan_facts.SiteWan`` and nothing else: no
database, no network, no vendor. It answers with one of ``CAUSES``, how sure
it is and the evidence in plain words. The rules, first match wins:

1. ``POWER``: a power signal around the drop, unless a reading taken after
   the drop shows the site still online.
2. ``REGIONAL``: other sites in the area lost the same ISP at about the same
   time (``netcontrol.regional_outage`` compares them).
3. ``DEGRADATION``: loss or latency rose on a link right before it dropped.
4. ``ISP_LINK``: a link is down while another one works.
5. ``VPN``: a tunnel is down while the links are fine.
6. ``DEGRADATION``: as 3, on a link that still reads as up.
7. ``UNKNOWN``: nothing above. A site that is dark on its only link lands
   here: a failed link, a failed device and a power cut look the same from
   outside, so the provider is not blamed.

Each reading that is missing, or that speaks against the cause, takes the
confidence down one level. A stale WAN reading takes it to the lowest, except
for ``POWER``, which does not rest on that reading: there it counts as one.
``REGIONAL`` does not rest on it either: how sure it is follows from how many
sites are affected.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

from netcontrol.integrations.traffic import parse_time
from netcontrol.wan_facts import (
    SAMPLE_HISTORY,
    PowerSignal,
    RegionalOutage,
    SiteWan,
    WanSample,
    WanUplink,
)

POWER = "power"
REGIONAL = "regional_isp_outage"
DEGRADATION = "circuit_degradation"
ISP_LINK = "isp_link_down"
VPN = "vpn"
UNKNOWN = "unknown"
CAUSES = (REGIONAL, ISP_LINK, DEGRADATION, VPN, POWER, UNKNOWN)
CONFIDENCES = ("low", "medium", "high")

# A reading older than this no longer says how the site is now.
STALE_AFTER = timedelta(hours=1)
# "Right before the drop", and what it is compared with.
RECENT = timedelta(minutes=30)
BASELINE = SAMPLE_HISTORY
# How much of a change is a rise. Both conditions of a measure must hold.
LOSS_FLOOR_PCT = 5.0
LOSS_RISE_PCT = 5.0
LATENCY_FACTOR = 2.0
LATENCY_RISE_MS = 50.0
# A power signal this long before the drop (a UPS runs for a while first) or
# after it (the drop is noticed late, or the signal is) belongs to the drop.
POWER_BEFORE = timedelta(hours=2)
POWER_AFTER = timedelta(minutes=15)
# A regional outage with this many sites, or this share of the comparable
# ones, is likelier than one with fewer.
REGIONAL_SITES = 5
REGIONAL_SHARE = 0.5


@dataclass
class OutageCause:
    cause: str
    confidence: str
    evidence: list[str]
    # The counts behind ``REGIONAL``; ``None`` for any other cause.
    regional: RegionalOutage | None = None


@dataclass
class _Case:
    """What is held against and for one answer while it is put together."""

    level: int
    evidence: list[str] = field(default_factory=list)

    def doubt(self, text: str, levels: int = 1) -> None:
        self.evidence.append(text)
        self.level -= levels

    def result(self, cause: str) -> OutageCause:
        level = 0 if cause == UNKNOWN else max(0, self.level)
        return OutageCause(cause, CONFIDENCES[level], self.evidence)


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _name(site: SiteWan, uplink: WanUplink) -> str:
    """The link's name, with its device when the site has several."""
    several = len({u.device for u in site.uplinks}) > 1
    return f"{uplink.name} on {uplink.device_name or uplink.device}" if several else uplink.name


def _names(site: SiteWan, uplinks: list[WanUplink]) -> str:
    return _join([_name(site, u) for u in uplinks])


def _with_isp(site: SiteWan, uplink: WanUplink) -> str:
    name = _name(site, uplink)
    return f"{name} ({uplink.isp})" if uplink.isp else name


def _rise(uplink: WanUplink, lost_at: datetime | None) -> str | None:
    """How loss or latency rose on ``uplink`` right before ``lost_at``, in
    words; ``None`` when it did not or cannot be told.

    The last two readings must both be raised: the period in which a link
    drops reads as part loss, which is the drop itself and not a warning of
    it. A reading of total loss is the outage too and is left out."""
    if lost_at is None:
        return None
    timed = [(at, s) for s in uplink.samples if (at := parse_time(s.at)) is not None]
    before = sorted(
        ((at, s) for at, s in timed if lost_at - BASELINE <= at <= lost_at and (s.loss_pct or 0) < 100),
        key=lambda pair: pair[0],
    )

    def compare(read: Callable[[WanSample], float | None]) -> tuple[float, float] | None:
        """The usual value and the lower one of the last two."""
        values = [(at, value) for at, s in before if (value := read(s)) is not None]
        usual = [value for at, value in values if at < lost_at - RECENT]
        last = [value for at, value in values if at >= lost_at - RECENT][-2:]
        return (median(usual), min(last)) if usual and len(last) == 2 else None

    parts = []
    loss = compare(lambda s: s.loss_pct)
    if loss and loss[1] >= LOSS_FLOOR_PCT and loss[1] - loss[0] >= LOSS_RISE_PCT:
        parts.append(f"packet loss rose from {loss[0]:.0f}% to at least {loss[1]:.0f}%")
    latency = compare(lambda s: s.latency_ms)
    if latency and latency[1] >= LATENCY_FACTOR * latency[0] and latency[1] - latency[0] >= LATENCY_RISE_MS:
        parts.append(f"latency rose from {latency[0]:.0f} ms to at least {latency[1]:.0f} ms")
    return " and ".join(parts) or None


@dataclass
class _Power:
    # The power problems that belong to the drop, one signal a device.
    bad: list[PowerSignal] = field(default_factory=list)
    # Devices of ``bad`` whose power came back since.
    restored: set[str] = field(default_factory=set)
    # Devices with good power since the drop and no problem.
    good: list[str] = field(default_factory=list)
    # Devices whose last problem is too long ago to belong to the drop.
    old: list[str] = field(default_factory=list)

    def words(self) -> list[str]:
        return [
            (f"{s.device} reported that it lost power." if s.state == "lost" else f"{s.device} was running on battery.")
            + (" Its power has come back since." if s.device in self.restored else "")
            for s in self.bad
        ]


def _power(site: SiteWan, lost_at: datetime | None, now: datetime) -> _Power:
    """What the power signals say about the drop. Power that came back before
    the drop ends a problem; power that came back after it does not. When the
    time of the drop is not known, a problem has to be recent as of ``now``.
    A signal with no time counts only when its device gave none with one."""
    out = _Power()
    around = lost_at or now
    for device in dict.fromkeys(s.device for s in site.power):
        signals = [s for s in site.power if s.device == device]
        timed = sorted(
            ((at, s) for s in signals if (at := parse_time(s.at)) is not None),
            key=lambda pair: pair[0],
        )
        if not timed:
            out.bad += [s for s in signals if s.state in ("lost", "on_battery")][-1:]
            continue
        ok = [at for at, s in timed if s.state == "ok"]
        problems = [(at, s) for at, s in timed if s.state in ("lost", "on_battery") and at <= around + POWER_AFTER]
        if problems:
            at, signal = problems[-1]
            if lost_at is None or not any(at < back < lost_at for back in ok):
                if at < around - POWER_BEFORE:
                    out.old.append(device)
                    continue
                out.bad.append(signal)
                if any(back > at for back in ok):
                    out.restored.add(device)
                continue
        if lost_at is not None and any(lost_at <= at <= lost_at + POWER_AFTER for at in ok):
            out.good.append(device)
    return out


def _spread(site: SiteWan) -> str:
    """Whether other sites are down too, in words."""
    if site.other_sites_down is None:
        return "Whether other sites are down too is not known."
    if site.other_sites_down == 0:
        return "No other site is down: the trouble is isolated to this site."
    if site.other_sites_down == 1:
        return "One other site is down too, so the trouble may not be isolated to this site."
    return f"{site.other_sites_down} other sites are down too, so the trouble may not be isolated to this site."


def _regional_words(found: RegionalOutage) -> str:
    return (
        f"{found.affected} of {found.comparable} comparable sites lost {found.isp} "
        f"within {found.minutes} minutes of each other."
    )


def regional_cause(found: RegionalOutage, more: Sequence[str] = ()) -> OutageCause:
    """The cause of a site that is part of a regional outage; ``more`` is
    what the site's own readings add to the evidence."""
    area = "in the same city" if found.radius_km is None else f"within about {found.radius_km} km"
    evidence = [_regional_words(found), f"Comparable sites use the same ISP {area}."]
    if found.others_work:
        evidence.append("Sites on other ISPs in the area did not go down with them.")
    many = found.affected >= REGIONAL_SITES
    most = found.affected >= REGIONAL_SHARE * found.comparable
    return OutageCause(REGIONAL, CONFIDENCES[many + most], [*evidence, *more], found)


def add_outside(cause: dict, mark: str, line: str, backs: Sequence[str]) -> None:
    """Add what an outside source reports to a cause in its stored form.

    ``mark`` names the source first (then what kind of report, so one is told
    once) and ``backs`` the causes the report speaks for: such a cause is one
    level surer, once for each source. Nothing here lowers a confidence."""
    outside = dict(cause.get("outside") or {})
    source = mark.split()[0]
    backed = any(k.split()[0] == source and cause["cause"] in note["backs"] for k, note in outside.items())
    if cause["cause"] in backs and not backed:
        level = CONFIDENCES.index(cause["confidence"])
        cause["confidence"] = CONFIDENCES[min(level + 1, len(CONFIDENCES) - 1)]
    cause["evidence"] = [*cause["evidence"], line]
    cause["outside"] = {**outside, mark: {"line": line, "backs": list(backs)}}


def keep_outside(stored: str | None, cause: dict) -> dict:
    """``cause``, which is about to replace ``stored``, with what outside
    sources had added to that: a source that no longer answers takes nothing
    back."""
    try:
        replaced = dict(cause)
        for mark, note in json.loads(stored or "{}").get("outside", {}).items():
            add_outside(replaced, mark, note["line"], note["backs"])
        return replaced
    except AttributeError, KeyError, TypeError, ValueError:
        return cause


def keep_earlier(stored: str | None, cause: dict) -> dict:
    """``cause``, which is about to replace ``stored`` on an open alert. A
    regional outage keeps what was thought before it as
    ``thought_at_the_time``, ``None`` for no cause; over another regional one
    (more sites joined) what that one kept stays."""
    if cause.get("cause") != REGIONAL:
        return cause
    try:
        before = json.loads(stored or "null")
    except ValueError:
        before = None
    if not isinstance(before, dict):
        before = None
    if before is None or before.get("cause") != REGIONAL:
        return {**cause, "thought_at_the_time": before}
    if "thought_at_the_time" not in before:
        return cause
    return {**cause, "thought_at_the_time": before["thought_at_the_time"]}


def later_cause(
    earlier: dict | None, on_battery: Sequence[str], found_after: Sequence[str], restarted: Sequence[str]
) -> OutageCause | None:
    """The cause of an outage that is over, from the devices of the site that
    ran on battery or restarted during it, or were first found on battery right
    after it (``found_after``); ``None`` when what was said then (``earlier``,
    ``None`` for nothing) stands.

    A UPS on battery is a power signal and outweighs another cause, as in
    ``likely_cause``. A restart alone can be a planned one, so it only
    explains an outage that had no known cause."""
    before = (earlier or {}).get("cause")
    battery = bool(on_battery or found_after)
    if before == POWER or not (battery or restarted):
        return None
    unexplained = before in (None, UNKNOWN)
    if not battery and not unexplained:
        return None
    case = _Case(int(battery) + int(battery and bool(restarted)) - int(not unexplained))
    case.evidence += [f"{device} was running on battery during the outage." for device in on_battery]
    case.evidence += [f"{device} was found on battery right after the site came back." for device in found_after]
    case.evidence += [f"{device} restarted during the outage." for device in restarted]
    if not battery:
        case.evidence.append("No UPS reported running on battery, and a planned restart would look the same.")
    if earlier:
        label = str(before).replace("_", " ")
        case.evidence.append(
            f"At the time of the outage the cause was thought to be {label} ({earlier.get('confidence')} confidence)."
        )
    else:
        case.evidence.append("No cause was given at the time of the outage.")
    return case.result(POWER)


def likely_cause(site: SiteWan, *, now: datetime, lost_at: datetime | None = None) -> OutageCause:
    """Why ``site`` most likely lost its connectivity at ``lost_at`` (``None``
    when that is not known). Times are aware; ``now`` only tells how old the
    readings are."""
    observed = parse_time(site.observed_at)
    before_drop = observed is not None and lost_at is not None and observed < lost_at
    dark = site.edge_online is False

    # An offline device cannot say that its link works.
    read_up = [u for u in site.uplinks if u.state in ("up", "degraded")]
    working = [] if dark else [u for u in read_up if not u.device_offline]
    stale_up = [u for u in read_up if u not in working]
    down = [u for u in site.uplinks if u.state == "down"]
    unread = [u for u in site.uplinks if u.state is None]
    # The same link working on another device of the site (a standby pair):
    # that device lost it, the provider did not.
    elsewhere = [u for u in down if any(w.name == u.name and w.device != u.device for w in working)]
    down = [u for u in down if u not in elsewhere]
    rises = [(u, words) for u in site.uplinks if (words := _rise(u, lost_at))]
    risen = [u for u, _ in rises]
    fine = [u for u in working if u.state == "up" and u not in risen and not _lossy_now(u, now)]
    tunnels_down = [t for t in site.tunnels if t.state == "down"]
    power = _power(site, lost_at, now)
    alive = observed is not None and not before_drop and (site.edge_online is True or bool(working))

    def reading_age(case: _Case, stale_levels: int = len(CONFIDENCES)) -> None:
        if observed is None:
            case.doubt("There is no time on the WAN reading, so it may be old.")
        elif before_drop:
            case.doubt("The WAN reading is from before the connection was lost.", stale_levels)
        elif now - observed > STALE_AFTER:
            case.doubt("The WAN reading is old, so the site may have changed since.", stale_levels)
        if lost_at is None:
            case.doubt("When the connection was lost is not known.")

    def power_conflict(case: _Case) -> None:
        for words in power.words():
            case.doubt(f"{words} That speaks for a power problem.")

    def ailing(uplink: WanUplink) -> str | None:
        """What is wrong with a link that works, in words."""
        name = _name(site, uplink)
        found = []
        if uplink.state == "degraded":
            found.append(f"{name} reads as degraded.")
        found += [f"On {name}, {words} before the connection was lost." for u, words in rises if u == uplink]
        if _lossy_now(uplink, now):
            found.append(f"{name} loses {uplink.loss_pct:.0f}% of its packets now.")
        return " ".join(found) or None

    def degradation(found: list[tuple[WanUplink, str]], level: int) -> OutageCause:
        case = _Case(level)
        for uplink, words in found:
            case.evidence.append(f"On {_with_isp(site, uplink)}, {words} before the connection was lost.")
        links = [u for u, _ in found]
        # A dark site lost every link it had, whatever they last read as.
        lost = [u for u in site.uplinks if u.state != "not_connected"] if dark else down
        steady = [u for u in lost if u not in links]
        if steady:
            case.doubt(f"{_names(site, steady)} went down too, with no such rise.")
        others = [u for u in working if u not in links]
        if others:
            verb = "last read as working" if before_drop else "still works" if len(others) == 1 else "still work"
            case.evidence.append(f"{_names(site, others)} {verb}.")
        for uplink in others:
            if trouble := ailing(uplink):
                case.doubt(trouble)
        still_up = [u for u in links if u in working and not before_drop]
        if still_up:
            case.evidence.append(f"{_names(site, still_up)} still reads as up.")
            if any(u in fine for u in others):
                case.doubt("Another link was there to take over.")
        power_conflict(case)
        reading_age(case)
        return case.result(DEGRADATION)

    if power.bad and not alive:
        case = _Case(2 if any(s.state == "lost" for s in power.bad) else 1, power.words())
        if power.restored and lost_at is None:
            case.doubt("Whether the power came back before or after the connection was lost is not known.")
        if any(parse_time(s.at) is None for s in power.bad):
            case.doubt("There is no time on a power signal, so it may be old.")
        for device in power.good:
            case.doubt(f"{device} reported good power after the connection was lost.")
        for uplink, words in rises:
            case.doubt(f"On {_name(site, uplink)}, {words} before the connection was lost, which speaks for the link.")
        if working and observed is None:
            case.doubt(f"{_names(site, working)} {'reads' if len(working) == 1 else 'read'} as up.")
        if site.regional:
            case.doubt(f"{_regional_words(site.regional)} That speaks for the ISP.")
        reading_age(case, stale_levels=1)
        return case.result(POWER)

    if site.regional:
        own = [f"On {_name(site, uplink)}, {words} before the connection was lost." for uplink, words in rises]
        own += [f"{words} That speaks for a power problem." for words in power.words()]
        return regional_cause(site.regional, own)

    dropped = [(u, words) for u, words in rises if dark or before_drop or u.device_offline or u.state not in ("up", "degraded")]
    if dropped:
        # Sure only when the site itself still reports that the link is down.
        seen = working and any(u in down for u, _ in dropped)
        return degradation(dropped, 2 if seen else 1)

    if down and working:
        case = _Case(2)
        verb = "is" if len(down) == 1 else "are"
        case.evidence.append(f"{_join([_with_isp(site, u) for u in down])} {verb} down.")
        if fine:
            case.evidence.append(f"{_names(site, fine)} {'works' if len(fine) == 1 else 'work'}.")
            if all(_measured_now(u, now) is None for u in fine):
                case.doubt("There is no recent loss reading for the working link.")
        for uplink in working:
            if trouble := ailing(uplink):
                # One healthy link is enough to say that another one works.
                case.doubt(f"{_name(site, uplink)} still carries traffic, but not well. {trouble}", 0 if fine else 1)
        if tunnels_down:
            case.doubt(f"VPN tunnels are down as well: {_join([t.peer for t in tunnels_down])}.")
        if site.edge_online is None:
            case.doubt("Whether the site's WAN device still reports is not known.")
        power_conflict(case)
        reading_age(case)
        return case.result(ISP_LINK)

    if tunnels_down and fine and not down:
        case = _Case(2)
        for tunnel in tunnels_down:
            case.evidence.append(f"The tunnel to {tunnel.peer} is down.")
            if tunnel.peer_state == "down":
                case.evidence.append(f"{tunnel.peer} is down itself.")
            elif tunnel.peer_state == "up":
                case.evidence.append(f"{tunnel.peer} is up, so the trouble is in the VPN between them.")
        case.evidence.append(f"{_names(site, fine)} {'works' if len(fine) == 1 else 'work'}.")
        if site.other_sites_down:
            case.evidence.append(_spread(site))
        if all(_measured_now(u, now) is None for u in fine):
            case.doubt("There is no recent loss reading for the working link.")
        if unread:
            case.doubt(f"There is no state for {_names(site, unread)}.")
        for uplink in working:
            if trouble := ailing(uplink):
                case.doubt(trouble)
        if site.edge_online is None:
            case.doubt("Whether the site's WAN device still reports is not known.")
        power_conflict(case)
        reading_age(case)
        return case.result(VPN)

    if rises:
        return degradation(rises, 1)

    case = _Case(0)
    if dark:
        case.evidence.append("The site's WAN device does not report any more.")
    if down:
        case.evidence.append(f"{_names(site, down)} {'reads' if len(down) == 1 else 'read'} as down.")
    if elsewhere:
        case.evidence.append(f"{_names(site, elsewhere)} is down, but the same link works on another device.")
    if stale_up:
        case.evidence.append(f"{_names(site, stale_up)} last read as up, which an offline device cannot confirm.")
    if working:
        case.evidence.append(f"{_names(site, working)} {'reads' if len(working) == 1 else 'read'} as up.")
        case.evidence += [trouble for u in working if (trouble := ailing(u))]
        if tunnels_down:
            case.evidence.append(f"VPN tunnels are down: {_join([t.peer for t in tunnels_down])}.")
    if site.edge_online and not read_up and down:
        case.evidence.append("The site's WAN device still reports, although no link reads as up.")
    if unread:
        case.evidence.append(f"There is no state for {_names(site, unread)}.")
    unplugged = [u for u in site.uplinks if u.state == "not_connected"]
    if unplugged:
        verb = "reads" if len(unplugged) == 1 else "read"
        case.evidence.append(f"{_names(site, unplugged)} {verb} as not connected.")
    if not site.uplinks:
        case.evidence.append("There is no WAN reading for this site.")
    case.evidence += power.words()
    if power.old:
        case.evidence.append(f"A power problem at {_join(power.old)} is too long ago to count.")
    in_use = [u for u in site.uplinks if u not in unplugged] or site.uplinks
    if not alive and not working and len({u.name for u in in_use}) == 1:
        case.evidence.append(
            "The site has one WAN link, so a failed link, a failed device and a power cut look the same from outside."
        )
    if site.uplinks or observed:
        reading_age(case)
    case.evidence.append(_spread(site))
    return case.result(UNKNOWN)


def _measured_now(uplink: WanUplink, now: datetime) -> float | None:
    """The link's current loss; ``None`` when not measured or too old."""
    at = parse_time(uplink.measured_at)
    return uplink.loss_pct if at is not None and now - at <= STALE_AFTER else None


def _lossy_now(uplink: WanUplink, now: datetime) -> bool:
    return (_measured_now(uplink, now) or 0) >= LOSS_FLOOR_PCT
