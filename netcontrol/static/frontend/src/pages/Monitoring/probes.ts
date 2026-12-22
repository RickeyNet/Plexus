// Synthetic probes (Monitoring -> Services -> Probes): the form per probe
// type (defaults, validation, request body), certificate expiry and the
// results view.

import type {
  DnsRecordType,
  Probe,
  ProbeApp,
  ProbeAppFacts,
  ProbeInput,
  ProbeOptions,
  ProbeResult,
  ProbeSeverity,
  ProbeType,
} from '@/api/serviceMonitoring';
import { formatBackendDate, formatRelativeTime, parseBackendDate } from '@/lib/datetime';

import { formatMs, intInRange, numberText, optionalPositive } from './serviceMonitoring';

export const PROBE_TYPES: { value: ProbeType; label: string }[] = [
  { value: 'http', label: 'HTTP(S)' },
  { value: 'tcp', label: 'TCP port' },
  { value: 'dns', label: 'DNS lookup' },
  { value: 'icmp', label: 'ICMP ping' },
  { value: 'app', label: 'Application' },
];

/** The applications an `app` probe reads, with what their credential is called. */
export const PROBE_APPS: { value: ProbeApp; label: string; credential: string; credentialRequired: boolean }[] = [
  { value: 'home_assistant', label: 'Home Assistant', credential: 'Long-lived access token', credentialRequired: true },
  { value: 'jellyfin', label: 'Jellyfin', credential: 'API key', credentialRequired: false },
];

export function probeAppInfo(app: ProbeApp | undefined) {
  return PROBE_APPS.find((a) => a.value === app) ?? PROBE_APPS[0];
}

/** The components of an application that report a newer release. */
export function pendingUpdates(app: ProbeAppFacts | null | undefined) {
  return (app?.components ?? []).filter((c) => c.update_available === true);
}

export function probeTypeLabel(t: ProbeType, app?: ProbeApp): string {
  if (t === 'app' && app) return probeAppInfo(app).label;
  return PROBE_TYPES.find((p) => p.value === t)?.label ?? t;
}

export const DNS_RECORD_TYPES: DnsRecordType[] = ['A', 'AAAA', 'CNAME', 'MX', 'TXT', 'NS', 'PTR', 'SOA'];
/** The record types the server's own resolver answers (DNS server left empty). */
export const OWN_RESOLVER_RECORD_TYPES: DnsRecordType[] = ['A', 'AAAA'];

export const DEFAULT_CERT_WARN_DAYS = 21;
export const PROBE_TARGET_MAX = 255;
export const PROBE_URL_MAX = 2000;

/** The option fields each probe type has, in form order. */
export type ProbeOptionField =
  | 'method'
  | 'expected_status'
  | 'body_contains'
  | 'tls'
  | 'verify_tls'
  | 'cert_warn_days'
  | 'server'
  | 'record_type'
  | 'expected'
  | 'count';

export const PROBE_OPTION_FIELDS: Record<ProbeType, ProbeOptionField[]> = {
  http: ['method', 'expected_status', 'body_contains', 'verify_tls', 'cert_warn_days'],
  tcp: ['tls', 'verify_tls', 'cert_warn_days'],
  dns: ['server', 'record_type', 'expected'],
  icmp: ['count'],
  app: ['verify_tls', 'cert_warn_days'],
};

/** The option fields the form shows: body match only for GET, certificate fields only with TLS. */
export function visibleOptionFields(form: Pick<ProbeForm, 'probe_type' | 'method' | 'tls'>): ProbeOptionField[] {
  return PROBE_OPTION_FIELDS[form.probe_type].filter((f) => {
    if (f === 'body_contains') return form.method === 'GET';
    if (form.probe_type === 'tcp' && (f === 'verify_tls' || f === 'cert_warn_days')) return form.tls;
    return true;
  });
}

/** Text of every field; numbers stay text so a field can be cleared and retyped. */
export interface ProbeForm {
  name: string;
  probe_type: ProbeType;
  target: string;
  port: string;
  host_id: number | null;
  /** The remote poller that runs it (null: the Plexus server). */
  poller_id: number | null;
  enabled: boolean;
  interval_seconds: string;
  timeout_seconds: string;
  failures_to_alert: string;
  severity: ProbeSeverity;
  latency_warn_ms: string;
  // Options of every type; the body sends those of the chosen type.
  method: 'GET' | 'HEAD';
  expected_status: string;
  body_contains: string;
  verify_tls: boolean;
  cert_warn_days: string;
  tls: boolean;
  server: string;
  record_type: DnsRecordType;
  expected: string;
  count: string;
  // `app` probes.
  app: ProbeApp;
  /** Typed only: the stored one is never sent to the browser. */
  credential: string;
  /** Remove the stored credential on save. */
  clear_credential: boolean;
  /** Whether the probe being edited has one stored. */
  has_credential: boolean;
}

export function emptyProbeForm(): ProbeForm {
  return {
    name: '',
    probe_type: 'http',
    target: '',
    port: '',
    host_id: null,
    poller_id: null,
    enabled: true,
    interval_seconds: '60',
    timeout_seconds: '5',
    failures_to_alert: '2',
    severity: 'critical',
    latency_warn_ms: '',
    method: 'GET',
    expected_status: '200-399',
    body_contains: '',
    verify_tls: true,
    cert_warn_days: String(DEFAULT_CERT_WARN_DAYS),
    tls: false,
    server: '',
    record_type: 'A',
    expected: '',
    count: '3',
    app: 'home_assistant',
    credential: '',
    clear_credential: false,
    has_credential: false,
  };
}

/** The form of an existing probe; options it does not set show their defaults. */
export function probeFormFrom(p: Probe): ProbeForm {
  const d = emptyProbeForm();
  const o: ProbeOptions = p.options ?? {};
  return {
    name: p.name,
    probe_type: p.probe_type,
    target: p.target,
    port: numberText(p.port),
    host_id: p.host_id,
    poller_id: p.poller_id ?? null,
    enabled: p.enabled,
    interval_seconds: String(p.interval_seconds),
    timeout_seconds: String(p.timeout_seconds),
    failures_to_alert: String(p.failures_to_alert),
    severity: p.severity,
    latency_warn_ms: numberText(p.latency_warn_ms),
    method: o.method ?? d.method,
    expected_status: o.expected_status ?? d.expected_status,
    body_contains: o.body_contains ?? d.body_contains,
    verify_tls: o.verify_tls ?? d.verify_tls,
    cert_warn_days: o.cert_warn_days != null ? String(o.cert_warn_days) : d.cert_warn_days,
    tls: o.tls ?? d.tls,
    server: o.server ?? d.server,
    record_type: o.record_type ?? d.record_type,
    expected: o.expected ?? d.expected,
    count: o.count != null ? String(o.count) : d.count,
    app: o.app ?? d.app,
    credential: '',
    clear_credential: false,
    has_credential: p.probe_type === 'app' && !!p.has_credential,
  };
}

// "200-399", "200,301-302": status codes and ranges, comma separated.
const EXPECTED_STATUS_RE = /^\s*[1-5]\d\d(\s*-\s*[1-5]\d\d)?(\s*,\s*[1-5]\d\d(\s*-\s*[1-5]\d\d)?)*\s*$/;

/** Whether `text` is an expected-status list the server reads. */
export function isExpectedStatus(text: string): boolean {
  return EXPECTED_STATUS_RE.test(text);
}

// An IPv4 or IPv6 address (the DNS server field); the server checks it again.
const IPV4_RE = /^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/;
function isIpAddress(text: string): boolean {
  return IPV4_RE.test(text) || (text.includes(':') && /^[0-9a-fA-F:.]+$/.test(text));
}

export type ProbeFormErrors = Partial<Record<keyof ProbeForm, string>>;

/** The limits of the probes API, checked before sending. Only the chosen type's fields are checked. */
export function validateProbeForm(form: ProbeForm): ProbeFormErrors {
  const e: ProbeFormErrors = {};
  if (!form.name.trim()) e.name = 'Name is required';

  const target = form.target.trim();
  if (!target) e.target = 'Target is required';
  else if (form.probe_type === 'http' || form.probe_type === 'app') {
    if (!/^https?:\/\/\S+$/i.test(target)) e.target = 'Enter an http:// or https:// URL';
    else if (form.probe_type === 'app' && /[?#]/.test(target)) e.target = 'Enter the base URL, without a query';
    else if (target.length > PROBE_URL_MAX) e.target = `At most ${PROBE_URL_MAX} characters`;
  } else if (target.length > PROBE_TARGET_MAX) e.target = `At most ${PROBE_TARGET_MAX} characters`;
  else if (form.probe_type !== 'dns' && /\s|\//.test(target)) e.target = 'Enter a host name or IP address';

  if (form.probe_type === 'tcp') {
    const port = intInRange(form.port, 1, 65535, 'Port');
    if (port.error) e.port = port.error;
  }
  const interval = intInRange(form.interval_seconds, 30, 86400, 'Interval');
  if (interval.error) e.interval_seconds = interval.error;
  const timeout = intInRange(form.timeout_seconds, 1, 30, 'Timeout');
  if (timeout.error) e.timeout_seconds = timeout.error;
  const failures = intInRange(form.failures_to_alert, 1, 10, 'Failures to alert');
  if (failures.error) e.failures_to_alert = failures.error;
  const latency = optionalPositive(form.latency_warn_ms, 'Latency warning');
  if (latency.error) e.latency_warn_ms = latency.error;

  const fields = visibleOptionFields(form);
  if (fields.includes('expected_status') && !isExpectedStatus(form.expected_status)) {
    e.expected_status = 'Status codes and ranges, comma separated, e.g. 200,301-302';
  }
  if (fields.includes('cert_warn_days')) {
    const cert = intInRange(form.cert_warn_days, 0, 365, 'Certificate warning');
    if (cert.error) e.cert_warn_days = cert.error;
  }
  if (form.probe_type === 'dns') {
    const server = form.server.trim();
    if (server && !isIpAddress(server)) e.server = 'Enter an IP address, or leave empty';
    if (!server && !OWN_RESOLVER_RECORD_TYPES.includes(form.record_type)) {
      e.record_type = 'Without a DNS server only A and AAAA can be looked up';
    }
  }
  if (form.probe_type === 'icmp') {
    const count = intInRange(form.count, 1, 10, 'Count');
    if (count.error) e.count = count.error;
  }
  if (form.probe_type === 'app') {
    const info = probeAppInfo(form.app);
    const typed = form.credential.trim();
    if (/\s/.test(typed)) e.credential = `The ${info.credential.toLowerCase()} has no spaces`;
    else if (info.credentialRequired && !typed && (!form.has_credential || form.clear_credential)) {
      e.credential = `${info.label} needs a ${info.credential.toLowerCase()}`;
    }
  }
  return e;
}

/** The options of the chosen type (validate first). */
export function probeOptionsBody(form: ProbeForm): ProbeOptions {
  switch (form.probe_type) {
    case 'http': {
      const o: ProbeOptions = {
        method: form.method,
        expected_status: form.expected_status.trim(),
        verify_tls: form.verify_tls,
        cert_warn_days: Number(form.cert_warn_days.trim()),
      };
      // The body match is GET only; a HEAD probe leaves it out.
      if (form.method === 'GET') o.body_contains = form.body_contains;
      return o;
    }
    case 'tcp':
      return form.tls
        ? { tls: true, verify_tls: form.verify_tls, cert_warn_days: Number(form.cert_warn_days.trim()) }
        : { tls: false };
    case 'dns':
      return { server: form.server.trim(), record_type: form.record_type, expected: form.expected.trim() };
    case 'icmp':
      return { count: Number(form.count.trim()) };
    case 'app':
      return { app: form.app, verify_tls: form.verify_tls, cert_warn_days: Number(form.cert_warn_days.trim()) };
  }
}

/** The request body of a valid form (validate first): POST, PUT and the test. */
export function probeFormBody(form: ProbeForm): ProbeInput {
  const body = probeSettingsBody(form);
  if (form.probe_type === 'app') {
    // Write-only: sent when typed, '' to remove it, left out to keep it.
    const typed = form.credential.trim();
    if (typed) body.credential = typed;
    else if (form.clear_credential) body.credential = '';
  }
  return body;
}

function probeSettingsBody(form: ProbeForm): ProbeInput {
  return {
    name: form.name.trim(),
    probe_type: form.probe_type,
    target: form.target.trim(),
    port: form.probe_type === 'tcp' ? Number(form.port.trim()) : null,
    host_id: form.host_id,
    poller_id: form.poller_id,
    enabled: form.enabled,
    interval_seconds: Number(form.interval_seconds.trim()),
    timeout_seconds: Number(form.timeout_seconds.trim()),
    failures_to_alert: Number(form.failures_to_alert.trim()),
    severity: form.severity,
    latency_warn_ms: optionalPositive(form.latency_warn_ms, '').value,
    options: probeOptionsBody(form),
  };
}

/** The target as the list shows it: `host:port` for TCP. */
export function probeTargetText(p: Pick<Probe, 'probe_type' | 'target' | 'port'>): string {
  return p.probe_type === 'tcp' && p.port != null ? `${p.target}:${p.port}` : p.target;
}

/** The certificate warning window of a probe (0 = no certificate alert). */
export function certWarnDays(p: Pick<Probe, 'options'>): number {
  return p.options?.cert_warn_days ?? DEFAULT_CERT_WARN_DAYS;
}

/**
 * Where a probe's certificate expiry stands: `expired`, `soon` (within the
 * probe's `cert_warn_days`), `ok`; null with no certificate read.
 */
export function certExpiryState(
  p: Pick<Probe, 'cert_expires_at' | 'options'>,
  now: number = Date.now(),
): 'expired' | 'soon' | 'ok' | null {
  const at = parseBackendDate(p.cert_expires_at);
  if (!at) return null;
  const left = at.getTime() - now;
  if (left <= 0) return 'expired';
  const warn = certWarnDays(p);
  return warn > 0 && left <= warn * 86_400_000 ? 'soon' : 'ok';
}

/** The latency points of the results chart (checks with a latency). */
export function latencyPoints(results: readonly ProbeResult[]): { time: string; value: number }[] {
  return results.flatMap((r) => (r.latency_ms != null ? [{ time: r.checked_at, value: r.latency_ms }] : []));
}

/** The failed checks, newest first, at most `limit`. */
export function failedChecks(results: readonly ProbeResult[], limit = 50): ProbeResult[] {
  const failed: ProbeResult[] = [];
  for (let i = results.length - 1; i >= 0 && failed.length < limit; i -= 1) {
    if (results[i].status === 'down') failed.push(results[i]);
  }
  return failed;
}

/**
 * Why a probe is flagged, one plain line from what its last check stored:
 * down (since when, the last check's error, the failed checks in a row
 * against the number that raises the alert), latency above its warning,
 * the certificate expired or expiring. '' for a probe with nothing wrong.
 */
export function probeReasonLine(
  p: Pick<
    Probe,
    | 'status'
    | 'status_since'
    | 'last_detail'
    | 'consecutive_failures'
    | 'failures_to_alert'
    | 'last_latency_ms'
    | 'latency_warn_ms'
    | 'cert_expires_at'
    | 'options'
  >,
  now: number = Date.now(),
): string {
  const parts: string[] = [];
  if (p.status === 'down') {
    const since = p.status_since ? ` since ${formatRelativeTime(p.status_since, now)}` : '';
    parts.push(`Down${since}: ${p.last_detail || 'the last check failed'}`);
    if (p.consecutive_failures > 0) {
      parts.push(
        `${p.consecutive_failures} failed check${p.consecutive_failures === 1 ? '' : 's'} in a row (alerts at ${p.failures_to_alert})`,
      );
    }
  }
  if (p.status === 'up' && p.latency_warn_ms != null && p.last_latency_ms != null && p.last_latency_ms > p.latency_warn_ms) {
    parts.push(`Latency ${formatMs(p.last_latency_ms)} above the ${formatMs(p.latency_warn_ms)} warning`);
  }
  const cert = certExpiryState(p, now);
  if (cert === 'expired') parts.push(`Certificate expired ${formatBackendDate(p.cert_expires_at)}`);
  else if (cert === 'soon') parts.push(`Certificate expires ${formatBackendDate(p.cert_expires_at)}`);
  return parts.join(' · ');
}
