import type { AlertRule, AlertRuleType } from '@/api/monitoring';

/** What a rule judges: the value read, its change per minute, or that no value was read. */
export const RULE_TYPE_OPTIONS: { value: AlertRuleType; label: string }[] = [
  { value: 'threshold', label: 'Value' },
  { value: 'rate_of_change', label: 'Change per minute' },
  { value: 'no_data', label: 'No value read' },
];

/** The operators a critical or reset level works with. */
export const ORDERED_OPERATORS = ['>', '>=', '<', '<='];

/** The hours the rule Test can look back (raw samples are kept 48 hours). */
export const RULE_TEST_MAX_HOURS = 48;

/** A number field's value for the API: null when left empty. */
export function optionalNumber(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

/** The rule's condition as one line: `cpu >= 80 (critical 95, reset 70)`. */
export function ruleConditionText(r: Pick<AlertRule, 'metric' | 'operator' | 'value' | 'rule_type' | 'critical_value' | 'reset_value'>): string {
  if (r.rule_type === 'no_data') return `no ${r.metric} value read`;
  const subject = r.rule_type === 'rate_of_change' ? `${r.metric} change/min` : r.metric;
  const extras: string[] = [];
  if (r.critical_value != null) extras.push(`critical ${r.critical_value}`);
  if (r.reset_value != null) extras.push(`reset ${r.reset_value}`);
  return `${subject} ${r.operator} ${r.value}${extras.length ? ` (${extras.join(', ')})` : ''}`;
}
