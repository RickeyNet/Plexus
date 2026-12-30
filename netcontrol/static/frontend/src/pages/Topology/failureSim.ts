// The failure simulation of the map: what is picked to fail, the link that
// holds it (`?fail=device:12,link:<id>,site:3`), how each saved path of the
// result is grouped (lost, changed, undecided), what the map draws for it and
// the file a result is downloaded as. Pure: no React, no requests.

import type { FailureImpact, FailurePicks, ImpactPath } from '@/api/failure';
import { toCsv, type CsvCell } from '@/lib/csv';
import { formatBackendDateTime, formatRelativeTime } from '@/lib/datetime';
import type { Tone } from '@/lib/severity';

export const FAIL_PARAM = 'fail';
/** How many picks are failed together at most (the server's limit). */
export const MAX_PICKS = 4;
/** At and below this width the result is a list of cards, not a table. */
export const NARROW_QUERY = '(max-width: 640px)';

export type PickKind = 'device' | 'link' | 'site' | 'circuit';
const KINDS: readonly PickKind[] = ['device', 'link', 'site', 'circuit'];

/** One thing picked to fail; `id` is the map's node or link id, or the id of a site or circuit, as text. */
export interface FailurePick {
  kind: PickKind;
  id: string;
}

/** What a pick is called on screen; `names` are those of the map, the sites and the circuits. */
export interface PickNames {
  nodes: readonly { id: number | string; label: string }[];
  edges: readonly { id: number | string; from: number | string; to: number | string }[];
  sites: readonly { id: number; name: string }[];
  circuits: readonly { id: number; cid: string }[];
}

/** "Core 01", "Core 01 to Dist 01", a site's name, a circuit's id; the bare id for one that is not known here. */
export function pickLabel(pick: FailurePick, names: PickNames): string {
  const node = (id: number | string) => names.nodes.find((n) => String(n.id) === String(id))?.label ?? String(id);
  if (pick.kind === 'device') return node(pick.id);
  if (pick.kind === 'link') {
    const edge = names.edges.find((e) => String(e.id) === pick.id);
    return edge ? `${node(edge.from)} to ${node(edge.to)}` : pick.id;
  }
  if (pick.kind === 'site') return names.sites.find((s) => String(s.id) === pick.id)?.name ?? `Site ${pick.id}`;
  return names.circuits.find((c) => String(c.id) === pick.id)?.cid ?? `Circuit ${pick.id}`;
}

export function pickKey(pick: FailurePick): string {
  return `${pick.kind}:${pick.id}`;
}

export function samePicks(a: readonly FailurePick[], b: readonly FailurePick[]): boolean {
  const keys = new Set(a.map(pickKey));
  return a.length === b.length && b.every((pick) => keys.has(pickKey(pick)));
}

/**
 * `picks` with `pick` added, or taken out when it is in already. A fifth pick
 * is refused: `note` says so and the picks stay as they are.
 */
export function togglePick(picks: readonly FailurePick[], pick: FailurePick): { picks: FailurePick[]; note: string } {
  const key = pickKey(pick);
  if (picks.some((p) => pickKey(p) === key)) return { picks: picks.filter((p) => pickKey(p) !== key), note: '' };
  if (picks.length >= MAX_PICKS) {
    return { picks: [...picks], note: `At most ${MAX_PICKS} can be failed together. Remove one to pick another.` };
  }
  return { picks: [...picks, pick], note: '' };
}

/**
 * The picks of `?fail=`. Anything that is not a pick (an unknown kind, a site
 * that is not a number, a repeat, a fifth) is dropped, so a stale or
 * hand-typed link opens what it can instead of an error.
 */
export function readFailure(params: URLSearchParams): FailurePick[] {
  const picks: FailurePick[] = [];
  for (const part of (params.get(FAIL_PARAM) ?? '').split(',')) {
    const at = part.indexOf(':');
    const kind = part.slice(0, at) as PickKind;
    if (at < 1 || !KINDS.includes(kind)) continue;
    let id: string;
    try {
      id = decodeURIComponent(part.slice(at + 1)).trim();
    } catch {
      continue;
    }
    if (!id || id.length > 600) continue;
    if ((kind === 'site' || kind === 'circuit') && !/^[1-9]\d{0,9}$/.test(id)) continue;
    const pick = { kind, id };
    if (picks.length < MAX_PICKS && !picks.some((p) => pickKey(p) === pickKey(pick))) picks.push(pick);
  }
  return picks;
}

/** The value of `?fail=` for `picks`; null (no parameter) for none. */
export function failureParam(picks: readonly FailurePick[]): string | null {
  return picks.length ? picks.map((p) => `${p.kind}:${encodeURIComponent(p.id)}`).join(',') : null;
}

/** The link that opens the map on the result of `picks`, from the page's own address `href`. */
export function shareLink(href: string, picks: readonly FailurePick[]): string {
  const url = new URL(href);
  const value = failureParam(picks);
  if (value) url.searchParams.set(FAIL_PARAM, value);
  else url.searchParams.delete(FAIL_PARAM);
  return url.toString();
}

/** The picks as the server takes them; null for none. */
export function toRequest(picks: readonly FailurePick[]): FailurePicks | null {
  if (!picks.length) return null;
  const of = (kind: PickKind) => picks.filter((p) => p.kind === kind).map((p) => p.id);
  return { devices: of('device'), links: of('link'), sites: of('site').map(Number), circuits: of('circuit').map(Number) };
}

// ── The saved paths of a result ──────────────────────────────────────────────

/**
 * How a saved path the failure affects is shown. `lost`: the traffic no
 * longer passes (nowhere to go, or a rule blocks it on the new path).
 * `changed`: it takes another path, in full or in part. `undecided`: Plexus
 * cannot show a path and cannot show there is none, or the path was not
 * checked. `ended`: its own end is what was failed.
 */
export type PathGroup = 'lost' | 'undecided' | 'changed' | 'ended';

export const GROUP_ORDER: readonly PathGroup[] = ['lost', 'undecided', 'changed', 'ended'];

export const GROUPS: Record<PathGroup, { label: string; tone: Tone; legend: string }> = {
  lost: { label: 'Lost', tone: 'danger', legend: 'the path it takes now' },
  undecided: { label: 'Undecided', tone: 'warning', legend: 'the path it takes now' },
  changed: { label: 'Changed', tone: 'info', legend: 'the path it would take' },
  ended: { label: 'Ends at what was failed', tone: 'neutral', legend: '' },
};

export function pathGroup(path: Pick<ImpactPath, 'after' | 'checked'>): PathGroup {
  if (!path.checked || path.after === 'unknown') return 'undecided';
  if (path.after === 'lost' || path.after === 'blocked') return 'lost';
  if (path.after === 'ends_at_failed') return 'ended';
  return 'changed';
}

/** The affected paths, worst first: lost, undecided, changed, then those that end at what was failed. */
export function sortedPaths(paths: readonly ImpactPath[]): ImpactPath[] {
  const rank = (p: ImpactPath) => GROUP_ORDER.indexOf(pathGroup(p));
  return [...paths].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name) || a.id - b.id);
}

export function groupCounts(paths: readonly ImpactPath[]): Record<PathGroup, number> {
  const counts: Record<PathGroup, number> = { lost: 0, undecided: 0, changed: 0, ended: 0 };
  for (const path of paths) counts[pathGroup(path)] += 1;
  return counts;
}

/** "192.0.2.10 to 198.51.100.20 (tcp/443)". */
export function flowText(path: Pick<ImpactPath, 'source' | 'destination' | 'protocol' | 'port'>): string {
  const traffic = path.protocol ? `${path.protocol}${path.port != null ? `/${path.port}` : ''}` : '';
  return `${path.source} to ${path.destination}${traffic ? ` (${traffic})` : ''}`;
}

// ── On the map ───────────────────────────────────────────────────────────────

/** How a device or link of the map is drawn for a result; `was` is the present path of a selected changed path. */
export type MapMark = 'lost' | 'undecided' | 'changed' | 'was';
const MARK_RANK: Record<MapMark, number> = { lost: 3, undecided: 2, changed: 1, was: 0 };

/** What the map draws for a result; ids are text, as in a pick. */
export interface FailureMarks {
  /** The devices and links that are failed (down). */
  failedNodes: Set<string>;
  failedEdges: Set<string>;
  /** The devices no link joins to the rest any longer. */
  cutOff: Set<string>;
  nodes: Map<string, MapMark>;
  edges: Map<string, MapMark>;
}

function mark(into: Map<string, MapMark>, ids: readonly (number | string)[] | undefined, as: MapMark) {
  for (const id of ids ?? []) {
    const key = String(id);
    const had = into.get(key);
    if (had === undefined || MARK_RANK[as] > MARK_RANK[had]) into.set(key, as);
  }
}

/**
 * The marks of `report` for the failure set `picks`: what is failed, what is
 * cut off, and the saved paths. A lost or undecided path is drawn where it
 * runs now, a changed one where it would run. Where paths share a device or
 * link the worst wins: lost, then undecided, then changed. With `selected`
 * (a saved path id) only that path is drawn, a changed one with the path it
 * takes now as well.
 */
export function failureMarks(
  report: FailureImpact | null | undefined,
  picks: readonly FailurePick[],
  selected: number | null = null,
): FailureMarks {
  const marks: FailureMarks = { failedNodes: new Set(), failedEdges: new Set(), cutOff: new Set(), nodes: new Map(), edges: new Map() };
  for (const pick of picks) {
    if (pick.kind === 'device') marks.failedNodes.add(pick.id);
    if (pick.kind === 'link') marks.failedEdges.add(pick.id);
  }
  if (!report) return marks;
  for (const element of report.failed) {
    if (element.kind === 'device' && element.node != null) marks.failedNodes.add(String(element.node));
    if (element.kind === 'link' && element.edge != null) marks.failedEdges.add(String(element.edge));
  }
  for (const device of report.devices) {
    if (device.after === 'down') marks.failedNodes.add(String(device.node));
    else marks.cutOff.add(String(device.node));
  }
  for (const path of report.saved_paths.affected) {
    if (!path.map || (selected !== null && path.id !== selected)) continue;
    const group = pathGroup(path);
    if (group === 'ended') continue;
    const drawn = group === 'changed' ? path.map.simulated : path.map.present;
    if (group === 'changed' && selected !== null) {
      mark(marks.nodes, path.map.present.nodes, 'was');
      mark(marks.edges, path.map.present.edges, 'was');
    }
    mark(marks.nodes, drawn.nodes, group);
    mark(marks.edges, drawn.edges, group);
  }
  return marks;
}

/** Whether a result has anything to draw. */
export function hasMarks(marks: FailureMarks): boolean {
  return marks.failedNodes.size + marks.failedEdges.size + marks.cutOff.size + marks.nodes.size + marks.edges.size > 0;
}

// ── How old the data is ──────────────────────────────────────────────────────

/**
 * What a result says about the age of the data it rests on. `oldest` is when
 * the oldest route, configuration or routing state used was collected, `now`
 * a time in milliseconds.
 */
export function dataAge(oldest: string | null | undefined, now: number): string {
  if (!oldest) {
    return 'No collection date is known for the data this rests on. Collect the devices again to be sure it is current.';
  }
  return `The oldest data this rests on was collected ${formatRelativeTime(oldest, now)} (${formatBackendDateTime(oldest)}). A change on the network since then is not in it.`;
}

// ── The download ─────────────────────────────────────────────────────────────

export const SIMULATION_LINE = 'This is a simulation from collected data. Nothing was failed or changed on the network.';

/** A result as a spreadsheet: what it is, what was failed, then one row per path, service, site and device. */
export function impactCsv(report: FailureImpact, link: string, now: number): string {
  const rows: CsvCell[][] = [
    ['Kind', 'Name', 'Detail', 'Before', 'After', 'Result', 'Why'],
    ['Simulation', SIMULATION_LINE, dataAge(report.oldest_capture, now), '', '', '', ''],
    ['Link', link, '', '', '', '', ''],
  ];
  for (const element of report.failed) {
    rows.push(['Failed', element.label, (element.parts ?? []).join('; '), '', '', element.kind, '']);
  }
  for (const path of sortedPaths(report.saved_paths.affected)) {
    const group = GROUPS[pathGroup(path)].label;
    rows.push(['Saved path', path.name, flowText(path), path.before ?? '', path.label, group, path.summary]);
  }
  for (const service of report.services) {
    rows.push(['Service', service.name, '', service.before, service.after, '', service.summary]);
  }
  for (const site of report.sites) {
    const down = `${site.after.devices_down} of ${site.devices} devices down`;
    rows.push(['Site', site.name, down, site.before.state, site.after.state, '', '']);
  }
  for (const device of report.devices) {
    rows.push(['Device', device.label, '', device.before, device.after, '', device.reason]);
  }
  for (const text of [...report.left_out, ...report.notes]) rows.push(['Note', text, '', '', '', '', '']);
  return toCsv(rows);
}

/** "failure-simulation-2026-12-30.csv" for the day of `now`. */
export function impactFileName(now: number): string {
  return `failure-simulation-${new Date(now).toISOString().slice(0, 10)}.csv`;
}

/** The verdict of a path's trace now, in words: "Allowed", "Not checked" for none. */
export function beforeText(before: string | null | undefined): string {
  if (!before) return 'Not checked';
  const text = before.replace(/_/g, ' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}
