"""Meraki AutoVPN peer loss, latency, jitter and traffic as bucketed link samples.

``collector._vpn_stats`` stores the answers of
``GET /organizations/{organizationId}/appliance/vpn/stats`` as
``raw["org"]["vpn_stats"]``: one ``{"t0", "t1", "rows"}`` per
``WINDOW_SECONDS`` window. ``vpn_stats_samples`` turns them into one sample
per network, peer network and window (``netcontrol.integrations.link_metrics``),
which ``normalize`` puts on the AutoVPN tunnel's edge as ``metric_samples``.

What Meraki documents (Dashboard API v1, operation
``getOrganizationApplianceVpnStats``): query ``t0`` / ``t1`` (at most 31
days back), ``perPage`` 3 to 300, ``networkIds[]``; "Usage values come from
20-minute aggregate data. For accurate usageSummary values, use windows of
at least 20 minutes. Shorter or very recent windows may return 0." The
answer is a list of networks (``networkId``, ``networkName``) each with
``merakiVpnPeers``: ``networkId`` / ``networkName`` of the peer,
``usageSummary`` (``receivedInKilobytes``, ``sentInKilobytes``), and per
uplink pair (``senderUplink``, ``receiverUplink``) ``latencySummaries``
(``avgLatencyMs``...), ``lossPercentageSummaries`` (``avgLossPercentage``...),
``jitterSummaries`` (``avgJitter``...) and ``mosSummaries`` (``avgMos``...).
Only AutoVPN (Meraki) peers are reported: a non-Meraki IPsec peer has no
statistics here.

What a sample holds (per window, from the network's side):

  - ``latency_ms`` / ``loss_pct`` / ``jitter_ms``: the worst (largest)
    ``avgLatencyMs`` / ``avgLossPercentage`` / ``avgJitter`` over the uplink
    pairs of the peer (a tunnel is as good as its worst path; the pair is
    not named). The reference gives no unit for jitter: taken as
    milliseconds, as the dashboard shows it. MOS is not stored.
  - ``in_bps`` / ``out_bps``: ``receivedInKilobytes`` / ``sentInKilobytes``
    x 1000 x 8 over the window's seconds (kilobytes taken as 1000 bytes; the
    reference does not say).

The windows are ``WINDOW_SECONDS`` (Meraki's aggregation) and end
``DELAY_SECONDS`` before the collection, so the 20-minute aggregates are
complete: a bucket read too early would be stored as zero and never read
again. Pure: no database, no network. Not checked against a live
organization.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.link_metrics import make_sample, number, worst
from netcontrol.integrations.traffic import parse_time

# Meraki's usage aggregation, and the size of one window.
WINDOW_SECONDS = 1200
# How long before the collection the newest window ends.
DELAY_SECONDS = 1800
_KILOBYTE = 1000


def _worst_of(summaries: Any, field: str) -> float | None:
    return worst(s.get(field) for s in summaries or [] if isinstance(s, dict))


def peer_sample(peer: dict, start: Any, end: Any) -> dict[str, Any] | None:
    """One window's sample of a peer of ``merakiVpnPeers`` (``start`` /
    ``end``: the window), or ``None`` when it reports nothing."""
    seconds = (end - start).total_seconds()
    found = peer.get("usageSummary")
    usage: dict = found if isinstance(found, dict) else {}
    received, sent = number(usage.get("receivedInKilobytes")), number(usage.get("sentInKilobytes"))
    rate = 8 * _KILOBYTE / seconds if seconds > 0 else None
    return make_sample(
        start,
        end,
        latency_ms=_worst_of(peer.get("latencySummaries"), "avgLatencyMs"),
        loss_pct=_worst_of(peer.get("lossPercentageSummaries"), "avgLossPercentage"),
        jitter_ms=_worst_of(peer.get("jitterSummaries"), "avgJitter"),
        in_bps=received * rate if received is not None and rate else None,
        out_bps=sent * rate if sent is not None and rate else None,
    )


def vpn_stats_samples(windows: Any) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """``{(network id, peer network id): [sample, ...]}`` (oldest first) of
    the stored windows, from the network's side."""
    found: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for window in windows if isinstance(windows, list) else []:
        if not isinstance(window, dict):
            continue
        start, end = parse_time(window.get("t0")), parse_time(window.get("t1"))
        if start is None or end is None or end <= start:
            continue
        for row in window.get("rows") or []:
            if not isinstance(row, dict) or not row.get("networkId"):
                continue
            for peer in row.get("merakiVpnPeers") or []:
                if not isinstance(peer, dict) or not peer.get("networkId"):
                    continue
                sample = peer_sample(peer, start, end)
                if sample is not None:
                    found.setdefault((str(row["networkId"]), str(peer["networkId"])), []).append(sample)
    for samples in found.values():
        samples.sort(key=lambda s: s["at"])
    return found


def reversed_samples(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``samples`` seen from the other end of the tunnel: in and out swap."""
    return [
        {**s, "in_bps": s["out_bps"], "out_bps": s["in_bps"]} if "in_bps" in s and "out_bps" in s else dict(s)
        for s in samples
    ]


def tunnel_samples(
    stats: dict[tuple[str, str], list[dict[str, Any]]], network_id: str, peer_network_id: str
) -> list[dict[str, Any]]:
    """The samples of the tunnel from ``network_id`` to ``peer_network_id``:
    as that network reports them, else as the peer reports them, in and out
    swapped."""
    own = stats.get((str(network_id), str(peer_network_id)))
    if own:
        return own
    return reversed_samples(stats.get((str(peer_network_id), str(network_id))) or [])
