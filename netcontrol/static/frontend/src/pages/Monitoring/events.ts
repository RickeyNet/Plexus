// Pure helpers of Monitoring -> Events, kept apart from the component so they
// can be unit tested.

import type { EventAlert, SyslogEvent } from '@/api/monitoring';
import { isActivationKey } from '@/lib/clickable';

/**
 * The key handler of a link inside an event row or detail: it keeps Enter
 * and Space, which would open the row too, off the row, and lets every
 * other key through. Stopping them all kept Escape from the detail dialog
 * while its sender link had focus (seen in MC-19).
 */
export function stopActivationKey(e: { key: string; stopPropagation: () => void }): void {
  if (isActivationKey(e.key)) e.stopPropagation();
}

/**
 * The Type filter. The values are the stored `event_type` of
 * trap_syslog_events (`syslog`, `trap`), which GET /metrics/events filters on.
 */
export const EVENT_TYPES: { value: string; label: string }[] = [
  { value: 'syslog', label: 'Syslog' },
  { value: 'trap', label: 'SNMP Trap' },
];

/** The host column: the inventory hostname, else the host id, else the source address. */
export function eventHostLabel(e: Pick<SyslogEvent, 'hostname' | 'host_id' | 'source_ip'>): string {
  if (e.hostname) return e.hostname;
  if (e.host_id != null) return String(e.host_id);
  return e.source_ip || '-';
}

/**
 * The React key of an event row: the stored row id, so a row keeps its key
 * when a refetch or the search shifts the list. The position is only the
 * fallback for a row without one.
 */
export function eventRowKey(e: SyslogEvent, index: number): string {
  return typeof e.id === 'number' ? `id:${e.id}` : `at:${index}`;
}

/**
 * The trap name of a stored trap message (`linkDown: ifIndex 12, ...` ->
 * `linkDown`); '' for an unknown trap (`SNMP trap <oid>: ...`) or a message
 * with no name.
 */
export function trapName(message: string | undefined): string {
  const text = message ?? '';
  const colon = text.indexOf(':');
  if (colon <= 0) return '';
  const head = text.slice(0, colon);
  return /^[A-Za-z][A-Za-z0-9]*$/.test(head) ? head : '';
}

// ── The URL of Monitoring > Events > Syslog & traps ──────────────────────────
// Filters and the open event live in the query string (monitoring-ux rule 7),
// so Back from a device or alert page returns to the same list.

/** The path of the Syslog & traps list. */
export const EVENTS_PATH = '/monitoring/events';
/** The event whose detail is open (its stored id). */
export const EVENT_PARAM = 'event';
export const EVENT_SEVERITY_PARAM = 'severity';
/** `trap`; absent: syslog. */
export const EVENT_TYPE_PARAM = 'type';
export const EVENT_SEARCH_PARAM = 'q';

/** The Severity filter (the stored syslog severities). */
export const EVENT_SEVERITIES: { value: string; label: string }[] = [
  { value: '', label: 'All severities' },
  { value: 'emergency', label: 'Emergency' },
  { value: 'alert', label: 'Alert' },
  { value: 'critical', label: 'Critical' },
  { value: 'error', label: 'Error' },
  { value: 'warning', label: 'Warning' },
  { value: 'notice', label: 'Notice' },
  { value: 'info', label: 'Info' },
  { value: 'debug', label: 'Debug' },
];

/** A stored id from the URL: a whole number above 0, else null. */
export function parseEventId(value: string | null): number | null {
  if (!value || !/^\d{1,15}$/.test(value)) return null;
  const n = Number(value);
  return n > 0 ? n : null;
}

export function parseEventType(value: string | null): string | null {
  return EVENT_TYPES.some((t) => t.value === value) ? value : null;
}

export function parseEventSeverity(value: string | null): string | null {
  return value && EVENT_SEVERITIES.some((s) => s.value === value) ? value : null;
}

/** The list of one type, searched (a sender's messages: `{ q: '192.0.2.1' }`). */
export function eventsLink(filter: { type?: string; q?: string } = {}): string {
  const params = new URLSearchParams();
  if (filter.type && filter.type !== 'syslog') params.set(EVENT_TYPE_PARAM, filter.type);
  if (filter.q) params.set(EVENT_SEARCH_PARAM, filter.q);
  const qs = params.toString();
  return qs ? `${EVENTS_PATH}?${qs}` : EVENTS_PATH;
}

/** The events whose sender, message, type, severity or OID contains `search` (case ignored). */
export function searchEvents(events: readonly SyslogEvent[], search: string): SyslogEvent[] {
  const q = search.trim().toLowerCase();
  if (!q) return [...events];
  return events.filter((e) =>
    [e.hostname, e.source_ip, e.message, e.event_type, e.severity, e.event_data, e.oid]
      .filter(Boolean)
      .some((v) => String(v).toLowerCase().includes(q)),
  );
}

/** Whether the sender of an event is an inventory host (`in_inventory`, else its `host_id`). */
export function senderInInventory(e: Pick<SyslogEvent, 'in_inventory' | 'host_id'>): boolean {
  return e.in_inventory ?? e.host_id != null;
}

/** The badge of a sender that is no inventory host, and why it matters. */
export const NOT_IN_INVENTORY = {
  text: 'Not in inventory',
  title: 'No inventory host has this address: no alert rule acts on its messages and it has no device page.',
};

/** The text of the link to the alert an event raised: names the alert and the rule. */
export function eventAlertText(alert: Pick<EventAlert, 'id' | 'rule_name'>): string {
  return `Alert #${alert.id}: ${alert.rule_name}`;
}

/** What a rule does with the event: `Raises`, `Clears`. */
export function matchActionText(action: string): string {
  if (action === 'raise') return 'Raises';
  if (action === 'clear') return 'Clears';
  return action || '-';
}
