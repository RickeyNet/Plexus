"""Traffic of AWS site-to-site VPN connections and Direct Connect connections
from CloudWatch, as bucketed link samples.

Read once per region at each discovery (``read_link_metrics``) with one
``GetMetricData`` call per 500 series (IAM action
``cloudwatch:GetMetricData``), over the last ``LOOKBACK_SECONDS`` in
``PERIOD_SECONDS`` buckets; the samples are stored on the resource's
metadata (``SAMPLES_KEY``) and the normaliser puts them on the VPN
connection's edge or the Direct Connect connection's node as
``metric_samples`` (``netcontrol.integrations.link_metrics``), where
availability tracking stores each new bucket at its own time. The
lookback spans three hourly discoveries, so a missed discovery leaves no
gap; a bucket read again is stored once.

What AWS documents (Site-to-Site VPN User Guide, "Monitor AWS
Site-to-Site VPN tunnels using Amazon CloudWatch"; Direct Connect User
Guide, "Monitor with Amazon CloudWatch"):

  - ``AWS/VPN`` ``TunnelDataIn``: "The bytes received on the AWS side of
    the connection through the VPN tunnel from a customer gateway. Each
    metric data point represents the number of bytes received after the
    previous data point. Use the Sum statistic"; ``TunnelDataOut`` the
    bytes sent to the customer gateway. Dimension ``VpnId`` (the
    connection: both tunnels together). The VPN namespace has no latency,
    jitter or loss metric (``TunnelState`` is the up / down state the
    discovery already reads from ``VgwTelemetry``).
  - ``AWS/DX`` ``ConnectionBpsIngress`` / ``ConnectionBpsEgress``: "The
    bitrate for inbound data to / outbound data from the AWS side of the
    connection", bits per second, the average over the period (5 minutes
    by default). Dimension ``ConnectionId``. No latency metric.
  - ``GetMetricData``: up to 500 queries per call, timestamps are the
    start of each period.

What a sample holds (per connection and five-minute bucket), received /
sent by the AWS end:

  - VPN: ``in_bps`` = ``TunnelDataIn`` Sum x 8 / period, ``out_bps`` =
    ``TunnelDataOut`` Sum x 8 / period. AWS notes these count status checks
    and ARP / BGP traffic too, so a down tunnel may show a small rate.
  - Direct Connect: ``in_bps`` = ``ConnectionBpsIngress``, ``out_bps`` =
    ``ConnectionBpsEgress`` (Average).
  - a bucket where either direction has no data point gives no sample.

Pure apart from ``read_link_metrics``, which takes a boto3 CloudWatch
client (or any object with ``get_metric_data``). Not checked against a
live account.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.integrations.link_metrics import WINDOW_SECONDS, make_sample, number
from netcontrol.integrations.traffic import parse_time

PERIOD_SECONDS = WINDOW_SECONDS
LOOKBACK_SECONDS = 3 * 3600
# CloudWatch publishes the VPN and DX data points within minutes; the
# newest buckets are left for the next discovery.
SETTLE_SECONDS = 600
SAMPLES_KEY = "link_samples"
SECTION = "link_metrics"
TITLE = "VPN tunnel and Direct Connect traffic (CloudWatch)"
ACTIONS = ("cloudwatch:GetMetricData",)
# GetMetricData accepts up to 500 queries per call and returns up to
# 100,800 data points a page: 500 series x 36 buckets fit in one page, so
# the page bound is a guard only.
_BATCH = 500
_MAX_PAGES = 5
# kind -> (namespace, dimension, ((direction, metric, statistic), ...))
_SERIES: dict[str, tuple[str, str, tuple[tuple[str, str, str], ...]]] = {
    "vpn": ("AWS/VPN", "VpnId", (("in", "TunnelDataIn", "Sum"), ("out", "TunnelDataOut", "Sum"))),
    "dx": (
        "AWS/DX",
        "ConnectionId",
        (("in", "ConnectionBpsIngress", "Average"), ("out", "ConnectionBpsEgress", "Average")),
    ),
}


def metric_queries(ids: dict[str, list[str]]) -> tuple[list[dict[str, Any]], dict[str, tuple[str, str, str]]]:
    """The ``MetricDataQueries`` for ``ids`` (``{"vpn": [VpnId...], "dx":
    [ConnectionId...]}``) and, by query id, ``(kind, resource id,
    direction)``."""
    queries: list[dict[str, Any]] = []
    meta: dict[str, tuple[str, str, str]] = {}
    for kind, (namespace, dimension, series) in _SERIES.items():
        for index, resource_id in enumerate(dict.fromkeys(i for i in ids.get(kind) or [] if i)):
            for direction, metric, statistic in series:
                query_id = f"{kind}{index}{direction}"
                meta[query_id] = (kind, resource_id, direction)
                queries.append(
                    {
                        "Id": query_id,
                        "MetricStat": {
                            "Metric": {
                                "Namespace": namespace,
                                "MetricName": metric,
                                "Dimensions": [{"Name": dimension, "Value": resource_id}],
                            },
                            "Period": PERIOD_SECONDS,
                            "Stat": statistic,
                        },
                        "ReturnData": True,
                    }
                )
    return queries, meta


def read_window(now: datetime) -> tuple[datetime, datetime]:
    """``(start, end)`` of a read at ``now``: ``LOOKBACK_SECONDS`` up to
    ``now`` minus ``SETTLE_SECONDS``, on whole periods."""
    current = now if now.tzinfo else now.replace(tzinfo=UTC)
    latest = int(current.timestamp()) - SETTLE_SECONDS
    end = latest - latest % PERIOD_SECONDS
    return datetime.fromtimestamp(end - LOOKBACK_SECONDS, UTC), datetime.fromtimestamp(end, UTC)


def _stamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return parse_time(value)


def link_samples(results: list[dict[str, Any]], meta: dict[str, tuple[str, str, str]]) -> dict[tuple[str, str], list]:
    """``{(kind, resource id): [sample, ...]}`` (oldest first) from the
    ``MetricDataResults`` of ``metric_queries``."""
    points: dict[tuple[str, str], dict[datetime, dict[str, float]]] = {}
    for result in results:
        if not isinstance(result, dict) or str(result.get("Id")) not in meta:
            continue
        kind, resource_id, direction = meta[str(result["Id"])]
        series = points.setdefault((kind, resource_id), {})
        for stamp, value in zip(result.get("Timestamps") or [], result.get("Values") or [], strict=False):
            at, found = _stamp(stamp), number(value)
            if at is not None and found is not None and found >= 0:
                series.setdefault(at, {})[direction] = found
    samples: dict[tuple[str, str], list] = {}
    for (kind, resource_id), series in points.items():
        # Sums are bytes over the period; averages are already bits per second.
        scale = 8 / PERIOD_SECONDS if kind == "vpn" else 1.0
        for start, values in sorted(series.items()):
            if "in" not in values or "out" not in values:
                continue
            sample = make_sample(
                start,
                start + timedelta(seconds=PERIOD_SECONDS),
                in_bps=values["in"] * scale,
                out_bps=values["out"] * scale,
            )
            if sample is not None:
                samples.setdefault((kind, resource_id), []).append(sample)
    return samples


def read_link_metrics(client: Any, ids: dict[str, list[str]], now: datetime) -> dict[tuple[str, str], list]:
    """Read the traffic of ``ids`` (see ``metric_queries``) with
    ``GetMetricData`` (one call per 500 series, each paginated by
    ``NextToken``) and return ``link_samples``. Blocking; raises what the
    client raises."""
    queries, meta = metric_queries(ids)
    start, end = read_window(now)
    results: list[dict[str, Any]] = []
    for offset in range(0, len(queries), _BATCH):
        batch = queries[offset : offset + _BATCH]
        token = None
        for _page in range(_MAX_PAGES):
            kwargs: dict[str, Any] = {
                "MetricDataQueries": batch,
                "StartTime": start,
                "EndTime": end,
                "ScanBy": "TimestampAscending",
            }
            if token:
                kwargs["NextToken"] = token
            answer = client.get_metric_data(**kwargs) or {}
            results += [r for r in answer.get("MetricDataResults") or [] if isinstance(r, dict)]
            token = answer.get("NextToken")
            if not token:
                break
    return link_samples(_merged(results), meta)


def _merged(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The pages of one query id joined into one result."""
    found: dict[str, dict[str, Any]] = {}
    for result in results:
        entry = found.setdefault(str(result.get("Id")), {"Id": result.get("Id"), "Timestamps": [], "Values": []})
        entry["Timestamps"] += list(result.get("Timestamps") or [])
        entry["Values"] += list(result.get("Values") or [])
    return list(found.values())
