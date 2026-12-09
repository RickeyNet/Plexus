// UI state of the AP planner: views, the click-to-pick modes, keyboard
// nudge steps, the drag payload type and default radios of a new AP.
import type { ApBand, ApRadio } from '@/api/apPlanner';
import type { GeoFloor } from '@/api/floorPlan';

import type { Point } from './planning';
import { BAND_LABELS, BANDS } from './radios';

export type PlannerView = 'pins' | 'coverage' | 'channels';

export const VIEW_OPTIONS: readonly { key: PlannerView; label: string; title: string }[] = [
  { key: 'pins', label: 'Pins', title: 'APs by status' },
  { key: 'coverage', label: 'Coverage', title: 'Estimated signal of the planned radios (needs the scale)' },
  { key: 'channels', label: 'Channels', title: 'APs colored by planned channel, with conflicts' },
];

export const BAND_OPTIONS: readonly { key: ApBand; label: string }[] = BANDS.map((b) => ({ key: b, label: BAND_LABELS[b] }));

/**
 * What a click on the plan does: nothing special (select, drag), drop a new
 * AP, place an AP from the tray, or mark the two ends of a known distance.
 */
export type PlannerMode =
  | { kind: 'idle' }
  | { kind: 'add' }
  | { kind: 'place'; apId: number }
  | { kind: 'scale'; points: Point[] };

export const IDLE: PlannerMode = { kind: 'idle' };

/** The instruction shown while a pick mode is on. */
export function modeHint(mode: PlannerMode, apName?: string): string {
  if (mode.kind === 'add') return 'Click on the plan where the new AP goes.';
  if (mode.kind === 'place') return `Click on the plan where ${apName ?? 'the AP'} goes.`;
  if (mode.kind === 'scale') {
    return mode.points.length === 0
      ? 'Click the first end of a distance you know (a wall, a corridor).'
      : 'Click the other end of that distance.';
  }
  return '';
}

/** dataTransfer type of an AP dragged from the tray onto the plan. */
export const AP_DRAG_TYPE = 'application/x-plexus-ap';

/** Arrow-key nudge of a focused AP, as a share of the image (Shift: the large step). */
export const NUDGE_STEP = 0.0025;
export const NUDGE_STEP_LARGE = 0.02;

export const ARROW_DIRECTIONS: Record<string, readonly [number, number]> = {
  ArrowLeft: [-1, 0],
  ArrowRight: [1, 0],
  ArrowUp: [0, -1],
  ArrowDown: [0, 1],
};

/** Pointer travel (px) before a press on an AP becomes a drag rather than a click. */
export const DRAG_THRESHOLD_PX = 4;

/** Radios of a new planned AP: 2.4 and 5 GHz on, automatic channels; 6 GHz off. */
export const DEFAULT_PLANNED_RADIOS: readonly ApRadio[] = [
  { band: '2.4', enabled: true, channel: null, width_mhz: 20, power_dbm: null },
  { band: '5', enabled: true, channel: null, width_mhz: 40, power_dbm: null },
  { band: '6', enabled: false, channel: null, width_mhz: null, power_dbm: null },
];

/** A positive integer id from a query parameter, else null. */
export function parseId(value: string | null | undefined): number | null {
  if (!value) return null;
  const n = Number(value);
  return Number.isInteger(n) && n > 0 ? n : null;
}

/** The floor to show: the chosen one when the site has it, else the site's first; null without floors. */
export function pickFloorId(chosen: number | null, floors: readonly Pick<GeoFloor, 'id'>[] | undefined): number | null {
  if (!floors?.length) return null;
  return chosen !== null && floors.some((f) => f.id === chosen) ? chosen : floors[0].id;
}
