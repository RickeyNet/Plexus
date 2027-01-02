/**
 * Pure helpers of the Virtualization page's health columns: the words and
 * tone of a state, the load of a host, cluster, datastore or virtual machine
 * as short texts, and the search of the Hosts and Datastores tabs
 * (docs/virtualization.md, "State, load and alerts on this page").
 */
import type { HealthLoad, VirtualizationHealth } from '@/api/virtualization';
import { formatBytesValue } from '@/lib/chartFormat';
import type { Tone } from '@/lib/severity';
import { formatMemory } from '@/lib/virtualization';

/** At this width and under, the lists stack each record's health under its name. */
export const PHONE_QUERY = '(max-width: 640px)';

/** Shown for a record no source reports. */
export const NOT_MONITORED = 'Not monitored';
export const NOT_MONITORED_WHY =
  'No source reports this record: it was typed by hand, or it comes from a cloud account. It works as before, without a state.';

const STATE_LABELS: Record<string, string> = { up: 'Up', degraded: 'Degraded', down: 'Down', unknown: 'Unknown' };
const STATE_TONES: Record<string, Tone> = { up: 'success', degraded: 'warning', down: 'danger', unknown: 'neutral' };

export function healthStateLabel(state: string): string {
  return STATE_LABELS[state] ?? STATE_LABELS.unknown;
}

export function healthStateTone(state: string): Tone {
  return STATE_TONES[state] ?? 'neutral';
}

/** "VMware vSphere" or "Microsoft Hyper-V". */
export function healthProviderLabel(provider: string): string {
  return provider === 'hyperv' ? 'Microsoft Hyper-V' : provider === 'vsphere' ? 'VMware vSphere' : provider;
}

function percent(value: number): string {
  return `${Math.round(value)}%`;
}

const LOAD_TEXT: { key: keyof HealthLoad; text: (value: number, load: HealthLoad) => string }[] = [
  { key: 'cpu_pct', text: (v) => `CPU ${percent(v)}` },
  { key: 'cpu_mhz', text: (v) => `CPU ${Math.round(v).toLocaleString()} MHz` },
  { key: 'memory_pct', text: (v) => `Memory ${percent(v)}` },
  { key: 'memory_mb', text: (v) => `Memory ${formatMemory(Math.round(v))}` },
  { key: 'storage_pct', text: (v) => `Storage ${percent(v)}` },
  { key: 'storage_bytes', text: (v, load) => load.capacity_bytes == null ? `Storage ${formatBytesValue(v)}` : `${formatBytesValue(v)} used` },
  {
    key: 'free_bytes',
    text: (v, load) =>
      load.capacity_bytes == null ? `${formatBytesValue(v)} free` : `${formatBytesValue(v)} free of ${formatBytesValue(load.capacity_bytes)}`,
  },
  { key: 'running_machines', text: (v) => `${Math.round(v).toLocaleString()} running` },
];

/**
 * The values the last collection read, in a fixed order: "CPU 42%",
 * "Memory 61%", "Storage 70%". A value that was not read is left out (a gap,
 * never a zero); an empty list means nothing was read.
 */
export function healthLoadParts(load: HealthLoad | undefined): string[] {
  if (!load) return [];
  const parts = LOAD_TEXT.flatMap(({ key, text }) => {
    const value = load[key];
    return typeof value === 'number' && Number.isFinite(value) ? [text(value, load)] : [];
  });
  if ('storage_bytes' in load && load.free_bytes == null && load.capacity_bytes != null) {
    parts.push(`${formatBytesValue(load.capacity_bytes)} capacity`);
  }
  return parts;
}

/** The highest share (CPU, memory, storage) of a load, for its tone; null when none was read. */
export function healthPeakShare(load: HealthLoad | undefined): number | null {
  const shares = [load?.cpu_pct, load?.memory_pct, load?.storage_pct].filter((v): v is number => typeof v === 'number');
  return shares.length ? Math.max(...shares) : null;
}

/** "3 open alerts", "1 open alert". */
export function healthAlertsLabel(count: number): string {
  return `${count.toLocaleString()} open alert${count === 1 ? '' : 's'}`;
}

/** Whether `needle` (lower case) is in the entity's name, source, cluster or state. */
export function matchesHealthSearch(h: VirtualizationHealth, needle: string): boolean {
  return !needle || [h.name, h.source, h.cluster, h.host, healthStateLabel(h.state), h.raw_status].some((v) => v?.toLowerCase().includes(needle));
}

const STATE_ORDER: Record<string, number> = { down: 0, degraded: 1, up: 2, unknown: 3 };

/** Down first, then degraded, up and unknown; by name within a state. */
export function byHealthState(a: VirtualizationHealth, b: VirtualizationHealth): number {
  return (STATE_ORDER[a.state] ?? 3) - (STATE_ORDER[b.state] ?? 3) || a.name.localeCompare(b.name);
}
