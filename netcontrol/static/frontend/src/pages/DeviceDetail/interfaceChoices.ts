/**
 * Helpers of the device page's "Polling choices" card: an interface's type
 * label, why it is left out, and the bandwidth text typed into a row.
 */
import type { InterfaceChoice } from '@/api/monitoring';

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
  return 'Left out';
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
