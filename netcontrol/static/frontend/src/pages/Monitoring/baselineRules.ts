// Monitoring > Configure > Rules, Kind Baseline rules: the form of a
// baseline deviation rule and the words its table writes, kept apart from
// BaselineRulesTab.tsx so they are unit tested.
import type { BaselineRule, BaselineRuleBody, BaselineSeverity } from '@/api/baselines';

/**
 * The polled metrics a baseline is learned for (a poll result field that is
 * also stored as a time series), with their labels. Any other stored metric
 * name may be typed.
 */
export const BASELINE_METRICS: readonly { value: string; label: string }[] = [
  { value: 'cpu_percent', label: 'CPU %' },
  { value: 'memory_percent', label: 'Memory %' },
  { value: 'response_time_ms', label: 'Response time (ms)' },
  { value: 'packet_loss_pct', label: 'Packet loss %' },
  { value: 'route_count', label: 'Route count' },
  { value: 'if_up_count', label: 'Interfaces up' },
  { value: 'if_down_count', label: 'Interfaces down' },
  { value: 'vpn_tunnels_up', label: 'VPN tunnels up' },
  { value: 'vpn_tunnels_down', label: 'VPN tunnels down' },
];

/** A metric's label ("CPU %"), else its name. */
export function baselineMetricLabel(metric: string): string {
  return BASELINE_METRICS.find((m) => m.value === metric)?.label ?? metric;
}

/** The prefix of a baseline deviation alert's metric (`baseline_<metric>`, `baseline_alerting.py`). */
const ALERT_PREFIX = 'baseline_';

/** The alert metric a baseline rule raises: `baseline_cpu_percent`. */
export function baselineAlertMetric(metric: string): string {
  return `${ALERT_PREFIX}${metric}`;
}

/** The measured metric of a baseline deviation alert's metric (`baseline_cpu_percent` -> `cpu_percent`), else null. */
export function baselineMetricOfAlert(alertMetric: string | null | undefined): string | null {
  if (!alertMetric?.startsWith(ALERT_PREFIX)) return null;
  return alertMetric.slice(ALERT_PREFIX.length) || null;
}

export const BASELINE_SEVERITIES: readonly { value: BaselineSeverity; label: string }[] = [
  { value: 'info', label: 'Info' },
  { value: 'warning', label: 'Warning' },
  { value: 'critical', label: 'Critical' },
];

/** The form of a baseline rule; numbers as typed. */
export interface BaselineRuleForm {
  name: string;
  description: string;
  metric_name: string;
  host_id: string;
  group_id: string;
  sensitivity: string;
  min_samples: string;
  learning_days: string;
  enabled: boolean;
  severity: BaselineSeverity;
  cooldown_minutes: string;
}

// The server's defaults (`BaselineAlertRuleCreate`).
export const EMPTY_BASELINE_RULE_FORM: BaselineRuleForm = {
  name: '',
  description: '',
  metric_name: 'cpu_percent',
  host_id: '',
  group_id: '',
  sensitivity: '2',
  min_samples: '100',
  learning_days: '14',
  enabled: true,
  severity: 'warning',
  cooldown_minutes: '30',
};

function severityOf(value: string): BaselineSeverity {
  return BASELINE_SEVERITIES.some((s) => s.value === value) ? (value as BaselineSeverity) : 'warning';
}

export function formFromBaselineRule(rule: BaselineRule): BaselineRuleForm {
  return {
    name: rule.name,
    description: rule.description ?? '',
    metric_name: rule.metric_name,
    host_id: rule.host_id != null ? String(rule.host_id) : '',
    group_id: rule.group_id != null ? String(rule.group_id) : '',
    sensitivity: String(rule.sensitivity),
    min_samples: String(rule.min_samples),
    learning_days: String(rule.learning_days),
    enabled: rule.enabled,
    severity: severityOf(rule.severity),
    cooldown_minutes: String(rule.cooldown_minutes),
  };
}

function numberOr(text: string, fallback: number, min: number, max: number): number {
  const n = Number(text.trim());
  if (!text.trim() || !Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, n));
}

/** The body to send; a number left blank or not a number takes the default, one out of range its nearest bound. */
export function bodyFromBaselineForm(form: BaselineRuleForm): BaselineRuleBody {
  const id = (text: string) => (text ? Number(text) : null);
  return {
    name: form.name.trim(),
    description: form.description.trim(),
    metric_name: form.metric_name.trim(),
    host_id: id(form.host_id),
    group_id: id(form.group_id),
    sensitivity: numberOr(form.sensitivity, 2, 0.5, 10),
    min_samples: Math.round(numberOr(form.min_samples, 100, 1, 100_000)),
    learning_days: Math.round(numberOr(form.learning_days, 14, 1, 90)),
    enabled: form.enabled,
    severity: form.severity,
    cooldown_minutes: Math.round(numberOr(form.cooldown_minutes, 30, 0, 10_080)),
  };
}

/** "±2 standard deviations": how far from usual a reading may go. */
export function sensitivityLabel(sensitivity: number): string {
  return `±${sensitivity} standard deviation${sensitivity === 1 ? '' : 's'}`;
}
