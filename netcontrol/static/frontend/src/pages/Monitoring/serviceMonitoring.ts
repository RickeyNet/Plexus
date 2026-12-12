// Helpers the Services, Probes and Path tests sub-tabs share (Monitoring ->
// Services). Each feature's own helpers are in services.ts, probes.ts and
// pathTests.ts.

import { statusTone, type Tone } from '@/lib/severity';

import { ALERTS_ACK_PARAM, ALERTS_SEARCH_PARAM, ALERTS_SOURCE_PARAM } from './helpers';
import { ALERTS_BASE } from './monitoringTabs';

export type ServiceMonitoringSubTab = 'services' | 'probes' | 'path-tests';

export const SERVICE_MONITORING_TABS: { key: ServiceMonitoringSubTab; label: string }[] = [
  { key: 'services', label: 'Services' },
  { key: 'probes', label: 'Probes' },
  { key: 'path-tests', label: 'Path tests' },
];

/** The one line non-admins see above the probe and path test lists. */
export const ADMIN_MANAGED_NOTE =
  'These are managed by administrators: the server sends traffic to the targets they choose.';

/** Periods of the probe results and path test runs views (`?hours=`). */
export const HOUR_WINDOWS: { hours: number; label: string }[] = [
  { hours: 24, label: 'Last 24h' },
  { hours: 168, label: 'Last 7 days' },
  { hours: 720, label: 'Last 30 days' },
];

/** Windows of the services list (`?days=`). */
export const DAY_WINDOWS: { days: number; label: string }[] = [
  { days: 7, label: 'Last 7 days' },
  { days: 30, label: 'Last 30 days' },
  { days: 90, label: 'Last 90 days' },
  { days: 365, label: 'Last 365 days' },
];

/** The query parameter of the services list's window. */
export const SERVICE_DAYS_PARAM = 'days';
/** The window with no `?days=`. */
export const DEFAULT_SERVICE_DAYS = 30;

/** `?days=`: one of the ``DAY_WINDOWS``, else null. */
export function parseServiceDays(value: string | null): number | null {
  const days = Number(value);
  return value && DAY_WINDOWS.some((w) => w.days === days) ? days : null;
}

const TONE_RANK: Record<Tone, number> = { danger: 0, warning: 1, info: 2, neutral: 2, primary: 2, success: 3 };

/**
 * Sort key of a probe, service or path test status, worst first: down /
 * unreached / error 0, degraded 1, unknown 2, up / reached 3.
 */
export function statusSortRank(status: string | null | undefined): number {
  return TONE_RANK[statusTone(status)];
}

/** A copy sorted worst status first, then by name. */
export function sortByStatus<T extends { status: string; name: string }>(items: readonly T[]): T[] {
  return [...items].sort(
    (a, b) => statusSortRank(a.status) - statusSortRank(b.status) || a.name.localeCompare(b.name),
  );
}

/** Milliseconds with one decimal ("12.4 ms"), or "-" when unknown. */
export function formatMs(ms: number | null | undefined): string {
  return ms != null ? `${ms.toFixed(1)} ms` : '-';
}

/** A loss percentage with one decimal ("2.5%"), or "-" when unknown. */
export function formatLossPct(pct: number | null | undefined): string {
  return pct != null ? `${pct.toFixed(1)}%` : '-';
}

/**
 * An integer field's text checked against [min, max]: the number, or the
 * error to show under the field.
 */
export function intInRange(
  text: string,
  min: number,
  max: number,
  label: string,
): { value: number; error: '' } | { value: null; error: string } {
  const t = text.trim();
  const n = Number(t);
  if (!t || !Number.isInteger(n) || n < min || n > max) {
    return { value: null, error: `${label} must be a whole number from ${min} to ${max}` };
  }
  return { value: n, error: '' };
}

/**
 * An optional positive number ("latency warning"): null when empty, else the
 * number, or the error to show.
 */
export function optionalPositive(
  text: string,
  label: string,
): { value: number | null; error: string } {
  const t = text.trim();
  if (!t) return { value: null, error: '' };
  const n = Number(t);
  if (!Number.isFinite(n) || n <= 0) return { value: null, error: `${label} must be a number above 0, or empty` };
  return { value: n, error: '' };
}

/** A number field's text from a stored value ("" for null). */
export function numberText(v: number | null | undefined): string {
  return v == null ? '' : String(v);
}

/**
 * The alerts of a probe, path test or service in the one Alerts list,
 * acknowledged and cleared too: a probe's or path test's by its Source
 * (`probe`, `path_test`) searched for its name (the alerts' `subject_name`),
 * a service's searched for its name (its status and SLA alerts name it).
 */
export function subjectAlertsLink(kind: 'probe' | 'path_test' | 'service', name: string): string {
  const params = new URLSearchParams();
  if (kind !== 'service') params.set(ALERTS_SOURCE_PARAM, kind);
  params.set(ALERTS_SEARCH_PARAM, name);
  params.set(ALERTS_ACK_PARAM, 'all');
  return `${ALERTS_BASE}?${params.toString()}`;
}
