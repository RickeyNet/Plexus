// The parts of the alert page (/monitoring/alerts/:alertId) worked out from
// its data, kept apart from AlertDetail.tsx so they are unit tested
// (component files may only export components): the stored time series of
// the measured value and the window to chart, and the alert's own timeline.
import type { MetricSample } from '@/api/dashboard';
import type { AlertEscalationStep, AlertNotification, MonitoringAlert } from '@/api/monitoring';
import { parseBackendDate } from '@/lib/datetime';
import type { TimeSeries } from '@/lib/echart';
import { alertCompareLink } from '@/lib/metricCompare';
import { sampleValue } from '@/pages/Dashboard/helpers';
import { flowTalkersPath, parseFlowWindow } from '@/pages/DeviceDetail/flowView';

import { baselineMetricOfAlert } from './baselineRules';
import { plexusClosedReason } from './helpers';

/**
 * The stored sample (``metric_samples``, written per poll by
 * ``metrics_engine.emit_metric_samples_from_poll``) of an alert metric
 * whose name differs; any other metric of a host alert is sampled under
 * its own name (health checks, UPS, custom OIDs).
 */
const SAMPLE_METRICS: Record<string, string> = {
  cpu: 'cpu_percent',
  memory: 'memory_percent',
  interface_down: 'if_down_count',
  vpn_down: 'vpn_tunnels_down',
  route_churn: 'route_count',
  response_time: 'response_time_ms',
  packet_loss: 'packet_loss_pct',
  // Reachability: the ping loss of each poll.
  host_down: 'packet_loss_pct',
  host_unreachable: 'packet_loss_pct',
};

/**
 * The time series to chart for an alert's value; null with no host (nothing
 * sampled). A baseline deviation alert (`baseline_<metric>`) charts its metric.
 */
export function alertSampleMetric(alert: Pick<MonitoringAlert, 'host_id' | 'metric'>): string | null {
  if (alert.host_id == null || !alert.metric) return null;
  return SAMPLE_METRICS[alert.metric] ?? baselineMetricOfAlert(alert.metric) ?? alert.metric;
}

/**
 * The Compare metrics page opened from a host alert, on the sample the alert is
 * measured by (``alertSampleMetric``), or on the interface's in, out and
 * utilization for an alert on one interface (``ifIndex``, the detail's
 * ``interface_index``); null with no host.
 */
export function alertCompareTo(
  alert: Pick<MonitoringAlert, 'host_id' | 'metric'>,
  ifIndex?: number | null,
): string | null {
  if (alert.host_id == null) return null;
  return alertCompareLink(alert.host_id, alertSampleMetric(alert) ?? alert.metric, ifIndex);
}

/** The ranges ``GET /api/metrics/query`` takes, shortest first, with their length in hours. */
const RANGES: readonly [string, number][] = [
  ['1h', 1],
  ['6h', 6],
  ['24h', 24],
  ['7d', 24 * 7],
  ['30d', 24 * 30],
];

/**
 * The shortest range that shows the alert from an hour before it was
 * raised until now (at most 30 days).
 */
export function alertChartRange(createdAt: string | null | undefined, now: number = Date.now()): string {
  const raised = parseBackendDate(createdAt);
  if (!raised) return '24h';
  const hours = (now - raised.getTime()) / 3600_000 + 1;
  return (RANGES.find(([, h]) => h >= hours) ?? RANGES[RANGES.length - 1])[0];
}

/** The per-interface traffic metrics whose alert opens the interface's top talkers. */
const FLOW_ALERT_METRICS: ReadonlySet<string> = new Set([
  'if_utilization_pct',
  'if_utilization_p95',
  'if_days_to_threshold',
  'if_in_rate_bps',
  'if_out_rate_bps',
]);

/**
 * The device Flow tab cut to the interface a traffic alert (utilization or
 * bit rate) is about, over the window of its chart (`alertChartRange`):
 * who is using the interface. Null for any other alert, or with no
 * interface (`interface` of the alert detail).
 */
export function alertFlowLink(
  alert: Pick<MonitoringAlert, 'host_id' | 'metric' | 'created_at'>,
  ifName: string | null | undefined,
  now: number = Date.now(),
): string | null {
  if (alert.host_id == null || !ifName || !FLOW_ALERT_METRICS.has(alert.metric)) return null;
  return flowTalkersPath(alert.host_id, ifName, parseFlowWindow(alertChartRange(alert.created_at, now)) ?? undefined);
}

/**
 * The measured value as one chart series (oldest first), from the rows of
 * ``GET /api/metrics/query``; a sample with no value is left out, not
 * drawn as a measured 0.
 */
export function alertValueSeries(rows: readonly MetricSample[] | undefined, name: string): TimeSeries[] {
  const data = (rows ?? []).flatMap((d) => {
    const value = sampleValue(d);
    const time = d.sampled_at || d.period_start || '';
    return value == null || !time ? [] : [{ time, value }];
  });
  data.sort((a, b) => (parseBackendDate(a.time)?.getTime() ?? 0) - (parseBackendDate(b.time)?.getTime() ?? 0));
  return [{ name, data }];
}

/** One moment of an alert's timeline. */
export interface AlertTimelineEntry {
  at: string;
  kind:
    | 'raised'
    | 'notified'
    | 'notify_failed'
    | 'escalated'
    | 'policy_step'
    | 'acknowledged'
    | 'cleared'
    | 'resolved'
    | 'recovery'
    | 'last_seen';
  text: string;
}

/** The ``acknowledged_by`` of an alert its source closed (``routes/db/monitoring.py`` AUTO_RESOLVED). */
const AUTO_RESOLVED = 'auto-resolved';

function channelText(n: AlertNotification): string {
  const name = n.channel_name || n.channel_id;
  return n.channel_type ? `${name} (${n.channel_type})` : name;
}

/** "Escalation policy Network, step 2 (repeat 1): on call Sam" for a step the alert reached. */
export function escalationStepText(s: AlertEscalationStep): string {
  const repeat = s.cycle > 0 ? ` (repeat ${s.cycle})` : '';
  const who = s.oncall_name ? `: on call ${s.oncall_name}${s.rotation_name ? ` (${s.rotation_name})` : ''}` : '';
  const note = s.note ? `; ${s.note}` : '';
  return `Escalation policy ${s.policy_name || 'step'}, step ${s.step + 1}${repeat}${who}${note}`;
}

/**
 * What happened to the alert, oldest first: raised, each notice sent on
 * which channel (or given up on), escalated, each escalation policy step
 * reached while it stayed unacknowledged, acknowledged, cleared, the
 * recovery notices, and last seen while it repeats.
 */
export function alertTimeline(
  alert: MonitoringAlert,
  notifications: readonly AlertNotification[] = [],
  steps: readonly AlertEscalationStep[] = [],
): AlertTimelineEntry[] {
  const out: AlertTimelineEntry[] = [];
  const push = (at: string | null | undefined, kind: AlertTimelineEntry['kind'], text: string) => {
    if (at) out.push({ at, kind, text });
  };
  push(alert.created_at, 'raised', `Raised (${alert.severity})`);
  for (const n of notifications) {
    const resolved = n.event === 'resolved';
    const notice = resolved
      ? 'Recovery notice'
      : n.event === 'escalated'
        ? 'Escalation notice'
        : n.event === 'policy_step'
          ? 'Escalation step notice'
          : n.event === 'incident'
            ? 'Incident notice'
            : 'Notice';
    if (n.ok) {
      // A note on a sent notice: "In a digest of 12 notices" (the channel's rate limit).
      const note = n.error ? ` (${n.error.charAt(0).toLowerCase()}${n.error.slice(1)})` : '';
      push(n.sent_at, resolved ? 'recovery' : 'notified', `${notice === 'Notice' ? 'Notified' : `${notice} sent`} on ${channelText(n)}${note}`);
    } else if (n.attempts === 0) {
      // Never tried: dropped from the channel's outbox (a full queue, a removed channel).
      const why = n.error.replace(/^Dropped: /, '');
      push(n.sent_at, 'notify_failed', `${notice} dropped on ${channelText(n)}${why ? `: ${why}` : ''}`);
    } else {
      const tries = n.attempts === 1 ? '1 attempt' : `${n.attempts} attempts`;
      push(
        n.sent_at,
        'notify_failed',
        `${notice} not delivered on ${channelText(n)} after ${tries}${n.error ? `: ${n.error}` : ''}`,
      );
    }
  }
  for (const s of steps) push(s.fired_at, 'policy_step', escalationStepText(s));
  if (alert.escalated) {
    const to = alert.original_severity && alert.original_severity !== alert.severity ? ` to ${alert.severity}` : '';
    push(alert.escalated_at, 'escalated', `Escalated${to}`);
  }
  if ((alert.occurrence_count ?? 1) > 1 && alert.last_seen_at && alert.last_seen_at !== alert.created_at) {
    push(alert.last_seen_at, 'last_seen', `Last seen (${alert.occurrence_count} occurrences)`);
  }
  if (alert.acknowledged && alert.acknowledged_by !== AUTO_RESOLVED) {
    push(alert.acknowledged_at, 'acknowledged', `Acknowledged${alert.acknowledged_by ? ` by ${alert.acknowledged_by}` : ''}`);
  }
  const resolvedBy = alert.resolved_by ?? '';
  if (alert.state === 'resolved' && resolvedBy && !resolvedBy.startsWith(AUTO_RESOLVED)) {
    // An operator resolved it (its cleared time is that moment, not its source's).
    push(alert.resolved_at ?? alert.cleared_at, 'resolved', `Resolved by ${resolvedBy}`);
  } else if (alert.cleared_at) {
    const why = plexusClosedReason(resolvedBy);
    push(
      alert.cleared_at,
      'cleared',
      why ? `Closed by Plexus: ${why}` : 'Cleared: its source saw the condition gone',
    );
  } else if (alert.acknowledged && alert.acknowledged_by === AUTO_RESOLVED) {
    push(alert.acknowledged_at, 'cleared', 'Cleared: its source resolved it');
  }
  const time = (e: AlertTimelineEntry) => parseBackendDate(e.at)?.getTime() ?? 0;
  // Stable: two moments at the same second keep the order above.
  return out
    .map((e, i) => ({ e, i }))
    .sort((a, b) => time(a.e) - time(b.e) || a.i - b.i)
    .map(({ e }) => e);
}
