/**
 * Monitoring poll interval overrides of inventory groups and hosts (the
 * backend's `netcontrol.poll_schedule`): a host is polled at its own
 * interval, else its group's, else the global one in Settings > Monitoring,
 * never below the minimum interval set there.
 */
import { formatInterval } from '@/lib/datetime';

/** The minimum interval itself never goes below this. */
export const HARD_MIN_POLL_INTERVAL = 30;
/** The minimum interval when the settings carry none. */
export const DEFAULT_MIN_POLL_INTERVAL = 60;
/** The longest poll interval (one day). */
export const MAX_POLL_INTERVAL = 86400;

export type PollIntervalSource = 'host' | 'group' | 'global';

/** The form text of a stored override: '' when it inherits. */
export function pollIntervalText(seconds: number | null | undefined): string {
  return seconds ? String(seconds) : '';
}

/**
 * An override typed in a form: `value` is null (inherit) for an empty field,
 * else whole seconds within the floor and one day; `error` says what is wrong.
 */
export function parsePollInterval(
  text: string,
  floor: number = DEFAULT_MIN_POLL_INTERVAL,
): { value: number | null; error: string | null } {
  const trimmed = text.trim();
  if (!trimmed) return { value: null, error: null };
  if (!/^\d+$/.test(trimmed)) return { value: null, error: 'Enter a whole number of seconds, or leave it empty.' };
  const seconds = Number(trimmed);
  const low = Math.max(HARD_MIN_POLL_INTERVAL, floor);
  if (seconds < low) return { value: null, error: `The poll interval must be at least ${low} seconds.` };
  if (seconds > MAX_POLL_INTERVAL) {
    return { value: null, error: `The poll interval must be at most ${MAX_POLL_INTERVAL} seconds (one day).` };
  }
  return { value: seconds, error: null };
}

/**
 * The `poll_interval_seconds` a create or update sends: on a create the
 * value when one is set; on an edit only a change (undefined leaves the
 * stored value alone, null returns to the inherited interval).
 */
export function pollIntervalToSend(
  saved: number | null | undefined,
  value: number | null,
  isEdit: boolean,
): number | null | undefined {
  if (!isEdit) return value ?? undefined;
  return (saved ?? null) === value ? undefined : value;
}

const SOURCE_LABELS: Record<PollIntervalSource, string> = {
  host: 'own interval',
  group: "group's interval",
  global: 'global interval',
};

/** "every 5m (group's interval)", or '' without an interval. */
export function describePollInterval(seconds: number | null | undefined, source: string | null | undefined): string {
  if (!seconds) return '';
  const label = SOURCE_LABELS[source as PollIntervalSource];
  return label ? `every ${formatInterval(seconds)} (${label})` : `every ${formatInterval(seconds)}`;
}
