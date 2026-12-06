import type { OidProfile } from '@/api/monitoring';

// Custom OID profiles (Monitoring -> Configure -> OID Profiles). The server
// validates and stores them (netcontrol/custom_oids.py); the poll reads each
// entry's OID and stores the value as the metric custom_<metric_name>, which
// is also the alert rule metric.

export const CUSTOM_METRIC_PREFIX = 'custom_';

export interface OidEntry {
  oid: string;
  metric_name: string;
  label: string;
  type: string;
}

/** The entries of a stored profile's `oids_json`; [] when it is not a list. */
export function parseOidEntries(oidsJson: string | null | undefined): OidEntry[] {
  let raw: unknown;
  try {
    raw = JSON.parse(oidsJson || '[]');
  } catch {
    return [];
  }
  if (!Array.isArray(raw)) return [];
  const out: OidEntry[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const e = item as Record<string, unknown>;
    const name = typeof e.metric_name === 'string' ? e.metric_name : '';
    if (!name) continue;
    out.push({
      oid: typeof e.oid === 'string' ? e.oid : '',
      metric_name: name,
      label: typeof e.label === 'string' ? e.label : '',
      type: typeof e.type === 'string' ? e.type : 'gauge',
    });
  }
  return out;
}

/**
 * Why the OID mappings text of the profile form is not a list of mappings,
 * each an object that names an `oid` and a `metric_name`; '' when it is.
 * Only the shape is checked here, so a slip is named next to the field. The
 * rules for the values (OID syntax, metric name pattern, limits) are the
 * server's, `parse_entries` in netcontrol/custom_oids.py, and its refusal is
 * shown as the save error.
 */
export function oidMappingsError(text: string): string {
  let raw: unknown;
  try {
    raw = JSON.parse(text.trim() || '[]');
  } catch {
    return 'OID mappings must be valid JSON';
  }
  if (!Array.isArray(raw)) return 'OID mappings must be a JSON list';
  for (const [i, item] of raw.entries()) {
    const n = i + 1;
    if (!item || typeof item !== 'object' || Array.isArray(item)) return `OID mapping ${n} must be an object`;
    const e = item as Record<string, unknown>;
    for (const key of ['oid', 'metric_name']) {
      if (typeof e[key] !== 'string' || !e[key].trim()) return `OID mapping ${n} needs "${key}"`;
    }
  }
  return '';
}

/** One alert rule metric option per custom metric name of the profiles
 *  (the first profile naming it gives the label), sorted by label. */
export function customMetricOptions(profiles: OidProfile[]): { value: string; label: string }[] {
  const seen = new Map<string, string>();
  const ordered = [...profiles].sort((a, b) => a.id - b.id);
  for (const p of ordered) {
    for (const e of parseOidEntries(p.oids_json)) {
      const value = CUSTOM_METRIC_PREFIX + e.metric_name;
      if (seen.has(value)) continue;
      const rate = e.type === 'counter' ? ' per second' : '';
      seen.set(value, `${e.label || e.metric_name}${rate} (custom OID)`);
    }
  }
  return [...seen.entries()]
    .map(([value, label]) => ({ value, label }))
    .sort((a, b) => a.label.localeCompare(b.label));
}
