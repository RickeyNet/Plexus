import type { AlertMatchFilter, AlertSuppression, MonitoringAlert, MonitoringPoll, SlaStatus } from '@/api/monitoring';
import { parseBackendDate } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';
import type { Tone } from '@/lib/severity';

import { VENDOR_ALERT_FEEDS } from './vendorAlertFeeds';

/**
 * The Devices tab badge of a host reported down (GET /api/monitoring/polls):
 * `Down` for a root cause, `Unreachable behind <host>` for a host behind
 * one, none otherwise.
 */
export function reachabilityBadge(
  poll: Pick<MonitoringPoll, 'reachability' | 'unreachable_behind'>,
): { tone: Tone; label: string } | null {
  if (poll.reachability === 'down') return { tone: 'danger', label: 'Down' };
  if (poll.reachability === 'unreachable') {
    const behind = poll.unreachable_behind ?? [];
    return { tone: 'neutral', label: behind.length ? `Unreachable behind ${behind.join(', ')}` : 'Unreachable' };
  }
  return null;
}

/**
 * Tone of a "how many are bad" stat tile: `tone` while the count is above
 * zero, none at zero or while it is unknown, so a healthy 0 is not red.
 */
export function countTone(count: number | null | undefined, tone: Tone): Tone | undefined {
  return typeof count === 'number' && count > 0 ? tone : undefined;
}

// Tables of both Availability sub-tabs (Devices and Integrations) share
// one look: DataTable, sticky header, this height cap.
export const AVAILABILITY_TABLE_MAX_HEIGHT = 520;

/** The periods the Availability sub-tabs offer (`days`), each with its own select. */
export const AVAILABILITY_PERIODS: readonly { days: number; label: string }[] = [
  { days: 1, label: 'Last 24h' },
  { days: 7, label: 'Last 7 days' },
  { days: 30, label: 'Last 30 days' },
];

export type AvailabilityTableView = 'current' | 'outages' | 'changes';

/** The tables of both Availability sub-tabs, under the same words. */
export const AVAILABILITY_TABLE_VIEWS: readonly { key: AvailabilityTableView; label: string }[] = [
  { key: 'current', label: 'Current state' },
  { key: 'outages', label: 'Outages' },
  { key: 'changes', label: 'State changes' },
];

/**
 * The Component column of the device availability tables: `device` for the
 * device itself (the server's `host`, or none), else the type and id
 * (`interface Gi1/0/1`).
 */
export function componentLabel(type?: string | null, id?: string | null): string {
  const kind = !type || type === 'host' ? 'device' : type;
  return `${kind}${id ? ` ${id}` : ''}`;
}

// Opacity of the text of a disabled rule or an expired suppression. Applied to
// the description only, never to the row's action buttons.
export const INACTIVE_OPACITY = 0.55;

/**
 * Where a suppression window stands at `now`: `Active` inside it, `Scheduled`
 * before it starts, `Expired` once it ended. Only an expired one is dimmed:
 * a scheduled one is still to come.
 */
export function suppressionStatus(
  suppression: Pick<AlertSuppression, 'starts_at' | 'ends_at'>,
  now: Date,
): { label: 'Active' | 'Scheduled' | 'Expired'; tone: Tone; dim: boolean } {
  const starts = parseBackendDate(suppression.starts_at) ?? new Date(NaN);
  const ends = parseBackendDate(suppression.ends_at) ?? new Date(NaN);
  if (ends <= now) return { label: 'Expired', tone: 'neutral', dim: true };
  if (starts <= now && ends > now) return { label: 'Active', tone: 'success', dim: false };
  return { label: 'Scheduled', tone: 'info', dim: false };
}

/** Uptime percentage with two decimals, or "-" when unknown. */
export function formatUptimePct(pct: number | null | undefined): string {
  return pct != null ? `${pct.toFixed(2)}%` : '-';
}

export function formatUptime(seconds: number | null | undefined): string {
  if (seconds == null) return 'N/A';
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d > 0) return `${d}d ${h}h ${m}m`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

export function formatMinutes(min: number | null | undefined): string {
  if (min == null) return '-';
  if (min < 60) return `${min.toFixed(1)}m`;
  const h = Math.floor(min / 60);
  const m = Math.round(min % 60);
  return `${h}h ${m}m`;
}

// Badge class and label of each server-computed SLA status (see
// /api/sla/compliance); `none` is a host with no SLA target.
export const SLA_STATUS_BADGE: Record<SlaStatus | 'none', { cls: string; label: string }> = {
  met: { cls: 'badge badge-success', label: 'Met' },
  warn: { cls: 'badge badge-warning', label: 'Warning' },
  breach: { cls: 'badge badge-danger', label: 'Breach' },
  no_data: { cls: 'badge badge-secondary', label: 'No Data' },
  none: { cls: 'badge badge-secondary', label: 'No Target' },
};

export function slaStatusBadge(status: SlaStatus | null | undefined): { cls: string; label: string } {
  return SLA_STATUS_BADGE[status ?? 'none'];
}

// Route churn used to be its own tab; it is the alert list filtered to this
// metric, plus a per-host route history action.
export const ROUTE_CHURN = 'route_churn';

// Query parameters of the Alerts tab: every filter is in the URL, so a
// filtered view can be bookmarked and linked to. A value the tab does not
// know reads as absent.
/** The one host whose alerts it lists. */
export const ALERTS_HOST_PARAM = 'host';
/** The search text. */
export const ALERTS_SEARCH_PARAM = 'q';
/** An ``ALERT_SOURCES`` key. */
export const ALERTS_SOURCE_PARAM = 'source';
/** ``critical``, ``warning`` or ``info``. */
export const ALERTS_SEVERITY_PARAM = 'severity';
/** ``open``, ``ack`` or ``all`` (``defaultAlertsAck`` when absent). */
export const ALERTS_ACK_PARAM = 'ack';
/** ``1``: the route churn alerts only. */
export const ALERTS_CHURN_PARAM = 'churn';
/** The longest search the server takes (``q``). */
export const ALERTS_SEARCH_MAX = 200;

export type AlertsAck = 'open' | 'ack' | 'all';

export const ALERT_SEVERITIES: readonly string[] = ['critical', 'warning', 'info'];

/** The Alerts tab filtered to one host's alerts (all of them, acknowledged too). */
export function hostAlertsLink(hostId: number): string {
  return `/monitoring/alerts?${ALERTS_HOST_PARAM}=${hostId}`;
}

/** The detail page of one alert (route `/monitoring/alerts/:alertId`). */
export function alertDetailLink(alertId: number): string {
  return `/monitoring/alerts/${alertId}`;
}

/** The alert id of the detail page's path segment; null when not a positive whole number. */
export function parseAlertId(value: string | null | undefined): number | null {
  if (!value || !/^\d+$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

/**
 * Where an alert stands: `Cleared` once its source saw the condition gone,
 * `Acknowledged` (with `stillActive` while the condition is still there),
 * else `Open`.
 */
export function alertState(
  alert: Pick<MonitoringAlert, 'acknowledged' | 'cleared_at' | 'still_active'>,
): { label: 'Open' | 'Acknowledged' | 'Cleared'; tone: Tone; stillActive: boolean } {
  if (alert.cleared_at) return { label: 'Cleared', tone: 'success', stillActive: false };
  if (alert.acknowledged) return { label: 'Acknowledged', tone: 'neutral', stillActive: Boolean(alert.still_active) };
  return { label: 'Open', tone: 'warning', stillActive: false };
}

/**
 * The Alerts tab filtered to the alerts one integration raised on inventory
 * hosts (an ``ALERT_SOURCES`` key), acknowledged ones too.
 */
export function alertsSourceLink(source: string): string {
  return `/monitoring/alerts?${new URLSearchParams({ [ALERTS_SOURCE_PARAM]: source, [ALERTS_ACK_PARAM]: 'all' }).toString()}`;
}

/** The host id of `?host=`; null when absent or not a positive whole number. */
export function parseAlertsHost(value: string | null): number | null {
  if (!value || !/^\d+$/.test(value)) return null;
  const id = Number(value);
  return id > 0 ? id : null;
}

/** `?source=`: an ``ALERT_SOURCES`` key, else null. */
export function parseAlertsSource(value: string | null): string | null {
  return value && ALERT_SOURCES.some((s) => s.key === value) ? value : null;
}

/** `?severity=`: one of ``ALERT_SEVERITIES``, else null. */
export function parseAlertsSeverity(value: string | null): string | null {
  return value && ALERT_SEVERITIES.includes(value) ? value : null;
}

/** `?ack=`: ``open``, ``ack`` or ``all``, else null. */
export function parseAlertsAck(value: string | null): AlertsAck | null {
  return value === 'open' || value === 'ack' || value === 'all' ? value : null;
}

/** `?churn=1`: true, else null. */
export function parseAlertsChurn(value: string | null): true | null {
  return value === '1' ? true : null;
}

/** The acknowledgement filter with no `?ack=`: a host's alerts open with the acknowledged ones too. */
export function defaultAlertsAck(hasHost: boolean): AlertsAck {
  return hasHost ? 'all' : 'open';
}

/** The `?ack=` value of a choice: none for the default, so the URL stays short. */
export function alertsAckParam(ack: AlertsAck, hasHost: boolean): string | null {
  return ack === defaultAlertsAck(hasHost) ? null : ack;
}

/**
 * What the Alerts list says when it lists nothing. With the default
 * Unacknowledged filter and no other filter it says only that none is
 * unacknowledged and offers the acknowledged ones (`showAcknowledged`): an
 * acknowledged alert whose condition is still there is listed only there,
 * marked Still active.
 */
export function alertsEmptyState(f: {
  ackFilter: AlertsAck;
  severity: string;
  search: string;
  source: string;
  routeChurnOnly: boolean;
  hostId: number | null;
}): { message: string; showAcknowledged: boolean } {
  if (f.routeChurnOnly && !f.search && !f.source) {
    return {
      message: 'No route churn alerts. They are generated when a route table changes between polling cycles.',
      showAcknowledged: false,
    };
  }
  if (f.search || f.source) return { message: 'No alert matches the search and filters.', showAcknowledged: false };
  if (f.ackFilter === 'open' && !f.severity && !f.routeChurnOnly && f.hostId == null) {
    return { message: 'No unacknowledged alerts.', showAcknowledged: true };
  }
  return { message: 'No alerts', showAcknowledged: false };
}

/**
 * The integrations the Alerts tab's Source filter offers: the alerts each
 * raised have a metric that starts with the key and a space (``meraki
 * wireless``, ``cato connectivity``; ``topology <entity>`` for the
 * availability of what the integrations collect). The vendor alert feeds
 * come from ``VENDOR_ALERT_FEEDS``, so a new feed is listed here too.
 */
export const ALERT_SOURCES: readonly { key: string; label: string }[] = [
  { key: 'meraki', label: 'Meraki' },
  ...Object.entries(VENDOR_ALERT_FEEDS).map(([key, feed]) => ({ key, label: feed.vendor })),
  { key: 'topology', label: 'Integration availability' },
];

/**
 * The server-side filter of the Alerts tab: every control of its toolbar
 * maps to a query parameter of GET /api/monitoring/alerts.
 */
export function alertsFilter(controls: {
  ackFilter: 'all' | 'open' | 'ack';
  severity: string;
  search: string;
  routeChurnOnly: boolean;
  /** An ``ALERT_SOURCES`` key, or empty for every source. */
  source: string;
}): { acknowledged: boolean | null; severity: string; q: string; metric: string; source: string } {
  return {
    acknowledged: controls.ackFilter === 'open' ? false : controls.ackFilter === 'ack' ? true : null,
    severity: controls.severity,
    q: controls.search,
    metric: controls.routeChurnOnly ? ROUTE_CHURN : '',
    source: controls.source,
  };
}

/**
 * What "Acknowledge all matching" sends: the list request's own filters
 * (the host, search, severity, source and the route churn metric), without
 * the acknowledgement filter and paging.
 */
export function alertMatchFilter(
  filter: Omit<ReturnType<typeof alertsFilter>, 'acknowledged'> & { host_id?: number | null },
): AlertMatchFilter {
  return {
    host_id: filter.host_id ?? null,
    severity: filter.severity,
    q: filter.q,
    metric: filter.metric,
    source: filter.source,
  };
}

/**
 * Whether "Acknowledge all matching" is offered: more alerts match than the
 * page shows, and some of them may be unacknowledged (not with the
 * Acknowledged-only filter).
 */
export function offersAckAllMatching(ackFilter: AlertsAck, total: number, shown: number): boolean {
  return ackFilter !== 'ack' && total > shown;
}

/**
 * The confirmation text of "Acknowledge all matching". With the
 * Unacknowledged filter the count is `total`; with All the number of
 * unacknowledged ones among them is not known. With no search or filter
 * set, it says this is every open alert.
 */
export function ackAllMatchingMessage(ackFilter: AlertsAck, total: number, filter: AlertMatchFilter): string {
  const filtered = Boolean(filter.host_id != null || filter.severity || filter.q || filter.metric || filter.source);
  const what =
    ackFilter === 'open'
      ? `all ${countLabel(total, 'unacknowledged alert', 'unacknowledged alerts')}`
      : 'every unacknowledged alert';
  if (!filtered) {
    return `Acknowledge ${what}? No search or filter is set, so this is every open alert, on every page.`;
  }
  return `Acknowledge ${what} matching the current filters? This covers every page, not only the alerts shown.`;
}
