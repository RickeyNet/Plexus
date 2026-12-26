/** Words and choices of the "do not monitor a kind of device" form. Pure. */
import type { AuthStatus } from '@/api/auth';
import type { MonitoringKind, MonitoringKindRules } from '@/api/monitoringKinds';
import { canWriteFeature } from '@/lib/tabGating';

export const EMPTY_KIND: MonitoringKind = { device_type: '', device_category: '', model: '' };

export const KIND_FIELDS: { prop: keyof MonitoringKind; label: string }[] = [
  { prop: 'device_type', label: 'Device type' },
  { prop: 'device_category', label: 'Category' },
  { prop: 'model', label: 'Model' },
];

/** A choice reaches every group, so an account limited to some may not change it. */
export function canChangeKinds(auth: AuthStatus | undefined): boolean {
  return canWriteFeature('inventory', auth) && !auth?.object_scope?.restricted;
}

export function kindLabel(kind: MonitoringKind): string {
  return KIND_FIELDS.filter((field) => kind[field.prop])
    .map((field) => `${field.label}: ${kind[field.prop]}`)
    .join(', ');
}

/** The values of one field, among the devices that match the other fields chosen. */
export function kindValues(
  kinds: MonitoringKindRules['kinds'],
  prop: keyof MonitoringKind,
  chosen: MonitoringKind,
): string[] {
  const values = kinds
    .filter((k) =>
      KIND_FIELDS.every((field) => field.prop === prop || !chosen[field.prop] || k[field.prop] === chosen[field.prop]),
    )
    .map((k) => k[prop]);
  if (chosen[prop]) values.push(chosen[prop]);
  return [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b));
}
