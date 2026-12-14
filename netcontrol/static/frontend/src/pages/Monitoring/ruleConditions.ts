import type { AlertRule, AlertRuleConditions, AlertRuleMatch, AlertRuleType } from '@/api/monitoring';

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

/** The rule's condition as one line: `cpu >= 80 (critical 95, reset 70)`, and its
 * compound conditions: `cpu >= 80 AND (memory >= 90 OR route_count < 5)`. */
export function ruleConditionText(
  r: Pick<AlertRule, 'metric' | 'operator' | 'value' | 'rule_type' | 'critical_value' | 'reset_value' | 'conditions'>,
): string {
  if (r.rule_type === 'no_data') return `no ${r.metric} value read`;
  const subject = r.rule_type === 'rate_of_change' ? `${r.metric} change/min` : r.metric;
  const extras: string[] = [];
  if (r.critical_value != null) extras.push(`critical ${r.critical_value}`);
  if (r.reset_value != null) extras.push(`reset ${r.reset_value}`);
  const own = `${subject} ${r.operator} ${r.value}${extras.length ? ` (${extras.join(', ')})` : ''}`;
  if (!r.conditions?.groups.length) return own;
  const groups = r.conditions.groups.map((g) => {
    const parts = g.conditions.map((c) => `${c.metric} ${c.operator} ${c.value}`);
    return parts.length > 1 ? `(${parts.join(` ${matchWord(g.match)} `)})` : parts[0];
  });
  return [own, ...groups].join(` ${matchWord(r.conditions.match)} `);
}

function matchWord(match: AlertRuleMatch): string {
  return match === 'any' ? 'OR' : 'AND';
}

/** How a group's conditions, or the rule's own condition and its groups, are joined. */
export const MATCH_OPTIONS: { value: AlertRuleMatch; label: string }[] = [
  { value: 'all', label: 'All (AND)' },
  { value: 'any', label: 'Any (OR)' },
];

/** The server's limits on compound conditions. */
export const MAX_CONDITION_GROUPS = 5;
export const MAX_GROUP_CONDITIONS = 10;

/** One comparison while it is edited: the value as typed. */
export interface ConditionDraft {
  metric: string;
  operator: string;
  value: string;
}

export interface GroupDraft {
  match: AlertRuleMatch;
  conditions: ConditionDraft[];
}

export function newCondition(): ConditionDraft {
  return { metric: 'memory', operator: '>=', value: '90' };
}

export function newGroup(): GroupDraft {
  return { match: 'all', conditions: [newCondition()] };
}

/** A rule's stored compound conditions as editable groups. */
export function groupDrafts(conditions?: AlertRuleConditions | null): GroupDraft[] {
  return (conditions?.groups ?? []).map((g) => ({
    match: g.match,
    conditions: g.conditions.map((c) => ({ metric: c.metric, operator: c.operator, value: String(c.value) })),
  }));
}

/** Edited groups for the API: null when there are none. An empty value is 0. */
export function conditionsPayload(match: AlertRuleMatch, groups: GroupDraft[]): AlertRuleConditions | null {
  const kept = groups.filter((g) => g.conditions.length > 0);
  if (!kept.length) return null;
  return {
    match,
    groups: kept.map((g) => ({
      match: g.match,
      conditions: g.conditions.map((c) => ({ metric: c.metric, operator: c.operator, value: Number(c.value) || 0 })),
    })),
  };
}

/** Weekday labels in schedule bit order (bit 0 = Monday). */
export const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const ALL_DAYS = 0b1111111;

/** The rule's active schedule as text (`Mon–Fri 08:00–18:00 Europe/Amsterdam`); "" when always. */
export function scheduleText(r: Pick<AlertRule, 'schedule_days' | 'schedule_start' | 'schedule_end' | 'schedule_time_zone'>): string {
  const mask = r.schedule_days ?? 0;
  const hours = r.schedule_start && r.schedule_end ? `${r.schedule_start}–${r.schedule_end}` : '';
  if (!hours && (mask === 0 || mask === ALL_DAYS)) return '';
  const days = mask === 0 || mask === ALL_DAYS ? 'Every day' : weekdayText(mask);
  return [days, hours, hours ? r.schedule_time_zone || 'UTC' : ''].filter(Boolean).join(' ');
}

function weekdayText(mask: number): string {
  // Runs of three or more days in a row read as a span: Mon–Fri.
  const parts: string[] = [];
  let i = 0;
  while (i < 7) {
    if (!(mask >> i & 1)) {
      i += 1;
      continue;
    }
    let j = i;
    while (j + 1 < 7 && mask >> (j + 1) & 1) j += 1;
    if (j - i >= 2) parts.push(`${WEEKDAYS[i]}–${WEEKDAYS[j]}`);
    else for (let k = i; k <= j; k += 1) parts.push(WEEKDAYS[k]);
    i = j + 1;
  }
  return parts.join(', ');
}

/** The site, tag and device type a rule is narrowed to, as text; "" for none. */
export function narrowScopeText(r: Pick<AlertRule, 'site_id' | 'site_name' | 'tag_id' | 'tag_name' | 'device_type'>): string {
  const parts: string[] = [];
  if (r.site_id != null) parts.push(`Site: ${r.site_name ?? 'removed site'}`);
  if (r.tag_id != null) parts.push(`Tag: ${r.tag_name ?? 'removed tag'}`);
  if (r.device_type) parts.push(`Type: ${r.device_type}`);
  return parts.join(' · ');
}
