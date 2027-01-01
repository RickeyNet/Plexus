/**
 * Shared by the alert feed panels (Meraki alerts, the vendor alert feeds such
 * as the Cato events feed): one row shape for the table, its search, filters
 * (sent to the server too) and column sorts, the labels of how Plexus alerted, the poll status of a
 * feed and the Poll Now summary.
 */
import type { MerakiAlert } from '@/api/merakiAlerts';
import type { AlertFeedParams, AlertFeedSource, VendorAlert } from '@/api/vendorAlerts';
import { formatCount } from '@/lib/formatCount';
import { severityRank } from '@/lib/severity';
import { compareDate, compareNumber, compareText, type Comparator, type SortDir } from '@/lib/useTableSort';
import { formatDuration } from '@/pages/Reports/helpers';

export interface AlertFeedRow {
  key: string;
  severity: string;
  status: 'open' | 'resolved';
  title: string;
  message: string;
  /** The device, site or link the alert is about. */
  subject: string;
  /** Where it is (network, site). */
  where: string;
  /** The source (organization, account). */
  source: string;
  /** Its id: what the source filter sends to the server. */
  orgRef: number;
  startedAt: string;
  /** The last event, or when it resolved. */
  lastAt: string;
  /** How the vendor reported it (``poll, webhook``; the event sub-type). */
  via: string;
  alertVia: string;
  muted: boolean;
  /** The inventory device the entry was matched to, or null. */
  hostId: number | null;
  /** The tracked entity the entry is about (its detail `?entity=`); absent or '' for none. */
  entityKey?: string;
  /** What the vendor reported of the failure itself (an Azure Backup failure), labelled; '' for none. */
  note?: string;
  /**
   * The lowered text of the columns the server's search looks in, so the
   * search narrows the rows loaded at once exactly as the server will.
   */
  searchText: string;
}

/** The searched texts as one lowered haystack (a newline cannot be typed in the search). */
function haystack(values: readonly (string | null | undefined)[]): string {
  return values.map((v) => (v ?? '').toLowerCase()).join('\n');
}

export const ALERT_VIA_LABELS: Record<string, string> = {
  // An alert under Alerts: on the matched device, else with no host (MC-07).
  monitoring: 'Alert raised',
  notification: 'Notified',
  topology: 'Already notified (availability)',
  host_down: 'Already notified (device down)',
  suppressed: 'Suppressed by vendor',
  muted: 'Muted',
  not_monitored: 'Not monitored',
  port_not_counted: 'Not a network link',
};

/** What Plexus did with an alert, for the table's last column. */
export function alertViaText(alertVia: string, severity: string): string {
  return ALERT_VIA_LABELS[alertVia] ?? (severity === 'info' ? 'Listed only' : '-');
}

export const FEED_STATUS_LABELS: Record<string, string> = {
  ok: 'Reading',
  positioned: 'Started (reads from now on)',
  partial: 'Reading, in part',
  refused: 'Refused by the vendor',
  no_access: 'No access',
  rate_limited: 'Rate limited',
  unreachable: 'Unreachable',
  error: 'Error',
};

export function feedStatusText(status: string): string {
  return status ? (FEED_STATUS_LABELS[status] ?? status) : 'Not polled yet';
}

export function merakiAlertRow(a: MerakiAlert): AlertFeedRow {
  return {
    key: a.alert_key,
    severity: a.severity,
    status: a.status,
    title: a.title,
    message: a.message,
    subject: a.device_name || a.device_serial || '-',
    where: a.network_name,
    source: a.org_name || String(a.org_ref),
    orgRef: a.org_ref,
    startedAt: a.started_at,
    lastAt: a.status === 'resolved' ? a.resolved_at : a.last_seen,
    via: a.seen_via.join(', '),
    alertVia: a.alert_via,
    muted: Boolean(a.muted),
    hostId: a.host_id ?? null,
    entityKey: a.entity_key ?? '',
    // The columns GET /api/monitoring/meraki-alerts searches (``q``).
    searchText: haystack([
      a.title,
      a.message,
      a.device_name,
      a.device_serial,
      a.network_name,
      a.org_name,
      a.alert_type,
      a.category,
    ]),
  };
}

/**
 * A failed Azure Backup job in one line, by who said it: what failed (item,
 * operation, job ID) and the error Azure reported, or that Azure gave no
 * reason and where to look. '' for any other alert. Never the rule's
 * description, which is the alert's message.
 */
export function backupFailureNote(detail: Record<string, unknown> | undefined): string {
  if (!detail || !detail.backup_vault) return '';
  const text = (key: string) => (typeof detail[key] === 'string' ? (detail[key] as string).trim() : '');
  const where = [
    ['Item', text('backup_item')],
    ['Operation', text('backup_operation')],
    ['Job', text('backup_job_id')],
  ]
    .filter(([, v]) => v)
    .map(([k, v]) => `${k}: ${v}`);
  const said = [text('backup_error_code'), text('backup_error_title') || text('backup_error_message')].filter(Boolean).join(' ');
  where.push(said ? `Azure reported: ${said}` : "Azure gave no specific reason; see the vault's Backup Jobs view");
  return where.join(' · ');
}

function aciFaultNote(detail: VendorAlert['detail']): string {
  return [
    detail?.confirmed === false && 'Unconfirmed',
    typeof detail?.age_seconds === 'number' && `Open for ${formatDuration(detail.age_seconds)}`,
    detail?.ack === true && 'Acknowledged in APIC',
    typeof detail?.occur === 'number' && `APIC occurrences: ${formatCount(detail.occur)}`,
  ].filter(Boolean).join(' · ');
}

export function vendorAlertRow(a: VendorAlert): AlertFeedRow {
  return {
    key: a.alert_key,
    severity: a.severity,
    status: a.status,
    title: a.title,
    message: a.message,
    subject: a.entity_name || a.entity_id || '-',
    where: a.site && a.site !== a.entity_name ? a.site : '',
    source: a.org_name || String(a.org_ref),
    orgRef: a.org_ref,
    startedAt: a.started_at,
    lastAt: a.status === 'resolved' ? a.resolved_at : a.last_seen,
    via: a.event_sub_type || a.event_type,
    alertVia: a.alert_via,
    muted: Boolean(a.muted),
    hostId: a.host_id ?? null,
    entityKey: a.entity_key ?? '',
    note: a.provider === 'cisco_aci' ? aciFaultNote(a.detail) : backupFailureNote(a.detail),
    // The columns GET /api/monitoring/vendor-alerts searches (``q``).
    searchText: haystack([
      a.title,
      a.message,
      a.entity_name,
      a.entity_id,
      a.site,
      a.org_name,
      a.event_type,
      a.event_sub_type,
    ]),
  };
}

/**
 * The toolbar of a feed panel. The search, severity and source run on the
 * server over every stored alert (``feedServerParams``) and narrow the rows
 * loaded at once while that answer is on its way; Show muted narrows the
 * rows loaded only.
 */
export interface AlertFeedFilter {
  /** Matched in the alert's name and message, its device / entity, site / network, source and type. */
  search: string;
  /** ``critical``, ``warning``, ``info``, or empty for every severity. */
  severity: string;
  /** One organization or account (the row's ``orgRef``), or null for all. */
  orgRef: number | null;
  showMuted: boolean;
}

export const EMPTY_FEED_FILTER: AlertFeedFilter = { search: '', severity: '', orgRef: null, showMuted: false };

/** Whether the search, severity or source narrows the list (Show muted aside). */
export function feedFilterActive(f: AlertFeedFilter): boolean {
  return Boolean(f.search.trim() || f.severity || f.orgRef != null);
}

/** What the server is asked for: ``search`` is the (debounced) text of the search box. */
export function feedServerParams(f: AlertFeedFilter, search: string): AlertFeedParams {
  return { q: search.trim(), severity: f.severity, org_ref: f.orgRef };
}

/** The rows the toolbar keeps, in their order. */
export function filterFeedRows(rows: readonly AlertFeedRow[], f: AlertFeedFilter): AlertFeedRow[] {
  const needle = f.search.trim().toLowerCase();
  return rows.filter(
    (r) =>
      (f.showMuted || !r.muted) &&
      (!f.severity || r.severity.toLowerCase() === f.severity) &&
      (f.orgRef == null || r.orgRef === f.orgRef) &&
      (!needle || r.searchText.includes(needle)),
  );
}

/** The organizations or accounts of the rows, by name (for a server that does not list them). */
export function feedSources(rows: readonly AlertFeedRow[]): AlertFeedSource[] {
  const names = new Map<number, string>();
  for (const r of rows) if (!names.has(r.orgRef)) names.set(r.orgRef, r.source);
  return [...names]
    .map(([org_ref, org_name]) => ({ org_ref, org_name }))
    .sort((a, b) => compareText(a.org_name, b.org_name) || compareNumber(a.org_ref, b.org_ref));
}

/**
 * The source filter's choices: the sources the server lists (every one with
 * alerts, the search and filters aside), else those of the rows, and the
 * chosen one even when it no longer has alerts.
 */
export function feedSourceOptions(
  sources: readonly AlertFeedSource[] | undefined,
  rows: readonly AlertFeedRow[],
  chosen: number | null,
): { value: number; label: string }[] {
  const options = (sources ?? feedSources(rows)).map((s) => ({ value: s.org_ref, label: s.org_name || String(s.org_ref) }));
  if (chosen != null && !options.some((o) => o.value === chosen)) {
    options.push({ value: chosen, label: rows.find((r) => r.orgRef === chosen)?.source ?? String(chosen) });
  }
  return options;
}

/** Every alert of the feed (the search and filters aside), from the server's sources; undefined when unknown. */
export function feedTotal(sources: readonly AlertFeedSource[] | undefined): number | undefined {
  if (!sources || sources.some((s) => typeof s.count !== 'number')) return undefined;
  return sources.reduce((sum, s) => sum + (s.count ?? 0), 0);
}

/**
 * The line above a feed's table: a list cut off at the server's limit says
 * so, a narrowed one how many of the feed's alerts it shows; empty otherwise.
 */
export function feedCountText(c: {
  /** Rows in the table. */
  shown: number;
  /** Rows the server sent. */
  returned: number;
  /** Alerts matching on the server, past its limit (absent from older servers). */
  total: number | undefined;
  /** Every alert of the feed, the search and filters aside. */
  feedTotal: number;
  narrowed: boolean;
}): string {
  if (c.total != null && c.total > c.returned) {
    return `Showing the first ${formatCount(c.returned)} of ${formatCount(c.total)} matching alerts - narrow the search.`;
  }
  return c.narrowed ? `Showing ${formatCount(c.shown)} of ${formatCount(c.feedTotal)} alerts.` : '';
}

export type FeedSortKey = 'severity' | 'title' | 'subject' | 'source' | 'started' | 'last';

const statusRank = (r: AlertFeedRow) => (r.status === 'open' ? 0 : 1);

/**
 * Ascending comparators of the sortable columns. Severity keeps the server's
 * order: open before resolved, then most severe first.
 */
export const FEED_COMPARATORS: Record<FeedSortKey, Comparator<AlertFeedRow>> = {
  severity: (a, b) =>
    compareNumber(statusRank(a), statusRank(b)) || compareNumber(severityRank(a.severity), severityRank(b.severity)),
  title: (a, b) => compareText(a.title, b.title),
  subject: (a, b) => compareText(a.subject, b.subject) || compareText(a.where, b.where),
  source: (a, b) => compareText(a.source, b.source),
  started: (a, b) => compareDate(a.startedAt, b.startedAt),
  last: (a, b) => compareDate(a.lastAt, b.lastAt),
};

/** Times sort newest first on the first click. */
export const FEED_FIRST_DIR: Partial<Record<FeedSortKey, SortDir>> = { started: 'desc', last: 'desc' };

/** Rows a column ranks equal: the latest event first. */
export const feedTieBreak: Comparator<AlertFeedRow> = (a, b) => compareDate(b.lastAt, a.lastAt);

export interface PollOutcome {
  ok: boolean;
  polled: number;
  failed?: number;
  new?: number;
  resolved?: number;
  error?: string;
}

/**
 * The message shown after Poll Now. ``noun`` names a source (organization,
 * account); ``settingsWhere`` is where the per-source errors are shown.
 */
export function pollSummary(r: PollOutcome, noun: string, settingsWhere = 'Topology > Sources'): string {
  if (r.ok) return `Polled ${r.polled} ${noun}(s): ${r.new ?? 0} new, ${r.resolved ?? 0} resolved.`;
  if (r.error) return `Poll failed: ${r.error}.`;
  return `Polled ${r.polled} ${noun}(s); ${r.failed ?? 0} failed. See ${settingsWhere} for the error.`;
}
