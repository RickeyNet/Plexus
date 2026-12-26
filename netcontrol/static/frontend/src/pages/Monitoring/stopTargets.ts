/**
 * "Stop monitoring" from alerts: the "not monitored" rule form filled in for
 * the integration entities they are about (devices take the monitoring mode
 * dialog instead). Pure, unit tested in StopMonitoring.test.tsx.
 */
import type { AlertStopEntity } from '@/api/monitoring';

import { EMPTY_RULE_FORM, type RuleFormValues } from './topologyRules';

/** The value every entity has, else ''. */
function shared(entities: readonly AlertStopEntity[], value: (e: AlertStopEntity) => string): string {
  const values = new Set(entities.map(value));
  return values.size === 1 ? [...values][0] : '';
}

/**
 * One entity: its source, organization, type, site and name. Several: what
 * they all share; `note` says the rule may reach further than they do.
 */
export function entitiesRulePrefill(entities: readonly AlertStopEntity[]): { values: RuleFormValues; note: string } {
  const provider = shared(entities, (e) => e.provider);
  const values: RuleFormValues = {
    ...EMPTY_RULE_FORM,
    provider,
    // An organization belongs to its source.
    org_ref: provider ? shared(entities, (e) => String(e.org_ref)) : '',
    entity_type: shared(entities, (e) => e.entity_type),
    site: shared(entities, (e) => e.site),
  };
  if (entities.length === 1) {
    values.name_contains = entities[0].name;
    return { values, note: 'Filled in for this item. Check the count below: other names may contain this one.' };
  }
  values.raw_status = shared(entities, (e) => e.raw_status);
  const nothing = Object.values(values).every((v) => !v);
  return {
    values,
    note: nothing
      ? `The ${entities.length} items here have nothing in common that a rule can name. Set the conditions yourself.`
      : `Filled in from what the ${entities.length} items here have in common, so the rule may match more. Compare that with the count below.`,
  };
}
