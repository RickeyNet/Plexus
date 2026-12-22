/**
 * Readable names of the metrics the poller records and the built-in graph
 * templates plot: the one list behind the dashboard panel metric picker and
 * the graph template metric suggestions.
 */
export const METRIC_LABELS: readonly (readonly [string, string])[] = [
  ['cpu_percent', 'CPU usage (%)'],
  ['cpu_usage', 'CPU usage'],
  ['memory_percent', 'Memory usage (%)'],
  ['memory_usage', 'Memory usage'],
  ['memory_used_mb', 'Memory used (MB)'],
  ['memory_total_mb', 'Memory total (MB)'],
  ['response_time_ms', 'Response time (ms)'],
  ['ping_rtt', 'Ping round trip'],
  ['packet_loss_pct', 'Packet loss (%)'],
  ['uptime_seconds', 'Uptime (seconds)'],
  ['uptime', 'Uptime'],
  ['if_in_octets', 'Interface traffic in'],
  ['if_out_octets', 'Interface traffic out'],
  ['if_utilization_in', 'Interface utilization in'],
  ['if_utilization_out', 'Interface utilization out'],
  ['if_in_errors_rate', 'Interface errors in'],
  ['if_out_errors_rate', 'Interface errors out'],
  ['if_in_discards_rate', 'Interface discards in'],
  ['if_out_discards_rate', 'Interface discards out'],
  ['if_in_crc_errors_rate', 'Interface CRC errors in'],
  ['if_in_broadcast_pkts_rate', 'Interface broadcast packets in'],
  ['if_out_broadcast_pkts_rate', 'Interface broadcast packets out'],
  ['if_in_multicast_pkts_rate', 'Interface multicast packets in'],
  ['if_out_multicast_pkts_rate', 'Interface multicast packets out'],
  ['if_up_count', 'Interfaces up'],
  ['if_down_count', 'Interfaces down'],
  ['route_count', 'Route count'],
  ['vpn_tunnels_up', 'VPN tunnels up'],
  ['vpn_tunnels_down', 'VPN tunnels down'],
];

/** The metric names alone, as suggestions; any other name in the metric store also works. */
export const METRIC_NAMES: readonly string[] = METRIC_LABELS.map(([value]) => value);

/**
 * The options for a select, with the current value appended when it is not
 * one of them (a row saved by an older client or the API), so editing the
 * row does not silently change it.
 */
export function withCurrentOption(
  options: readonly { value: string; label: string }[],
  current: string,
): { value: string; label: string }[] {
  if (!current || options.some((o) => o.value === current)) return [...options];
  return [...options, { value: current, label: current }];
}
