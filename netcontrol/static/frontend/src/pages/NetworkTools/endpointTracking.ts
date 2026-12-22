// Helpers of the Watch List, New Addresses and Free Ports tabs of MAC
// Tracking: their words, form checks and the VLAN list.

import type {
  EndpointSeverity,
  MacWatch,
  MacWatchSettings,
  NewAddressRule,
  NewAddressRuleSettings,
  PortStatus,
} from '@/api/endpointTracking';
import type { Tone } from '@/lib/severity';

export const SEVERITIES: readonly { value: EndpointSeverity; label: string }[] = [
  { value: 'info', label: 'Info' },
  { value: 'warning', label: 'Warning' },
  { value: 'critical', label: 'Critical' },
];

export const PORT_STATUS: Record<PortStatus, { label: string; tone: Tone; title: string }> = {
  free: { label: 'Free', tone: 'success', title: 'No link, and no use seen for the chosen time' },
  in_use: { label: 'In use', tone: 'info', title: 'The port has a link' },
  recent: { label: 'Used recently', tone: 'warning', title: 'No link now, but in use within the chosen time' },
  watching: {
    label: 'Not sure yet',
    tone: 'neutral',
    title: 'No use seen, but Plexus has not read this port for the chosen time yet',
  },
  unknown: { label: 'Unknown', tone: 'neutral', title: 'The switch did not say whether the port has a link' },
};

export const FREE_PORT_DAYS = [7, 30, 90, 180] as const;

export function watchSettings(watch: MacWatch | null): MacWatchSettings {
  return {
    name: watch?.name ?? '',
    alert_appears: watch?.alert_appears ?? true,
    alert_moves: watch?.alert_moves ?? true,
    absent_hours: watch?.absent_hours ?? 24,
    severity: watch?.severity ?? 'warning',
  };
}

export function ruleSettings(rule: NewAddressRule | null): NewAddressRuleSettings {
  return {
    name: rule?.name ?? '',
    enabled: rule?.enabled ?? true,
    scope: rule?.scope ?? 'all',
    scope_ids: rule?.scope_ids ?? [],
    vlans: rule?.vlans ?? [],
    skip_randomized: rule?.skip_randomized ?? false,
    severity: rule?.severity ?? 'warning',
  };
}

/** Whether `text` is one MAC address in any common spelling. */
export function isMac(text: string): boolean {
  return /^[0-9a-f]{12}$/i.test(text.trim().replace(/[:.\s-]/g, ''));
}

/** `10, 20-22` as VLAN ids; null when a part is no VLAN. */
export function parseVlans(text: string): number[] | null {
  const ids = new Set<number>();
  for (const part of text.split(/[\s,]+/).filter(Boolean)) {
    const match = /^(\d{1,4})(?:-(\d{1,4}))?$/.exec(part);
    if (!match) return null;
    const [first, last] = [Number(match[1]), Number(match[2] ?? match[1])];
    if (first < 1 || last > 4094 || first > last) return null;
    for (let id = first; id <= last; id += 1) ids.add(id);
  }
  return [...ids].sort((a, b) => a - b);
}

/** What a rule looks at: "Inventory groups Campus, Lab, VLAN 10". */
export function ruleScopeText(rule: NewAddressRule, names: ReadonlyMap<number, string>): string {
  const named = rule.scope_ids.map((id) => names.get(id) ?? `#${id}`).join(', ');
  const where = {
    all: 'Every switch and Meraki network',
    meraki: 'Every Meraki network',
    groups: `Inventory groups ${named}`,
    hosts: `Devices ${named}`,
  }[rule.scope];
  return rule.vlans.length ? `${where}, VLAN ${rule.vlans.join(', ')}` : where;
}

/** Whether a rule is off, still learning, or alerting. */
export function ruleState(rule: NewAddressRule, now: number): { label: string; tone: Tone } {
  if (!rule.enabled) return { label: 'Off', tone: 'neutral' };
  if (rule.learn_until && Date.parse(rule.learn_until) > now) return { label: 'Learning', tone: 'info' };
  return { label: 'Alerting', tone: 'success' };
}
