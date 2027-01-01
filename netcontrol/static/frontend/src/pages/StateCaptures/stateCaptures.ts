// Pure helpers of the State Captures tab and of a deployment's state: what a
// capture is called, what a difference says, and the limits of the state
// checks form.
import type {
  DesignCheckChange,
  DesignCheckOutcome,
  StateAreaDiff,
  StateCapture,
  StateChecks,
  StateHostDiff,
} from '@/api/stateCaptures';
import { countLabel, formatCount } from '@/lib/formatCount';
import type { Tone } from '@/lib/severity';

export function captureTitle(
  capture: Pick<StateCapture, 'id' | 'name' | 'phase' | 'deployment_id' | 'deployment_name'>,
): string {
  if (capture.deployment_id != null) {
    const deployment = capture.deployment_name || `deployment #${capture.deployment_id}`;
    return `${capture.phase === 'after' ? 'After' : 'Before'} ${deployment}`;
  }
  return capture.name || `Capture #${capture.id}`;
}

/** "12 → 10", with "-" for a side that was not read. */
export function countChange(row: Pick<StateAreaDiff, 'before' | 'after'>): string {
  const text = (n: number | null) => (n == null ? '-' : formatCount(n));
  return `${text(row.before)} → ${text(row.after)}`;
}

/** The result of one area: its badge and what it means. */
export function areaResult(row: StateAreaDiff): { text: string; tone: Tone } {
  if (row.result === 'same') return { text: 'Same', tone: 'neutral' };
  if (row.result === 'not_compared') return { text: 'Not compared', tone: 'neutral' };
  if (row.result === 'unread') return { text: 'Not read after', tone: 'danger' };
  if (row.lost > 0) return { text: `${formatCount(row.lost)} lost`, tone: 'warning' };
  return { text: row.total > 0 ? `${formatCount(row.total)} changed` : 'Changed', tone: 'info' };
}

export function hasDifference(host: StateHostDiff): boolean {
  return host.areas.some((row) => row.result === 'changed' || row.result === 'unread');
}

/** Devices that break the rule first, then those with a difference, then by name. */
export function worstFirst(hosts: StateHostDiff[]): StateHostDiff[] {
  const rank = (host: StateHostDiff) => (host.reasons?.length ? 0 : hasDifference(host) ? 1 : 2);
  return [...hosts].sort((a, b) => rank(a) - rank(b) || a.hostname.localeCompare(b.hostname));
}

/** The line above a comparison: "State changed on 2 of 5 devices". */
export function differenceSummary(hosts: StateHostDiff[]): string {
  if (hosts.length === 0) return 'No device is in both captures';
  const changed = hosts.filter(hasDifference).length;
  return changed === 0
    ? `Nothing changed on ${countLabel(hosts.length, 'device', 'devices')}`
    : `State changed on ${formatCount(changed)} of ${countLabel(hosts.length, 'device', 'devices')}`;
}

export type LimitKey = Exclude<keyof StateChecks, 'enabled'>;

/** The limits, in the order the form and the deployment show them. */
export const LIMITS: { key: LimitKey; label: string; percent: boolean }[] = [
  { key: 'neighbors_lost', label: 'Routing neighbors lost', percent: false },
  { key: 'interfaces_down', label: 'Interfaces gone down', percent: false },
  { key: 'routes_lost_pct', label: 'Routes lost (%)', percent: true },
  { key: 'mac_drop_pct', label: 'MAC addresses lost (%)', percent: true },
  { key: 'arp_drop_pct', label: 'ARP entries lost (%)', percent: true },
];

/** The server's defaults (`StateRule` in netcontrol/device_state.py). */
export const DEFAULT_CHECKS: StateChecks = {
  enabled: true,
  neighbors_lost: 0,
  interfaces_down: 0,
  routes_lost_pct: 10,
  mac_drop_pct: 50,
  arp_drop_pct: 50,
};

/** The text of each limit's field; '' is "not checked". */
export type LimitDraft = Record<LimitKey, string>;

export function limitDraft(checks: StateChecks): LimitDraft {
  return Object.fromEntries(
    LIMITS.map(({ key }) => [key, checks[key] == null ? '' : String(checks[key])]),
  ) as LimitDraft;
}

/** What is wrong with one field, or undefined. */
export function limitError(text: string, percent: boolean): string | undefined {
  const value = text.trim();
  if (!value) return undefined;
  const max = percent ? 100 : 10_000;
  return /^\d+$/.test(value) && Number(value) <= max ? undefined : `Enter a whole number from 0 to ${formatCount(max)}`;
}

/** The checks a deployment is created with. */
export function checksFromDraft(enabled: boolean, draft: LimitDraft): StateChecks {
  const limits = Object.fromEntries(
    LIMITS.map(({ key }) => [key, draft[key].trim() ? Number(draft[key]) : null]),
  ) as Record<LimitKey, number | null>;
  return { enabled, ...limits };
}

/** "Routing neighbors lost: 0, Routes lost: 10%": the most a deployment may lose. */
export function limitsText(checks: StateChecks): string {
  return LIMITS.filter(({ key }) => checks[key] != null)
    .map(({ key, label, percent }) => `${label.replace(' (%)', '')}: ${checks[key]}${percent ? '%' : ''}`)
    .join(', ');
}

/** What a change made of a design check's subject, as it is named. */
export const DESIGN_OUTCOME_LABELS: Record<DesignCheckOutcome, string> = {
  newly_failed: 'Newly failed',
  not_read: 'Not read',
  already_failed: 'Failed before too',
  fixed: 'Fixed',
};

/** The counts in one sentence: what the change did to the design checks. */
export function designChecksSummary(result: DesignCheckChange): string {
  const parts = (Object.keys(DESIGN_OUTCOME_LABELS) as DesignCheckOutcome[]).map(
    (key) => `${result.counts[key]} ${DESIGN_OUTCOME_LABELS[key].toLowerCase()}`,
  );
  if (result.counts.passed !== null) parts.push(`${result.counts.passed} passed`);
  return parts.join(', ');
}
