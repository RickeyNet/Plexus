// Path tests (Monitoring -> Services -> Path tests): the form (defaults,
// validation, request body) and the hop view (unanswered hops, which hops
// a path change moved).

import type { PathHop, PathTest, PathTestInput, PathTestProtocol, PathTestRun } from '@/api/serviceMonitoring';
import { formatRelativeTime } from '@/lib/datetime';

import { formatMs, intInRange, numberText, optionalPositive } from './serviceMonitoring';

export const DEFAULT_UDP_PORT = 33434;

/** "Run now" waits for the traceroute, which can take up to a minute. */
export const RUN_BUSY_LABEL = 'Running (up to a minute)…';
export const PATH_TARGET_MAX = 255;

export interface PathTestForm {
  name: string;
  target: string;
  host_id: number | null;
  protocol: PathTestProtocol;
  port: string;
  max_hops: string;
  interval_seconds: string;
  enabled: boolean;
  alert_on_change: boolean;
  latency_warn_ms: string;
  failures_to_alert: string;
  /** The remote poller that runs it (null: the Plexus server). */
  poller_id: number | null;
}

export function emptyPathTestForm(): PathTestForm {
  return {
    name: '',
    target: '',
    host_id: null,
    protocol: 'icmp',
    port: String(DEFAULT_UDP_PORT),
    max_hops: '30',
    interval_seconds: '900',
    enabled: true,
    alert_on_change: true,
    latency_warn_ms: '',
    failures_to_alert: '2',
    poller_id: null,
  };
}

export function pathTestFormFrom(t: PathTest): PathTestForm {
  return {
    name: t.name,
    target: t.target,
    host_id: t.host_id,
    protocol: t.protocol,
    port: t.port != null ? String(t.port) : String(DEFAULT_UDP_PORT),
    max_hops: String(t.max_hops),
    interval_seconds: String(t.interval_seconds),
    enabled: t.enabled,
    alert_on_change: t.alert_on_change,
    latency_warn_ms: numberText(t.latency_warn_ms),
    failures_to_alert: String(t.failures_to_alert),
    poller_id: t.poller_id ?? null,
  };
}

export type PathTestFormErrors = Partial<Record<keyof PathTestForm, string>>;

/** The limits of the path tests API, checked before sending. */
export function validatePathTestForm(form: PathTestForm): PathTestFormErrors {
  const e: PathTestFormErrors = {};
  if (!form.name.trim()) e.name = 'Name is required';
  const target = form.target.trim();
  if (!target) e.target = 'Target is required';
  else if (target.length > PATH_TARGET_MAX) e.target = `At most ${PATH_TARGET_MAX} characters`;
  else if (/\s|\//.test(target)) e.target = 'Enter a host name or IP address';
  if (form.protocol === 'udp') {
    const port = intInRange(form.port, 1, 65535, 'Port');
    if (port.error) e.port = port.error;
  }
  const hops = intInRange(form.max_hops, 1, 64, 'Max hops');
  if (hops.error) e.max_hops = hops.error;
  const interval = intInRange(form.interval_seconds, 300, 86400, 'Interval');
  if (interval.error) e.interval_seconds = interval.error;
  const failures = intInRange(form.failures_to_alert, 1, 10, 'Failures to alert');
  if (failures.error) e.failures_to_alert = failures.error;
  const latency = optionalPositive(form.latency_warn_ms, 'Latency warning');
  if (latency.error) e.latency_warn_ms = latency.error;
  return e;
}

/** The request body of a valid form (validate first). */
export function pathTestFormBody(form: PathTestForm): PathTestInput {
  return {
    name: form.name.trim(),
    target: form.target.trim(),
    host_id: form.host_id,
    protocol: form.protocol,
    port: form.protocol === 'udp' ? Number(form.port.trim()) : null,
    max_hops: Number(form.max_hops.trim()),
    interval_seconds: Number(form.interval_seconds.trim()),
    enabled: form.enabled,
    alert_on_change: form.alert_on_change,
    latency_warn_ms: optionalPositive(form.latency_warn_ms, '').value,
    failures_to_alert: Number(form.failures_to_alert.trim()),
    poller_id: form.poller_id,
  };
}

/** A hop's address, or `*` for a hop that did not answer. */
export function hopAddressText(hop: Pick<PathHop, 'address'>): string {
  return hop.address ?? '*';
}

/**
 * The run a changed run is compared with: the nearest older run in `runs`
 * (newest first) whose path differs. A changed run is the one that
 * confirmed a new path, so the run just before it usually already took the
 * new path; the old path is the last one that differs. null when the list
 * holds no such run.
 */
export function baselineRun(runs: readonly PathTestRun[], index: number): PathTestRun | null {
  const run = runs[index];
  if (!run) return null;
  for (let i = index + 1; i < runs.length; i += 1) {
    if (runs[i].path_hash !== run.path_hash) return runs[i];
  }
  return null;
}

/**
 * The TTLs of `hops` whose address differs from the baseline's hop at the
 * same TTL, or that the baseline lacks. A hop that did not answer in either
 * run is not marked: the server does not count a lost answer as a change.
 */
export function changedHopTtls(hops: readonly PathHop[], baseline: readonly PathHop[]): Set<number> {
  const before = new Map(baseline.map((h) => [h.ttl, h.address]));
  const changed = new Set<number>();
  for (const h of hops) {
    if (!before.has(h.ttl)) changed.add(h.ttl);
    else {
      const was = before.get(h.ttl);
      if (h.address != null && was != null && was !== h.address) changed.add(h.ttl);
    }
  }
  return changed;
}

/** The farthest hop that answered (highest TTL with an address), or null. */
export function lastAnsweringHop<H extends Pick<PathHop, 'ttl' | 'address'>>(hops: readonly H[]): H | null {
  let last: H | null = null;
  for (const h of hops) if (h.address != null && (last == null || h.ttl > last.ttl)) last = h;
  return last;
}

/** A hop named for a reason line: TTL, address and its inventory host. */
export function hopText(hop: Pick<PathHop, 'ttl' | 'address' | 'hostname'>): string {
  return `hop ${hop.ttl} (${hopAddressText(hop)}${hop.hostname ? `, ${hop.hostname}` : ''})`;
}

/**
 * Why a path test is flagged, one plain line from its newest run: not
 * reached (since when, the farthest hop that answered, of how many tried),
 * an error (the run's error), the round trip above its warning. '' for a
 * test with nothing wrong.
 */
export function pathTestReasonLine(
  t: Pick<PathTest, 'status' | 'status_since' | 'last_error' | 'hops' | 'last_rtt_ms' | 'latency_warn_ms' | 'target'>,
  now: number = Date.now(),
): string {
  const since = t.status_since ? ` since ${formatRelativeTime(t.status_since, now)}` : '';
  if (t.status === 'error') return `Error${since}: ${t.last_error || 'the last run failed'}`;
  if (t.status === 'unreached') {
    const hop = lastAnsweringHop(t.hops ?? []);
    const where = hop
      ? `the last answer came from ${hopText(hop)} of ${t.hops.length} tried`
      : 'no hop answered';
    return `Not reached${since}: ${t.target} did not answer; ${where}${t.last_error ? ` (${t.last_error})` : ''}`;
  }
  if (t.status === 'reached' && t.latency_warn_ms != null && t.last_rtt_ms != null && t.last_rtt_ms > t.latency_warn_ms) {
    return `Round trip ${formatMs(t.last_rtt_ms)} above the ${formatMs(t.latency_warn_ms)} warning`;
  }
  return '';
}
