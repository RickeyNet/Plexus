import type { AlertRule, InterfaceScope } from '@/api/monitoring';

// Per-interface alert rule metrics. The server evaluates each one per
// interface of a device (one alert per interface, at most 25 per device and
// rule, then one summary alert) over the interfaces the rule's
// interface_scope / interface_match select.

export const INTERFACE_METRIC_OPTIONS: { value: string; label: string }[] = [
  { value: 'if_down', label: 'Interface down (1 down, 0 up)' },
  { value: 'if_utilization_pct', label: 'Interface utilization (% of speed)' },
  { value: 'if_in_rate_bps', label: 'Interface traffic in (bits/s)' },
  { value: 'if_out_rate_bps', label: 'Interface traffic out (bits/s)' },
  { value: 'if_in_errors_rate', label: 'Interface errors in (per second)' },
  { value: 'if_out_errors_rate', label: 'Interface errors out (per second)' },
  { value: 'if_in_discards_rate', label: 'Interface discards in (per second)' },
  { value: 'if_out_discards_rate', label: 'Interface discards out (per second)' },
  { value: 'if_in_crc_errors_rate', label: 'Interface CRC errors in (per second)' },
  { value: 'if_in_broadcast_pkts_rate', label: 'Interface broadcast packets in (per second)' },
  { value: 'if_out_broadcast_pkts_rate', label: 'Interface broadcast packets out (per second)' },
  { value: 'if_in_multicast_pkts_rate', label: 'Interface multicast packets in (per second)' },
  { value: 'if_out_multicast_pkts_rate', label: 'Interface multicast packets out (per second)' },
  { value: 'lacp_active_members', label: 'Port-channel active LACP members' },
  { value: 'if_utilization_p95', label: 'Interface utilization, 95th percentile of yesterday (%)' },
  { value: 'if_days_to_threshold', label: 'Interface days until a utilization threshold' },
];

/** Judged once a day from the stored history, not at each poll. */
export const isCapacityMetric = (metric: string): boolean =>
  metric === 'if_utilization_p95' || metric === 'if_days_to_threshold';

export const DAYS_TO_THRESHOLD_METRIC = 'if_days_to_threshold';
/** The utilization percent the days are counted to, as on Monitoring > Capacity. */
export const DEFAULT_CAPACITY_THRESHOLD = 80;

/** Longest interface name glob the server accepts. */
export const INTERFACE_MATCH_MAX = 128;

const INTERFACE_METRICS = new Set(INTERFACE_METRIC_OPTIONS.map((o) => o.value));

/** Whether the rule metric is evaluated per interface. */
export function isInterfaceMetric(metric: string): boolean {
  return INTERFACE_METRICS.has(metric);
}

/** The interface fields of a rule create/update body: the chosen scope and
 *  trimmed glob for a per-interface metric, both "" for any other metric
 *  (so an edit away from an interface metric clears them). */
export function interfaceRuleFields(
  metric: string,
  scope: string,
  match: string,
): { interface_scope: InterfaceScope; interface_match: string } {
  if (!isInterfaceMetric(metric)) return { interface_scope: '', interface_match: '' };
  return {
    interface_scope: scope === 'critical' ? 'critical' : 'all',
    interface_match: match.trim(),
  };
}

/** The rule card's interface selection (" · Interfaces: critical, Te*"), or "". */
export function interfaceScopeText(rule: Pick<AlertRule, 'metric' | 'interface_scope' | 'interface_match'>): string {
  if (!isInterfaceMetric(rule.metric) && !rule.interface_scope) return '';
  const parts = [rule.interface_scope === 'critical' ? 'critical' : 'all'];
  if (rule.interface_match) parts.push(rule.interface_match);
  return ` · Interfaces: ${parts.join(', ')}`;
}
