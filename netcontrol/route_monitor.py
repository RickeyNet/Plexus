"""Route table monitoring: the per-prefix history of each host's route table
and the alerts on it (docs/monitoring.md "Route table monitoring").

The route table capture (``netcontrol.routes.route_capture``) stores a
host's table text in ``route_snapshots`` when it changed: the monitoring
poll's full read over SSH, the topology inventory collection and the
OPNsense collection alike. Each time one is written, this module reads the
new and the previous text with the platform's route parser (the path
trace's, ``netcontrol.integrations.pathtrace``) into one entry per
(VRF, prefix): protocol, next hops (ECMP sorted), administrative distance
and metric, and stores what changed between them in ``route_changes``
(``added``, ``withdrawn`` or ``changed``, with the route before and after).
The current table stays the newest snapshot: nothing is copied per poll.

Alerts, raised into ``monitoring_alerts`` on the server and held by an
acknowledgement until they clear, like the poll's (suppressions apply per
metric, the default cooldown reopens one that cleared moments ago):

* ``route_withdrawn`` (critical, one per prefix): a watched prefix
  (``route_watches``, per host or per inventory group) is not in the table;
  and, with ``route_alert_default_lost`` on, a default route (``0.0.0.0/0``
  or ``::/0``, any VRF) that was in the previous read and is gone. It
  resolves when the prefix is back, or when it is no longer watched.
* ``route_next_hop_changed`` (warning, one per prefix): a watched prefix
  whose next hops are not its expected next hop (when the watch names one),
  or (when it does not) changed from what they were. It resolves when the
  next hop is back; without an expected next hop, a new next hop that held
  for ``MEMORY_SECONDS`` (24 hours) is taken as the new normal and the alert
  resolves.
* ``route_mass_withdrawal`` (critical, one per host): at least
  ``route_mass_withdraw_count`` prefixes, or ``route_mass_withdraw_pct`` %
  of a table of at least ``route_mass_withdraw_min_routes``, withdrawn
  between two reads. It resolves when the table is back within those
  bounds of its size before the withdrawal, or after 24 hours.
* ``route_churn`` (an event, one per host, resolved an hour after the last
  one by the poll's event expiry): at least ``route_churn_threshold``
  prefixes changed between two reads (critical at five times that); not
  raised with a mass withdrawal. A platform whose table is not parsed
  (PAN-OS) is compared by its route count.

Noise: single changes of a full table are history only; only the watched
prefixes, the default route, a mass withdrawal and churn over the threshold
alert. A capture past the path trace's ``CAPTURE_LIMIT`` is partial: only
prefixes in both reads are compared, and nothing is said about a prefix
that may be past the limit (no withdrawal, no watch alert, no mass
withdrawal). At most ``MAX_CHANGES_PER_READ`` changes of one read are
stored (watched and default prefixes first).

The next-hop baselines and the size before a mass withdrawal are kept in
process and saved in the database through ``netcontrol.health_memory``
(part ``route_table``), so a restart neither resolves nor re-raises them.
"""

from __future__ import annotations

import ipaddress
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol import health_memory
from netcontrol.integrations.pathtrace.inventory import CAPTURE_LIMIT, TRUNCATED, parse_route_table
from netcontrol.integrations.pathtrace.platforms import platform_of
from netcontrol.telemetry import redact_value

LOGGER = logging.getLogger("plexus.route_monitor")

CHURN_METRIC = "route_churn"
CHURN_ALERT_TYPE = "churn"
WITHDRAWN_METRIC = "route_withdrawn"
NEXT_HOP_METRIC = "route_next_hop_changed"
MASS_METRIC = "route_mass_withdrawal"
STATE_ALERT_TYPE = "status"
ALERT_METRICS = (WITHDRAWN_METRIC, NEXT_HOP_METRIC, MASS_METRIC, CHURN_METRIC)

ADDED = "added"
WITHDRAWN = "withdrawn"
CHANGED = "changed"

DEFAULT_PREFIXES = ("0.0.0.0/0", "::/0")
MAX_CHANGES_PER_READ = 5000
MEMORY_SECONDS = 24 * 3600
MAX_WATCHES = 200
MAX_VRF_LENGTH = 64
MAX_NOTE_LENGTH = 200
RESOLVED_BACK = "auto-resolved (route back)"
RESOLVED_UNWATCHED = "auto-resolved (no longer watched)"
RESOLVED_ACCEPTED = "auto-resolved (new next hop held 24 hours)"
RESOLVED_RECOVERED = "auto-resolved (route table recovered)"
RESOLVED_EXPIRED = "auto-resolved (24 hours since the withdrawal)"


# ── The table ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Route:
    """One (VRF, prefix) of a table: what a change compares."""

    protocol: str
    next_hops: tuple[str, ...]
    distance: int | None = None
    metric: int | None = None

    def hops_text(self) -> str:
        return ", ".join(self.next_hops)


@dataclass(frozen=True)
class Table:
    """A parsed capture: ``{(vrf, prefix): Route}``; ``complete`` is False
    for a capture cut at ``CAPTURE_LIMIT``."""

    routes: dict[tuple[str, str], Route]
    complete: bool = True


def _hop(route: dict) -> str:
    """A forwarding route's next hop: the address, else the egress
    interface (a connected route), else its kind (``blackhole``)."""
    return str(route.get("next_hop") or route.get("interface") or route.get("kind") or "")


def build_table(routes: Iterable[dict], complete: bool = True) -> Table:
    """One ``Route`` per (VRF, prefix) of a parser's forwarding routes: the
    next hops of every line of the prefix, the protocol, distance and metric
    of its first."""
    first: dict[tuple[str, str], dict] = {}
    hops: dict[tuple[str, str], set[str]] = {}
    for route in routes:
        key = (str(route.get("vrf") or ""), str(route.get("prefix") or ""))
        if not key[1]:
            continue
        first.setdefault(key, route)
        hop = _hop(route)
        if hop:
            hops.setdefault(key, set()).add(hop)
    table = {
        key: Route(
            protocol=str(route.get("source") or route.get("kind") or ""),
            next_hops=tuple(sorted(hops.get(key, ()))),
            distance=route.get("distance"),
            metric=route.get("metric"),
        )
        for key, route in first.items()
    }
    return Table(table, complete)


def applies(device_type: str | None) -> bool:
    """Whether a device type's captures are parsed (PAN-OS: not yet)."""
    return platform_of(str(device_type or "")).routes is not None


def read_table(text: str, device_type: str | None) -> Table | None:
    """A stored capture as a ``Table``; None when the platform's captures
    are not parsed, or the text is empty or in a format not recognised."""
    if not applies(device_type):
        return None
    routes, missing = parse_route_table(str(text or "")[:CAPTURE_LIMIT], str(device_type or ""))
    if not routes:
        return None
    return build_table(routes, complete=TRUNCATED not in missing)


@dataclass(frozen=True)
class Change:
    vrf: str
    prefix: str
    change: str
    before: Route | None
    after: Route | None


def diff(old: Table, new: Table) -> list[Change]:
    """The changes from ``old`` to ``new``, by VRF and prefix. When either
    is partial only the prefixes in both are compared."""
    partial = not (old.complete and new.complete)
    changes: list[Change] = []
    for key in sorted(old.routes.keys() | new.routes.keys()):
        before, after = old.routes.get(key), new.routes.get(key)
        if before is not None and after is not None:
            if before != after:
                changes.append(Change(key[0], key[1], CHANGED, before, after))
        elif partial:
            continue
        elif after is not None:
            changes.append(Change(key[0], key[1], ADDED, None, after))
        else:
            changes.append(Change(key[0], key[1], WITHDRAWN, before, None))
    return changes


def change_row(change: Change) -> tuple:
    """A change in ``routes.db.route_history.CHANGE_COLUMNS`` order."""
    before, after = change.before, change.after
    return (
        change.vrf,
        change.prefix,
        change.change,
        before.protocol if before else "",
        after.protocol if after else "",
        before.hops_text() if before else "",
        after.hops_text() if after else "",
        before.distance if before else None,
        after.distance if after else None,
        before.metric if before else None,
        after.metric if after else None,
    )


def _route_of_row(row: dict, side: str) -> Route | None:
    """The route before or after (``side``) of a stored change row."""
    if (side == "before" and row.get("change") == ADDED) or (side == "after" and row.get("change") == WITHDRAWN):
        return None
    hops = str(row.get(f"next_hops_{side}") or "")
    return Route(
        protocol=str(row.get(f"protocol_{side}") or ""),
        next_hops=tuple(h.strip() for h in hops.split(",") if h.strip()),
        distance=row.get(f"distance_{side}"),
        metric=row.get(f"metric_{side}"),
    )


def route_payload(route: Route | None) -> dict[str, Any] | None:
    if route is None:
        return None
    return {
        "protocol": route.protocol,
        "next_hops": list(route.next_hops),
        "distance": route.distance,
        "metric": route.metric,
    }


def change_payload(row: dict) -> dict[str, Any]:
    """A stored change row for the API."""
    return {
        "id": row.get("id"),
        "changed_at": row.get("changed_at"),
        "vrf": row.get("vrf") or "",
        "prefix": row.get("prefix") or "",
        "change": row.get("change") or "",
        "before": route_payload(_route_of_row(row, "before")),
        "after": route_payload(_route_of_row(row, "after")),
    }


def net_diff(rows: Iterable[dict]) -> list[dict[str, Any]]:
    """The net change of each prefix over stored change rows (oldest
    first): the route before its first change in the window against the
    route after its last. A prefix back where it started is left out."""
    first: dict[tuple[str, str], dict] = {}
    last: dict[tuple[str, str], dict] = {}
    for row in rows:
        key = (str(row.get("vrf") or ""), str(row.get("prefix") or ""))
        first.setdefault(key, row)
        last[key] = row
    out: list[dict[str, Any]] = []
    for key in sorted(first):
        before, after = _route_of_row(first[key], "before"), _route_of_row(last[key], "after")
        if before == after:
            continue
        kind = ADDED if before is None else WITHDRAWN if after is None else CHANGED
        out.append(
            {
                "vrf": key[0],
                "prefix": key[1],
                "change": kind,
                "before": route_payload(before),
                "after": route_payload(after),
            }
        )
    return out


# ── Settings and watches ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    default_lost: bool = True
    mass_pct: float = 20.0
    mass_count: int = 100
    mass_min_routes: int = 10
    churn_threshold: int = 50


def settings() -> Settings:
    cfg = state.MONITORING_CONFIG
    defaults = state.MONITORING_DEFAULTS

    def value(key: str) -> Any:
        return cfg.get(key, defaults.get(key))

    return Settings(
        enabled=bool(value("route_monitoring_enabled")),
        default_lost=bool(value("route_alert_default_lost")),
        mass_pct=float(value("route_mass_withdraw_pct") or 0),
        mass_count=int(value("route_mass_withdraw_count") or 0),
        mass_min_routes=int(value("route_mass_withdraw_min_routes") or 0),
        churn_threshold=int(value("route_churn_threshold") or 0),
    )


def clean_prefix(text: Any) -> str:
    """A prefix as the parsers spell it (``192.0.2.0/24``, ``2001:db8::/32``);
    ``default`` is ``0.0.0.0/0`` and ``default6`` is ``::/0``. ValueError
    for anything else."""
    raw = str(text or "").strip().lower()
    if raw in ("default", "default4"):
        return DEFAULT_PREFIXES[0]
    if raw == "default6":
        return DEFAULT_PREFIXES[1]
    if not raw:
        raise ValueError("A prefix is required")
    try:
        return str(ipaddress.ip_network(raw, strict=False))
    except ValueError:
        raise ValueError(f"Not a prefix: {str(text)[:64]}") from None


def clean_watches(raw: Any) -> list[dict[str, str]]:
    """Watches from an API body: a list of ``{prefix, vrf, expected_next_hop,
    note}``; repeats of one (VRF, prefix) keep the first. ValueError with a
    message for the caller."""
    if not isinstance(raw, list):
        raise ValueError('The body must be {"watches": [...]}')
    if len(raw) > MAX_WATCHES:
        raise ValueError(f"At most {MAX_WATCHES} watched prefixes")
    out: dict[tuple[str, str], dict[str, str]] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each watch must be an object with a prefix")
        prefix = clean_prefix(item.get("prefix"))
        vrf = str(item.get("vrf") or "").strip()
        if len(vrf) > MAX_VRF_LENGTH or any(c.isspace() for c in vrf):
            raise ValueError(f"Not a VRF name: {vrf[:64]}")
        hop = str(item.get("expected_next_hop") or "").strip()
        if hop:
            try:
                hop = str(ipaddress.ip_address(hop))
            except ValueError:
                raise ValueError(f"Not an address: {hop[:64]}") from None
        note = str(item.get("note") or "").strip()[:MAX_NOTE_LENGTH]
        out.setdefault((vrf, prefix), {"prefix": prefix, "vrf": vrf, "expected_next_hop": hop, "note": note})
    return list(out.values())


def watched(rows: Iterable[dict]) -> dict[tuple[str, str], str]:
    """``{(vrf, prefix): expected next hop or ""}`` of a host's watch rows
    (its own and its group's); a host's own watch wins over its group's."""
    out: dict[tuple[str, str], str] = {}
    for row in sorted(rows, key=lambda r: 0 if r.get("host_id") is not None else 1):
        out.setdefault(
            (str(row.get("vrf") or ""), str(row.get("prefix") or "")), str(row.get("expected_next_hop") or "")
        )
    return out


# ── Memory (saved through health_memory) ────────────────────────────────────

# ``{host_id: {"vrf|prefix": (next hops before the change, monotonic time of
# the last change)}}``: the watched prefixes with an open next-hop alert and
# no expected next hop.
_NEXT_HOP: dict[int, dict[str, tuple[tuple[str, ...], float]]] = {}
# ``{host_id: (table size before the withdrawal, monotonic time)}``.
_MASS: dict[int, tuple[int, float]] = {}


class _Memory:
    name = "route_table"

    def dump(self, host_id: int) -> dict[tuple[str, str], tuple[Any, float | None]]:
        rows: dict[tuple[str, str], tuple[Any, float | None]] = {
            ("next_hop", key): (list(hops), at) for key, (hops, at) in _NEXT_HOP.get(host_id, {}).items()
        }
        if host_id in _MASS:
            size, at = _MASS[host_id]
            rows[("mass", "")] = (size, at)
        return rows

    def restore(self, host_id: int, kind: str, key: str, value: Any, at: float | None) -> bool:
        if at is None or time.monotonic() - at > MEMORY_SECONDS:
            return False
        if kind == "next_hop" and isinstance(value, list):
            _NEXT_HOP.setdefault(host_id, {}).setdefault(key, (tuple(str(v) for v in value), at))
            return True
        if kind == "mass" and isinstance(value, int):
            _MASS.setdefault(host_id, (value, at))
            return True
        return False


MEMORY = _Memory()
health_memory.register(MEMORY)


def forget_all() -> None:
    """Drop the in-process memory (tests)."""
    _NEXT_HOP.clear()
    _MASS.clear()


# ── The rules ────────────────────────────────────────────────────────────────


def key_text(vrf: str, prefix: str) -> str:
    return f"{vrf}|{prefix}"


def prefix_label(vrf: str, prefix: str) -> str:
    return f"{prefix} (VRF {vrf})" if vrf else prefix


def alert_key(host_id: int, metric: str, vrf: str = "", prefix: str = "") -> str:
    """The dedup key of a route alert: per prefix for the withdrawn and next
    hop alerts, per host for the mass withdrawal and churn."""
    if metric == CHURN_METRIC:
        return f"{host_id}:{CHURN_METRIC}:{CHURN_ALERT_TYPE}"
    if metric == MASS_METRIC:
        return f"{host_id}:{MASS_METRIC}:{STATE_ALERT_TYPE}"
    return f"{host_id}:{metric}:{key_text(vrf, prefix)}"


def _key_prefix(host_id: int, metric: str, key: str) -> tuple[str, str] | None:
    """The (VRF, prefix) of one of this host's per-prefix alert keys."""
    head = f"{host_id}:{metric}:"
    if not key.startswith(head):
        return None
    vrf, sep, prefix = key[len(head) :].rpartition("|")
    return (vrf, prefix) if sep and prefix else None


@dataclass
class Outcome:
    """What one evaluation decided: the alerts to raise (the shape of the
    poll's built-in checks, with their dedup key) and the keys to resolve."""

    raises: list[dict[str, Any]] = field(default_factory=list)
    resolves: list[tuple[str, str]] = field(default_factory=list)
    mass: bool = False

    def raise_(self, metric: str, key: str, message: str, severity: str, value: float, alert_type: str = "") -> None:
        self.raises.append(
            {
                "metric": metric,
                "alert_type": alert_type or STATE_ALERT_TYPE,
                "message": message,
                "severity": severity,
                "value": float(value),
                "dedup_key": key,
            }
        )


def _lost(conf: Settings, baseline: int, now_count: int) -> bool:
    """Whether a table down from ``baseline`` to ``now_count`` routes is
    over the mass withdrawal bounds."""
    lost = baseline - now_count
    if lost <= 0:
        return False
    by_count = conf.mass_count > 0 and lost >= conf.mass_count
    by_pct = conf.mass_pct > 0 and baseline >= max(1, conf.mass_min_routes) and lost * 100 >= conf.mass_pct * baseline
    return by_count or by_pct


def evaluate(
    host_id: int,
    new: Table,
    changes: list[Change] | None,
    watches: dict[tuple[str, str], str],
    open_keys: Iterable[str],
    conf: Settings,
    *,
    old: Table | None = None,
    now: float | None = None,
) -> Outcome:
    """The alert rules (module docstring) on one read of a host's table.
    ``changes`` is None when there is no previous read to compare with (the
    first capture, or a watch re-check): then only the watch rules run.
    Updates the memory."""
    now = time.monotonic() if now is None else now
    out = Outcome()
    open_set = set(open_keys)
    present = new.routes
    by_key = {(c.vrf, c.prefix): c for c in changes or []}

    # Watched prefixes and the default route: withdrawn.
    for (vrf, prefix), _expected in sorted(watches.items()):
        key = alert_key(host_id, WITHDRAWN_METRIC, vrf, prefix)
        if (vrf, prefix) in present:
            if key in open_set:
                out.resolves.append((key, RESOLVED_BACK))
        elif new.complete:
            change = by_key.get((vrf, prefix))
            was = f" (was via {change.before.hops_text()})" if change and change.before else ""
            verb = "was withdrawn" if change else "is not in the route table"
            out.raise_(WITHDRAWN_METRIC, key, f"Watched route {prefix_label(vrf, prefix)} {verb}{was}", "critical", 0)
    if conf.default_lost:
        for change in changes or []:
            if (
                change.change != WITHDRAWN
                or change.prefix not in DEFAULT_PREFIXES
                or (change.vrf, change.prefix) in watches
            ):
                continue
            was = f" (was via {change.before.hops_text()})" if change.before and change.before.next_hops else ""
            out.raise_(
                WITHDRAWN_METRIC,
                alert_key(host_id, WITHDRAWN_METRIC, change.vrf, change.prefix),
                f"Default route {prefix_label(change.vrf, change.prefix)} was withdrawn{was}",
                "critical",
                0,
            )
    raised = {r["dedup_key"] for r in out.raises}
    for key in sorted(open_set - raised):
        vp = _key_prefix(host_id, WITHDRAWN_METRIC, key)
        if vp is None or vp in watches:
            continue
        if vp in present:
            out.resolves.append((key, RESOLVED_BACK))
        elif not (conf.default_lost and vp[1] in DEFAULT_PREFIXES):
            out.resolves.append((key, RESOLVED_UNWATCHED))

    # Watched prefixes: next hop.
    memory = _NEXT_HOP.setdefault(host_id, {})
    for (vrf, prefix), expected in sorted(watches.items()):
        key = alert_key(host_id, NEXT_HOP_METRIC, vrf, prefix)
        text = key_text(vrf, prefix)
        route = present.get((vrf, prefix))
        if expected:
            memory.pop(text, None)
            if route is None:
                continue
            if expected in route.next_hops:
                if key in open_set:
                    out.resolves.append((key, RESOLVED_BACK))
            else:
                out.raise_(
                    NEXT_HOP_METRIC,
                    key,
                    f"Watched route {prefix_label(vrf, prefix)} is via {route.hops_text() or 'no next hop'}, "
                    f"expected via {expected}",
                    "warning",
                    0,
                )
            continue
        change = by_key.get((vrf, prefix))
        baseline = memory.get(text)
        if (
            change is not None
            and change.change == CHANGED
            and change.before is not None
            and change.after is not None
            and change.before.next_hops != change.after.next_hops
        ):
            baseline = (baseline[0] if baseline else change.before.next_hops, now)
            memory[text] = baseline
        if baseline is None:
            if key in open_set:
                out.resolves.append((key, RESOLVED_BACK))
            continue
        if route is None:
            continue
        if route.next_hops == baseline[0]:
            memory.pop(text, None)
            if key in open_set:
                out.resolves.append((key, RESOLVED_BACK))
        elif now - baseline[1] > MEMORY_SECONDS:
            memory.pop(text, None)
            out.resolves.append((key, RESOLVED_ACCEPTED))
        else:
            out.raise_(
                NEXT_HOP_METRIC,
                key,
                f"Watched route {prefix_label(vrf, prefix)} next hop changed from "
                f"{', '.join(baseline[0]) or 'none'} to {route.hops_text() or 'none'}",
                "warning",
                0,
            )
    for text in [t for t in memory if tuple(t.rsplit("|", 1)) not in watches]:
        del memory[text]
    for key in sorted(open_set):
        vp = _key_prefix(host_id, NEXT_HOP_METRIC, key)
        if vp is not None and vp not in watches:
            out.resolves.append((key, RESOLVED_UNWATCHED))
    if not memory:
        _NEXT_HOP.pop(host_id, None)

    # Mass withdrawal.
    mass_key = alert_key(host_id, MASS_METRIC)
    held = _MASS.get(host_id)
    if changes is not None and old is not None and old.complete and new.complete:
        withdrawn = sum(1 for c in changes if c.change == WITHDRAWN)
        before = len(old.routes)
        if withdrawn and _lost(conf, before, before - withdrawn):
            size = held[0] if held else before
            _MASS[host_id] = (size, now)
            out.mass = True
            out.raise_(
                MASS_METRIC,
                mass_key,
                f"{withdrawn} of {before} routes withdrawn since the previous read ({len(new.routes)} left)",
                "critical",
                withdrawn,
            )
            held = None
        elif held is not None and not _lost(conf, held[0], len(new.routes)):
            _MASS.pop(host_id, None)
            out.resolves.append((mass_key, RESOLVED_RECOVERED))
            held = None
    if held is not None and now - held[1] > MEMORY_SECONDS:
        _MASS.pop(host_id, None)
        out.resolves.append((mass_key, RESOLVED_EXPIRED))
    elif host_id not in _MASS and mass_key in open_set and not any(k == mass_key for k, _ in out.resolves):
        # An open alert with no memory of its baseline: nothing holds it.
        out.resolves.append((mass_key, RESOLVED_RECOVERED))

    # Churn: many prefixes changed in one read.
    if changes is not None and not out.mass:
        _churn(out, host_id, conf, len(changes), f"{_counts(changes)} ({_size(old)} -> {len(new.routes)} routes)")
    return out


def _counts(changes: list[Change]) -> str:
    counts = {kind: sum(1 for c in changes if c.change == kind) for kind in (ADDED, WITHDRAWN, CHANGED)}
    return ", ".join(f"{n} {kind}" for kind, n in counts.items() if n)


def _size(table: Table | None) -> str:
    return str(len(table.routes)) if table is not None else "?"


def _churn(out: Outcome, host_id: int, conf: Settings, count: int, detail: str) -> None:
    if conf.churn_threshold <= 0 or count < conf.churn_threshold:
        return
    out.raise_(
        CHURN_METRIC,
        alert_key(host_id, CHURN_METRIC),
        f"Route table changed: {detail}",
        "critical" if count >= 5 * conf.churn_threshold else "warning",
        count,
        CHURN_ALERT_TYPE,
    )


def count_churn(host_id: int, conf: Settings, old_count: int, new_count: int) -> Outcome:
    """A table that is not parsed: churn from its route count alone."""
    out = Outcome()
    _churn(out, host_id, conf, abs(new_count - old_count), f"{old_count} -> {new_count} routes")
    return out


def expire(host_id: int, open_keys: Iterable[str], now: float | None = None) -> Outcome:
    """An unchanged read: only the memory past ``MEMORY_SECONDS`` resolves
    (a next hop that held, a mass withdrawal that did not recover)."""
    now = time.monotonic() if now is None else now
    out = Outcome()
    open_set = set(open_keys)
    memory = _NEXT_HOP.get(host_id, {})
    for text, (_hops, at) in list(memory.items()):
        if now - at > MEMORY_SECONDS:
            del memory[text]
            vrf, _, prefix = text.rpartition("|")
            key = alert_key(host_id, NEXT_HOP_METRIC, vrf, prefix)
            if key in open_set:
                out.resolves.append((key, RESOLVED_ACCEPTED))
    if not memory:
        _NEXT_HOP.pop(host_id, None)
    held = _MASS.get(host_id)
    if held is not None and now - held[1] > MEMORY_SECONDS:
        _MASS.pop(host_id, None)
        out.resolves.append((alert_key(host_id, MASS_METRIC), RESOLVED_EXPIRED))
    return out


def _has_memory(host_id: int) -> bool:
    return bool(_NEXT_HOP.get(host_id)) or host_id in _MASS


def _ordered_changes(changes: list[Change], watches: dict[tuple[str, str], str]) -> list[Change]:
    """At most ``MAX_CHANGES_PER_READ`` changes, the watched and default
    prefixes first."""
    if len(changes) <= MAX_CHANGES_PER_READ:
        return changes
    first = [c for c in changes if (c.vrf, c.prefix) in watches or c.prefix in DEFAULT_PREFIXES]
    rest = [c for c in changes if not ((c.vrf, c.prefix) in watches or c.prefix in DEFAULT_PREFIXES)]
    return (first + rest)[:MAX_CHANGES_PER_READ]


# ── Orchestration ────────────────────────────────────────────────────────────


async def _route_alert_keys(host_id: int) -> set[str]:
    keys = await db.list_open_monitoring_alert_keys(host_id, include_held=True)
    heads = tuple(f"{host_id}:{metric}:" for metric in ALERT_METRICS)
    return {k for k in keys if k.startswith(heads)}


async def apply(host: dict, outcome: Outcome, poll_id: int | None = None) -> int:
    """Raise and resolve what an evaluation decided; returns how many alerts
    were raised. A suppressed metric raises nothing."""
    host_id = int(host["id"])
    created = 0
    for key, reason in outcome.resolves:
        await db.resolve_monitoring_alerts(key, reason)
    suppressed: dict[str, bool] = {}
    for chk in outcome.raises:
        metric = chk["metric"]
        if metric not in suppressed:
            suppressed[metric] = await db.is_alert_suppressed(host_id, metric, host.get("group_id"))
        if suppressed[metric]:
            continue
        await db.create_monitoring_alert(
            host_id=host_id,
            poll_id=poll_id,
            alert_type=chk["alert_type"],
            metric=metric,
            message=chk["message"],
            severity=chk["severity"],
            value=chk["value"],
            dedup_key=chk["dedup_key"],
            hostname=str(host.get("hostname") or ""),
            cooldown_minutes=state.default_cooldown_minutes(),
            hold_acknowledged=True,
        )
        created += 1
    return created


async def process_capture(
    host_id: int,
    text: str,
    route_count: int,
    previous: dict | None,
    written: bool,
    *,
    host: dict | None = None,
    poll_id: int | None = None,
) -> int:
    """After a route table read was stored (``written``) or found unchanged:
    record the changes against ``previous`` (the host's newest snapshot
    before it) and raise or resolve the route alerts. Returns how many
    alerts were raised. Never raises."""
    conf = settings()
    if not conf.enabled:
        return 0
    try:
        await health_memory.ensure_loaded()
        if not written:
            if not _has_memory(host_id):
                return 0
            outcome = expire(host_id, await _route_alert_keys(host_id))
            if not outcome.resolves:
                return 0
            return await apply(host or {"id": host_id}, outcome, poll_id)
        host = host or await db.get_host(host_id)
        if not host:
            return 0
        device_type = host.get("device_type")
        new = read_table(text, device_type)
        if new is None:
            if previous is None:
                return 0
            outcome = count_churn(host_id, conf, int(previous.get("route_count") or 0), int(route_count))
            return await apply(host, outcome, poll_id)
        old = read_table(str(previous.get("routes_text") or ""), device_type) if previous else None
        changes = diff(old, new) if old is not None else None
        watches = watched(await db.list_route_watches_for_host(host_id, host.get("group_id")))
        if changes:
            await db.record_route_changes(host_id, [change_row(c) for c in _ordered_changes(changes, watches)])
        outcome = evaluate(host_id, new, changes, watches, await _route_alert_keys(host_id), conf, old=old)
        return await apply(host, outcome, poll_id)
    except Exception as exc:  # noqa: BLE001 - the capture is stored; the next read tries again
        LOGGER.warning("route monitor: host %s not evaluated: %s", host_id, redact_value(str(exc)))
        return 0
    finally:
        await health_memory.flush(host_id)


async def recheck_watches(host: dict) -> int:
    """Run the watch rules on a host's newest capture at once (its watches
    or its group's changed): a watched prefix already missing alerts now, an
    unwatched one's alert resolves. Returns how many alerts were raised."""
    if not settings().enabled:
        return 0
    host_id = int(host["id"])
    snapshot = await db.get_latest_route_snapshot(host_id)
    if not snapshot:
        return 0
    table = read_table(str(snapshot.get("routes_text") or ""), host.get("device_type"))
    if table is None:
        return 0
    await health_memory.ensure_loaded()
    try:
        watches = watched(await db.list_route_watches_for_host(host_id, host.get("group_id")))
        outcome = evaluate(host_id, table, None, watches, await _route_alert_keys(host_id), settings())
        return await apply(host, outcome)
    finally:
        await health_memory.flush(host_id)


def table_payload(table: Table, watches: dict[tuple[str, str], str], query: str = "", limit: int = 5000) -> dict:
    """The current table for the API: one row per (VRF, prefix), filtered by
    ``query`` (a part of the prefix, VRF, protocol or a next hop)."""
    q = query.strip().lower()
    rows: list[dict[str, Any]] = []
    for (vrf, prefix), route in sorted(table.routes.items()):
        if q and not any(q in part.lower() for part in (vrf, prefix, route.protocol, *route.next_hops)):
            continue
        rows.append({"vrf": vrf, "prefix": prefix, **(route_payload(route) or {}), "watched": (vrf, prefix) in watches})
    return {"total": len(rows), "routes": rows[: max(1, limit)], "truncated": len(rows) > limit}
