// What is down or alerting among the collected items, counted by what a "not
// monitored" rule can name, and the rule form of one such group.

import type { TopologyAvailabilityEntity } from '@/api/monitoring';
import { formatCount } from '@/lib/formatCount';
import { entityTypeLabel } from '@/pages/Dashboard/sourceHealth';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

import type { RuleFormValues } from './topologyRules';

export type BreakdownBy = 'site' | 'type' | 'source' | 'org' | 'status';

export const BREAKDOWN_CHOICES: readonly { value: BreakdownBy; label: string }[] = [
  { value: 'site', label: 'Site' },
  { value: 'type', label: 'Type' },
  { value: 'source', label: 'Source' },
  { value: 'org', label: 'Organization' },
  { value: 'status', label: 'Status reported' },
];

export interface BreakdownGroup {
  id: string;
  name: string;
  count: number;
  /** The rule conditions that name the group; null when a rule cannot (no site or status reported). */
  conditions: Partial<RuleFormValues> | null;
}

/** Down, degraded or with an unresolved alert. What is muted or not monitored is silent already. */
export function isDownOrAlerting(e: TopologyAvailabilityEntity): boolean {
  if (e.muted || e.not_monitored) return false;
  return e.current_state === 'down' || e.current_state === 'degraded' || e.alerting === true;
}

function groupOf(e: TopologyAvailabilityEntity, by: BreakdownBy): Omit<BreakdownGroup, 'count'> {
  switch (by) {
    case 'site':
      return { id: e.site.toLowerCase(), name: e.site || 'No site reported', conditions: e.site ? { site: e.site } : null };
    case 'type':
      return { id: e.entity_type, name: entityTypeLabel(e.entity_type), conditions: { entity_type: e.entity_type } };
    case 'source':
      return { id: e.provider, name: sourceTypeLabel(e.provider), conditions: { provider: e.provider } };
    case 'org':
      return {
        id: `${e.provider}:${e.org_ref}`,
        name: `${e.org_name || e.org_ref} (${sourceTypeLabel(e.provider)})`,
        conditions: { provider: e.provider, org_ref: String(e.org_ref) },
      };
    case 'status':
      return {
        id: e.raw_status.toLowerCase(),
        name: e.raw_status || 'No status reported',
        conditions: e.raw_status ? { raw_status: e.raw_status } : null,
      };
  }
}

/** The down or alerting items of `entities`, counted by `by`, the largest group first. */
export function topologyBreakdown(entities: readonly TopologyAvailabilityEntity[], by: BreakdownBy): BreakdownGroup[] {
  const groups = new Map<string, BreakdownGroup>();
  for (const e of entities.filter(isDownOrAlerting)) {
    const own = groupOf(e, by);
    const found = groups.get(own.id);
    if (found) found.count += 1;
    else groups.set(own.id, { ...own, count: 1 });
  }
  return [...groups.values()].sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
}

/** The rule form of one group: what the filters set, narrowed to the group. */
export function groupRulePrefill(
  filters: RuleFormValues,
  chosen: BreakdownGroup,
): { values: RuleFormValues; note: string } {
  return {
    values: { ...filters, ...chosen.conditions },
    note: `Filled in for "${chosen.name}", where ${formatCount(chosen.count)} are down or alerting. The rule also covers what meets these conditions and is up, so check the count below.`,
  };
}
