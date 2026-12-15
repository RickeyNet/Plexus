// Pure helpers of the Show Commands tab: what a run is called, what it
// covered, the body a new one sends, and the summary of a comparison.
import type {
  CommandCatalog,
  CommandRun,
  CommandRunBody,
  CompareResult,
  CompareRow,
} from '@/api/commandRuns';
import type { InventoryGroupFull } from '@/api/inventory';
import { countLabel } from '@/lib/formatCount';
import type { Tone } from '@/lib/severity';

export function runTitle(run: Pick<CommandRun, 'id' | 'name'>): string {
  return run.name || `Run #${run.id}`;
}

export function runTarget(run: Pick<CommandRun, 'group_name' | 'hosts_total'>): string {
  const devices = countLabel(run.hosts_total, 'device', 'devices');
  return run.group_name ? `${run.group_name} (${devices})` : devices;
}

/** The sets by label, then the typed commands: "Interfaces, show version". */
export function runCommands(run: Pick<CommandRun, 'sets' | 'commands'>, catalog: CommandCatalog | undefined): string {
  const labels = new Map((catalog?.sets ?? []).map((s) => [s.key, s.label]));
  return [...run.sets.map((key) => labels.get(key) ?? key), ...run.commands].join(', ');
}

/** "3 ok, 1 partly read, 1 failed, 2 skipped", without the zeros. */
export function runCounts(
  run: Pick<CommandRun, 'hosts_ok' | 'hosts_partial' | 'hosts_failed' | 'hosts_skipped'>,
): string {
  return [
    run.hosts_ok > 0 && `${run.hosts_ok} ok`,
    run.hosts_partial > 0 && `${run.hosts_partial} partly read`,
    run.hosts_failed > 0 && `${run.hosts_failed} failed`,
    run.hosts_skipped > 0 && `${run.hosts_skipped} skipped`,
  ]
    .filter(Boolean)
    .join(', ');
}

/** One command per line; blank lines dropped. */
export function typedCommands(text: string): string[] {
  return text.split('\n').map((line) => line.trim()).filter(Boolean);
}

/**
 * The target part of a new run: the group when the picked hosts are exactly
 * one group's, so the run is listed under its name, else the hosts.
 */
export function runTargetBody(
  groups: InventoryGroupFull[],
  hostIds: ReadonlySet<number>,
): Pick<CommandRunBody, 'group_id' | 'host_ids'> {
  const whole = groups.find((g) => {
    const hosts = g.hosts ?? [];
    return hosts.length > 0 && hosts.length === hostIds.size && hosts.every((h) => hostIds.has(h.id));
  });
  return whole ? { group_id: whole.id } : { host_ids: [...hostIds] };
}

/** The platforms of the picked hosts, all of them while none is picked. */
export function platformsOf(
  catalog: CommandCatalog,
  groups: InventoryGroupFull[],
  hostIds: ReadonlySet<number>,
): CommandCatalog['platforms'] {
  if (hostIds.size === 0) return catalog.platforms;
  const types = new Set(
    groups.flatMap((g) => g.hosts ?? []).filter((h) => hostIds.has(h.id)).map((h) => h.device_type),
  );
  return catalog.platforms.filter((p) => p.device_types.some((t) => types.has(t)));
}

export const COMPARE_LABEL: Record<CompareResult, { text: string; tone: Tone; title: string }> = {
  same: { text: 'Same', tone: 'neutral', title: 'Both runs read the same output' },
  changed: { text: 'Changed', tone: 'warning', title: 'The output differs between the two runs' },
  only_base: { text: 'Earlier run only', tone: 'neutral', title: 'The later run has no result for this command' },
  only_other: { text: 'Later run only', tone: 'neutral', title: 'The earlier run has no result for this command' },
  not_compared: { text: 'Not compared', tone: 'neutral', title: 'One of the two runs got no answer' },
};

export interface HostComparison {
  hostId: number;
  hostname: string;
  rows: CompareRow[];
  changed: number;
}

/** The rows by device, those with a changed output first. */
export function compareByHost(rows: CompareRow[]): HostComparison[] {
  const hosts = new Map<number, HostComparison>();
  for (const row of rows) {
    const host = hosts.get(row.host_id) ?? { hostId: row.host_id, hostname: row.hostname, rows: [], changed: 0 };
    host.rows.push(row);
    if (row.result === 'changed') host.changed += 1;
    hosts.set(row.host_id, host);
  }
  return [...hosts.values()].sort(
    (a, b) => Number(b.changed > 0) - Number(a.changed > 0) || a.hostname.localeCompare(b.hostname),
  );
}
