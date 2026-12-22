// The map's state in its URL: `?group=<id>&layout=<mode>&overlay=util,stp,status&host=<id>`.
// A value that is not one of these reads as unset, so a stale or hand-typed
// link opens the default map instead of an error.

import type { TopologyViewState } from '@/api/topology';
import { LAYOUT_OPTIONS, type LayoutMode, type Overlays } from './toolbarModel';

export const GROUP_PARAM = 'group';
export const LAYOUT_PARAM = 'layout';
export const OVERLAY_PARAM = 'overlay';
export const HOST_PARAM = 'host';
export const NEIGHBORS_PARAM = 'neighbors';

const DEFAULT_LAYOUT: LayoutMode = 'tidy';
const OVERLAY_NAMES = ['util', 'stp', 'status'] as const;

/** The inventory group id of `?group=`, or '' (all groups) when absent or not a whole number. */
export function readGroup(params: URLSearchParams): string {
  const v = params.get(GROUP_PARAM);
  return v && /^[1-9]\d{0,9}$/.test(v) ? v : '';
}

/** The layout of `?layout=`; an unknown name is the default tidy tree. */
export function readLayout(params: URLSearchParams): LayoutMode {
  const v = params.get(LAYOUT_PARAM);
  return LAYOUT_OPTIONS.find((o) => o.value === v)?.value ?? DEFAULT_LAYOUT;
}

/** The overlays of `?overlay=` (a comma list); unknown names are ignored. */
export function readOverlays(params: URLSearchParams): Overlays {
  const names = new Set((params.get(OVERLAY_PARAM) ?? '').split(','));
  return { util: names.has('util'), stp: names.has('stp'), status: names.has('status') };
}

/** The device of `?host=` (the map's node id), or null when absent or not a device id. */
export function readFocus(params: URLSearchParams): number | null {
  const v = params.get(HOST_PARAM);
  return v && /^[1-9]\d{0,9}$/.test(v) ? Number(v) : null;
}

/** Whether `?neighbors=1` asks for the focused device to be shown with the devices linked to it. */
export function readNeighbors(params: URLSearchParams): boolean {
  return params.get(NEIGHBORS_PARAM) === '1';
}

/**
 * The map nodes linked to `id` by an edge drawn on this map (so only what the
 * account can see), without `id` itself, in first-seen order.
 */
export function neighborIds(
  edges: readonly { from: number | string; to: number | string }[],
  id: number | string,
): (number | string)[] {
  const out = new Set<number | string>();
  for (const e of edges) {
    if (e.from === id && e.to !== id) out.add(e.to);
    else if (e.to === id && e.from !== id) out.add(e.from);
  }
  return [...out];
}

/** What a `?host=<id>&neighbors=1` link does once the map is drawn. */
export type FocusPlan =
  | { kind: 'missing'; notice: string }
  | { kind: 'focus'; lit: (number | string)[]; banner: string | null; notice: string | null };

/**
 * The plan for a focus link: a device that is not drawn is reported; a device
 * asked for with its neighbors lights it and the neighbors drawn on this map
 * (`isDrawn` tells which nodes are), with its own banner wording.
 */
export function focusPlan(
  edges: readonly { from: number | string; to: number | string }[],
  isDrawn: (id: number | string) => boolean,
  target: number,
  label: string,
  withNeighbors: boolean,
): FocusPlan {
  if (!isDrawn(target)) return { kind: 'missing', notice: 'That device is not on the map with the current filters' };
  if (!withNeighbors) return { kind: 'focus', lit: [], banner: null, notice: null };
  const near = neighborIds(edges, target).filter(isDrawn);
  return {
    kind: 'focus',
    lit: [target, ...near],
    banner: `${label} and ${near.length} linked device${near.length === 1 ? '' : 's'} highlighted. Click one to see its details.`,
    notice: near.length ? null : 'No neighbors of that device are on the map',
  };
}

/** The parameter changes that make the URL say this view (null drops one: the defaults are not written). */
export function viewParams(group: string, layout: LayoutMode, overlays: Overlays): Record<string, string | null> {
  const on = OVERLAY_NAMES.filter((n) => overlays[n]);
  return {
    [GROUP_PARAM]: group || null,
    [LAYOUT_PARAM]: layout === DEFAULT_LAYOUT ? null : layout,
    [OVERLAY_PARAM]: on.length ? on.join(',') : null,
  };
}

/**
 * Whether a group the URL names may be used: any group while the list is not
 * known (`undefined` loading, `null` failed to load), else only one of the
 * groups this account can see.
 */
export function groupIsKnown(group: string, visibleIds: readonly (number | string)[] | null | undefined): boolean {
  if (!group || !visibleIds) return true;
  return visibleIds.some((id) => String(id) === group);
}

/** The state a saved view keeps for the map's current group, layout and overlays. */
export function viewState(group: string, layout: LayoutMode, overlays: Overlays): TopologyViewState {
  return { group: group || undefined, layout, overlay: OVERLAY_NAMES.filter((n) => overlays[n]) };
}

/** A saved view read back as the map's settings; anything unknown falls to the defaults. */
export function readViewState(state: TopologyViewState): { group: string; layout: LayoutMode; overlays: Overlays } {
  const group = state.group && /^[1-9]\d{0,9}$/.test(state.group) ? state.group : '';
  const layout = LAYOUT_OPTIONS.find((o) => o.value === state.layout)?.value ?? DEFAULT_LAYOUT;
  const names = new Set(state.overlay ?? []);
  return { group, layout, overlays: { util: names.has('util'), stp: names.has('stp'), status: names.has('status') } };
}

/** The saved view that says exactly this map state, if any (the picked one when several do). */
export function matchingView<T extends { id?: number | string; state: TopologyViewState }>(
  views: readonly T[],
  group: string,
  layout: LayoutMode,
  overlays: Overlays,
  pickedId?: number | string | null,
): T | undefined {
  const now = JSON.stringify(readViewState(viewState(group, layout, overlays)));
  const same = (v: T) => JSON.stringify(readViewState(v.state)) === now;
  // Views with identical settings: the one the user picked wins over the first.
  const picked = pickedId == null ? undefined : views.find((v) => v.id === pickedId && same(v));
  return picked ?? views.find(same);
}
