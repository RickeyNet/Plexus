/**
 * The device page's Timeline: the host's alerts, syslog messages, record
 * changes and up / down changes (of the host and its interfaces) merged
 * into one list, newest first, and the Kind filter over it.
 */
import type { AvailabilityTransition } from '@/api/monitoring';
import type { MonitoringAlert, SyslogEvent } from '@/api/deviceDetail';
import type { ObjectChange } from '@/api/objectChanges';
import { toDate } from '@/lib/datetime';
import { actionLabel } from '@/lib/objectChanges';
import { statusLabel } from '@/lib/severity';

export const TIMELINE_KINDS = [
  { key: 'all', label: 'All' },
  { key: 'alert', label: 'Alerts' },
  { key: 'syslog', label: 'Syslog' },
  { key: 'change', label: 'Changes' },
  { key: 'state', label: 'Up / down' },
] as const;

export type TimelineFilter = (typeof TIMELINE_KINDS)[number]['key'];
export type TimelineKind = Exclude<TimelineFilter, 'all'>;

/** The Kind filter a `?kind=` value names; anything else is All. */
export function parseTimelineKind(value: string | null): TimelineFilter {
  return TIMELINE_KINDS.some((k) => k.key === value) ? (value as TimelineFilter) : 'all';
}

/** The label of one entry's kind (singular). */
export const KIND_LABELS: Record<TimelineKind, string> = {
  alert: 'Alert',
  syslog: 'Syslog',
  change: 'Change',
  state: 'Up / down',
};

export interface TimelineEntry {
  /** Unique across kinds: `<kind>-<id or position>`. */
  key: string;
  kind: TimelineKind;
  /** The source's time text, as the backend sent it. */
  at: string | null;
  /** Milliseconds since the epoch; 0 without a time, so it sorts last. */
  sortTime: number;
  /** A severity (alert, syslog) or a state (`up`, `down`) for the badge. */
  severity: string;
  /** The line the row shows. */
  text: string;
  /** Second line: who, what metric, which fields. */
  detail: string;
  alert?: MonitoringAlert;
  change?: ObjectChange;
  /** An up / down change of an interface: its name, for the interface link. */
  interfaceName?: string;
}

export interface TimelineSources {
  alerts?: MonitoringAlert[];
  syslog?: SyslogEvent[];
  changes?: ObjectChange[];
  transitions?: AvailabilityTransition[];
  /** Interface names by ifIndex (the last poll), to name an interface change. */
  interfaceNames?: ReadonlyMap<string, string>;
}

function sortTime(value: string | null | undefined): number {
  return toDate(value ?? null)?.getTime() ?? 0;
}

function changeDetail(c: ObjectChange): string {
  const fields = Object.keys(c.changes ?? {});
  const who = `by ${c.user || 'system'}`;
  return fields.length ? `${fields.join(', ')} ${who}` : who;
}

function stateText(t: AvailabilityTransition, interfaceName: string | undefined): string {
  const to = statusLabel(t.new_state || 'unknown');
  const from = t.old_state && t.old_state !== 'unknown' ? ` (was ${statusLabel(t.old_state)})` : '';
  if (t.entity_type === 'interface') return `Interface ${interfaceName || t.entity_id || '?'} ${to}${from}`;
  return `Device ${to}${from}`;
}

/** Every source's entries in one list, newest first; the filter keeps one kind. */
export function mergeTimeline(sources: TimelineSources, filter: TimelineFilter = 'all'): TimelineEntry[] {
  const out: TimelineEntry[] = [];
  const want = (kind: TimelineKind) => filter === 'all' || filter === kind;
  if (want('alert')) {
    for (const a of sources.alerts ?? []) {
      out.push({
        key: `alert-${a.id}`,
        kind: 'alert',
        at: a.created_at,
        sortTime: sortTime(a.created_at),
        severity: a.severity,
        text: a.message || a.metric || `Alert #${a.id}`,
        detail: [a.metric, a.acknowledged ? 'Acknowledged' : 'Open'].filter(Boolean).join(' · '),
        alert: a,
      });
    }
  }
  if (want('syslog')) {
    (sources.syslog ?? []).forEach((e, i) => {
      out.push({
        key: `syslog-${i}`,
        kind: 'syslog',
        at: e.timestamp ?? null,
        sortTime: sortTime(e.timestamp),
        severity: e.severity || '',
        text: e.message || e.event_data || '-',
        detail: '',
      });
    });
  }
  if (want('change')) {
    for (const c of sources.changes ?? []) {
      out.push({
        key: `change-${c.id}`,
        kind: 'change',
        at: c.changed_at,
        sortTime: sortTime(c.changed_at),
        severity: c.action,
        text: `${actionLabel(c.action)} ${c.object_label || 'this host'}`,
        detail: changeDetail(c),
        change: c,
      });
    }
  }
  if (want('state')) {
    for (const t of sources.transitions ?? []) {
      const interfaceName =
        t.entity_type === 'interface' ? sources.interfaceNames?.get(String(t.entity_id ?? '')) : undefined;
      out.push({
        key: `state-${t.id}`,
        kind: 'state',
        at: t.transition_at ?? null,
        sortTime: sortTime(t.transition_at),
        severity: t.new_state || '',
        text: stateText(t, interfaceName),
        detail: '',
        interfaceName,
      });
    }
  }
  // Newest first; a stable sort keeps each source's own order on a tie.
  return out.sort((a, b) => b.sortTime - a.sortTime);
}
