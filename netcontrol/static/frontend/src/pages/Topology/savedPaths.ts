// Helpers of the saved paths of Path Mode (SavedPathsModal.tsx,
// SavedPathFormModal.tsx, TraceComparison.tsx): their words, the settings
// form and the choice of two runs to compare.

import type { PathTraceQuery } from '@/api/meraki';
import type {
  ComparedHop,
  SavedPath,
  SavedPathRun,
  SavedPathSettings,
  SavedPathStatus,
  SavedPathVerdict,
} from '@/api/savedPaths';
import { formatBackendDateTime, toDate } from '@/lib/datetime';
import type { Tone } from '@/lib/severity';
import { asUserText } from '@/lib/sourceUser';
import type { TraceLinkState, TraceUrl } from '@/lib/tracePath';

import { verdictLabel } from './pathTrace';

export const SAVED_PATH_STATUS: Record<SavedPathStatus, { label: string; tone: Tone }> = {
  unknown: { label: 'Not run yet', tone: 'neutral' },
  expected: { label: 'As expected', tone: 'success' },
  changed: { label: 'Changed', tone: 'warning' },
  error: { label: 'Error', tone: 'danger' },
};

const INTERVALS: readonly { value: number; label: string }[] = [
  { value: 300, label: 'Every 5 minutes' },
  { value: 900, label: 'Every 15 minutes' },
  { value: 3600, label: 'Every hour' },
  { value: 21_600, label: 'Every 6 hours' },
  { value: 86_400, label: 'Every day' },
  { value: 604_800, label: 'Every week' },
];

export const NAME_MAX = 120;

/** The words and colour of a run's verdict. */
export function runVerdict(verdict: SavedPathVerdict): { label: string; color: string } {
  if (verdict === '') return { label: '-', color: 'var(--text-muted)' };
  return verdict === 'not_traced' ? { label: 'Not traced', color: 'var(--text-muted)' } : verdictLabel(verdict);
}

type Flow = Pick<SavedPath, 'source' | 'destination' | 'destination_app' | 'protocol' | 'port' | 'source_user'>;

/** The traffic as typed in the Traffic box: `tcp/443`, empty for any. */
function trafficOf({ protocol, port }: { protocol: string; port?: number | null }): string {
  return protocol && port != null ? `${protocol}/${port}` : protocol;
}

/** `192.0.2.5 → 198.51.100.5, tcp/443`, with the user it is traced for. */
export function flowText(path: Flow): string {
  const ends = `${path.source} → ${path.destination_app || path.destination}`;
  return `${ends}, ${trafficOf(path) || 'any traffic'}${asUserText(path.source_user)}`;
}

/** A name to start from when a trace is saved. */
export function suggestedName(query: PathTraceQuery): string {
  const traffic = trafficOf(query);
  const ends = `${query.source} to ${query.destination_app ?? query.destination ?? ''}`;
  return `${ends}${traffic ? ` ${traffic}` : ''}`.slice(0, NAME_MAX);
}

/** The trace of a saved path, to open on the map. */
export function savedPathTrace(path: Flow): TraceUrl {
  return { src: path.source, dst: path.destination_app || path.destination, traffic: trafficOf(path) };
}

/** The user that trace is run as, for the link's history entry. */
export function savedPathLinkState(path: Flow): TraceLinkState {
  return { traceUser: path.source_user };
}

/** The form's start: the settings of `path`, or those of a new one called `name`. */
export function settingsOf(path: SavedPath | null, name = ''): SavedPathSettings {
  if (!path) return { name, scheduled: true, interval_seconds: 3600, alert_on_change: true };
  const { scheduled, interval_seconds, alert_on_change } = path;
  return { name: path.name, scheduled, interval_seconds, alert_on_change };
}

/** The intervals to choose from, `current` included when it is another one. */
export function intervalChoices(current: number): readonly { value: number; label: string }[] {
  if (INTERVALS.some((c) => c.value === current)) return INTERVALS;
  return [...INTERVALS, { value: current, label: `Every ${current} seconds` }].sort((a, b) => a.value - b.value);
}

/** When a run was made, or the past date it was traced as of. */
export function runWhen(run: Pick<SavedPathRun, 'as_of' | 'started_at'>): string {
  return run.as_of ? `As of ${formatBackendDateTime(run.as_of)}` : formatBackendDateTime(run.started_at);
}

type RunMarks = Pick<SavedPath, 'expected_run_id' | 'last_run_id'>;

/** A run in a list to choose from: when, its verdict, and whether it is the expected or the newest one. */
export function runLabel(run: SavedPathRun, path: RunMarks): string {
  const marks = [run.id === path.expected_run_id ? 'expected' : '', run.id === path.last_run_id ? 'newest' : ''].filter(Boolean);
  return `${runWhen(run)} · ${runVerdict(run.verdict).label}${marks.length ? ` (${marks.join(', ')})` : ''}`;
}

/**
 * The two runs compared until others are chosen: the expected and the newest
 * one, else the two made last, the one over older data first. Null with fewer
 * than two runs.
 */
export function defaultComparison(runs: readonly SavedPathRun[], path: RunMarks): { before: number; after: number } | null {
  const { expected_run_id: before, last_run_id: after } = path;
  const listed = (id: number | null) => runs.some((r) => r.id === id);
  if (before != null && after != null && before !== after && listed(before) && listed(after)) return { before, after };
  if (runs.length < 2) return null;
  const dataOf = (r: SavedPathRun) => toDate(r.as_of ?? r.started_at)?.getTime() ?? 0;
  const [older, newer] = [runs[1], runs[0]].sort((a, b) => dataOf(a) - dataOf(b));
  return { before: older.id, after: newer.id };
}

/** A compared hop: `core-sw1 · HQ · in Vlan10 → out Gi0/1`. */
export function comparedHopText(hop: ComparedHop): string {
  const ports = [hop.in ? `in ${hop.in}` : '', hop.out ? `out ${hop.out}` : ''].filter(Boolean).join(' → ');
  return [hop.label || 'Internet', hop.site && hop.site !== hop.label ? hop.site : '', ports].filter(Boolean).join(' · ');
}
