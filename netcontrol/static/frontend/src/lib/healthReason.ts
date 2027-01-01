/**
 * The reason line: the one plain line that says why a device is flagged -
 * what was measured, against what, since when and what raised it - written
 * from the facts the server gives each reason (`netcontrol/host_health.py`,
 * `GET /api/monitoring/hosts/{id}/health`, the `health.top_reason` of a poll
 * row, the `reason` of an alert). Every page that shows a reason writes it
 * here, and the link of a reason (the alert, the interface, the certificate,
 * the SLA target, the probe or the service behind it) is chosen here.
 *
 * `alertOriginKind` sorts an alert by what raised it; the alert detail page's
 * longer "What raised it" sentence (`pages/Monitoring/alertOrigin.ts`) is
 * written from the same sorting. Pure, unit tested in healthReason.test.ts.
 */
import type { HealthReason, HostHealth } from '@/api/monitoring';

import { formatBackendDateTime, formatRelativeTime } from './datetime';
import { devicePath } from './devicePath';
import { probePath, servicePath } from './serviceMonitoringPaths';
import type { Tone } from './severity';

/** What an alert with no inventory host is about (`subject_kind`, migration 0191). */
export const ALERT_SUBJECT_LABELS: Record<string, string> = {
  probe: 'Probe',
  path_test: 'Path test',
  saved_path: 'Saved path',
  endpoint: 'Address',
  vendor_alert: 'Vendor alert',
  /** Plexus itself (its poll loop behind). */
  system: 'Plexus',
  service: 'Service',
  /** An integration entity or check finding with no inventory device. */
  entity: 'Integration',
};

/** The fields of an alert that name what it is about. */
export interface AlertSubjectFields {
  host_id?: number | null;
  hostname?: string | null;
  ip_address?: string | null;
  subject_kind?: string | null;
  subject_name?: string | null;
}

/**
 * The name of what an alert is about: its device's name or address, else
 * (an alert of a probe, path test or vendor feed entry with no host) the
 * subject's kind and name, e.g. "Probe portal-https".
 */
export function alertSubjectName(alert: AlertSubjectFields): string {
  if (alert.host_id != null) return alert.hostname || alert.ip_address || `Device #${alert.host_id}`;
  const kind = ALERT_SUBJECT_LABELS[alert.subject_kind ?? ''] ?? '';
  return [kind, alert.subject_name ?? ''].filter(Boolean).join(' ') || '-';
}

/** The detail page of one alert (route `/monitoring/alerts/:alertId`). */
export function alertDetailLink(alertId: number): string {
  return `/monitoring/alerts/${alertId}`;
}

/** An alert source: a metric prefix (`<key> `) and its name (`ALERT_SOURCES`). */
export interface AlertSourceName {
  key: string;
  label: string;
}

/** What raised an alert, as `alertOriginKind` sorts it. */
export type AlertOriginKind =
  | { kind: 'host_down' }
  | { kind: 'host_unreachable' }
  | { kind: 'rule'; ruleId: number }
  | { kind: 'trap' }
  | { kind: 'syslog' }
  | { kind: 'running_check' }
  | { kind: 'sla' }
  | { kind: 'topology' }
  | { kind: 'feed'; label: string }
  | { kind: 'other'; alertType: string };

/**
 * What raised an alert, from its metric, type and rule. `sources`: the
 * integration feeds by metric prefix (`ALERT_SOURCES` of the Monitoring
 * page); an integration alert's metric starts with the source key and a
 * space (routes/db/monitoring.py `_alerts_where`).
 */
export function alertOriginKind(
  alert: { alert_type?: string | null; metric?: string | null; rule_id?: number | null },
  sources: readonly AlertSourceName[] = [],
): AlertOriginKind {
  const metric = alert.metric ?? '';
  // _evaluate_host_reachability (netcontrol/routes/monitoring.py).
  if (metric === 'host_down') return { kind: 'host_down' };
  if (metric === 'host_unreachable') return { kind: 'host_unreachable' };
  // The user's alert rules (_evaluate_alerts_for_poll, _evaluate_interface_rule).
  if (alert.rule_id) return { kind: 'rule', ruleId: alert.rule_id };
  // netcontrol/trap_rules.py and netcontrol/syslog_rules.py (apply_actions).
  if (alert.alert_type === 'trap') return { kind: 'trap' };
  if (alert.alert_type === 'syslog') return { kind: 'syslog' };
  // netcontrol/routes/running_checks.py.
  if (alert.alert_type === 'running_check') return { kind: 'running_check' };
  // The scheduled SLA evaluation of hosts, services and integration entities.
  if (alert.alert_type === 'sla_breach') return { kind: 'sla' };
  // netcontrol/routes/topology_availability.py: `topology <entity type>`.
  if (metric.startsWith('topology ')) return { kind: 'topology' };
  const source = sources.find((s) => metric.startsWith(`${s.key} `));
  if (source) return { kind: 'feed', label: source.label };
  return { kind: 'other', alertType: alert.alert_type || 'unknown' };
}

const VENDOR_NAMES: Record<string, string> = { apc_ups: 'UPS', synology_dsm: 'NAS', cato_socket: 'Cato Socket' };

/** "what raised it", short, for the reason line. */
export function reasonOrigin(reason: HealthReason, sources: readonly AlertSourceName[] = []): string {
  switch (reason.kind) {
    case 'host_down':
      return 'the poller: its last polls failed';
    case 'host_unreachable':
      return 'the poller: every way to it is down';
    case 'vendor':
      return `the ${VENDOR_NAMES[reason.vendor ?? ''] ?? 'vendor'} state the last poll read`;
    case 'interface_down':
      return 'the critical interface check of the last poll';
    case 'sla_missed':
      return 'the scheduled SLA evaluation';
    case 'certificate':
      return 'the certificate check';
    case 'probe':
      return 'the probe';
    case 'service':
      return 'the service status';
    default:
      break;
  }
  const origin = alertOriginKind(reason, sources);
  switch (origin.kind) {
    case 'host_down':
    case 'host_unreachable':
      return 'the poller';
    case 'rule':
      return reason.rule_name ? `alert rule "${reason.rule_name}"` : `alert rule #${origin.ruleId}`;
    case 'trap':
      return 'a trap rule';
    case 'syslog':
      return 'a syslog rule';
    case 'running_check':
      return 'a running state check';
    case 'sla':
      return 'the scheduled SLA evaluation';
    case 'topology':
      return 'integration availability';
    case 'feed':
      return `the ${origin.label} alert feed`;
    default:
      return `alert type ${origin.alertType}`;
  }
}

/** A number as the line shows it: whole, else up to two decimals. */
export function formatReasonNumber(value: number): string {
  if (Number.isInteger(value)) return String(value);
  return String(Number(value.toFixed(2)));
}

/** "what was measured, against what", or '' when the reason has no figure. */
export function reasonMeasure(reason: HealthReason): string {
  const value = reason.value;
  const limit = reason.threshold;
  switch (reason.kind) {
    // The down alert's value is a flag (0), not a measure: the message says it.
    case 'host_down':
    case 'host_unreachable':
    case 'interface_down':
      return '';
    // The message of a failed check says what was found and expected.
    case 'alert':
      if (reason.alert_type === 'running_check') return '';
      break;
    case 'certificate': {
      const left = reason.days_left ?? value;
      if (left == null) return '';
      const days = left < 0 ? `expired ${formatReasonNumber(-left)} days ago` : `${formatReasonNumber(left)} days left`;
      return limit != null ? `${days}, limit ${formatReasonNumber(limit)} days` : days;
    }
    case 'sla_missed': {
      if (value == null) return '';
      const window = reason.window_days ? ` over ${reason.window_days} days` : '';
      const target = reason.target_value != null ? ` against target ${formatReasonNumber(reason.target_value)}` : '';
      const warn = reason.warning_value != null ? `, warning ${formatReasonNumber(reason.warning_value)}` : '';
      return `${reason.metric.replace(/^sla_/, '') || 'measured'} ${formatReasonNumber(value)}${window}${target}${warn}`;
    }
    case 'service': {
      const members = (reason.members ?? []).map((m) =>
        [m.member_type === 'probe' ? `probe #${m.probe_id ?? '?'}` : m.if_name || m.member_type, m.state]
          .filter(Boolean)
          .join(' '),
      );
      return members.length ? `members here: ${members.join(', ')}` : '';
    }
    default:
      break;
  }
  if (value == null) return '';
  const metric = reason.metric || 'value';
  return limit != null
    ? `${metric} ${formatReasonNumber(value)} against ${formatReasonNumber(limit)}`
    : `${metric} ${formatReasonNumber(value)}`;
}

/** "since when": the start and how long ago, or '' when the reason has none. */
export function reasonSince(reason: HealthReason, now: number = Date.now()): string {
  if (!reason.since) return '';
  return `since ${formatBackendDateTime(reason.since)} (${formatRelativeTime(reason.since, now)})`;
}

/**
 * The reason line: its message, then what was measured against what, since
 * when and what raised it, joined by " · ". An acknowledged alert says so.
 */
export function reasonLine(
  reason: HealthReason,
  opts: { sources?: readonly AlertSourceName[]; now?: number } = {},
): string {
  const parts = [
    reason.message || reason.metric || reason.kind,
    reasonMeasure(reason),
    reasonSince(reason, opts.now),
    `raised by ${reasonOrigin(reason, opts.sources)}`,
  ];
  if (reason.acknowledged) parts.push('acknowledged');
  return parts.filter(Boolean).join(' · ');
}

/** Where a reason leads and the link's text (it names the target). */
export interface ReasonLink {
  to: string;
  label: string;
}

/**
 * The link of a reason: the thing behind it - the interface, certificate,
 * SLA target, probe or service - else its alert. A certificate opens its
 * detail on the Hardware tab (`?cert=<key>`). An SLA target opens the
 * device's SLA detail (`?host=`); a probe and a service open their detail
 * (`?probe=<id>`, `?service=<id>`, `lib/serviceMonitoringPaths.ts`).
 */
export function reasonLink(reason: HealthReason, hostId: number): ReasonLink | null {
  const subject = reason.subject;
  const name = subject?.name ? ` ${subject.name}` : subject?.id != null ? ` #${subject.id}` : '';
  switch (reason.kind) {
    case 'interface_down':
      return { to: devicePath(hostId, 'interfaces', { if: subject?.name || undefined }), label: `Interface${name}` };
    case 'certificate':
      // Its detail on the Hardware tab when the server named its key; else the list.
      return {
        to: `${devicePath(hostId, 'hardware', { cert: subject?.key || undefined })}#certificates`,
        label: `Certificate${name}`,
      };
    case 'sla_missed':
      return { to: `/monitoring/availability/sla?host=${hostId}`, label: `SLA target${name}` };
    case 'probe':
      return { to: probePath(subject?.id), label: `Probe${name}` };
    case 'service':
      return { to: servicePath(subject?.id), label: `Service${name}` };
    default:
      break;
  }
  if (reason.alert_id != null) return { to: alertDetailLink(reason.alert_id), label: `Alert #${reason.alert_id}` };
  if (reason.kind === 'vendor') return { to: devicePath(hostId), label: 'Device state' };
  if (subject?.type === 'interface') {
    return { to: devicePath(hostId, 'interfaces', { if: subject.name || undefined }), label: `Interface${name}` };
  }
  return null;
}

const STATE_LABELS: Record<string, { label: string; tone: Tone }> = {
  down: { label: 'Down', tone: 'danger' },
  unreachable: { label: 'Unreachable', tone: 'neutral' },
  critical: { label: 'Critical', tone: 'danger' },
  warning: { label: 'Warning', tone: 'warning' },
  ok: { label: 'OK', tone: 'success' },
};

/** The badge of a host state. */
export function healthState(state: string | null | undefined): { label: string; tone: Tone } {
  return STATE_LABELS[state ?? ''] ?? { label: state || 'Unknown', tone: 'neutral' };
}

/**
 * The suppression and maintenance in force over the host, one line each:
 * "Alerts suppressed", "Alerts suppressed for cpu, memory",
 * "Maintenance window: Night patching". Empty when none.
 */
export function healthWindows(
  health: Pick<HostHealth, 'suppressed' | 'suppressed_metrics' | 'maintenance'>,
): string[] {
  const lines: string[] = [];
  if (health.suppressed) lines.push('Alerts suppressed for this device');
  else if (health.suppressed_metrics?.length) lines.push(`Alerts suppressed for ${health.suppressed_metrics.join(', ')}`);
  const windows = (health.maintenance ?? []).filter(Boolean);
  if (windows.length) {
    lines.push(`${windows.length === 1 ? 'Maintenance window' : 'Maintenance windows'}: ${windows.join(', ')}`);
  }
  return lines;
}
