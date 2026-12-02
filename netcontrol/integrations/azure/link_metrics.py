"""Traffic of Azure gateway connections and ExpressRoute circuits from Azure
Monitor, as bucketed link samples.

Read once per discovery (``read_link_metrics``) with the Azure Monitor
metrics batch API (``azure-monitor-query`` ``MetricsClient.query_resources``,
``POST {region}.metrics.monitor.azure.com/subscriptions/{id}/metrics:getBatch``;
RBAC action ``Microsoft.Insights/Metrics/Read``, part of Reader): one call
per resource type, region and 50 resources (Microsoft's limit for one batch:
the same subscription, region and resource type), over the last
``LOOKBACK_SECONDS`` at one-minute grain. The samples go on the resource's
metadata (``SAMPLES_KEY``); the normaliser puts them on the connection's
edge or the circuit's node as ``metric_samples``
(``netcontrol.integrations.link_metrics``), where availability tracking
stores each new five-minute bucket at its own time. The lookback spans three
hourly discoveries; a bucket read again is stored once.

What Microsoft documents ("Supported metrics - Microsoft.Network/connections"
and "- Microsoft.Network/expressRouteCircuits"):

  - ``Microsoft.Network/connections`` (every gateway connection: site-to-site
    IPsec, VNet-to-VNet, ExpressRoute): ``BitsInPerSecond`` "Bits ingressing
    Azure per second", ``BitsOutPerSecond`` "Bits egressing Azure per
    second"; unit BitsPerSecond, aggregation Average, no dimensions, time
    grain PT1M.
  - ``Microsoft.Network/expressRouteCircuits``: ``BitsInPerSecond`` /
    ``BitsOutPerSecond``, BitsPerSecond, aggregations Total, Average,
    Minimum, Maximum, dimensions ``PeeringType`` and ``DeviceRole``
    (primary / secondary link), PT1M. Read with Total, so that a minute is
    the sum over the peerings and both links of the circuit.
  - a batch answer names its resource only in each metric's ``id``
    (``<resource ID>/providers/Microsoft.Insights/metrics/<name>``;
    ``MetricsQueryResult`` of azure-monitor-query 1.4 has no resource ID).
  - Neither type, nor the VPN gateway (``virtualNetworkGateways``: tunnel
    bytes, packets, drops, BGP), has a latency, jitter or loss metric.

What a sample holds (per resource and five-minute bucket), received / sent
by Azure: ``in_bps`` / ``out_bps`` the mean of the bucket's one-minute
values of ``BitsInPerSecond`` / ``BitsOutPerSecond``; a bucket with no
value in either direction gives no sample.

Pure apart from ``read_link_metrics``, which takes a factory of clients
(one per region; the stand-ins of the tests answer like ``MetricsClient``).
Not checked against a live subscription.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.integrations.link_metrics import WINDOW_SECONDS, make_sample, number

LOOKBACK_SECONDS = 3 * 3600
# Azure Monitor has a minute's value within a few minutes: newer buckets
# are left for the next discovery.
SETTLE_SECONDS = 600
SAMPLES_KEY = "link_samples"
SECTION = "link_metrics"
TITLE = "Gateway connection and ExpressRoute traffic (Azure Monitor)"
ACTIONS = ("Microsoft.Insights/Metrics/Read",)
# Microsoft's limit of resources in one batch call.
BATCH_SIZE = 50
CONNECTION_TYPE = "Microsoft.Network/connections"
CIRCUIT_TYPE = "Microsoft.Network/expressRouteCircuits"
METRIC_NAMES = ("BitsInPerSecond", "BitsOutPerSecond")
_AGGREGATION = {CONNECTION_TYPE: "Average", CIRCUIT_TYPE: "Total"}


def region_name(location: str) -> str:
    """An Azure region as it stands in a host name ("East US" -> "eastus");
    "" for a value that is not a region name. The region comes from a
    resource and ends up in the host the access token is sent to, so
    nothing but letters and digits is let through."""
    name = str(location or "").strip().lower().replace(" ", "")
    return name if name.isascii() and name.isalnum() else ""


def regional_endpoint(location: str) -> str:
    """The metrics batch endpoint of an Azure region (public cloud). Raises
    ``ValueError`` for a value that is not a region name."""
    name = region_name(location)
    if not name:
        raise ValueError("not an Azure region name")
    return f"https://{name}.metrics.monitor.azure.com"


def read_window(now: datetime) -> tuple[datetime, datetime]:
    """``(start, end)`` of a read at ``now``: ``LOOKBACK_SECONDS`` up to
    ``now`` minus ``SETTLE_SECONDS``, on whole five-minute buckets."""
    current = now if now.tzinfo else now.replace(tzinfo=UTC)
    latest = int(current.timestamp()) - SETTLE_SECONDS
    end = latest - latest % WINDOW_SECONDS
    return datetime.fromtimestamp(end - LOOKBACK_SECONDS, UTC), datetime.fromtimestamp(end, UTC)


def _subscription(resource_id: str) -> str:
    parts = [p for p in str(resource_id).split("/") if p]
    lowered = [p.lower() for p in parts]
    return parts[lowered.index("subscriptions") + 1] if "subscriptions" in lowered[:-1] else ""


def batches(targets: list[tuple[str, str, str]]) -> list[tuple[str, str, list[str]]]:
    """``targets`` (``(resource type, region, resource ID)``) as the batch
    calls that read them: ``(resource type, region, [resource ID, ...])``,
    at most ``BATCH_SIZE`` IDs each, one subscription, region and type per
    call."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for kind, location, resource_id in targets:
        region = region_name(location)
        if kind not in _AGGREGATION or not region or not resource_id:
            continue
        key = (kind, region, _subscription(resource_id).lower())
        if resource_id not in groups.setdefault(key, []):
            groups[key].append(resource_id)
    return [
        (kind, location, ids[offset : offset + BATCH_SIZE])
        for (kind, location, _sub), ids in groups.items()
        for offset in range(0, len(ids), BATCH_SIZE)
    ]


def _get(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _stamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _metric_name(metric: Any) -> str:
    name = _get(metric, "name")
    return str(_get(name, "value") if name is not None and not isinstance(name, str) else name or "")


_METRIC_ID_SUFFIX = "/providers/microsoft.insights/metrics/"


def metric_resource_id(metric: Any) -> str:
    """The resource ID (lower case) a ``Metric`` belongs to, from its ``id``
    (``<resource ID>/providers/Microsoft.Insights/metrics/<name>``): a batch
    result names its resource only there."""
    text = str(_get(metric, "id") or "").lower()
    return text.split(_METRIC_ID_SUFFIX, 1)[0] if _METRIC_ID_SUFFIX in text else ""


def result_samples(results: Any, aggregation: str) -> dict[str, list[dict[str, Any]]]:
    """``{resource ID (lower case): [sample, ...]}`` (oldest first) of the
    results of one batch call (``MetricsQueryResult``s: ``metrics`` ->
    ``timeseries`` -> ``data`` of ``MetricValue`` with ``timestamp`` and the
    aggregation's value)."""
    field = aggregation.lower()
    minutes: dict[str, dict[str, dict[datetime, float]]] = {}
    for result in results or []:
        for metric in _get(result, "metrics") or []:
            direction = {"BitsInPerSecond": "in", "BitsOutPerSecond": "out"}.get(_metric_name(metric))
            resource_id = metric_resource_id(metric)
            if direction is None or not resource_id:
                continue
            values = minutes.setdefault(resource_id, {"in": {}, "out": {}})[direction]
            for series in _get(metric, "timeseries") or []:
                for point in _get(series, "data") or []:
                    at, value = _stamp(_get(point, "timestamp")), number(_get(point, field))
                    if at is not None and value is not None and value >= 0:
                        # Several series (none expected without a split) add up.
                        values[at] = values.get(at, 0.0) + value
    found = {resource_id: _buckets(values) for resource_id, values in minutes.items()}
    return {resource_id: samples for resource_id, samples in found.items() if samples}


def _buckets(minutes: dict[str, dict[datetime, float]]) -> list[dict[str, Any]]:
    """The five-minute samples of one resource's one-minute values."""
    buckets: dict[int, dict[str, list[float]]] = {}
    for direction, values in minutes.items():
        for at, value in values.items():
            start = int(at.timestamp()) - int(at.timestamp()) % WINDOW_SECONDS
            buckets.setdefault(start, {"in": [], "out": []})[direction].append(value)
    found = []
    for start, bucket in sorted(buckets.items()):
        if not bucket["in"] or not bucket["out"]:
            continue
        begin = datetime.fromtimestamp(start, UTC)
        sample = make_sample(
            begin,
            begin + timedelta(seconds=WINDOW_SECONDS),
            in_bps=sum(bucket["in"]) / len(bucket["in"]),
            out_bps=sum(bucket["out"]) / len(bucket["out"]),
        )
        if sample is not None:
            found.append(sample)
    return found


def read_link_metrics(
    client_for: Callable[[str], Any], targets: list[tuple[str, str, str]], now: datetime
) -> dict[str, list[dict[str, Any]]]:
    """``{resource ID (lower case): [sample, ...]}`` of ``targets`` (see
    ``batches``), read with ``client_for(region).query_resources`` (one
    client per region, made once). Blocking; raises what the client
    raises."""
    start, end = read_window(now)
    clients: dict[str, Any] = {}
    found: dict[str, list[dict[str, Any]]] = {}
    for kind, location, ids in batches(targets):
        if location not in clients:
            clients[location] = client_for(location)
        aggregation = _AGGREGATION[kind]
        results = clients[location].query_resources(
            resource_ids=ids,
            metric_namespace=kind,
            metric_names=list(METRIC_NAMES),
            timespan=(start, end),
            granularity=timedelta(minutes=1),
            aggregations=[aggregation],
        )
        found.update(result_samples(results, aggregation))
    return found
