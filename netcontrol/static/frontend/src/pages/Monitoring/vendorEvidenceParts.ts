// Helpers of the "What Meraki reports" section (VendorEvidence.tsx).

import type { AlertIncidentDetail } from '@/api/monitoring';

/** The affected devices of an incident as one sentence ("" when it affects no more than one visible device). */
export function affectedText(inc: AlertIncidentDetail): string {
  const names = inc.resources.map((r) => r.name || r.serial);
  const rest = Math.max(0, inc.resource_count - names.length);
  if (names.length + rest < 2) return '';
  const hidden = inc.hidden_resources;
  const more = rest - hidden;
  const parts = [...names];
  if (hidden > 0) parts.push(`${hidden} you cannot view`);
  if (more > 0) parts.push(`${more} not listed by Meraki`);
  return `Affects ${inc.resource_count} devices: ${parts.join(', ')}.`;
}

/** The devices a Meraki alert's evidence (`detail.resources`) lists, by name or serial. */
export function evidenceDevices(detail: Record<string, unknown>): string[] {
  const resources = Array.isArray(detail.resources) ? detail.resources : [];
  const names: string[] = [];
  for (const item of resources) {
    if (!item || typeof item !== 'object') continue;
    const row = item as Record<string, unknown>;
    const name = [row.name, row.deviceName, row.serial, row.deviceSerial].find(
      (v) => typeof v === 'string' && v.trim() !== '',
    );
    if (typeof name === 'string') names.push(name);
  }
  return names;
}
