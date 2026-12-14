/**
 * The interface parts of the device page's Interfaces tab: which interface a
 * `?if=<name>` names, and the "Errors and QoS by interface" rows (the error
 * counts of the old Interface Errors tab and the policies of the old QoS tab,
 * one row per interface).
 */
import type { InterfaceErrorSummaryEntry, InterfaceTimeSeriesResult, MonitoringPoll, PollIfDetail } from '@/api/deviceDetail';
import type { QosClass } from '@/api/qos';
import { parseJsonArray } from '@/lib/json';

export const ERROR_METRICS = ['if_in_errors', 'if_out_errors', 'if_in_discards', 'if_out_discards', 'if_in_crc_errors'] as const;
export type ErrorMetric = (typeof ERROR_METRICS)[number];

export const ERROR_METRIC_LABELS: Record<ErrorMetric, string> = {
  if_in_errors: 'In Errors',
  if_out_errors: 'Out Errors',
  if_in_discards: 'In Discards',
  if_out_discards: 'Out Discards',
  if_in_crc_errors: 'CRC Errors',
};

/** The interfaces of the last poll (`if_details`, a list or its JSON text). */
export function pollInterfaces(poll: MonitoringPoll | null): PollIfDetail[] {
  const details = poll?.if_details;
  return typeof details === 'string' ? parseJsonArray<PollIfDetail>(details) : Array.isArray(details) ? details : [];
}

/**
 * The ifIndex of the interface named `name`, looked up in the last poll, the
 * traffic samples, the error summary and the QoS classes in that order; null
 * when none knows it.
 */
export function resolveIfIndex(
  name: string,
  sources: {
    poll?: MonitoringPoll | null;
    ifData?: InterfaceTimeSeriesResult;
    errors?: InterfaceErrorSummaryEntry[];
    qos?: QosClass[];
  },
): number | null {
  const fromPoll = pollInterfaces(sources.poll ?? null).find((i) => i.name === name);
  if (fromPoll) return fromPoll.if_index;
  const samples = [...(sources.ifData?.latest ?? []), ...(sources.ifData?.data ?? [])];
  const fromSamples = samples.find((d) => d.if_name === name);
  if (fromSamples) return fromSamples.if_index;
  const fromErrors = sources.errors?.find((e) => e.if_name === name);
  if (fromErrors) return fromErrors.if_index;
  const fromQos = sources.qos?.find((c) => c.if_name === name || c.interface === name);
  return fromQos ? fromQos.if_index : null;
}

export interface ErrorsQosRow {
  ifIndex: number;
  name: string;
  /** The largest count of each metric in the range; null when not read. */
  counts: Record<ErrorMetric, number | null>;
  /** "<policy> (<direction>)" of each attached service policy. */
  policies: string[];
  /** Classes dropping past their threshold. */
  alertingClasses: number;
}

const errorTotal = (row: ErrorsQosRow) => ERROR_METRICS.reduce((sum, m) => sum + (row.counts[m] ?? 0), 0);

/**
 * One row per interface with errors or discards in the range, or a QoS
 * policy: the most errors first, then by name.
 */
export function errorsQosRows(errors: InterfaceErrorSummaryEntry[], qos: QosClass[]): ErrorsQosRow[] {
  const rows = new Map<number, ErrorsQosRow>();
  const row = (ifIndex: number, name: string) => {
    let r = rows.get(ifIndex);
    if (!r) {
      r = {
        ifIndex,
        name,
        counts: {
          if_in_errors: null,
          if_out_errors: null,
          if_in_discards: null,
          if_out_discards: null,
          if_in_crc_errors: null,
        },
        policies: [],
        alertingClasses: 0,
      };
      rows.set(ifIndex, r);
    }
    return r;
  };
  for (const e of errors) {
    const counts = ERROR_METRICS.map((m) => e.metrics?.[m]?.max_value ?? null);
    if (!counts.some((v) => (v ?? 0) > 0)) continue;
    const r = row(e.if_index, e.if_name || `idx-${e.if_index}`);
    ERROR_METRICS.forEach((m, i) => (r.counts[m] = counts[i]));
  }
  for (const c of qos) {
    const r = row(c.if_index, c.if_name || c.interface);
    if (!c.parent) {
      const policy = `${c.policy} (${c.direction})`;
      if (!r.policies.includes(policy)) r.policies.push(policy);
    }
    if (c.alerting) r.alertingClasses += 1;
  }
  return [...rows.values()].sort((a, b) => errorTotal(b) - errorTotal(a) || a.name.localeCompare(b.name));
}
