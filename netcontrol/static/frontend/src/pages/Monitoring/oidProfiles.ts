import type { OidProfile } from '@/api/monitoring';

// Custom OID profiles (Monitoring -> Configure -> OID Profiles). The server
// validates and stores them (netcontrol/custom_oids.py); the poll reads each
// entry's OID (a table entry's column, each row) and stores the value as the
// metric custom_<metric_name>, which is also the alert rule metric. A text
// entry is shown on the device and is no metric.

export const CUSTOM_METRIC_PREFIX = 'custom_';

export interface OidEntry {
  oid: string;
  metric_name: string;
  label: string;
  /** gauge, counter, enum or text. */
  type: string;
  /** A table column, walked; set only when true. */
  table?: boolean;
  /** How an alert rule sees a table's rows: max, min, sum or avg. */
  aggregate?: string;
}

/** The entry types, with what each stores. */
export const ENTRY_TYPES: readonly { value: string; label: string }[] = [
  { value: 'gauge', label: 'gauge: the number read' },
  { value: 'counter', label: 'counter: its change per second' },
  { value: 'enum', label: 'enum: a number with names' },
  { value: 'text', label: 'text: shown on the device, no metric' },
];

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
    const entry: OidEntry = {
      oid: typeof e.oid === 'string' ? e.oid : '',
      metric_name: name,
      label: typeof e.label === 'string' ? e.label : '',
      type: typeof e.type === 'string' ? e.type : 'gauge',
    };
    if (e.table === true) {
      entry.table = true;
      entry.aggregate = typeof e.aggregate === 'string' ? e.aggregate : 'max';
    }
    out.push(entry);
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

/** How a rule sees a table's rows, by aggregate (OID profiles and REST pollers). */
export const AGGREGATE_WORDS: Record<string, string> = {
  max: 'highest row',
  min: 'lowest row',
  sum: 'sum of rows',
  avg: 'average of rows',
};

/** One metric option per custom metric name of the profiles (the first
 *  profile naming it gives the label), sorted by label. A text entry is no
 *  metric; a table's option says which of its rows a rule compares. */
export function customMetricOptions(profiles: OidProfile[]): { value: string; label: string }[] {
  const seen = new Map<string, string>();
  const ordered = [...profiles].sort((a, b) => a.id - b.id);
  for (const p of ordered) {
    for (const e of parseOidEntries(p.oids_json)) {
      const value = CUSTOM_METRIC_PREFIX + e.metric_name;
      if (seen.has(value)) continue;
      if (e.type === 'text') {
        seen.set(value, '');
        continue;
      }
      const rate = e.type === 'counter' ? ' per second' : '';
      const rows = e.table ? `, ${AGGREGATE_WORDS[e.aggregate ?? 'max'] ?? 'highest row'}` : '';
      seen.set(value, `${e.label || e.metric_name}${rate} (custom OID${rows})`);
    }
  }
  return [...seen.entries()]
    .filter(([, label]) => label !== '')
    .map(([value, label]) => ({ value, label }))
    .sort((a, b) => a.label.localeCompare(b.label));
}

/** The SYNTAX of a MIB object that holds text, not a number. */
const TEXT_SYNTAX = /OCTET STRING|DisplayString|SnmpAdminString|PhysAddress|MacAddress|DateAndTime|OBJECT IDENTIFIER/i;

/** The mappings text with one more entry for a MIB object found by name:
 *  a column becomes a table entry, an object with named numbers an enum,
 *  a string or address a text entry.
 *  The text unchanged when it is not a JSON list. */
export function withMibEntry(
  text: string,
  obj: { name: string; oid: string; kind: string; syntax?: string; enums: Record<string, string> },
): string {
  let raw: unknown;
  try {
    raw = JSON.parse(text.trim() || '[]');
  } catch {
    return text;
  }
  if (!Array.isArray(raw)) return text;
  // An empty placeholder entry (the new profile's) is replaced.
  const list = raw.filter((e: unknown) => {
    if (!e || typeof e !== 'object') return true;
    const r = e as Record<string, unknown>;
    return Boolean(r.oid || r.metric_name);
  });
  const metric = obj.name
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .toLowerCase()
    .replace(/[^a-z0-9_]/g, '_')
    .replace(/^[^a-z]+/, '')
    .slice(0, 48) || 'value';
  const entry: Record<string, unknown> = {
    oid: obj.kind === 'scalar' ? `${obj.oid}.0` : obj.oid,
    metric_name: metric,
    label: obj.name,
    type: Object.keys(obj.enums).length > 0 ? 'enum' : TEXT_SYNTAX.test(obj.syntax ?? '') ? 'text' : 'gauge',
  };
  if (obj.kind === 'column') entry.table = true;
  if (entry.type === 'enum') entry.enum = obj.enums;
  return JSON.stringify([...list, entry], null, 2);
}

/** A custom value as shown: an enum's name and number, a text, a number. */
export function customValueText(v: { num_value: number | null; text_value: string | null }): string {
  if (v.text_value != null && v.num_value != null && v.text_value !== String(v.num_value)) {
    return `${v.text_value} (${v.num_value})`;
  }
  if (v.text_value != null) return v.text_value;
  if (v.num_value == null) return '';
  return Number.isInteger(v.num_value) ? String(v.num_value) : v.num_value.toFixed(2);
}

/** "2 groups and 1 device" of a profile's assignment. */
export function assignmentText(groups: number, hosts: number): string {
  const parts: string[] = [];
  if (groups) parts.push(`${groups} group${groups === 1 ? '' : 's'}`);
  if (hosts) parts.push(`${hosts} device${hosts === 1 ? '' : 's'}`);
  return parts.join(' and ');
}
