/**
 * The grouped view of the Alerts list (`?group_by=`): the choices, the names
 * of the groups and the address of an opened group. The server groups
 * (GET /api/monitoring/alerts/groups). Pure, unit tested in
 * alertGrouping.test.ts.
 */
import type { AlertGroup, AlertGroupBy } from '@/api/monitoring';
import { deviceTypeName } from '@/lib/deviceTypes';
import { entityTypeLabel } from '@/pages/Dashboard/sourceHealth';

import { ALERT_SOURCE_FILTERS } from './helpers';

/** What the list is grouped by; with `group_key` it lists that one group. */
export const ALERTS_GROUP_BY_PARAM = 'group_by';
/** The `key` of the opened group. */
export const ALERTS_GROUP_KEY_PARAM = 'group_key';
/** The name the filter chip shows for it (display only, not sent). */
export const ALERTS_GROUP_NAME_PARAM = 'group_name';

export const ALERT_GROUP_CHOICES: readonly { value: AlertGroupBy; label: string }[] = [
  { value: 'type', label: 'Alert type' },
  { value: 'source', label: 'Source' },
  { value: 'site', label: 'Site' },
  { value: 'device_type', label: 'Device type' },
  { value: 'device', label: 'Device' },
];

export function parseAlertsGroupBy(value: string | null): AlertGroupBy | null {
  return ALERT_GROUP_CHOICES.find((c) => c.value === value)?.value ?? null;
}

export function parseAlertsGroupKey(value: string | null): string | null {
  return value ? value.slice(0, 200) : null;
}

export function alertGroupByLabel(groupBy: AlertGroupBy): string {
  return ALERT_GROUP_CHOICES.find((c) => c.value === groupBy)?.label ?? groupBy;
}

// Sources the list's Source filter has no choice for.
const OTHER_SOURCES: Record<string, string> = {
  system: 'Plexus itself',
  service: 'Services',
  vendor_alert: 'Vendor alert feeds',
  entity: 'Integration availability',
  flow: 'Traffic flows',
  other: 'Other',
};

function words(value: string): string {
  const text = value.replace(/_/g, ' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function alertGroupName(groupBy: AlertGroupBy, group: Pick<AlertGroup, 'key' | 'name'>): string {
  const { key, name } = group;
  if (groupBy === 'type') return words(key);
  if (groupBy === 'source') {
    return ALERT_SOURCE_FILTERS.find((choice) => choice.key === key)?.label ?? OTHER_SOURCES[key] ?? words(key);
  }
  // Collected items with no inventory device, by what their integration reports.
  if ((groupBy === 'site' || groupBy === 'device_type') && key.startsWith('collected:')) {
    const value = key.slice('collected:'.length);
    return `${groupBy === 'site' ? value : entityTypeLabel(value)} (integration)`;
  }
  if (groupBy === 'site') return key === 'none' ? 'No site' : name || `Site #${key}`;
  if (groupBy === 'device') return key === 'none' ? 'No device' : name || `Device #${key}`;
  return key === 'none' ? 'No device type' : deviceTypeName(key);
}

/** The query string that opens one group, keeping every filter of `search`. */
export function alertGroupSearch(search: string, key: string, name: string): string {
  const params = new URLSearchParams(search);
  params.set(ALERTS_GROUP_KEY_PARAM, key);
  params.set(ALERTS_GROUP_NAME_PARAM, name);
  return `?${params.toString()}`;
}
