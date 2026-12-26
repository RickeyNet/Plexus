"""Which ports of which protocol a rule set lets through.

A port set says, for each protocol the trace asks about (``tcp``, ``udp``
and ``icmp`` for any traffic, else the one asked), the status of every port
asked about (one port, or 0-65535): ``ok`` (allowed), ``partial`` (allowed
for only part of the addresses asked about), ``unknown`` (a rule that may
or may not match makes the difference, rules were cut at collection, the
default action or the rule set itself was not collected) or ``blocked``. ICMP has no
ports: the whole protocol has one status. Sets combine port by port, the
worst status winning, as ``model.worst`` ranks them.

Rules are seen through ``Match``: how much of the addresses asked about a
rule covers (``FULL``, ``PART`` or ``NONE``, as in ``model``), its protocol,
the ports on the side the set enumerates (the destination port of a
request, the source port of a reply), the ports on the other side, and its
action. ``Shares`` divides the traffic among the rules of an ordered set,
the first that covers a port deciding it: the tracer's rule set evaluator
takes both the status of the whole and the port set from it, so a set asked
about every port agrees with the status of any one of them. ``first_match``
is the port set alone; ``allow_list`` evaluates an unordered union of allow
rules (AWS security groups).

Self-contained (``aws.reachability`` uses it, and ``model`` imports that
module); the statuses and covers are the values ``model`` uses. Pure (no I/O).
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from typing import Any

OK, BLOCKED, PARTIAL, UNKNOWN = "ok", "blocked", "partial", "unknown"
FULL, PART, NONE = 2, 1, 0
PROTOCOLS = ("tcp", "udp", "icmp")
ALL_PORTS = (0, 65535)

_RANK = {OK: 0, PARTIAL: 1, UNKNOWN: 2, BLOCKED: 3}
_ALLOWING = ("allow", "trust", "fastpath", "analyze")
_ANY_PROTOCOL = ("", "any", "all", "ip", "-1")
_PROTOCOL_NUMBERS = {"6": "tcp", "17": "udp", "1": "icmp", "58": "icmpv6"}
_WORDS = ((OK, "allowed", "allowed"), (PARTIAL, "partial", "in part"), (UNKNOWN, "unknown", "not decided"))

Segment = tuple[int, int, str]
Range = tuple[int, int]


@dataclass(frozen=True)
class Asked:
    """The traffic asked about: ``protocol`` (``""``: any), the ports of the
    side the set enumerates and those of the other side (``None``: every port)."""

    protocol: str
    ports: tuple[int, int] | None = None
    fixed: tuple[int, int] | None = None

    @property
    def protocols(self) -> tuple[str, ...]:
        return (self.protocol,) if self.protocol else PROTOCOLS

    def span(self, protocol: str) -> Range:
        """The ports asked about of ``protocol`` (ICMP: a single position)."""
        if protocol == "icmp":
            return (0, 0)
        return self.ports or ALL_PORTS


@dataclass(frozen=True)
class Match:
    """One rule: ``cover`` of the addresses (and zones, selectors...) asked
    about, ``protocol``, ``ports`` on the enumerated side (an expression such
    as ``"80,443"``, a ``(low, high)`` pair or a list of them, ``None`` for
    every port; ``None`` in a pair is an open end, as AWS writes it),
    ``action``, ``other_ports`` (an expression matched against
    ``Asked.fixed``), ``unresolved`` (it also matches on something
    Plexus cannot evaluate) and ``exceptions``, the traffic the rule leaves
    to the rules after it: each a ``Match`` of its own, whose action says
    nothing, and which may apply when it is ``unresolved``."""

    cover: int
    protocol: str
    ports: Any
    action: str
    other_ports: Any = None
    unresolved: bool = False
    exceptions: tuple[Match, ...] = ()


@dataclass(frozen=True)
class Ports:
    """Per protocol, sorted segments ``(low, high, status)`` covering the
    ports asked about."""

    asked: Asked
    segments: dict[str, tuple[Segment, ...]] = field(default_factory=dict)


# ── Ranges ──────────────────────────────────────────────────────────────────


def _protocol(raw: Any) -> str:
    """A rule's protocol, normalised as ``model.protocol_match`` reads it
    (``any`` for every protocol)."""
    text = str(raw or "").strip().lower()
    text = _PROTOCOL_NUMBERS.get(text, text)
    return "any" if text in _ANY_PROTOCOL else text


def _pair(low: Any, high: Any) -> Range:
    if low is None and high is None:
        return ALL_PORTS
    low = 0 if low is None else int(low)
    return (low, low if high is None else int(high))


def _ranges(expression: Any) -> list[Range] | None:
    """The port ranges of an expression; ``None`` when it cannot be read
    (``model.ports_match`` counts such a rule as covering in part)."""
    if expression is None:
        return [ALL_PORTS]
    if isinstance(expression, tuple) and len(expression) == 2 and not isinstance(expression[0], tuple):
        return [_pair(*expression)]
    if isinstance(expression, list):
        found: list[Range] = []
        for each in expression:
            if isinstance(each, tuple):
                found.append(_pair(*each))
                continue
            parsed = _ranges(each)
            if parsed is None:
                return None
            found.extend(parsed)
        return found or [ALL_PORTS]
    text = str(expression or "").strip().lower()
    if text in ("", "any", "*"):
        return [ALL_PORTS]
    ranges: list[Range] = []
    for part in text.replace(" ", "").split(","):
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not match:
            return None
        ranges.append(_pair(int(match.group(1)), int(match.group(2) or match.group(1))))
    return ranges


def _merge(ranges: list[Range]) -> list[Range]:
    merged: list[Range] = []
    for low, high in sorted(ranges):
        if merged and low <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], high))
        else:
            merged.append((low, high))
    return merged


def _clip(ranges: list[Range], span: Range) -> list[Range]:
    return _merge(
        [(max(low, span[0]), min(high, span[1])) for low, high in ranges if low <= span[1] and high >= span[0]]
    )


# The three below take and give ranges as ``_merge`` gives them: sorted, apart.
# Rule sets run to thousands of rules, each for a port or two: these cost what
# the shorter list is long, not what the longer one is.


def _reached(ranges: list[Range], port: int) -> int:
    """The position of the first of ``ranges`` that ends at ``port`` or after it."""
    after = bisect_right(ranges, (port, ALL_PORTS[1]))
    return after - 1 if after and ranges[after - 1][1] >= port else after


def _join(kept: list[Range], ranges: list[Range]) -> list[Range]:
    """What is in either of two lists of ranges."""
    joined, ranges = (list(kept), ranges) if len(kept) >= len(ranges) else (list(ranges), kept)
    for low, high in ranges:
        first = last = _reached(joined, low - 1)
        while last < len(joined) and joined[last][0] <= high + 1:
            last += 1
        if last > first:
            low, high = min(low, joined[first][0]), max(high, joined[last - 1][1])
        joined[first:last] = [(low, high)]
    return joined


def _subtract(ranges: list[Range], taken: list[Range]) -> list[Range]:
    """``ranges`` without ``taken``."""
    left = list(ranges)
    for low, high in _intersect(ranges, taken):
        at = _reached(left, low)
        ends = (left[at][0], low - 1), (high + 1, left[at][1])
        left[at : at + 1] = [each for each in ends if each[0] <= each[1]]
    return left


def _intersect(a: list[Range], b: list[Range]) -> list[Range]:
    """What two lists of ranges share."""
    few, many = (a, b) if len(a) <= len(b) else (b, a)
    found: list[Range] = []
    for low, high in few:
        for i in range(_reached(many, low), len(many)):
            if many[i][0] > high:
                break
            found.append((max(low, many[i][0]), min(high, many[i][1])))
    return found


def _fixed_cover(expression: Any, ports: tuple[int, int] | None) -> int:
    """How much of ``ports`` (``None``: any port) an expression covers, as
    ``model.ports_match`` says."""
    ranges = _ranges(expression)
    if ranges is None:
        return PART
    if any(low <= 0 and high >= 65535 for low, high in ranges):
        return FULL
    if ports is None:
        return PART
    if any(low <= ports[0] and ports[1] <= high for low, high in ranges):
        return FULL
    if any(not (ports[1] < low or ports[0] > high) for low, high in ranges):
        return PART
    return NONE


def _family(action: str) -> str:
    if action in _ALLOWING:
        return "allow"
    return "deny" if action == "deny" else action


def _way(action: str) -> str:
    """Where an action sends the traffic it decides: ``allow``, ``fastpath``
    (allowed, past the rule set that comes next), ``deny``, or the action
    itself where what becomes of the traffic is not known (``prompt``)."""
    return "fastpath" if action == "fastpath" else _family(action)


def _normalise(segments: list[Segment]) -> tuple[Segment, ...]:
    """Sorted, adjacent segments of one status joined."""
    joined: list[Segment] = []
    for low, high, status in sorted(segments):
        if joined and joined[-1][2] == status and low == joined[-1][1] + 1:
            joined[-1] = (joined[-1][0], high, status)
        else:
            joined.append((low, high, status))
    return tuple(joined)


def _worse(a: str, b: str) -> str:
    return a if _RANK[a] >= _RANK[b] else b


# ── Building sets ───────────────────────────────────────────────────────────


def uniform(status: str, asked: Asked) -> Ports:
    """Every port asked about with one status."""
    return Ports(asked, {p: ((*asked.span(p), status),) for p in asked.protocols})


def _rule_ranges(rule: Match, protocol: str, asked: Asked) -> tuple[list[Range], int]:
    """The ports asked about a rule covers for ``protocol``, and how much of
    the addresses and the other side's ports it covers."""
    span = asked.span(protocol)
    if protocol == "icmp":
        return [span], rule.cover
    cover = min(rule.cover, _fixed_cover(rule.other_ports, asked.fixed))
    ranges = _ranges(rule.ports)
    if ranges is None:
        ranges, cover = [ALL_PORTS], min(cover, PART)
    return _clip(ranges, span), cover


def _targets(rule: Match, asked: Asked) -> tuple[str, ...]:
    protocol = _protocol(rule.protocol)
    if protocol == "any":
        return asked.protocols
    return (protocol,) if protocol in asked.protocols else ()


# Any traffic is more than TCP, UDP and ICMP: the rest of it, as one position.
_OTHER = "other"


def _everything(asked: Asked) -> dict[str, list[Range]]:
    """All of the traffic asked about, by protocol. Of every port, 0 is
    none: a rule for ports 1-65535 covers them all."""
    found = {protocol: [asked.span(protocol)] for protocol in asked.protocols}
    if asked.ports is None:
        found.update({protocol: [(1, ALL_PORTS[1])] for protocol in found if protocol != "icmp"})
    if not asked.protocol:
        found[_OTHER] = [(0, 0)]
    return found


def _covered(rule: Match, asked: Asked) -> dict[str, tuple[list[Range], int]]:
    """``_rule_ranges`` for every protocol of the traffic asked about that
    the rule names, the other protocols of any traffic included (a rule for
    one of them, such as GRE, covers those in part, one that names ports
    none of them)."""
    found: dict[str, tuple[list[Range], int]] = {}
    for protocol in _targets(rule, asked):
        ranges, cover = _rule_ranges(rule, protocol, asked)
        if ranges and cover != NONE:
            found[protocol] = (ranges, cover)
    if not asked.protocol and rule.cover != NONE:
        protocol = _protocol(rule.protocol)
        if protocol not in ("any", *PROTOCOLS):
            found[_OTHER] = ([(0, 0)], PART)
        elif protocol == "any" and _fixed_cover(rule.ports, None) == _fixed_cover(rule.other_ports, None) == FULL:
            found[_OTHER] = ([(0, 0)], rule.cover)
    return found


def _left_out(rule: Match, protocol: str, asked: Asked) -> tuple[list[Range], list[Range], list[Range]]:
    """The ports of ``protocol`` the exceptions of a rule take out of it:
    for all of the addresses asked about, for part of them, and those where
    whether one applies is not known."""
    whole: list[Range] = []
    partly: list[Range] = []
    doubted: list[Range] = []
    if not rule.exceptions:
        return whole, partly, doubted
    for each in rule.exceptions:
        ranges, cover = _covered(each, asked).get(protocol, ([], NONE))
        (doubted if each.unresolved else whole if cover == FULL else partly).extend(ranges)
    return _merge(whole), _merge(partly), _merge(doubted)


@dataclass(frozen=True)
class Excepted:
    """What the exceptions of a rule do to the traffic the rule would decide:
    whether they take ``all`` of it out, or ``part`` of it (some of the
    ports, or all of them for part of the addresses), ``by`` which
    exceptions, and which others may take out some of what is left
    (``doubted``), each by its position in ``Match.exceptions``."""

    all: bool
    part: bool
    by: tuple[int, ...]
    doubted: tuple[int, ...]


@dataclass(frozen=True)
class Outcome:
    """What becomes of the traffic asked about once ``Shares`` is closed
    with the action that decides the rest of it. ``against``: the rules that
    decide some of it another way, and ``along``: those that decide some of
    it the same way, if none that may not match does; ``certain``: those of
    both that decide some of it whether such a rule matches or not; ``may``:
    the rules that may not match, where it matters whether they do, and
    ``idle``, where it does not; ``rest``: whether there was any left for the
    closing action. Rules are named by the order they were taken in.
    ``ports`` is the status of every port, ``status`` that of the whole."""

    against: tuple[int, ...]
    along: tuple[int, ...]
    certain: tuple[int, ...]
    may: tuple[int, ...]
    idle: tuple[int, ...]
    rest: bool
    status: str
    ports: Ports


@dataclass(frozen=True)
class Past:
    """The traffic a prefilter's rules take past the rule set that comes
    next (``fastpath``). ``shares`` of it: a protocol, its ports, for how
    much of the addresses, and whether that is certain (more of the same
    ports may go past it than is certain to). ``all``: whether nothing is
    left for that rule set to decide, what the prefilter itself denies
    being none of it."""

    shares: tuple[tuple[str, list[Range], int, bool], ...]
    all: bool


def _whole(statuses: set[str]) -> str:
    """The status of traffic whose parts have these: in part as soon as
    some of it is allowed for certain and some is not, else not decided
    when some of it is not."""
    if len(statuses) == 1:
        return next(iter(statuses))
    return PARTIAL if statuses & {OK, PARTIAL} else UNKNOWN


# The ways whose effect on the traffic is known.
_KNOWN_WAYS = ("allow", "deny")


@dataclass
class _Lane:
    """The ports of one protocol (``span``) as the rules of an ordered set
    divide them up. ``free``: the ports none of them has decided for all of
    the addresses. By way (``_family``): ``certain``, the ports some of whose
    traffic goes that way in any case, and ``perhaps``, those a rule that
    may not match would send that way, with how much of the addresses it
    covers (by ``(way, cover)``). ``doubt``: the ports where it matters
    whether such a rule matches. ``unread``: those whose deciding action
    does what is not known. ``from_1``: a rule names ports from 1 on."""

    span: list[Range]
    free: list[Range]
    certain: dict[str, list[Range]] = field(default_factory=dict)
    perhaps: dict[tuple[str, int], list[Range]] = field(default_factory=dict)
    doubt: list[Range] = field(default_factory=list)
    unread: list[Range] = field(default_factory=list)
    from_1: bool = False

    def add(self, ranges: list[Range], way: str, cover: int, sure: bool) -> list[Range]:
        """The next rule sends ``ranges``, which are free, ``way``, or may
        (not ``sure``): those it sends there in any case. A rule for part of
        the addresses leaves the rest of them to the rules after it, so one
        that may match takes away only what is certain of rules that may be
        for the same part."""
        settled = ranges
        for (its_way, its_cover), kept in self.perhaps.items():
            if its_way != way:
                self.doubt = _join(self.doubt, _intersect(ranges, kept))
                if its_cover == FULL or cover == PART:
                    settled = _subtract(settled, kept)
        if not sure:
            self.perhaps[way, cover] = _join(self.perhaps.get((way, cover), []), ranges)
            return []
        self.certain[way] = _join(self.certain.get(way, []), settled)
        if cover == FULL:
            self.free = _subtract(self.free, ranges)
            if way not in _KNOWN_WAYS:
                self.unread = _join(self.unread, ranges)
        return settled

    def _ended(self, way: str) -> tuple[_Lane, list[Range], list[Range], list[Range]]:
        """The lane once all that is free goes ``way``, with the ports some
        of whose traffic is allowed in any case, those some of whose is
        denied, and those where it is not known of some."""
        lane = replace(self, certain=dict(self.certain))
        lane.add(self.free, way, FULL, True)
        unsure = _merge([*lane.doubt, *(r for w, kept in lane.certain.items() if w not in _KNOWN_WAYS for r in kept)])
        return lane, lane.certain.get("allow", []), lane.certain.get("deny", []), unsure

    def allowed(self, way: str) -> list[tuple[list[Range], int, bool]]:
        """What is allowed once all that is free goes ``way``: ports, for
        how much of the addresses, and whether that is certain."""
        _lane, allow, deny, unsure = self._ended(way)
        some = _intersect(allow, _join(deny, unsure))
        return [(_subtract(allow, some), FULL, True), (some, PART, True), (unsure, FULL, False)]

    def closed(self, way: str) -> list[Segment]:
        """The status of every port once all that is free goes ``way``."""
        lane, allow, deny, unsure = self._ended(way)
        partial = _subtract(_intersect(allow, _join(unsure, deny)), lane.unread)
        unknown = _join(lane.unread, _subtract(unsure, allow))
        allowed = _subtract(allow, _join(partial, unknown))
        blocked = _subtract(self.span, _join(allowed, _join(partial, unknown)))
        found = ((allowed, OK), (partial, PARTIAL), (unknown, UNKNOWN), (blocked, BLOCKED))
        return sorted((low, high, status) for ranges, status in found for low, high in ranges)


@dataclass(frozen=True)
class _Share:
    """What a rule (by the order it was taken in) decides of one protocol,
    or may (not ``sure``): the ports, the way it sends them and for how much
    of the addresses. ``certain``: whether some of it goes that way whatever
    the rules that may not match do."""

    rule: int
    protocol: str
    ranges: list[Range]
    way: str
    cover: int
    sure: bool
    certain: bool


class Shares:
    """The rules of an ordered set, and which of the traffic asked about
    each decides: the first that covers a port decides it. A port an earlier
    rule decides is not a later rule's, whatever that one says of it; a
    rule for part of the addresses leaves the rest of them to the rules
    after it; a rule that may not match decides nothing, but leaves open
    what it would have decided otherwise. ``past`` is what goes past this
    rule set: allowed, as by a rule before the first."""

    def __init__(self, asked: Asked, past: Past | None = None) -> None:
        self._asked = asked
        self._lanes = {protocol: _Lane(span, span) for protocol, span in _everything(asked).items()}
        self._taken = 0
        self._shared: list[_Share] = []
        if past is not None:
            for protocol, ranges, cover, sure in past.shares:
                self._add(protocol, ranges, "allow", cover, sure)
            self._taken = 1

    def _add(self, protocol: str, ranges: list[Range], way: str, cover: int, sure: bool) -> None:
        """A share of the rule that is being taken."""
        if ranges:
            certain = self._lanes[protocol].add(ranges, _family(way), cover, sure)
            self._shared.append(_Share(self._taken, protocol, ranges, way, cover, sure, bool(certain)))

    @property
    def done(self) -> bool:
        """Whether nothing is left for a later rule to decide."""
        return not any(lane.free for lane in self._lanes.values())

    def excepted(self, rule: Match) -> Excepted:
        """What the exceptions of the next rule leave it of the traffic no
        rule before it decides."""
        mine = {
            protocol: _intersect(ranges, self._lanes[protocol].free)
            for protocol, (ranges, _cover) in (_covered(rule, self._asked) if rule.exceptions else {}).items()
        }
        left, partly = dict(mine), False
        by: list[int] = []
        maybe: list[tuple[int, str, list[Range]]] = []
        for position, each in enumerate(rule.exceptions):
            rest = dict(mine)
            for protocol, (ranges, cover) in _covered(each, self._asked).items():
                taken = _intersect(ranges, mine.get(protocol, []))
                if not taken:
                    continue
                if each.unresolved:
                    maybe.append((position, protocol, taken))
                    continue
                by.append(position)
                if cover == FULL:
                    left[protocol] = _subtract(left[protocol], taken)
                    rest[protocol] = _subtract(rest[protocol], taken)
                else:
                    partly = True
            if any(mine.values()) and not any(rest.values()):
                return Excepted(True, False, (position,), ())
        if by and not any(left.values()):
            return Excepted(True, False, tuple(dict.fromkeys(by)), ())
        doubted = [position for position, protocol, taken in maybe if _intersect(taken, left[protocol])]
        return Excepted(False, partly or left != mine, tuple(dict.fromkeys(by)), tuple(dict.fromkeys(doubted)))

    def take(self, rule: Match) -> None:
        """The next rule, in order."""
        for protocol, (ranges, cover) in _covered(rule, self._asked).items():
            lane = self._lanes[protocol]
            whole, partly, doubted = _left_out(rule, protocol, self._asked)
            lane.from_1 |= any(each[0][0] == 1 for each in (ranges, whole, partly, doubted) if each)
            mine = _subtract(_intersect(lane.free, ranges), whole)
            unsure = mine if rule.unresolved else _intersect(mine, doubted)
            for found, sure in ((unsure, False), (_subtract(mine, unsure), True)):
                # An exception for part of the addresses leaves the rule the rest of them.
                some = found if cover == PART else _intersect(found, partly)
                self._add(protocol, some, _way(rule.action), PART, sure)
                self._add(protocol, _subtract(found, some), _way(rule.action), FULL, sure)
        self._taken += 1

    def _open(self, way: str) -> tuple[set[int], set[int]]:
        """Of the rules that may not match, those that matter once the rest
        goes ``way`` (the traffic one would decide goes another way without
        it, by a rule after it or in the end; a way that is not known, ``""``,
        is never the same), and the others."""
        later = {(protocol, way): lane.free for protocol, lane in self._lanes.items()}
        matter: set[int] = set()
        others: set[int] = set()
        for share in reversed(self._shared):
            if not share.sure:
                differs = any(
                    _intersect(share.ranges, found)
                    for (p, w), found in later.items()
                    if p == share.protocol and (w != share.way or not w)
                )
                (matter if differs else others).add(share.rule)
            later[share.protocol, share.way] = _join(later.get((share.protocol, share.way), []), share.ranges)
        return matter, others - matter

    def past(self, action: str) -> Past | None:
        """What goes past the rule set that comes next once ``action``
        decides what no rule taken did; ``None`` when nothing does."""
        ways = {share.way for share in self._shared} | (set() if self.done else {_way(action)})
        if not ways - {"allow", "deny"}:
            return None

        def passes(way: str) -> str:
            return "allow" if way == "fastpath" else "deny" if way in _KNOWN_WAYS else ""

        lanes = {protocol: _Lane(lane.span, lane.span) for protocol, lane in self._lanes.items()}
        for share in self._shared:
            lanes[share.protocol].add(share.ranges, passes(share.way), share.cover, share.sure)
        rest = passes(_way(action))
        shares = tuple((protocol, *share) for protocol, lane in lanes.items() for share in lane.allowed(rest))
        return Past(shares, all=not ways - {"fastpath", "deny"})

    def close(self, action: str) -> Outcome:
        """``action`` decides what no rule taken did."""
        way = _way(action)
        lanes = {protocol: lane.closed(_family(way)) for protocol, lane in self._lanes.items()}
        segments: dict[str, tuple[Segment, ...]] = {}
        for protocol in self._asked.protocols:
            found, first = lanes[protocol], self._asked.span(protocol)[0]
            if first < found[0][0]:
                # Port 0 is none: as the port after it, or let through by nothing.
                found = [(first, first, BLOCKED if self._lanes[protocol].from_1 else found[0][2]), *found]
            segments[protocol] = _normalise(found)
        decided = [share for share in self._shared if share.sure]
        may, idle = self._open(way)
        return Outcome(
            against=tuple(sorted({share.rule for share in decided if share.way != way})),
            along=tuple(sorted({share.rule for share in decided if share.way == way})),
            certain=tuple(sorted({share.rule for share in decided if share.certain})),
            may=tuple(sorted(may)),
            idle=tuple(sorted(idle)),
            rest=not self.done,
            status=_whole({status for found in lanes.values() for _low, _high, status in found}),
            ports=Ports(self._asked, segments),
        )


def first_match(rules: list[Match], asked: Asked, default: str, complete: bool = True) -> Ports:
    """An ordered rule set where the first rule that covers a port decides
    it; ``default`` (``allow``, ``deny``, anything else: not known) decides
    the rest, unless the rules were cut at collection (``complete`` false)."""
    shares = Shares(asked)
    for rule in rules:
        if shares.done:
            break
        if rule.action != "monitor":
            shares.take(rule)
    return shares.close(default if complete else "").ports


def allow_list(rules: list[Match], asked: Asked, missing: bool = False) -> Ports:
    """A union of allow rules: what a rule covering all the addresses allows
    is allowed, what one covering part of them allows is partial, the rest
    is denied (not known when a part of the list was not collected)."""
    allowed: dict[str, list[Range]] = {p: [] for p in asked.protocols}
    partly: dict[str, list[Range]] = {p: [] for p in asked.protocols}
    for rule in rules:
        if rule.cover == NONE:
            continue
        for protocol in _targets(rule, asked):
            ranges, cover = _rule_ranges(rule, protocol, asked)
            if cover == FULL:
                allowed[protocol].extend(ranges)
            elif cover == PART:
                partly[protocol].extend(ranges)
    rest = UNKNOWN if missing else BLOCKED
    segments: dict[str, tuple[Segment, ...]] = {}
    for protocol in asked.protocols:
        span = [asked.span(protocol)]
        ok = _merge(allowed[protocol])
        part = _subtract(_merge(partly[protocol]), ok)
        left = _subtract(_subtract(span, ok), part)
        found = [(lo, hi, OK) for lo, hi in ok] + [(lo, hi, PARTIAL) for lo, hi in part]
        segments[protocol] = _normalise(found + [(lo, hi, rest) for lo, hi in left])
    return Ports(asked, segments)


def combine(a: Ports, b: Ports) -> Ports:
    """Port by port, the worse of two sets."""
    segments: dict[str, tuple[Segment, ...]] = {}
    for protocol in dict.fromkeys([*a.segments, *b.segments]):
        first, second = a.segments.get(protocol, ()), b.segments.get(protocol, ())
        if not first or not second:
            segments[protocol] = first or second
            continue
        bounds = sorted({s[0] for s in first + second} | {s[1] + 1 for s in first + second})
        found: list[Segment] = []
        for low, nxt in zip(bounds, bounds[1:], strict=False):
            statuses = [s[2] for s in first + second if s[0] <= low <= s[1]]
            if statuses:
                status = statuses[0]
                for other in statuses[1:]:
                    status = _worse(status, other)
                found.append((low, nxt - 1, status))
        segments[protocol] = _normalise(found)
    return Ports(a.asked, segments)


def across(sets: list[Ports]) -> Ports:
    """The ports let through when the traffic may take any one of several
    equal-cost paths, one set per path: a port every path treats alike keeps
    its status, one a path cannot decide is unknown, any other is partial."""
    first = sets[0]
    segments: dict[str, tuple[Segment, ...]] = {}
    for protocol in first.segments:
        rows = [each.segments.get(protocol, ()) for each in sets]
        bounds = sorted({s[0] for row in rows for s in row} | {s[1] + 1 for row in rows for s in row})
        found: list[Segment] = []
        for low, nxt in zip(bounds, bounds[1:], strict=False):
            statuses = {s[2] for row in rows for s in row if s[0] <= low <= s[1]}
            if statuses:
                status = statuses.pop() if len(statuses) == 1 else UNKNOWN if UNKNOWN in statuses else PARTIAL
                found.append((low, nxt - 1, status))
        segments[protocol] = _normalise(found)
    return Ports(first.asked, segments)


def status_of(ports: Ports, protocol: str, port: int | None = None) -> str:
    """The status of one port (ICMP, or ``None``: the first one asked about)."""
    segments = ports.segments[protocol]
    if protocol == "icmp" or port is None:
        return segments[0][2]
    return next(status for low, high, status in segments if low <= port <= high)


# ── JSON ────────────────────────────────────────────────────────────────────


def _show(ranges: list[Range]) -> str:
    if any(low <= 1 and high >= 65535 for low, high in ranges):
        return "any"
    return ", ".join(str(low) if low == high else f"{low}-{high}" for low, high in ranges)


def _phrase(found: dict[str, str]) -> str:
    return " · ".join("icmp" if p == "icmp" else f"{p} {found[p]}" for p in PROTOCOLS if p in found)


def to_json(ports: Ports) -> dict[str, Any]:
    """``{"allowed": {"tcp": "80, 443"}, "partial": {...}, "unknown": {...},
    "text": "allowed tcp 80, 443; ..."}``; ports listed nowhere are denied."""
    result: dict[str, Any] = {}
    phrases: list[str] = []
    for status, key, word in _WORDS:
        found: dict[str, str] = {}
        for protocol in PROTOCOLS:
            ranges = _merge([(lo, hi) for lo, hi, s in ports.segments.get(protocol, ()) if s == status])
            if ranges:
                found[protocol] = "any" if protocol == "icmp" else _show(ranges)
        result[key] = found
        if found:
            phrases.append(f"{word} {_phrase(found)}")
        elif status == OK:
            phrases.append("allowed none")
    result["text"] = "; ".join(phrases)
    return result


def from_json(data: dict[str, Any], asked: Asked) -> Ports:
    """A set back from its JSON, over the ports ``asked``. When one port is
    asked about, a protocol listed under a status has it whatever port it
    names: a destination NAT may have changed the port a later rule set saw."""
    single = asked.ports is not None and asked.ports[0] == asked.ports[1]
    segments: dict[str, tuple[Segment, ...]] = {}
    for protocol in asked.protocols:
        span = asked.span(protocol)
        found: list[Segment] = [(*span, BLOCKED)]
        for status, key, _word in _WORDS:
            text = (data.get(key) or {}).get(protocol)
            if not text:
                continue
            if single or protocol == "icmp" or text == "any":
                ranges = [span]
            else:
                ranges = _clip(_ranges(text) or [], span)
            for low, high in ranges:
                found = _paint(found, low, high, status)
        segments[protocol] = _normalise(found)
    return Ports(asked, segments)


def _paint(segments: list[Segment], low: int, high: int, status: str) -> list[Segment]:
    """``segments`` with ``low``-``high`` set to ``status``."""
    painted = [(lo, hi, s) for s_low, s_high, s in segments for lo, hi in _subtract([(s_low, s_high)], [(low, high)])]
    return sorted([*painted, (low, high, status)])
