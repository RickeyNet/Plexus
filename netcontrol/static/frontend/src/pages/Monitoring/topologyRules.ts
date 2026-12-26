// Not monitored rules (Monitoring > Configure > Not monitored): the form's
// values, the conditions sent from them, a rule in words, and the form filled
// in from the filters of Availability & SLA > Integrations.

import type { TopologyAvailabilityEntity, TopologyRule, TopologyRuleConditions } from '@/api/monitoring';
import { formatBackendDateTime } from '@/lib/datetime';
import { formatCount } from '@/lib/formatCount';
import { type AvailabilityStateFilter, entityTypeLabel } from '@/pages/Dashboard/sourceHealth';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

/** The server's bounds. */
export const RULE_TEXT_MAX = 200;
export const RULE_REASON_MAX = 500;
export const RULE_DOWN_DAYS_MAX = 36500;

/** The form's fields, as typed ('' is not set). */
export interface RuleFormValues {
  provider: string;
  org_ref: string;
  entity_type: string;
  raw_status: string;
  site: string;
  name_contains: string;
  down_days: string;
  reason: string;
}

export const EMPTY_RULE_FORM: RuleFormValues = {
  provider: '',
  org_ref: '',
  entity_type: '',
  raw_status: '',
  site: '',
  name_contains: '',
  down_days: '',
  reason: '',
};

export function ruleFormValues(rule: TopologyRule): RuleFormValues {
  return {
    provider: rule.provider,
    org_ref: rule.org_ref == null ? '' : String(rule.org_ref),
    entity_type: rule.entity_type,
    raw_status: rule.raw_status,
    site: rule.site,
    name_contains: rule.name_contains,
    down_days: rule.down_days == null ? '' : String(rule.down_days),
    reason: rule.reason,
  };
}

/** Why the "down for more than" days cannot be used, or ''. */
export function downDaysError(value: string): string {
  const text = value.trim();
  if (!text) return '';
  const n = Number(text);
  return /^\d+$/.test(text) && n >= 1 && n <= RULE_DOWN_DAYS_MAX
    ? ''
    : `Enter a whole number of days from 1 to ${RULE_DOWN_DAYS_MAX}`;
}

/** The conditions the form sets; null when it sets none or one cannot be used (no rule can be made). */
export function ruleConditions(v: RuleFormValues): TopologyRuleConditions | null {
  if (downDaysError(v.down_days)) return null;
  const c: TopologyRuleConditions = {
    provider: v.provider,
    org_ref: v.org_ref === '' ? null : Number(v.org_ref),
    entity_type: v.entity_type,
    raw_status: v.raw_status.trim(),
    site: v.site.trim(),
    name_contains: v.name_contains.trim(),
    down_days: v.down_days.trim() ? Number(v.down_days) : null,
  };
  return Object.values(c).some((x) => x !== '' && x !== null) ? c : null;
}

/** The conditions of a rule in words, one each; `orgName` names its organization. */
export function ruleConditionLines(
  rule: TopologyRuleConditions,
  orgName: (orgRef: number, provider: string) => string,
): string[] {
  const lines: string[] = [];
  if (rule.provider) lines.push(`Source: ${sourceTypeLabel(rule.provider)}`);
  if (rule.org_ref != null) lines.push(`Organization: ${orgName(rule.org_ref, rule.provider)}`);
  if (rule.entity_type) lines.push(`Type: ${entityTypeLabel(rule.entity_type)}`);
  if (rule.raw_status) lines.push(`Status reported: ${rule.raw_status}`);
  if (rule.site) lines.push(`Site: ${rule.site}`);
  if (rule.name_contains) lines.push(`Name contains: ${rule.name_contains}`);
  if (rule.down_days != null) lines.push(`Down for more than ${rule.down_days} day(s)`);
  return lines;
}

/** A row's "Not monitored" badge: who made the rule, when and why. */
export function notMonitoredTitle(rule: Pick<TopologyRule, 'reason' | 'created_by' | 'created_at'>): string {
  const by = rule.created_by ? ` by ${rule.created_by}` : '';
  const at = rule.created_at ? `, ${formatBackendDateTime(rule.created_at)}` : '';
  return `Not monitored: rule added${by}${at}${rule.reason ? ` (${rule.reason})` : ''}`;
}

export interface RuleFilters {
  provider: string;
  orgRef: number | null;
  entityType: string;
  stateFilter: AvailabilityStateFilter | null;
  search: string;
}

/**
 * The rule form filled in from the filters of the Integrations list: `all`
 * are the rows of its source, organization and type, `listed` those the state
 * filter and search keep. A rule has no "state" or "any text" condition, so:
 * a state filter becomes the status reported when every listed row reports
 * the same one; the search becomes the site when it is exactly one and in no
 * name, else "name contains". `note` says what the rule may differ in.
 */
export function rulePrefill(
  f: RuleFilters,
  all: readonly TopologyAvailabilityEntity[],
  listed: readonly TopologyAvailabilityEntity[],
): { values: RuleFormValues; note: string } {
  const values: RuleFormValues = { ...EMPTY_RULE_FORM, provider: f.provider, entity_type: f.entityType };
  if (f.orgRef != null) {
    values.org_ref = String(f.orgRef);
    const providers = new Set(all.map((e) => e.provider));
    if (!values.provider && providers.size === 1) values.provider = [...providers][0];
  }
  const search = f.search.trim();
  if (search) {
    const q = search.toLowerCase();
    const site = all.find((e) => e.site.toLowerCase() === q)?.site;
    if (site && !all.some((e) => e.name.toLowerCase().includes(q))) values.site = site;
    else values.name_contains = search;
  }
  const state = f.stateFilter;
  if (state && state !== 'muted' && state !== 'not_monitored') {
    const statuses = new Set(listed.map((e) => e.raw_status.toLowerCase()));
    if (statuses.size === 1) values.raw_status = listed[0].raw_status;
  }
  const notes: string[] = [];
  if (ruleConditions(values) || state || search) {
    notes.push(`Filled in from the filters, which list ${listed.length}. Compare that with the count below.`);
  }
  if (state && !values.raw_status) notes.push('The State filter is not carried over: a rule has no such condition.');
  return { values, note: notes.join(' ') };
}

/** The first names of a rule's matches, and how many more there are (`count` in all). */
export function matchedNames(names: readonly string[], count: number, shown = 5): string {
  const first = names.slice(0, shown);
  const more = count - first.length;
  return more > 0 ? `${first.join(', ')} and ${formatCount(more)} more` : first.join(', ');
}
