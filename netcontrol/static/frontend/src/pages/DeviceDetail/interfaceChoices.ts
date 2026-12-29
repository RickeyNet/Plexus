/**
 * The polling choices of the device page's interface tables: an interface's type
 * label, why it is left out, the bandwidth text typed into a row, and the rows
 * the tables list.
 */
import type { InterfaceChoice } from '@/api/monitoring';

import type { InterfaceRow } from './interfaceTable';

/** "ethernetCsmacd (6)", or the number alone; '' when the type is unknown. */
export function typeLabel(ifType: number | null | undefined, names: Record<string, string> = {}): string {
  if (ifType == null) return '';
  const name = names[String(ifType)];
  return name ? `${name} (${ifType})` : String(ifType);
}

/** The monitored state of a row as a sentence part. */
export function monitoredText(row: InterfaceChoice): string {
  if (row.monitored === null) return 'Not reported now';
  if (row.monitored) return 'Monitored';
  if (row.skip_reason === 'type') return 'Left out by type rule';
  if (row.skip_reason === 'name') return 'Left out by name rule';
  if (row.skip_reason === 'setting') return 'Left out by its own choice';
  return 'Left out';
}

/** What a saved choice that the last poll did not use yet will do; '' when none waits. */
export function pendingText(row: InterfaceChoice): string {
  if (row.monitored === true && row.setting_monitored === false) return 'Left out from the next poll';
  if (row.monitored !== false) return '';
  if (row.setting_monitored === true) return 'Monitored from the next poll';
  if (row.setting_monitored === null && row.skip_reason === 'setting') return 'Follows the rules from the next poll';
  return '';
}

/** A row of the interface tables: its figures and its polling choice. */
export interface ListedInterface extends InterfaceRow {
  alias?: string;
  alias_read?: boolean;
  if_type?: number | null;
  choice?: InterfaceChoice;
  /** Why the row has no figures (left out, or not reported now); unset for a monitored one. */
  off?: string;
}

/**
 * The polled rows, each with its choice, then the interfaces only the choices
 * know: those left out and saved choices for ones the device no longer reports.
 * An interface the latest poll (`polled`) does not list and the choices do not
 * call monitored keeps no figures, so an older sample is never shown as current.
 */
export function withChoices<T extends ListedInterface>(
  rows: readonly T[],
  choices: readonly InterfaceChoice[],
  polled: ReadonlySet<string>,
): (T | ListedInterface)[] {
  const byName = new Map(choices.map((c) => [c.name, c]));
  const offText = (c: InterfaceChoice) => (c.monitored === true || polled.has(c.name) ? undefined : monitoredText(c));
  const bare = (c: InterfaceChoice, if_index: number, off: string | undefined): ListedInterface => ({
    if_index,
    name: c.name,
    alias: c.alias,
    if_type: c.if_type,
    status: off ? '' : c.status || 'unknown',
    speed_mbps: off ? 0 : (c.speed_mbps ?? 0),
    in_rate_bps: null,
    out_rate_bps: null,
    utilization_pct: null,
    choice: c,
    off,
  });
  const listed = rows.map((row): T | ListedInterface => {
    const choice = byName.get(row.name);
    if (!choice) return row;
    const off = offText(choice);
    if (!off) return { ...row, choice };
    const empty = bare(choice, row.if_index, off);
    return { ...empty, alias: empty.alias || row.alias, alias_read: row.alias_read, if_type: empty.if_type ?? row.if_type };
  });
  const names = new Set(rows.map((r) => r.name));
  choices.forEach((c, at) => {
    // A choice without an index gets a negative one: unique, and no trend is read for it.
    if (!names.has(c.name)) listed.push(bare(c, c.if_index ?? -(at + 1), offText(c)));
  });
  return listed;
}

export type MonitoredChoice = 'rules' | 'always' | 'never';

export function choiceOf(value: boolean | null): MonitoredChoice {
  return value === null ? 'rules' : value ? 'always' : 'never';
}

export function choiceValue(choice: MonitoredChoice): boolean | null {
  return choice === 'rules' ? null : choice === 'always';
}

/**
 * A bandwidth typed in Mbit/s: null when empty, the number when above 0,
 * and undefined when it is not a valid bandwidth.
 */
export function parseBandwidth(text: string): number | null | undefined {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) && n > 0 && n <= 10_000_000 ? n : undefined;
}
