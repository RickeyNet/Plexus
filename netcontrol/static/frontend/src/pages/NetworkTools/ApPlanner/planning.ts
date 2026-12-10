// Coverage and channel planning of the AP planner: a log-distance signal
// model, channel spans with the standard bonding blocks, co-channel conflict
// detection, the floor scale and the coverage grid. Estimates for planning,
// not a site survey. Pure functions; the components import them.
import type { ApBand, ApPlacement, ApRadio } from '@/api/apPlanner';
import type { GeoFloor } from '@/api/floorPlan';
import { mixColors, withAlpha } from '@/lib/themeColors';

import { radioFor } from './radios';

// ── Signal model ────────────────────────────────────────────────────────────

/** Antenna gain used when nothing better is known (dBi). */
export const DEFAULT_GAIN_DBI = 4;

/** Transmit power assumed for a radio whose planned and observed power are unknown (dBm). */
export const DEFAULT_TX_DBM = 15;

/** Two APs on overlapping channels that hear each other above this interfere. */
export const CONFLICT_THRESHOLD_DBM = -82;

export type EnvironmentKey = 'open' | 'office' | 'dense';

/** Path-loss exponent per environment: open space, an office, dense walls. */
export const ENVIRONMENTS: Record<EnvironmentKey, { label: string; n: number }> = {
  open: { label: 'Open', n: 2.5 },
  office: { label: 'Office', n: 3.0 },
  dense: { label: 'Dense', n: 3.5 },
};

/** Frequency the model uses for a band when the radio has no channel (MHz). */
export const BAND_DEFAULT_MHZ: Record<ApBand, number> = { '2.4': 2437, '5': 5500, '6': 6500 };

/** Free-space path loss at 1 m (dB): 20·log10(f MHz) - 27.55. */
export function pathLoss1m(fMHz: number): number {
  return 20 * Math.log10(fMHz) - 27.55;
}

export interface LinkModel {
  txDbm: number;
  fMHz: number;
  /** Path-loss exponent. */
  n: number;
  gainDbi?: number;
}

/** Received signal at `meters` from the AP (distances under 1 m count as 1 m), dBm. */
export function rssiAt(meters: number, { txDbm, fMHz, n, gainDbi = DEFAULT_GAIN_DBI }: LinkModel): number {
  const d = Math.max(meters, 1);
  return txDbm + gainDbi - pathLoss1m(fMHz) - 10 * n * Math.log10(d);
}

/** Distance (m) at which the signal falls to `thresholdDbm`; 0 when it is below that even at 1 m. */
export function coverageRadiusM(thresholdDbm: number, model: LinkModel): number {
  const atOneMeter = rssiAt(1, model);
  if (atOneMeter < thresholdDbm) return 0;
  return 10 ** ((atOneMeter - thresholdDbm) / (10 * model.n));
}

// ── Channels ────────────────────────────────────────────────────────────────

/** Center frequency of a 20 MHz channel (MHz). */
export function channelCenterMHz(band: ApBand, channel: number): number {
  if (band === '2.4') return channel === 14 ? 2484 : 2407 + 5 * channel;
  if (band === '5') return 5000 + 5 * channel;
  return 5950 + 5 * channel;
}

/** The frequency range a radio occupies. */
export interface ChannelSpan {
  lo: number;
  hi: number;
  /** The width the span was built with (narrower than asked when the channel has no block that wide). */
  width: number;
}

// 5 GHz bonding blocks (first and last 20 MHz channel). 40 MHz blocks are
// the halves of the 80 MHz ones.
const BLOCKS_5_80: readonly [number, number][] = [
  [36, 48], [52, 64], [100, 112], [116, 128], [132, 144], [149, 161], [165, 177],
];
const BLOCKS_5_160: readonly [number, number][] = [[36, 64], [100, 128], [149, 177]];

function block5(channel: number, width: number): [number, number] | null {
  if (width === 160) return BLOCKS_5_160.find(([a, b]) => channel >= a && channel <= b) ?? null;
  const block80 = BLOCKS_5_80.find(([a, b]) => channel >= a && channel <= b);
  if (!block80) return null;
  if (width === 80) return block80;
  const [first] = block80;
  return channel < first + 8 ? [first, first + 4] : [first + 8, first + 12];
}

const LAST_6GHZ_CHANNEL = 233;

function block6(channel: number, width: number): [number, number] | null {
  const group = width / 20;
  const index = (channel - 1) / 4;
  if (!Number.isInteger(index)) return null;
  const start = Math.floor(index / group) * group;
  const first = 1 + 4 * start;
  const last = first + 4 * (group - 1);
  return last <= LAST_6GHZ_CHANNEL ? [first, last] : null;
}

function spanOfBlock(band: ApBand, first: number, last: number, width: number): ChannelSpan {
  return { lo: channelCenterMHz(band, first) - 10, hi: channelCenterMHz(band, last) + 10, width };
}

/**
 * The frequencies a radio on `channel` at `widthMhz` occupies. 2.4 GHz at
 * 40 MHz bonds upward from channels 1-7 and downward from 8-13 (14 is 20 MHz
 * only); 5 GHz uses the standard bonding blocks (80: 36-48, 52-64, 100-112,
 * 116-128, 132-144, 149-161, 165-177; 160: 36-64, 100-128, 149-177); 6 GHz
 * blocks are aligned from channel 1 in groups of 2, 4 or 8 channels. A
 * channel with no block of the width asked falls back to the next narrower.
 */
export function channelSpan(band: ApBand, channel: number, widthMhz: number | null | undefined): ChannelSpan {
  let width = widthMhz && widthMhz > 20 ? widthMhz : 20;
  const center = channelCenterMHz(band, channel);
  if (band === '2.4') {
    if (width >= 40 && channel !== 14) {
      return channel <= 7
        ? { lo: center - 10, hi: center + 30, width: 40 }
        : { lo: center - 30, hi: center + 10, width: 40 };
    }
    return { lo: center - 10, hi: center + 10, width: 20 };
  }
  while (width > 20) {
    const block = band === '5' ? block5(channel, width) : block6(channel, width);
    if (block) return spanOfBlock(band, block[0], block[1], width);
    width /= 2;
  }
  return { lo: center - 10, hi: center + 10, width: 20 };
}

/** True when two spans share any frequency (touching edges do not). */
export function spansOverlap(a: ChannelSpan, b: ChannelSpan): boolean {
  return a.lo < b.hi && b.lo < a.hi;
}

// ── Scale ───────────────────────────────────────────────────────────────────

export interface Point {
  /** 0..1 of the image width. */
  x: number;
  /** 0..1 of the image height. */
  y: number;
}

export interface ImageSize {
  width: number;
  height: number;
}

/** Real size of the floor drawing in meters. */
export interface FloorScale {
  widthM: number;
  heightM: number;
}

/**
 * The floor's scale: its stored width (and height, else the width times the
 * image's aspect ratio); null when no width is set or the height cannot be told.
 */
export function floorScale(
  floor: Pick<GeoFloor, 'width_m' | 'height_m'> | null | undefined,
  natural: ImageSize | null,
): FloorScale | null {
  const widthM = floor?.width_m;
  if (!widthM || !(widthM > 0)) return null;
  if (floor?.height_m && floor.height_m > 0) return { widthM, heightM: floor.height_m };
  if (!natural || natural.width <= 0) return null;
  return { widthM, heightM: (widthM * natural.height) / natural.width };
}

/** Meters per pixel of the image at its natural size. */
export function metersPerPixel(widthM: number, naturalWidth: number): number {
  return naturalWidth > 0 ? widthM / naturalWidth : 0;
}

/**
 * The floor's real size from two points on the image `distanceM` meters
 * apart, measured at the image's natural size; null when the points are
 * (nearly) the same or the distance is not positive.
 */
export function scaleFromPoints(
  a: Point,
  b: Point,
  natural: ImageSize,
  distanceM: number,
): { width_m: number; height_m: number } | null {
  const px = Math.hypot((b.x - a.x) * natural.width, (b.y - a.y) * natural.height);
  if (!(px >= 1) || !(distanceM > 0)) return null;
  const mpp = distanceM / px;
  const round = (v: number) => Math.round(v * 100) / 100;
  return { width_m: round(natural.width * mpp), height_m: round(natural.height * mpp) };
}

/** Distance in meters between two points of the drawing. */
export function distanceM(a: Point, b: Point, scale: FloorScale): number {
  return Math.hypot((a.x - b.x) * scale.widthM, (a.y - b.y) * scale.heightM);
}

// ── Emitters, coverage and conflicts ────────────────────────────────────────

/** A placed AP whose planned radio for the band is on. */
export interface Emitter {
  ap: ApPlacement;
  x: number;
  y: number;
  radio: ApRadio;
  txDbm: number;
  fMHz: number;
}

/**
 * The placed APs transmitting on `band` by their planned radios, with the
 * power the model uses (planned, else Meraki's, else DEFAULT_TX_DBM) and the
 * frequency (the channel's, else the band's default).
 */
export function bandEmitters(aps: readonly ApPlacement[], band: ApBand): Emitter[] {
  const out: Emitter[] = [];
  for (const ap of aps) {
    if (ap.x_pct == null || ap.y_pct == null) continue;
    const radio = radioFor(ap.radios, band);
    if (!radio?.enabled) continue;
    const txDbm = radio.power_dbm ?? radioFor(ap.observed, band)?.power_dbm ?? DEFAULT_TX_DBM;
    const fMHz = radio.channel != null ? channelCenterMHz(band, radio.channel) : BAND_DEFAULT_MHZ[band];
    out.push({ ap, x: ap.x_pct, y: ap.y_pct, radio, txDbm, fMHz });
  }
  return out;
}

/**
 * The strongest modeled signal (dBm) in each cell of a `cols` x `rows` grid
 * laid over the drawing, row by row (-Infinity where no AP transmits).
 */
export function coverageGrid(
  emitters: readonly Emitter[],
  { cols, rows, scale, n, gainDbi = DEFAULT_GAIN_DBI }: { cols: number; rows: number; scale: FloorScale; n: number; gainDbi?: number },
): Float32Array {
  const grid = new Float32Array(cols * rows).fill(-Infinity);
  // Signal at 1 m per emitter; past that it falls by 10·n·log10(d) = 5·n·log10(d²).
  const atOne = emitters.map((e) => e.txDbm + gainDbi - pathLoss1m(e.fMHz));
  const ex = emitters.map((e) => e.x * scale.widthM);
  const ey = emitters.map((e) => e.y * scale.heightM);
  const k = 5 * n;
  for (let j = 0; j < rows; j += 1) {
    const cy = ((j + 0.5) / rows) * scale.heightM;
    for (let i = 0; i < cols; i += 1) {
      const cx = ((i + 0.5) / cols) * scale.widthM;
      let best = -Infinity;
      for (let e = 0; e < atOne.length; e += 1) {
        const dx = cx - ex[e];
        const dy = cy - ey[e];
        const d2 = Math.max(dx * dx + dy * dy, 1);
        const rssi = atOne[e] - k * Math.log10(d2);
        if (rssi > best) best = rssi;
      }
      grid[j * cols + i] = best;
    }
  }
  return grid;
}

/** Signal bands of the coverage view, strongest first; below the last nothing is drawn. */
export const COVERAGE_BANDS: readonly { min: number; label: string; tokens: readonly string[] }[] = [
  { min: -60, label: '-60 dBm or better', tokens: ['--success'] },
  { min: -67, label: '-60 to -67 dBm', tokens: ['--success', '--warning'] },
  { min: -72, label: '-67 to -72 dBm', tokens: ['--warning'] },
  { min: -75, label: '-72 to -75 dBm', tokens: ['--danger'] },
];

/** Index into COVERAGE_BANDS for a signal; -1 below the weakest band. */
export function coverageBandIndex(rssi: number): number {
  return COVERAGE_BANDS.findIndex((b) => rssi >= b.min);
}

/** CSS color of a coverage band (a theme token, or an even mix of two), for the legend. */
export function coverageCssColor(tokens: readonly string[]): string {
  if (tokens.length === 1) return `var(${tokens[0]})`;
  return `color-mix(in srgb, var(${tokens[0]}), var(${tokens[1]}))`;
}

/** The same color as a concrete value for a canvas, from `read` (a themeColorReader). */
export function coverageCanvasColor(tokens: readonly string[], read: (name: string) => string): string {
  if (tokens.length === 1) return read(tokens[0]);
  return mixColors(read(tokens[0]), read(tokens[1]), 0.5);
}

/** Opacity of the coverage cells over the drawing (on screen and in an exported map). */
export const COVERAGE_FILL_ALPHA = 0.45;

/** The canvas fill of each COVERAGE_BANDS entry, in order, from `read` (a themeColorReader). */
export function coverageFillColors(read: (name: string) => string, alpha = COVERAGE_FILL_ALPHA): string[] {
  return COVERAGE_BANDS.map((b) => withAlpha(coverageCanvasColor(b.tokens, read), alpha));
}

/** The coverage legend's note on the model, for the environment `environment` (its label) and exponent `n`. */
export function coverageModelNote(environment: string, n: number): string {
  return (
    `Estimate from a log-distance model (${environment}, n = ${n.toFixed(1)}, ${DEFAULT_GAIN_DBI} dBi antennas), ` +
    'not a site survey. Walls and materials are not modeled.'
  );
}

/** What paintCoverage draws on: a 2D context, or a stand-in with the two members it uses. */
export interface CellCanvas {
  fillStyle: CanvasRenderingContext2D['fillStyle'];
  fillRect(x: number, y: number, w: number, h: number): void;
}

/**
 * Paints the coverage estimate into the box `x, y, width, height` of `ctx`:
 * a grid of cells about `cellPx` wide, each filled with `colors[i]` of its
 * strongest signal's COVERAGE_BANDS entry, nothing below the weakest band.
 * Cell edges are whole pixels, so neighbouring cells neither overlap (which
 * would darken the seams of a translucent fill) nor leave gaps.
 */
export function paintCoverage(
  ctx: CellCanvas,
  emitters: readonly Emitter[],
  {
    x = 0,
    y = 0,
    width,
    height,
    cellPx,
    scale,
    n,
    colors,
  }: { x?: number; y?: number; width: number; height: number; cellPx: number; scale: FloorScale; n: number; colors: readonly string[] },
): void {
  if (!emitters.length || width < 1 || height < 1 || !(cellPx > 0)) return;
  const cols = Math.ceil(width / cellPx);
  const rows = Math.ceil(height / cellPx);
  const grid = coverageGrid(emitters, { cols, rows, scale, n });
  const edge = (origin: number, size: number, i: number, count: number) => Math.round(origin + (size * i) / count);
  for (let j = 0; j < rows; j += 1) {
    const top = edge(y, height, j, rows);
    const bottom = edge(y, height, j + 1, rows);
    for (let i = 0; i < cols; i += 1) {
      const band = coverageBandIndex(grid[j * cols + i]);
      if (band < 0) continue;
      const left = edge(x, width, i, cols);
      ctx.fillStyle = colors[band];
      ctx.fillRect(left, top, edge(x, width, i + 1, cols) - left, bottom - top);
    }
  }
}

export interface ChannelConflict {
  a: ApPlacement;
  b: ApPlacement;
  /** Modeled signal of each AP at the other, when the floor has a scale. */
  aAtB: number | null;
  bAtA: number | null;
}

/**
 * Pairs of placed APs whose planned channels on `band` interfere. With a
 * scale: their channel spans overlap and each hears the other above
 * CONFLICT_THRESHOLD_DBM by the model. Without one: they share a channel.
 * APs on automatic channels (no planned channel) are left out.
 */
export function findConflicts(
  aps: readonly ApPlacement[],
  band: ApBand,
  { scale, n, gainDbi = DEFAULT_GAIN_DBI }: { scale: FloorScale | null; n: number; gainDbi?: number },
): ChannelConflict[] {
  const emitters = bandEmitters(aps, band).filter((e) => e.radio.channel != null);
  const conflicts: ChannelConflict[] = [];
  for (let i = 0; i < emitters.length; i += 1) {
    for (let j = i + 1; j < emitters.length; j += 1) {
      const a = emitters[i];
      const b = emitters[j];
      const chA = a.radio.channel as number;
      const chB = b.radio.channel as number;
      if (!scale) {
        if (chA === chB) conflicts.push({ a: a.ap, b: b.ap, aAtB: null, bAtA: null });
        continue;
      }
      if (!spansOverlap(channelSpan(band, chA, a.radio.width_mhz), channelSpan(band, chB, b.radio.width_mhz))) continue;
      const d = distanceM(a, b, scale);
      const aAtB = rssiAt(d, { txDbm: a.txDbm, fMHz: a.fMHz, n, gainDbi });
      const bAtA = rssiAt(d, { txDbm: b.txDbm, fMHz: b.fMHz, n, gainDbi });
      if (aAtB > CONFLICT_THRESHOLD_DBM && bAtA > CONFLICT_THRESHOLD_DBM) {
        conflicts.push({ a: a.ap, b: b.ap, aAtB, bAtA });
      }
    }
  }
  return conflicts;
}

/** The channel legend's text when no AP has a planned channel on the band. */
export const NO_PLANNED_CHANNELS = 'No planned channels on this band (automatic channels are not colored).';

/**
 * Fills of the channel view: one for every channel of the widest band (6 GHz
 * has 59), so no two channels share a color. Literal colors, not theme tokens:
 * a theme has too few, some almost alike, and the dots lie on the floor
 * drawing, not on the theme's surface. Ordered so each is as far as possible
 * from all before it (colorblind vision counted): a floor with few channels
 * gets the most distinct ones.
 */
export const CHANNEL_COLORS: readonly string[] = [
  '#2d78e1', '#ff9600', '#960000', '#00e1e1', '#4b8700', '#ff0f96', '#8700a5', '#d296ff',
  '#0000f0', '#3cf05a', '#005a78', '#c3695a', '#d20fff', '#96b469', '#00a5b4', '#785a1e',
  '#ffa5b4', '#a55ac3', '#b40069', '#5a3cd2', '#00c300', '#d2d200', '#ff2d00', '#a5c3ff',
  '#8796e1', '#ff5ae1', '#e178a5', '#e1c387', '#5a3c87', '#961ef0', '#1e693c', '#965a78',
  '#a5872d', '#c369ff', '#d21eb4', '#783c4b', '#1eb4ff', '#2d7896', '#d22d4b', '#004bb4',
  '#00b478', '#7869ff', '#3c8769', '#870f69', '#ff785a', '#a578a5', '#87e1a5', '#695aa5',
  '#a53c3c', '#5ad269', '#c34b87', '#963c96', '#ff87d2', '#4b0fff', '#5ac3a5', '#c39669',
  '#0f96ff', '#c396c3', '#f04b69',
];

/**
 * A color per planned channel of the band, from `palette` in channel order,
 * so the channel view and its legend agree.
 */
export function channelColors(
  aps: readonly ApPlacement[],
  band: ApBand,
  palette: readonly string[],
): Map<number, string> {
  const channels = [
    ...new Set(
      aps
        .map((ap) => radioFor(ap.radios, band))
        .filter((r): r is ApRadio => !!r?.enabled && r.channel != null)
        .map((r) => r.channel as number),
    ),
  ].sort((x, y) => x - y);
  return new Map(channels.map((ch, i) => [ch, palette[i % palette.length]]));
}
