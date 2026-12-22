import type { RestPoller } from '@/api/restPollers';

import { AGGREGATE_WORDS, CUSTOM_METRIC_PREFIX } from './oidProfiles';

// REST pollers (Monitoring -> Configure -> OID Profiles -> REST pollers). The
// server validates and stores them (netcontrol/rest_pollers.py); the poll of
// each assigned device fetches the URL and stores each entry's value as the
// metric custom_<metric_name>, the namespace of the OID profiles.

export interface RestEntry {
  path: string;
  metric_name: string;
  label: string;
  /** gauge, counter or text. */
  type: string;
  aggregate?: string;
}

export const REST_ENTRY_TYPES: readonly { value: string; label: string }[] = [
  { value: 'gauge', label: 'gauge: the number at the path' },
  { value: 'counter', label: 'counter: its change per second' },
  { value: 'text', label: 'text: shown on the device, no metric' },
];

export const DEFAULT_REST_ENTRIES =
  '[\n  {"path": "$.status.cpu", "metric_name": "", "label": "", "type": "gauge"}\n]';

/** The entries of a stored poller's `entries_json`; [] when it is not a list. */
export function parseRestEntries(entriesJson: string | null | undefined): RestEntry[] {
  let raw: unknown;
  try {
    raw = JSON.parse(entriesJson || '[]');
  } catch {
    return [];
  }
  if (!Array.isArray(raw)) return [];
  const out: RestEntry[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const e = item as Record<string, unknown>;
    if (typeof e.metric_name !== 'string' || !e.metric_name) continue;
    out.push({
      path: typeof e.path === 'string' ? e.path : '',
      metric_name: e.metric_name,
      label: typeof e.label === 'string' ? e.label : '',
      type: typeof e.type === 'string' ? e.type : 'gauge',
      aggregate: typeof e.aggregate === 'string' ? e.aggregate : undefined,
    });
  }
  return out;
}

/** What is wrong with the mappings text before it is sent; '' when it looks
 *  right (the server checks every field). */
export function restEntriesError(text: string): string {
  let raw: unknown;
  try {
    raw = JSON.parse(text || '');
  } catch {
    return 'Value mappings must be valid JSON';
  }
  if (!Array.isArray(raw) || raw.length === 0) return 'Value mappings must be a list of at least one entry';
  for (const [i, item] of raw.entries()) {
    const e = (item ?? {}) as Record<string, unknown>;
    if (typeof e.path !== 'string' || !e.path.trim()) return `Value mapping ${i + 1}: path is required`;
    if (typeof e.metric_name !== 'string' || !/^[a-z][a-z0-9_]{0,47}$/.test(e.metric_name)) {
      return `Value mapping ${i + 1}: metric_name must be lower-case letters, digits or underscores, starting with a letter`;
    }
  }
  return '';
}

/** One metric option per custom metric of the enabled REST pollers (text
 *  entries are no metric), for the metric pickers. */
export function restMetricOptions(pollers: RestPoller[]): { value: string; label: string }[] {
  const seen = new Map<string, string>();
  for (const p of [...pollers].sort((a, b) => a.id - b.id)) {
    if (!p.enabled) continue;
    for (const e of parseRestEntries(p.entries_json)) {
      const value = CUSTOM_METRIC_PREFIX + e.metric_name;
      if (seen.has(value) || e.type === 'text') continue;
      const rate = e.type === 'counter' ? ' per second' : '';
      const rows = e.path.includes('[*]') ? `, ${AGGREGATE_WORDS[e.aggregate ?? 'max'] ?? 'highest row'}` : '';
      seen.set(value, `${e.label || e.metric_name}${rate} (REST poller${rows})`);
    }
  }
  return [...seen.entries()].map(([value, label]) => ({ value, label }));
}

/** OID profile options first, then the REST metrics no profile names; sorted by label. */
export function mergeMetricOptions(
  oid: { value: string; label: string }[],
  rest: { value: string; label: string }[],
): { value: string; label: string }[] {
  const taken = new Set(oid.map((o) => o.value));
  return [...oid, ...rest.filter((o) => !taken.has(o.value))].sort((a, b) => a.label.localeCompare(b.label));
}

/** "3 values · 2 devices, 1 group" for a poller's card. */
export function restPollerSummary(p: RestPoller): string {
  const n = parseRestEntries(p.entries_json).length;
  const parts = [`${n} value${n === 1 ? '' : 's'}`];
  const hosts = p.host_ids?.length ?? 0;
  const groups = p.group_ids?.length ?? 0;
  const assigned: string[] = [];
  if (groups) assigned.push(`${groups} group${groups === 1 ? '' : 's'}`);
  if (hosts) assigned.push(`${hosts} device${hosts === 1 ? '' : 's'}`);
  if (assigned.length) parts.push(`assigned to ${assigned.join(', ')}`);
  return parts.join(' · ');
}
