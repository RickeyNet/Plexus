// What a missed SLA target says (monitoring-ux rule 2): the measured value,
// by how much it missed which target, over which window. One module for the
// device SLAs (Availability & SLA > SLA) and the integration entities' detail.

import type { SlaStatus } from '@/api/monitoring';

const SLA_METRICS: Record<string, { label: string; unit: string; digits: number }> = {
  uptime: { label: 'Uptime', unit: '%', digits: 3 },
  latency: { label: 'Latency', unit: ' ms', digits: 2 },
  jitter: { label: 'Jitter', unit: ' ms', digits: 2 },
  packet_loss: { label: 'Packet loss', unit: '%', digits: 2 },
};

/** A value of an SLA metric with its unit (`99.120%`, `182.50 ms`); `-` when none. */
export function formatSlaValue(metric: string, value: number | null | undefined): string {
  if (value == null) return '-';
  const m = SLA_METRICS[metric];
  return `${value.toFixed(m?.digits ?? 2)}${m?.unit ?? ''}`;
}

/** The latest evaluation of one SLA target, as the server reports it for a device or an entity. */
export interface SlaEvaluation {
  target_name: string;
  metric: string;
  value?: number | null;
  target_value: number;
  warning_value: number;
  status: SlaStatus;
  window_days: number;
}

/** Whether the evaluation missed its target (`warn` or `breach`). */
export function slaMissed(row: Pick<SlaEvaluation, 'status'>): boolean {
  return row.status === 'warn' || row.status === 'breach';
}

/**
 * The line of a missed target: `Uptime 99.120% is 0.780% below the target
 * 99.900% of Core uptime over 30 days (breach below 99.000%)`; a warning
 * says `(warning; breach below 99.000%)`. Uptime is
 * higher-is-better, the others lower-is-better (as the server classifies
 * them). Null when the target is met or has no value.
 */
export function slaMissLine(row: SlaEvaluation): string | null {
  if (!slaMissed(row) || row.value == null) return null;
  const m = SLA_METRICS[row.metric];
  const label = m?.label ?? row.metric;
  const higherIsBetter = row.metric === 'uptime';
  const by = Math.abs(row.value - row.target_value);
  const side = higherIsBetter ? 'below' : 'above';
  const level = row.status === 'breach' ? 'breach' : 'warning; breach';
  return (
    `${label} ${formatSlaValue(row.metric, row.value)} is ${formatSlaValue(row.metric, by)} ${side} the target ` +
    `${formatSlaValue(row.metric, row.target_value)} of ${row.target_name} over ${row.window_days} days ` +
    `(${level} ${side} ${formatSlaValue(row.metric, row.warning_value)})`
  );
}

/** The missed evaluations of `rows`, worst first (breach before warn), each with its line. */
export function slaMisses<T extends SlaEvaluation>(rows: readonly T[]): { row: T; line: string }[] {
  return rows
    .flatMap((row) => {
      const line = slaMissLine(row);
      return line ? [{ row, line }] : [];
    })
    .sort((a, b) => Number(b.row.status === 'breach') - Number(a.row.status === 'breach'));
}

/** Whether outages are what made this target miss (an uptime target): its line links them. */
export function slaMissFromOutages(row: Pick<SlaEvaluation, 'metric'>): boolean {
  return row.metric === 'uptime';
}
