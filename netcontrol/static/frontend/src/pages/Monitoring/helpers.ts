import type {
  AlertMatchFilter,
  AlertSubjectKind,
  AlertSuppression,
  MonitoringAlert,
  MonitoringPoll,
  SlaStatus,
} from '@/api/monitoring';
import { parseBackendDate } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';
import { endpointPath } from '@/lib/endpointPaths';
import { pathTestPath, probePath, servicePath } from '@/lib/serviceMonitoringPaths';
import { savedPathPath } from '@/lib/tracePath';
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

/**
 * The period of the Availability & SLA sub-tabs in the URL (`?days=`), so a
 * link (an SLA target's window) opens them over it and Back keeps it.
 */
export const AVAILABILITY_DAYS_PARAM = 'days';

/** `?days=`: a whole number of days from 1 to 365, else null (the sub-tab's default). */
export function parseAvailabilityDays(value: string | null): number | null {
  if (!value || !/^\d{1,3}$/.test(value)) return null;
  const days = parseInt(value, 10);
  return days >= 1 && days <= 365 ? days : null;
}

/** The row detail of a device on Availability > Devices and SLA (`?host=<id>`). */
export const AVAILABILITY_HOST_PARAM = 'host';

/** `?host=`: a positive inventory host id, else null. */
export function parseAvailabilityHost(value: string | null): number | null {
  if (!value || !/^\d{1,10}$/.test(value)) return null;
  const id = parseInt(value, 10);
  return id > 0 ? id : null;
}

/** The entity detail's parameter on Availability & SLA > Integrations: `?entity=<topologyEntityKey>`. */
export const ENTITY_PARAM = 'entity';

/** Availability & SLA > Integrations with the entity of `key` (`provider:org_ref:entity_type:entity_id`) open. */
export function topologyEntityKeyPath(key: string, days?: number): string {
  const params = new URLSearchParams({ [ENTITY_PARAM]: key });
  if (days) params.set(AVAILABILITY_DAYS_PARAM, String(days));
  return `/monitoring/availability/integrations?${params.toString()}`;
}

/** Availability > Devices with one device's outages and state changes open, over `days`. */
export function availabilityHostPath(hostId: number, days?: number): string {
  const params = new URLSearchParams({ [AVAILABILITY_HOST_PARAM]: String(hostId) });
  if (days) params.set(AVAILABILITY_DAYS_PARAM, String(days));
  return `/monitoring/availability?${params.toString()}`;
}

/** Availability > SLA with one device's SLA detail open. */
export function slaHostPath(hostId: number): string {
  return `/monitoring/availability/sla?${AVAILABILITY_HOST_PARAM}=${hostId}`;
}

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
  suppression: Pick<AlertSuppression, 'starts_at' | 'ends_at' | 'recurrence' | 'is_active'>,
  now: Date,
): { label: 'Active' | 'Scheduled' | 'Expired' | 'Repeats'; tone: Tone; dim: boolean } {
  // A repeating suppression never expires: in force now (the server's
  // reading), or between occurrences.
  if (suppression.recurrence && suppression.recurrence !== 'none') {
    return suppression.is_active
      ? { label: 'Active', tone: 'success', dim: false }
      : { label: 'Repeats', tone: 'info', dim: false };
  }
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

/**
 * Time in a window with no known up / down state (never polled yet, or not
 * polled), which the uptime leaves out; "-" when there was none.
 */
export function formatUnknownTime(seconds: number | null | undefined): string {
  return seconds ? formatUptime(seconds) : '-';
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
/** An ``ALERT_SOURCE_FILTERS`` key. */
export const ALERTS_SOURCE_PARAM = 'source';
/** ``critical``, ``warning`` or ``info``. */
export const ALERTS_SEVERITY_PARAM = 'severity';
/** The state filter: ``open``, ``ack``, ``unresolved``, ``resolved`` or ``all`` (``defaultAlertsAck`` when absent). */
export const ALERTS_ACK_PARAM = 'ack';
/** The owner filter: ``me`` (the signed-in user's alerts) or ``none`` (nobody's). */
export const ALERTS_OWNER_PARAM = 'owner';
/** ``1``: the route churn alerts only. */
export const ALERTS_CHURN_PARAM = 'churn';
/** The id of the alert rule whose alerts it lists (Configure > Rules links here). */
export const ALERTS_RULE_PARAM = 'rule';
/** The one metric whose alerts it lists: a syslog or trap rule's ``syslog_<key>``, ``trap_<key>``. */
export const ALERTS_METRIC_PARAM = 'metric';
/** The longest search the server takes (``q``). */
export const ALERTS_SEARCH_MAX = 200;
/** With ``subject_ref``: the one thing whose alerts it lists, exactly (``AlertSubjectKind``). */
export const ALERTS_SUBJECT_KIND_PARAM = 'subject_kind';
/** The id or key of that thing (``subject_kind``). */
export const ALERTS_SUBJECT_REF_PARAM = 'subject_ref';
/** The name the filter chip shows for that thing (display only, not sent). */
export const ALERTS_ABOUT_PARAM = 'about';

const ALERT_SUBJECT_KINDS: readonly AlertSubjectKind[] = [
  'probe',
  'path_test',
  'service',
  'vendor_alert',
  'system',
  'entity',
  'ap',
  'certificate',
  'flow',
  'saved_path',
  'endpoint',
  'single_point',
  'design_check',
  'source',
];

/** `?subject_kind=`: an ``AlertSubjectKind``, else null. */
export function parseAlertsSubjectKind(value: string | null): AlertSubjectKind | null {
  return ALERT_SUBJECT_KINDS.find((k) => k === value) ?? null;
}

/** `?subject_ref=`: at most 500 characters with no space, else null. */
export function parseAlertsSubjectRef(value: string | null): string | null {
  return value && value.length <= 500 && /^\S+$/.test(value) ? value : null;
}

/** `?about=`: the chip's name, at most 200 characters, else null. */
export function parseAlertsAbout(value: string | null): string | null {
  return value && value.length <= 200 ? value : null;
}

/**
 * The Alerts list kept to the alerts about one thing, by its id or key
 * (never its name, which misses renames and finds look-alikes), every
 * state: a probe, path test or service (its id), an integration entity
 * (its key), an access point (its id), a certificate (its key). `about`
 * names it on the filter chip.
 */
export function subjectAlertsPath(kind: AlertSubjectKind, ref: string | number, about = ''): string {
  const params = new URLSearchParams();
  params.set(ALERTS_SUBJECT_KIND_PARAM, kind);
  params.set(ALERTS_SUBJECT_REF_PARAM, String(ref));
  if (about) params.set(ALERTS_ABOUT_PARAM, about.slice(0, 200));
  params.set(ALERTS_ACK_PARAM, 'all');
  return `/monitoring/alerts?${params.toString()}`;
}

/**
 * The Alerts tab's state filter: open, acknowledged, both (unresolved),
 * resolved, or every alert.
 */
export type AlertsAck = 'open' | 'ack' | 'unresolved' | 'resolved' | 'all';

/** The state filter's choices, in the order the toolbar lists them. */
export const ALERTS_ACK_CHOICES: readonly { value: AlertsAck; label: string }[] = [
  { value: 'open', label: 'Open' },
  { value: 'ack', label: 'Acknowledged' },
  { value: 'unresolved', label: 'Open and acknowledged' },
  { value: 'resolved', label: 'Resolved' },
  { value: 'all', label: 'All states' },
];

/** The Alerts tab's owner filter (`?owner=`). */
export type AlertsOwner = 'me' | 'none';

/** `?owner=`: ``me`` or ``none``, else null. */
export function parseAlertsOwner(value: string | null): AlertsOwner | null {
  return value === 'me' || value === 'none' ? value : null;
}

/** How long an acknowledgement may last before the alert opens again (minutes; 0: until resolved). */
export const ACK_EXPIRY_CHOICES: readonly { minutes: number; label: string }[] = [
  { minutes: 0, label: 'Until resolved' },
  { minutes: 60, label: 'For 1 hour' },
  { minutes: 240, label: 'For 4 hours' },
  { minutes: 1440, label: 'For 24 hours' },
  { minutes: 10080, label: 'For 7 days' },
];

export const ALERT_SEVERITIES: readonly string[] = ['critical', 'warning', 'info'];

/** The Alerts tab filtered to one host's alerts (all of them, acknowledged too). */
export function hostAlertsLink(hostId: number): string {
  return `/monitoring/alerts?${ALERTS_HOST_PARAM}=${hostId}`;
}

/** The Alerts list filtered to the alerts one alert rule raised (unacknowledged: the default). */
export function ruleAlertsLink(ruleId: number): string {
  return `/monitoring/alerts?${ALERTS_RULE_PARAM}=${ruleId}`;
}

/** The Alerts list filtered to one metric (a syslog or trap rule's alerts; unacknowledged: the default). */
export function metricAlertsLink(metric: string): string {
  return `/monitoring/alerts?${new URLSearchParams({ [ALERTS_METRIC_PARAM]: metric }).toString()}`;
}

/** `?metric=`: a metric name (letters, digits, `_`, `-`, `.`, space; at most 200), else null. */
export function parseAlertsMetric(value: string | null): string | null {
  return value && value.length <= 200 && /^[\w .-]+$/.test(value) ? value : null;
}

/** The detail page of one alert (route `/monitoring/alerts/:alertId`). */
export { alertDetailLink } from '@/lib/healthReason';

/** `?rule=<id>` of Configure > Rules: opens that rule's editor. */
export const RULES_EDIT_PARAM = 'rule';

/** The rule that raised an alert, opened in its editor under Configure > Rules. */
export function alertRuleLink(ruleId: number): string {
  return `/monitoring/configure?${RULES_EDIT_PARAM}=${ruleId}`;
}

/** The alert id of the detail page's path segment; null when not a positive whole number. */
export function parseAlertId(value: string | null | undefined): number | null {
  if (!value || !/^\d+$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

/**
 * Where an alert stands: `Resolved` (by its source or an operator),
 * `Acknowledged` (with `stillActive` while the condition is still there),
 * else `Open`. A row without a `state` (an older server) is resolved once
 * its source saw the condition gone.
 */
export function alertState(
  alert: Pick<MonitoringAlert, 'acknowledged' | 'cleared_at' | 'still_active' | 'state'>,
): { label: 'Open' | 'Acknowledged' | 'Resolved'; tone: Tone; stillActive: boolean } {
  const state = alert.state ?? (alert.cleared_at ? 'resolved' : alert.acknowledged ? 'acknowledged' : 'open');
  if (state === 'resolved') return { label: 'Resolved', tone: 'success', stillActive: false };
  if (state === 'acknowledged') return { label: 'Acknowledged', tone: 'neutral', stillActive: Boolean(alert.still_active) };
  return { label: 'Open', tone: 'warning', stillActive: false };
}

/**
 * Why Plexus itself closed an alert that its source did not clear (no
 * recovery): the two vendor-feed reasons, a device set to off, a rule that stops monitoring it, a port
 * no longer counted and a device no longer fully monitored, else null. Shared by the
 * resolved-by text and the alert timeline.
 */
export function plexusClosedReason(resolvedBy: string | null | undefined): string | null {
  if (resolvedBy === 'auto-resolved (source no longer polled)') return 'its source is no longer polled';
  if (resolvedBy === 'auto-resolved (expired)') return 'it expired';
  if (resolvedBy === 'auto-resolved (monitoring off)') return 'monitoring of the device was turned off';
  if (resolvedBy === 'auto-resolved (not monitored)') return 'a rule marks it as not monitored';
  if (resolvedBy === 'auto-resolved (port not counted)') return 'the port is not a link between network devices';
  if (resolvedBy === 'auto-resolved (not fully monitored)') return 'the device is no longer fully monitored';
  return null;
}

/** Who resolved an alert, in words: its source (`auto-resolved…`), else the operator's name. */
export function resolvedByText(resolvedBy: string | null | undefined): string {
  const by = resolvedBy ?? '';
  if (!by) return '';
  const why = plexusClosedReason(by);
  if (why) return `Plexus (${why})`;
  return by.startsWith('auto-resolved') ? 'its source' : by;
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

/** `?source=`: an ``ALERT_SOURCE_FILTERS`` key, else null. */
export function parseAlertsSource(value: string | null): string | null {
  return value && ALERT_SOURCE_FILTERS.some((s) => s.key === value) ? value : null;
}

/** `?severity=`: one of ``ALERT_SEVERITIES``, else null. */
export function parseAlertsSeverity(value: string | null): string | null {
  return value && ALERT_SEVERITIES.includes(value) ? value : null;
}

/** `?ack=`: one of ``ALERTS_ACK_CHOICES``, else null. */
export function parseAlertsAck(value: string | null): AlertsAck | null {
  return ALERTS_ACK_CHOICES.find((c) => c.value === value)?.value ?? null;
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
  /** `?rule=` or `?metric=` narrows the list to one rule's alerts. */
  ruleId?: number | null;
  metric?: string;
  /** `?owner=` narrows the list to the signed-in user's alerts or nobody's. */
  owner?: AlertsOwner | null;
  /** `?subject_kind=` narrows the list to the alerts about one thing. */
  subject?: boolean;
}): { message: string; showAcknowledged: boolean } {
  if (f.subject) return { message: 'No alert about this matches the filters.', showAcknowledged: false };
  if (f.ruleId != null || f.metric) {
    return { message: 'No alert of this rule matches the filters.', showAcknowledged: f.ackFilter === 'open' };
  }
  if (f.owner) return { message: 'No alert with this owner matches the filters.', showAcknowledged: false };
  if (f.routeChurnOnly && !f.search && !f.source) {
    return {
      message: 'No route churn alerts. They are generated when a route table changes between polling cycles.',
      showAcknowledged: false,
    };
  }
  if (f.search || f.source) return { message: 'No alert matches the search and filters.', showAcknowledged: false };
  if (f.ackFilter === 'open' && !f.severity && !f.routeChurnOnly && f.hostId == null) {
    return { message: 'No open alerts.', showAcknowledged: true };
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

/** The two Cato checks whose findings the Alerts list shows under their Source. */
export type CatoCheckKey = 'cato-egress' | 'cato-shared-hosts';

/**
 * Every choice of the Alerts list's Source filter (``?source=``), each a
 * filter of GET /api/monitoring/alerts (``routes/db/monitoring.py``
 * ``_alerts_where``): the alerts raised on a device itself, about a probe
 * or a path test, by an integration (``ALERT_SOURCES``) or by a Cato check.
 */
export const ALERT_SOURCE_FILTERS: readonly { key: string; label: string }[] = [
  { key: 'device', label: 'Devices (polls, rules, traps, syslog)' },
  { key: 'probe', label: 'Probes' },
  { key: 'path_test', label: 'Path tests' },
  { key: 'saved_path', label: 'Saved paths' },
  { key: 'endpoint', label: 'Watched and new addresses' },
  ...ALERT_SOURCES,
  { key: 'cato-egress', label: 'Cato egress check' },
  { key: 'cato-shared-hosts', label: 'Cato shared hosts check' },
];

/**
 * The entries a Source keeps of its own besides the alerts it raised: a
 * vendor feed's alerts (info and muted ones and the resolved too) or a Cato
 * check's findings, listed under the alerts. Null for any other Source.
 */
export type AlertSourceEntries =
  | { kind: 'meraki' }
  | { kind: 'vendor'; provider: string }
  | { kind: 'check'; check: CatoCheckKey };

export function alertSourceEntries(source: string | null | undefined): AlertSourceEntries | null {
  if (source === 'meraki') return { kind: 'meraki' };
  if (source && source in VENDOR_ALERT_FEEDS) return { kind: 'vendor', provider: source };
  if (source === 'cato-egress' || source === 'cato-shared-hosts') return { kind: 'check', check: source };
  return null;
}

/**
 * The detail of the probe, path test, saved path or MAC address an alert is about
 * (`?probe=<id>`, `?path_test=<id>`, `?saved_path=<id>`; the list when the ref is not an id), with or without
 * the inventory device it is on: a probe on a device raises its alert on
 * that device, and the alert still opens the probe.
 */
export function alertCheckLink(alert: Pick<MonitoringAlert, 'subject_kind' | 'subject_ref'>): string | null {
  if (alert.subject_kind === 'probe') return probePath(alert.subject_ref);
  if (alert.subject_kind === 'path_test') return pathTestPath(alert.subject_ref);
  if (alert.subject_kind === 'saved_path') return savedPathPath(alert.subject_ref);
  if (alert.subject_kind === 'endpoint') return endpointPath(alert.subject_ref);
  return null;
}

/** Settings > System, where the System health view is. */
export const SYSTEM_HEALTH_PATH = '/settings/system';

/** Network Tools > Traffic Analysis > Alerts, where the flow alert rules are. */
export const FLOW_ALERT_RULES_PATH = '/network-tools/traffic/alerts';

/**
 * Where the subject of an alert with no inventory host opens: its probe,
 * path test or saved path detail (`?probe=<id>`, `?path_test=<id>`; the list when the
 * ref is not an id), a vendor feed entry the Alerts list kept to that feed
 * (where the feed's own entries show), a service its detail, an
 * integration entity its detail on Availability & SLA > Integrations, a Cato
 * check finding the Alerts list kept to that check. Null for a host alert (its name is
 * a ``DeviceLink``) and a subject with no place of its own.
 */
export function alertSubjectLink(
  alert: Pick<MonitoringAlert, 'host_id' | 'subject_kind' | 'subject_ref'>,
): string | null {
  if (alert.host_id != null) return null;
  const check = alertCheckLink(alert);
  if (check) return check;
  if (alert.subject_kind === 'vendor_alert') {
    const provider = (alert.subject_ref ?? '').split(':')[0];
    return parseAlertsSource(provider) ? alertsSourceLink(provider) : null;
  }
  // Plexus itself (its poll loop behind): the System health view.
  if (alert.subject_kind === 'system') return SYSTEM_HEALTH_PATH;
  // A service: its detail (the list when the ref is not an id).
  if (alert.subject_kind === 'service') return servicePath(alert.subject_ref);
  if (alert.subject_kind === 'entity') return entityAlertLink(alert.subject_ref ?? '');
  // A flow alert rule with no exporter host: the flow alert rules.
  if (alert.subject_kind === 'flow') return FLOW_ALERT_RULES_PATH;
  return null;
}

/** The dedup key prefix of a Cato check finding's alert and its Alerts source filter. */
const CHECK_SUBJECT_SOURCES: Record<string, string> = {
  cato_egress: 'cato-egress',
  cato_shared_host: 'cato-shared-hosts',
};

/**
 * Where an alert about an integration entity opens: a Cato check finding
 * (`<check>:<finding key>`) the Alerts list kept to that check, a tracked
 * entity (`provider:org_ref:entity_type:entity_id`) its detail.
 */
function entityAlertLink(ref: string): string | null {
  const check = CHECK_SUBJECT_SOURCES[ref.split(':')[0]];
  if (check) return alertsSourceLink(check);
  return /^[a-z]+:-?\d{1,10}:[a-z_]+:.+$/.test(ref) ? topologyEntityKeyPath(ref) : null;
}

/**
 * The server-side filter of the Alerts tab: every control of its toolbar
 * maps to a query parameter of GET /api/monitoring/alerts.
 */
export function alertsFilter(controls: {
  ackFilter: AlertsAck;
  severity: string;
  search: string;
  routeChurnOnly: boolean;
  /** An ``ALERT_SOURCES`` key, or empty for every source. */
  source: string;
  /** One metric (`?metric=`); Route churn, when on, wins. */
  metric?: string;
  /** `?owner=`: the signed-in user's alerts (`me`, with their `username`) or nobody's (`none`). */
  owner?: AlertsOwner | null;
  username?: string;
}): {
  state: AlertStateFilter;
  severity: string;
  q: string;
  metric: string;
  source: string;
  owner?: string;
  unowned?: true;
} {
  return {
    state: ALERTS_ACK_STATE[controls.ackFilter],
    severity: controls.severity,
    q: controls.search,
    metric: controls.routeChurnOnly ? ROUTE_CHURN : (controls.metric ?? ''),
    source: controls.source,
    ...(controls.owner === 'me' && controls.username ? { owner: controls.username } : {}),
    ...(controls.owner === 'none' ? { unowned: true as const } : {}),
  };
}

/** The `state` of GET /api/monitoring/alerts: a lifecycle state, `unresolved`, or '' for every one. */
export type AlertStateFilter = 'open' | 'acknowledged' | 'unresolved' | 'resolved' | '';

const ALERTS_ACK_STATE: Record<AlertsAck, AlertStateFilter> = {
  open: 'open',
  ack: 'acknowledged',
  unresolved: 'unresolved',
  resolved: 'resolved',
  all: '',
};

/**
 * What "Acknowledge all matching" sends: the list request's own filters
 * (the host, search, severity, source and the route churn metric), without
 * the acknowledgement filter and paging.
 */
export function alertMatchFilter(
  filter: Omit<ReturnType<typeof alertsFilter>, 'state'> & {
    host_id?: number | null;
    rule_id?: number | null;
    subject_kind?: AlertSubjectKind | '';
    subject_ref?: string;
    group_by?: AlertMatchFilter['group_by'];
    group_key?: string;
  },
): AlertMatchFilter {
  return {
    ...(filter.group_by && filter.group_key ? { group_by: filter.group_by, group_key: filter.group_key } : {}),
    ...(filter.subject_kind && filter.subject_ref
      ? { subject_kind: filter.subject_kind, subject_ref: filter.subject_ref }
      : {}),
    host_id: filter.host_id ?? null,
    rule_id: filter.rule_id ?? null,
    severity: filter.severity,
    q: filter.q,
    metric: filter.metric,
    source: filter.source,
    ...(filter.unowned ? { owner: '' } : filter.owner ? { owner: filter.owner } : {}),
  };
}

/**
 * Whether "Acknowledge all matching" is offered: more alerts match than the
 * page shows, and some of them may be open (not with the Acknowledged or
 * Resolved filter).
 */
export function offersAckAllMatching(ackFilter: AlertsAck, total: number, shown: number): boolean {
  return ackFilter !== 'ack' && ackFilter !== 'resolved' && total > shown;
}

/** Whether any search or filter narrows the alerts (the state filter apart). */
function hasMatchFilter(filter: AlertMatchFilter): boolean {
  return Boolean(
    filter.host_id != null ||
      filter.rule_id != null ||
      filter.severity ||
      filter.q ||
      filter.metric ||
      filter.source ||
      filter.owner != null ||
      filter.subject_kind ||
      filter.group_key,
  );
}

/**
 * Whether "Resolve all matching" is offered: more alerts match than the page
 * shows (not with the Resolved filter).
 */
export function offersResolveAllMatching(ackFilter: AlertsAck, total: number, shown: number): boolean {
  return ackFilter !== 'resolved' && total > shown;
}

/** The confirmation text of "Resolve all matching"; `count` is how many it resolves. */
export function resolveAllMatchingMessage(ackFilter: AlertsAck, count: number, filter: AlertMatchFilter): string {
  const state = ackFilter === 'open' ? 'open' : ackFilter === 'ack' ? 'acknowledged' : 'open or acknowledged';
  const what = `${count === 1 ? '' : 'all '}${countLabel(count, `${state} alert`, `${state} alerts`)}`;
  const reach = hasMatchFilter(filter)
    ? 'This covers every page, not only the alerts shown.'
    : 'No search or filter is set, so this is every one of them, on every page.';
  const matching = hasMatchFilter(filter) ? ' matching the current filters' : '';
  return `Resolve ${what}${matching}? ${reach} An alert whose condition is still there opens again at the next check.`;
}

const leftAlertsText = (changedSince: number, skipped: number): string[] => [
  changedSince
    ? `${countLabel(changedSince, 'alert was', 'alerts were')} changed since by the source or a user and ${changedSince === 1 ? 'is' : 'are'} left as ${changedSince === 1 ? 'it is' : 'they are'}.`
    : '',
  skipped ? `${countLabel(skipped, 'alert', 'alerts')} you may not change ${skipped === 1 ? 'is' : 'are'} left as ${skipped === 1 ? 'it is' : 'they are'}.` : '',
];

/** The confirmation text of the undo of a bulk acknowledge or resolve. */
export function alertUndoConfirm(alerts: number, skipped: number, changedSince: number): string {
  return [
    `Return ${countLabel(alerts, 'alert', 'alerts')} to the state ${alerts === 1 ? 'it' : 'each'} had before this change: open, or acknowledged by whoever had acknowledged it? No notice is sent.`,
    ...leftAlertsText(changedSince, skipped),
  ]
    .filter(Boolean)
    .join(' ');
}

/** What the undo of a bulk acknowledge or resolve did. */
export function alertUndoResult(restored: number, skipped: number, changedSince: number): string {
  return [
    `${countLabel(restored, 'alert has', 'alerts have')} the state from before the change.`,
    ...leftAlertsText(changedSince, skipped),
  ]
    .filter(Boolean)
    .join(' ');
}

/**
 * The confirmation text of "Acknowledge all matching". With the
 * Unacknowledged filter the count is `total`; with All the number of
 * unacknowledged ones among them is not known. With no search or filter
 * set, it says this is every open alert.
 */
export function ackAllMatchingMessage(ackFilter: AlertsAck, total: number, filter: AlertMatchFilter): string {
  const filtered = hasMatchFilter(filter);
  const what =
    ackFilter === 'open'
      ? `all ${countLabel(total, 'unacknowledged alert', 'unacknowledged alerts')}`
      : 'every unacknowledged alert';
  if (!filtered) {
    return `Acknowledge ${what}? No search or filter is set, so this is every open alert, on every page.`;
  }
  return `Acknowledge ${what} matching the current filters? This covers every page, not only the alerts shown.`;
}
