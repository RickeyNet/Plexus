import type { MonitoringPoll, SlaStatus } from '@/api/monitoring';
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

// Tables of both Availability sections (polled hosts and integrations) share
// one look: DataTable, sticky header, this height cap.
export const AVAILABILITY_TABLE_MAX_HEIGHT = 520;

// Opacity of the text of a disabled rule or an inactive suppression. Applied to
// the description only, never to the row's action buttons.
export const INACTIVE_OPACITY = 0.55;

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
