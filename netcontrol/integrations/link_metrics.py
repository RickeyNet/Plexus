"""Loss, latency, jitter and traffic history of links, read in time buckets.

A vendor that keeps a short history of its own link measurements (a Meraki
MX's uplink loss and latency, ``devices/uplinksLossAndLatency``; a Cato
site's link RTT, jitter, loss and traffic, ``accountMetrics``; a Meraki
AutoVPN peer pair's loss, latency, jitter and usage, ``appliance/vpn/stats``;
an AWS VPN tunnel's or Direct Connect connection's traffic, CloudWatch) is
read at each collection over the time since the last stored sample, in
buckets (``WINDOW_SECONDS`` unless the vendor's own aggregation is coarser),
rather than once at the collection time: an hourly collection then still
leaves a continuous history.

A normaliser puts the buckets of a link on its snapshot edge (or the node
of an entity that is a node, such as a Direct Connect connection) as
``metric_samples``, each one bucket::

    {"start": "<UTC YYYY-MM-DD HH:MM:SS>", "at": "<end of the bucket>",
     "latency_ms": float | None, "jitter_ms": float | None,
     "loss_pct": float | None,
     "in_bps": float, "out_bps": float}   # traffic only when reported

``in_bps`` / ``out_bps`` are the average traffic over the bucket in bits per
second, received / sent by the entity's device end (the convention of
``netcontrol.integrations.traffic``).

Availability tracking (``netcontrol.routes.topology_availability``) stores
each bucket that starts at or after the newest sample already stored for
the entity (``new_samples``) as one raw sample at its ``at`` time, with the
daily rollups, the way an OPNsense gateway's measurements are stored; the
SLA targets of topology entities evaluate them. A value a vendor does not
report is ``None`` (or absent) and is never made up.

Pure: no database, no network.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.integrations.traffic import format_bps, parse_time, store_time

# One bucket: the span of one Meraki call (its ``timespan`` is at most 300
# seconds), and the bucket size asked of Cato.
WINDOW_SECONDS = 300
# How far back a collection reads when nothing is stored yet, and at most
# (a source collected less often than this keeps a gap before each read).
DEFAULT_LOOKBACK_SECONDS = 3600
MAX_LOOKBACK_SECONDS = 6 * 3600
# The most buckets one link may carry on a snapshot.
MAX_SAMPLES_PER_LINK = MAX_LOOKBACK_SECONDS // WINDOW_SECONDS + 2
# The link quality values every sample has (``None`` when not reported).
QUALITY_KEYS = ("latency_ms", "jitter_ms", "loss_pct")
# The traffic values a sample has only when the vendor reports them.
TRAFFIC_KEYS = ("in_bps", "out_bps")
SAMPLE_KEYS = (*QUALITY_KEYS, *TRAFFIC_KEYS)


def number(value: Any) -> float | None:
    """``value`` as a finite float; ``None`` for anything else (a bool too)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        found = float(value)
    except ValueError:
        return None
    return found if math.isfinite(found) else None


def mean(values: Iterable[Any]) -> float | None:
    """The mean of the numbers among ``values`` (rounded to 3 places);
    ``None`` when there is none."""
    found = [v for v in (number(x) for x in values) if v is not None]
    return round(sum(found) / len(found), 3) if found else None


def worst(values: Iterable[Any]) -> float | None:
    """The largest of the numbers among ``values``; ``None`` when none."""
    found = [v for v in (number(x) for x in values) if v is not None]
    return max(found) if found else None


def clamp_lookback(seconds: Any) -> int:
    """``seconds`` rounded up to whole buckets, between one bucket and
    ``MAX_LOOKBACK_SECONDS``; ``DEFAULT_LOOKBACK_SECONDS`` when not a
    positive number."""
    found = number(seconds)
    if found is None or found <= 0:
        return DEFAULT_LOOKBACK_SECONDS
    buckets = max(1, math.ceil(found / WINDOW_SECONDS))
    return min(MAX_LOOKBACK_SECONDS, buckets * WINDOW_SECONDS)


def lookback_since(newest: Any, now: datetime | None = None) -> int:
    """How far back a collection reads: the time since ``newest`` (the
    newest sample stored, UTC text or a datetime), clamped by
    ``clamp_lookback``; ``DEFAULT_LOOKBACK_SECONDS`` when nothing is
    stored."""
    at = newest if isinstance(newest, datetime) else parse_time(newest)
    if at is None:
        return DEFAULT_LOOKBACK_SECONDS
    current = now or datetime.now(UTC)
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return clamp_lookback((current - at).total_seconds())


def aligned_windows(
    now: datetime, lookback_seconds: int, *, delay_seconds: int = 0, window_seconds: int = WINDOW_SECONDS
) -> list[tuple[datetime, datetime]]:
    """The buckets that cover ``lookback_seconds`` up to ``now`` minus
    ``delay_seconds`` (how long the vendor needs to have the data), on whole
    multiples of ``window_seconds`` since the epoch, so that consecutive
    collections ask for the same buckets: ``(start, end)``, newest first."""
    window = max(WINDOW_SECONDS, int(window_seconds))
    current = now if now.tzinfo else now.replace(tzinfo=UTC)
    latest = int(current.timestamp()) - max(0, int(delay_seconds))
    end = latest - latest % window
    count = max(1, math.ceil(clamp_lookback(lookback_seconds) / window))
    found = []
    for index in range(count):
        stop = end - index * window
        found.append((datetime.fromtimestamp(stop - window, UTC), datetime.fromtimestamp(stop, UTC)))
    return found


def make_sample(
    start: datetime,
    end: datetime,
    *,
    latency_ms: Any = None,
    jitter_ms: Any = None,
    loss_pct: Any = None,
    in_bps: Any = None,
    out_bps: Any = None,
) -> dict[str, Any] | None:
    """One bucket's sample (see the module docstring); ``None`` when it has
    no value at all. A traffic rate is kept only as a pair (in and out),
    never negative."""
    values = {"latency_ms": number(latency_ms), "jitter_ms": number(jitter_ms), "loss_pct": number(loss_pct)}
    return _sample(start, end, values, _traffic(in_bps, out_bps))


def _traffic(in_bps: Any, out_bps: Any) -> dict[str, float]:
    found = number(in_bps), number(out_bps)
    if found[0] is None or found[1] is None or found[0] < 0 or found[1] < 0:
        return {}
    return {"in_bps": round(found[0], 2), "out_bps": round(found[1], 2)}


def _sample(start: datetime, end: datetime, quality: dict, traffic: dict) -> dict[str, Any] | None:
    if all(v is None for v in quality.values()) and not traffic:
        return None
    return {"start": store_time(start), "at": store_time(end), **quality, **traffic}


def edge_samples(item: dict) -> list[dict[str, Any]]:
    """The valid ``metric_samples`` of a snapshot edge (or node), oldest
    first, at most ``MAX_SAMPLES_PER_LINK`` (the newest)."""
    found: list[dict[str, Any]] = []
    for sample in item.get("metric_samples") or []:
        if not isinstance(sample, dict):
            continue
        start, at = parse_time(sample.get("start")), parse_time(sample.get("at"))
        if start is None or at is None or start > at:
            continue
        kept = _sample(
            start,
            at,
            {key: number(sample.get(key)) for key in QUALITY_KEYS},
            _traffic(sample.get("in_bps"), sample.get("out_bps")),
        )
        if kept is not None:
            found.append(kept)
    found.sort(key=lambda s: str(s["at"]))
    return found[-MAX_SAMPLES_PER_LINK:]


def new_samples(samples: Iterable[dict], newest_stored: str | None) -> list[dict]:
    """The ``samples`` that start at or after ``newest_stored`` (the newest
    sample stored for the entity, UTC text; all of them when none): a
    bucket read again by the next collection is stored once, and a bucket
    that overlaps one already stored is left out."""
    if not newest_stored:
        return list(samples)
    floor = str(newest_stored)[:19].replace("T", " ")
    return [s for s in samples if str(s.get("start") or "") >= floor]


def latest_text(samples: list[dict]) -> str:
    """``loss 0.0 %, latency 21.4 ms, jitter 1.2 ms (5 min to 2026-01-01 10:05 UTC)``
    for the newest of ``samples`` (with ``in 1.20 Mbps, out 300 Kbps`` when it
    has traffic); ``""`` when there is none."""
    if not samples:
        return ""
    newest = max(samples, key=lambda s: str(s.get("at") or ""))
    parts = []
    for key, label, unit in (
        ("loss_pct", "loss", " %"),
        ("latency_ms", "latency", " ms"),
        ("jitter_ms", "jitter", " ms"),
    ):
        value = number(newest.get(key))
        if value is not None:
            parts.append(f"{label} {value:.1f}{unit}")
    traffic = _traffic(newest.get("in_bps"), newest.get("out_bps"))
    if traffic:
        parts.append(f"in {format_bps(traffic['in_bps'])}, out {format_bps(traffic['out_bps'])}")
    start, end = parse_time(newest.get("start")), parse_time(newest.get("at"))
    span = ""
    if start and end:
        minutes = round((end - start) / timedelta(minutes=1))
        span = f" ({minutes} min to {store_time(end)[:16]} UTC)"
    return ", ".join(parts) + span
