// Monitoring > Configure > Rules, Kind Running state checks: the form of a
// check and the words its table writes, kept apart from RunningChecksTab.tsx
// so they are unit tested.
import type {
  RunningCheck,
  RunningCheckBody,
  RunningCheckParams,
  RunningCheckRead,
  RunningCheckResult,
  RunningCheckSeverity,
} from '@/api/runningChecks';
import type { Tone } from '@/lib/severity';

import { baselineMetricLabel } from './baselineRules';

export const CHECK_READS: readonly { value: RunningCheckRead; label: string }[] = [
  { value: 'neighbors', label: 'Routing neighbors up' },
  { value: 'gateway', label: 'Active gateway (HSRP / VRRP)' },
  { value: 'route', label: 'Route in the route table' },
  { value: 'command', label: 'Lines of a show command' },
  { value: 'metric', label: 'Polled value' },
];

export const CHECK_PROTOCOLS: readonly { value: string; label: string }[] = [
  { value: '', label: 'Every protocol' },
  { value: 'bgp', label: 'BGP' },
  { value: 'ospf', label: 'OSPF' },
  { value: 'isis', label: 'IS-IS' },
  { value: 'eigrp', label: 'EIGRP' },
];

export const CHECK_OPERATORS: readonly { value: string; label: string }[] = [
  { value: '>=', label: 'At least' },
  { value: '<=', label: 'At most' },
  { value: '==', label: 'Exactly' },
  { value: '!=', label: 'Other than' },
  { value: '>', label: 'More than' },
  { value: '<', label: 'Less than' },
];

export const CHECK_SEVERITIES: readonly { value: RunningCheckSeverity; label: string }[] = [
  { value: 'info', label: 'Info' },
  { value: 'warning', label: 'Warning' },
  { value: 'critical', label: 'Critical' },
];

/** The form of a check; numbers as typed. */
export interface RunningCheckForm {
  name: string;
  description: string;
  enabled: boolean;
  host_id: string;
  group_id: string;
  read: RunningCheckRead;
  command: string;
  pattern: string;
  regex: boolean;
  protocol: string;
  virtual_ip: string;
  prefix: string;
  vrf: string;
  next_hop: string;
  metric: string;
  operator: string;
  expected: string;
  severity: RunningCheckSeverity;
  /** Minutes; 0: only on alerts. */
  interval_minutes: string;
  on_alerts: string;
}

export const EMPTY_RUNNING_CHECK_FORM: RunningCheckForm = {
  name: '',
  description: '',
  enabled: true,
  host_id: '',
  group_id: '',
  read: 'neighbors',
  command: '',
  pattern: '',
  regex: false,
  protocol: '',
  virtual_ip: '',
  prefix: '',
  vrf: '',
  next_hop: '',
  metric: 'cpu_percent',
  operator: '>=',
  expected: '1',
  severity: 'warning',
  interval_minutes: '15',
  on_alerts: '',
};

/** Whether the reading is "there" (1) or "not there" (0), not a count (`running_checks.yes_or_no`). */
export function isYesOrNo(read: RunningCheckRead, virtualIp: string | undefined): boolean {
  return read === 'route' || (read === 'gateway' && !!virtualIp?.trim());
}

export function formFromRunningCheck(check: RunningCheck): RunningCheckForm {
  const p = check.params;
  return {
    ...EMPTY_RUNNING_CHECK_FORM,
    name: check.name,
    description: check.description,
    enabled: check.enabled,
    host_id: check.host_id != null ? String(check.host_id) : '',
    group_id: check.group_id != null ? String(check.group_id) : '',
    read: check.read,
    command: p.command ?? '',
    pattern: p.pattern ?? '',
    regex: p.regex ?? false,
    protocol: p.protocol ?? '',
    virtual_ip: p.virtual_ip ?? '',
    prefix: p.prefix ?? '',
    vrf: p.vrf ?? '',
    next_hop: p.next_hop ?? '',
    metric: p.metric ?? EMPTY_RUNNING_CHECK_FORM.metric,
    operator: check.operator,
    expected: String(check.expected),
    severity: check.severity,
    interval_minutes: String(check.interval_seconds / 60),
    on_alerts: check.on_alerts.join(', '),
  };
}

function paramsFromForm(form: RunningCheckForm): RunningCheckParams {
  switch (form.read) {
    case 'command':
      return { command: form.command.trim(), pattern: form.pattern, regex: form.regex };
    case 'neighbors':
      return { protocol: form.protocol };
    case 'gateway':
      return { virtual_ip: form.virtual_ip.trim() };
    case 'route':
      return { prefix: form.prefix.trim(), vrf: form.vrf.trim(), next_hop: form.next_hop.trim() };
    default:
      return { metric: form.metric.trim() };
  }
}

/** The body to send. A yes-or-no reading compares with 1 (there) or 0 (not there). */
export function bodyFromRunningCheckForm(form: RunningCheckForm): RunningCheckBody {
  const id = (text: string) => (text ? Number(text) : null);
  const yesOrNo = isYesOrNo(form.read, form.virtual_ip);
  return {
    name: form.name.trim(),
    description: form.description.trim(),
    enabled: form.enabled,
    host_id: id(form.host_id),
    group_id: form.host_id ? null : id(form.group_id),
    read: form.read,
    params: paramsFromForm(form),
    operator: yesOrNo ? '==' : form.operator,
    expected: yesOrNo ? (Number(form.expected) === 0 ? 0 : 1) : Number(form.expected),
    severity: form.severity,
    interval_seconds: Math.round(Number(form.interval_minutes) * 60),
    on_alerts: form.on_alerts.split(',').map((s) => s.trim()).filter(Boolean),
  };
}

const via = (nextHop: string | undefined) => (nextHop ? ` via ${nextHop}` : '');
const inVrf = (vrf: string | undefined) => (vrf ? ` in VRF ${vrf}` : '');

/** What a check reads: "BGP neighbors up", "Route 0.0.0.0/0 via 192.0.2.1". */
export function checkReads(check: Pick<RunningCheck, 'read' | 'params'>): string {
  const p = check.params;
  switch (check.read) {
    case 'neighbors':
      return p.protocol
        ? `${CHECK_PROTOCOLS.find((x) => x.value === p.protocol)?.label ?? p.protocol} neighbors up`
        : 'Routing neighbors up';
    case 'gateway':
      return p.virtual_ip ? `Active gateway for ${p.virtual_ip}` : 'Groups it is the active gateway of';
    case 'route':
      return `Route ${p.prefix}${via(p.next_hop)}${inVrf(p.vrf)}`;
    case 'command':
      return `Lines of "${p.command}" ${p.regex ? 'that match' : 'with'} "${p.pattern}"`;
    default:
      return baselineMetricLabel(p.metric ?? '');
  }
}

/** What it expects: "At least 2", "Yes", "No". */
export function checkExpects(check: Pick<RunningCheck, 'read' | 'params' | 'operator' | 'expected'>): string {
  if (isYesOrNo(check.read, check.params.virtual_ip)) return check.expected === 0 ? 'No' : 'Yes';
  return `${CHECK_OPERATORS.find((o) => o.value === check.operator)?.label ?? check.operator} ${check.expected}`;
}

/** "Every 15 min", "Every 2 h", with the alerts that start it; only those when it has no schedule. */
export function checkRuns(check: Pick<RunningCheck, 'interval_seconds' | 'on_alerts'>): string[] {
  const out: string[] = [];
  const minutes = check.interval_seconds / 60;
  if (minutes > 0) out.push(minutes % 60 === 0 ? `Every ${minutes / 60} h` : `Every ${minutes} min`);
  if (check.on_alerts.length) out.push(`On alert: ${check.on_alerts.join(', ')}`);
  return out;
}

export const RESULT_STATUS: Record<RunningCheckResult['status'], { label: string; tone: Tone }> = {
  pass: { label: 'Pass', tone: 'success' },
  fail: { label: 'Fail', tone: 'danger' },
  unread: { label: 'Not read', tone: 'neutral' },
};

export const RUN_ON_LABELS: Record<RunningCheckResult['run_on'], string> = {
  schedule: 'on schedule',
  manual: 'run by a user',
  alert: 'on an alert',
};
