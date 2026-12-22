// The AP planner's map export, drawn: one floor as a picture that stands on
// its own. A white page (so it prints) with a header naming the site, floor,
// band and view, the floor drawing with the view over it (coverage cells,
// channel fills and conflict lines, every placed AP as a marker with its
// channel and short name), and a legend for the view. It paints a 2D canvas
// context from plain data through the same planning functions as the page,
// so the export and the screen agree. mapSheet (what to say and draw) and
// mapLayout (where) are pure; drawMap paints them; renderMapCanvas and
// encodeAndRelease are the browser side.
import type { ApBand, ApPlacement } from '@/api/apPlanner';
import type { GeoFloor } from '@/api/floorPlan';
import { toLocalInputValue } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';
import { resolveThemeVars, themeColorReader } from '@/lib/themeColors';
import { statusColor } from '@/pages/FloorPlan/statusColor';

import { type PlannerView, VIEW_OPTIONS } from './plannerState';
import {
  bandEmitters,
  type ChannelConflict,
  CHANNEL_COLORS,
  channelColors,
  CONFLICT_THRESHOLD_DBM,
  COVERAGE_BANDS,
  coverageFillColors,
  coverageModelNote,
  type Emitter,
  ENVIRONMENTS,
  type EnvironmentKey,
  findConflicts,
  floorScale,
  type FloorScale,
  type ImageSize,
  NO_PLANNED_CHANNELS,
  paintCoverage,
} from './planning';
import { BAND_LABELS, radioMark } from './radios';

// The page is white with dark ink whatever the app theme, so a printed or
// shared map reads the same everywhere: fixed colors on purpose, not tokens.
export const PAGE_COLOR = '#ffffff';
export const INK_COLOR = '#1f2328';
export const MUTED_INK_COLOR = '#57606a';
export const RULE_COLOR = '#c9d1d9';

/** The drawing's long edge in an exported map is clamped to this range (px). */
export const EXPORT_MIN_EDGE = 1600;
export const EXPORT_MAX_EDGE = 4000;
/** The size the server gives a floor until a browser measures its image (geo_floors defaults). */
const DEFAULT_IMAGE_SIZE: ImageSize = { width: 1200, height: 800 };
/** Long edge the sizes below are written for; everything scales with the drawing. */
const BASE_EDGE = 1600;
const LINE_HEIGHT = 1.3;

// ── Colors ──────────────────────────────────────────────────────────────────

/** The theme colors an export uses, resolved to values a canvas takes. */
export interface MapPalette {
  /** Ring color of an AP status (statusColor, resolved). */
  status: (status: string) => string;
  /** Fill of each COVERAGE_BANDS entry, translucent, as on the page. */
  coverage: readonly string[];
  /** Colors handed to the planned channels in channel order. */
  channels: readonly string[];
  conflict: string;
  /** The channel badge and its text. */
  badge: string;
  badgeText: string;
  fontFamily: string;
}

/**
 * The current theme's status and coverage colors for a canvas (which cannot
 * take `var(--x)`), from one theme read, and the channel colors.
 */
export function resolveMapPalette(read = themeColorReader(), fontFamily = 'sans-serif'): MapPalette {
  const lookup = (name: string) => read(name);
  return {
    status: (status) => resolveThemeVars(statusColor(status), lookup),
    coverage: coverageFillColors(lookup),
    channels: CHANNEL_COLORS,
    conflict: read('--danger', INK_COLOR),
    badge: read('--primary', INK_COLOR),
    badgeText: read('--on-primary', PAGE_COLOR),
    fontFamily,
  };
}

// ── Size ────────────────────────────────────────────────────────────────────

function usable(size: ImageSize | null | undefined): size is ImageSize {
  return !!size && size.width > 0 && size.height > 0;
}

/**
 * The drawing's size in the export: the loaded image's natural size, else
 * the floor's stored size (an SVG may report none), else the server's
 * default; its long edge clamped to EXPORT_MIN_EDGE..EXPORT_MAX_EDGE, so a
 * small raster or an SVG is drawn larger and a huge scan smaller.
 */
export function exportImageSize(natural: ImageSize | null, stored: ImageSize | null): ImageSize {
  const base = usable(natural) ? natural : usable(stored) ? stored : DEFAULT_IMAGE_SIZE;
  const long = Math.max(base.width, base.height);
  const k = Math.min(Math.max(long, EXPORT_MIN_EDGE), EXPORT_MAX_EDGE) / long;
  return { width: Math.max(1, Math.round(base.width * k)), height: Math.max(1, Math.round(base.height * k)) };
}

// ── What the map says ───────────────────────────────────────────────────────

export interface MapInput {
  siteName: string;
  floor: Pick<GeoFloor, 'name' | 'width_m' | 'height_m'>;
  aps: readonly ApPlacement[];
  band: ApBand;
  view: PlannerView;
  environment: EnvironmentKey;
  /** The drawing's size in the export (exportImageSize). */
  imageSize: ImageSize;
  date: Date;
  palette: MapPalette;
}

export type LegendKind = 'ring' | 'dot' | 'swatch' | 'line';

export interface LegendItem {
  kind: LegendKind;
  color: string;
  label: string;
}

/** What one floor's map says and draws, before any layout. */
export interface MapSheet {
  title: string;
  /** Header facts, joined with " · " and wrapped. */
  details: string[];
  /** A warning under the header (Coverage without a scale). */
  note: string | null;
  legend: LegendItem[];
  legendNote: string | null;
  /** The view drawn: Coverage without a scale is drawn as Pins. */
  drawn: PlannerView;
  scale: FloorScale | null;
  /** Path-loss exponent of the environment. */
  n: number;
  emitters: readonly Emitter[];
  conflicts: readonly ChannelConflict[];
  /** Planned channel -> fill (Channels view), empty otherwise. */
  channelFill: ReadonlyMap<number, string>;
}

const STATUS_LEGEND: readonly [string, string][] = [
  ['online', 'Online'],
  ['offline', 'Offline'],
  ['alerting', 'Alerting'],
  ['', 'Unknown, dormant or planned'],
];

function isPlaced(ap: ApPlacement): ap is ApPlacement & { x_pct: number; y_pct: number } {
  return ap.x_pct != null && ap.y_pct != null;
}

function viewLabel(view: PlannerView): string {
  return VIEW_OPTIONS.find((o) => o.key === view)?.label ?? view;
}

/** The header, legend and overlays of one floor's map. */
export function mapSheet(input: MapInput): MapSheet {
  const { floor, aps, band, view, palette } = input;
  const env = ENVIRONMENTS[input.environment];
  const scale = floorScale(floor, input.imageSize);
  const drawn: PlannerView = view === 'coverage' && !scale ? 'pins' : view;
  const placed = aps.filter(isPlaced).length;
  const unplaced = aps.length - placed;
  const bandLabel = BAND_LABELS[band];

  const details = [bandLabel, `${viewLabel(view)} view`];
  // The model needs the scale: without one, Channels flags only APs on the same channel.
  if (drawn !== 'pins' && scale) details.push(`Environment: ${env.label} (n = ${env.n.toFixed(1)})`);
  details.push(scale ? `Scale: ${scale.widthM.toFixed(1)} × ${scale.heightM.toFixed(1)} m` : 'No scale set');
  details.push(`${countLabel(placed, 'AP', 'APs')} on the plan`);
  if (unplaced > 0) details.push(`${unplaced} not placed (not drawn)`);
  details.push(`Exported ${toLocalInputValue(input.date).slice(0, 10)}`);

  const sheet: MapSheet = {
    title: input.siteName ? `${input.siteName} · ${floor.name}` : floor.name,
    details,
    note:
      view === 'coverage' && !scale
        ? "Coverage needs the floor's scale: this map shows the APs only. Set the scale in the AP planner to export the coverage."
        : null,
    legend: [],
    legendNote: null,
    drawn,
    scale,
    n: env.n,
    emitters: [],
    conflicts: [],
    channelFill: new Map(),
  };

  if (drawn === 'coverage') {
    sheet.emitters = bandEmitters(aps, band);
    sheet.legend = COVERAGE_BANDS.map((b, i) => ({ kind: 'swatch', color: palette.coverage[i], label: b.label }));
    sheet.legendNote = coverageModelNote(env.label, env.n);
  } else if (drawn === 'channels') {
    sheet.channelFill = channelColors(aps, band, palette.channels);
    sheet.conflicts = findConflicts(aps, band, { scale, n: env.n });
    sheet.legend = [...sheet.channelFill].map(([channel, color]) => ({ kind: 'dot', color, label: `ch ${channel}` }));
    if (sheet.conflicts.length > 0) sheet.legend.push({ kind: 'line', color: palette.conflict, label: 'Channel conflict' });
    const notes: string[] = [];
    if (sheet.channelFill.size === 0) notes.push(NO_PLANNED_CHANNELS);
    notes.push(
      scale
        ? `A conflict is two APs whose channels overlap and that hear each other above ${CONFLICT_THRESHOLD_DBM} dBm by the model.`
        : 'No scale set: only APs on the same channel are flagged as conflicts.',
    );
    notes.push(`${countLabel(sheet.conflicts.length, 'conflict', 'conflicts')} on ${bandLabel}. The ring is the AP's status.`);
    if (aps.some((ap) => isPlaced(ap) && radioMark(ap.radios, band).off)) notes.push(`"off" by an AP: its planned ${bandLabel} radio is off.`);
    sheet.legendNote = notes.join(' ');
  } else {
    sheet.legend = STATUS_LEGEND.map(([status, label]) => ({ kind: 'ring', color: palette.status(status), label }));
    sheet.legendNote = `The number by an AP is its planned ${bandLabel} channel, "off" a radio that is off; an AP on an automatic channel has neither.`;
  }
  return sheet;
}

// ── Layout ──────────────────────────────────────────────────────────────────

/** Width of `text` at `px` (bold or not) in the map's font. */
export type MeasureText = (text: string, px: number, bold: boolean) => number;

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface PlacedText {
  text: string;
  /** Left edge and top of the line (textBaseline top). */
  x: number;
  y: number;
  px: number;
  bold: boolean;
  muted: boolean;
}

export interface MarkerSize {
  radius: number;
  ring: number;
  badgePx: number;
  badgeHeight: number;
  labelPx: number;
  /** Widest line of a name; a longer name wraps. */
  labelMaxW: number;
  /** Height of one line of a name. */
  labelHeight: number;
  labelPad: number;
}

export interface MapLayout {
  width: number;
  height: number;
  /** Every size is its value for a 1600 px drawing times this. */
  unit: number;
  margin: number;
  /** Header and legend note lines. */
  texts: PlacedText[];
  image: Rect;
  legend: { item: LegendItem; swatch: Rect; text: PlacedText }[];
  marker: MarkerSize;
  /** Coverage grid cell (px). */
  cellPx: number;
  /** Width of the drawing's frame and of the legend's line sample. */
  rule: number;
}

/** `text` cut with an ellipsis to fit `maxW`. */
export function fitText(text: string, maxW: number, px: number, bold: boolean, measure: MeasureText): string {
  if (measure(text, px, bold) <= maxW) return text;
  let lo = 0;
  let hi = text.length;
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2);
    if (measure(`${text.slice(0, mid)}…`, px, bold) <= maxW) lo = mid;
    else hi = mid - 1;
  }
  return `${text.slice(0, lo).trimEnd()}…`;
}

/** `pieces` joined with `sep` into lines no wider than `maxW` (a piece wider than that alone is cut). */
export function wrapPieces(
  pieces: readonly string[],
  sep: string,
  maxW: number,
  px: number,
  bold: boolean,
  measure: MeasureText,
): string[] {
  const lines: string[] = [];
  let line = '';
  for (const piece of pieces) {
    const next = line ? `${line}${sep}${piece}` : piece;
    if (!line || measure(next, px, bold) <= maxW) {
      line = next;
      continue;
    }
    lines.push(line);
    line = piece;
  }
  if (line) lines.push(line);
  return lines.map((l) => fitText(l, maxW, px, bold, measure));
}

/**
 * `name` in full, in lines no wider than `maxW`: broken after a space or a
 * separator (- _ . /), inside a word only when the word alone is wider.
 */
export function wrapName(name: string, maxW: number, width: (text: string) => number): string[] {
  const lines: string[] = [];
  let line = '';
  for (const piece of name.trim().match(/[^\s_./-]*[\s_./-]|[^\s_./-]+/g) ?? []) {
    if (line && width((line + piece).trimEnd()) > maxW) {
      lines.push(line.trimEnd());
      line = '';
    }
    line += piece;
    while (line.length > 1 && width(line.trimEnd()) > maxW) {
      let n = line.length - 1;
      while (n > 1 && width(line.slice(0, n)) > maxW) n -= 1;
      lines.push(line.slice(0, n));
      line = line.slice(n);
    }
  }
  if (line.trim()) lines.push(line.trimEnd());
  return lines;
}

/** Where everything of `sheet` goes on a page around a drawing of `imageSize`. */
export function mapLayout(sheet: MapSheet, imageSize: ImageSize, measure: MeasureText): MapLayout {
  const unit = Math.max(imageSize.width, imageSize.height) / BASE_EDGE;
  const size = (v: number) => Math.max(1, Math.round(v * unit));
  const margin = size(40);
  const contentW = imageSize.width;
  const width = imageSize.width + 2 * margin;
  const titlePx = size(34);
  const textPx = size(22);
  const notePx = size(19);
  const lineH = (px: number) => Math.round(px * LINE_HEIGHT);
  const texts: PlacedText[] = [];
  let y = margin;
  const addLines = (lines: readonly string[], px: number, bold: boolean, muted: boolean) => {
    for (const text of lines) {
      texts.push({ text, x: margin, y, px, bold, muted });
      y += lineH(px);
    }
  };

  addLines([fitText(sheet.title, contentW, titlePx, true, measure)], titlePx, true, false);
  y += size(4);
  addLines(wrapPieces(sheet.details, ' · ', contentW, textPx, false, measure), textPx, false, true);
  if (sheet.note) {
    y += size(4);
    addLines(wrapPieces(sheet.note.split(' '), ' ', contentW, textPx, true, measure), textPx, true, false);
  }
  y += size(18);
  const image: Rect = { x: margin, y, w: imageSize.width, h: imageSize.height };
  y += imageSize.height + size(24);

  const swatch = size(22);
  const gap = size(10);
  const itemGap = size(32);
  const rowH = Math.max(swatch, lineH(textPx));
  const legend: MapLayout['legend'] = [];
  let x = margin;
  for (const item of sheet.legend) {
    const label = fitText(item.label, contentW - swatch - gap, textPx, false, measure);
    const itemW = (item.kind === 'line' ? swatch * 2 : swatch) + gap + measure(label, textPx, false);
    if (x > margin && x + itemW > margin + contentW) {
      x = margin;
      y += rowH + size(8);
    }
    const sw = item.kind === 'line' ? swatch * 2 : swatch;
    legend.push({
      item,
      swatch: { x, y: y + Math.round((rowH - swatch) / 2), w: sw, h: swatch },
      text: { text: label, x: x + sw + gap, y: y + Math.round((rowH - lineH(textPx)) / 2), px: textPx, bold: false, muted: false },
    });
    x += Math.ceil(itemW) + itemGap;
  }
  if (legend.length > 0) y += rowH;
  if (sheet.legendNote) {
    y += size(10);
    addLines(wrapPieces(sheet.legendNote.split(' '), ' ', contentW, notePx, false, measure), notePx, false, true);
  }
  y += margin;

  const badgePx = size(15);
  const labelPx = size(17);
  return {
    width,
    height: Math.round(y),
    unit,
    margin,
    texts,
    image,
    legend,
    marker: {
      radius: size(16),
      ring: Math.max(2, size(4)),
      badgePx,
      badgeHeight: Math.round(badgePx * 1.5),
      labelPx,
      labelMaxW: Math.min(size(320), width - margin),
      labelHeight: Math.round(labelPx * 1.45),
      labelPad: size(5),
    },
    cellPx: Math.max(4, size(5)),
    rule: Math.max(1, size(2)),
  };
}

// ── Drawing ─────────────────────────────────────────────────────────────────

/** A canvas font for the map. */
export function mapFont(px: number, bold: boolean, family: string): string {
  return `${bold ? '700 ' : ''}${px}px ${family}`;
}

function pill(ctx: CanvasRenderingContext2D, r: Rect): void {
  ctx.beginPath();
  if (typeof ctx.roundRect === 'function') ctx.roundRect(r.x, r.y, r.w, r.h, r.h / 2);
  else ctx.rect(r.x, r.y, r.w, r.h);
}

function circle(ctx: CanvasRenderingContext2D, x: number, y: number, radius: number): void {
  ctx.beginPath();
  ctx.arc(x, y, radius, 0, Math.PI * 2);
}

/** Paints `sheet` with `layout` on `ctx` (sized layout.width x layout.height), `image` being the floor drawing. */
export function drawMap(
  ctx: CanvasRenderingContext2D,
  image: CanvasImageSource,
  input: Pick<MapInput, 'aps' | 'band' | 'palette'>,
  sheet: MapSheet,
  layout: MapLayout,
): void {
  const { palette } = input;
  const font = (px: number, bold: boolean) => mapFont(px, bold, palette.fontFamily);
  ctx.fillStyle = PAGE_COLOR;
  ctx.fillRect(0, 0, layout.width, layout.height);
  ctx.textAlign = 'left';
  ctx.textBaseline = 'top';
  for (const t of layout.texts) {
    ctx.font = font(t.px, t.bold);
    ctx.fillStyle = t.muted ? MUTED_INK_COLOR : INK_COLOR;
    ctx.fillText(t.text, t.x, t.y);
  }

  const img = layout.image;
  ctx.drawImage(image, img.x, img.y, img.w, img.h);
  ctx.strokeStyle = RULE_COLOR;
  ctx.lineWidth = layout.rule;
  ctx.strokeRect(img.x - layout.rule / 2, img.y - layout.rule / 2, img.w + layout.rule, img.h + layout.rule);

  if (sheet.drawn === 'coverage' && sheet.scale) {
    paintCoverage(ctx, sheet.emitters, {
      x: img.x,
      y: img.y,
      width: img.w,
      height: img.h,
      cellPx: layout.cellPx,
      scale: sheet.scale,
      n: sheet.n,
      colors: palette.coverage,
    });
  }

  const at = (ap: { x_pct: number; y_pct: number }) => ({ x: img.x + ap.x_pct * img.w, y: img.y + ap.y_pct * img.h });
  const m = layout.marker;
  if (sheet.conflicts.length > 0) {
    ctx.save();
    ctx.strokeStyle = palette.conflict;
    ctx.lineWidth = Math.max(2, Math.round(m.ring * 0.75));
    ctx.setLineDash([m.radius * 0.75, m.radius * 0.5]);
    for (const c of sheet.conflicts) {
      if (!isPlaced(c.a) || !isPlaced(c.b)) continue;
      const a = at(c.a);
      const b = at(c.b);
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
    }
    ctx.restore();
  }

  // Dots first, then badges, then names, so no dot hides a name.
  const markers = input.aps.filter(isPlaced).map((ap) => {
    return { ap, pos: at(ap), ...radioMark(ap.radios, input.band) };
  });
  for (const { ap, pos, channel } of markers) {
    circle(ctx, pos.x, pos.y, m.radius);
    ctx.fillStyle = (sheet.drawn === 'channels' && channel != null && sheet.channelFill.get(channel)) || PAGE_COLOR;
    ctx.fill();
    ctx.lineWidth = m.ring;
    ctx.strokeStyle = palette.status(ap.status);
    ctx.stroke();
  }
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'center';
  ctx.font = font(m.badgePx, true);
  for (const { pos, channel, off } of markers) {
    if (channel == null && !off) continue;
    const text = off ? 'off' : String(channel);
    const w = Math.max(m.badgeHeight, ctx.measureText(text).width + m.badgeHeight * 0.6);
    const box = { x: pos.x + m.radius * 0.55, y: pos.y - m.radius * 1.55, w, h: m.badgeHeight };
    pill(ctx, box);
    ctx.fillStyle = off ? PAGE_COLOR : palette.badge;
    ctx.fill();
    if (off) {
      ctx.lineWidth = Math.max(1, Math.round(layout.rule / 2));
      ctx.strokeStyle = MUTED_INK_COLOR;
      ctx.stroke();
    }
    ctx.fillStyle = off ? INK_COLOR : palette.badgeText;
    ctx.fillText(text, box.x + box.w / 2, box.y + box.h / 2);
  }
  ctx.font = font(m.labelPx, false);
  const edge = Math.round(layout.margin / 4);
  for (const { ap, pos } of markers) {
    const lines = wrapName(ap.name, m.labelMaxW, (text) => ctx.measureText(text).width);
    if (lines.length === 0) continue;
    const w = Math.max(...lines.map((text) => ctx.measureText(text).width)) + m.labelPad * 2;
    const h = lines.length * m.labelHeight;
    const x = Math.min(Math.max(pos.x - w / 2, edge), layout.width - edge - w);
    // Under the dot; over it (and its badge) where it would run into the legend.
    const under = pos.y + m.radius + m.ring;
    const y = under + h <= img.y + img.h ? under : pos.y - m.radius * 1.55 - m.ring - h;
    const box = { x, y, w, h };
    ctx.fillStyle = PAGE_COLOR;
    ctx.fillRect(box.x, box.y, box.w, box.h);
    ctx.lineWidth = Math.max(1, Math.round(layout.rule / 2));
    ctx.strokeStyle = RULE_COLOR;
    ctx.strokeRect(box.x, box.y, box.w, box.h);
    ctx.fillStyle = INK_COLOR;
    lines.forEach((text, i) => ctx.fillText(text, box.x + box.w / 2, box.y + (i + 0.5) * m.labelHeight));
  }

  ctx.textAlign = 'left';
  ctx.textBaseline = 'top';
  for (const { item, swatch, text } of layout.legend) {
    const cx = swatch.x + swatch.w / 2;
    const cy = swatch.y + swatch.h / 2;
    if (item.kind === 'swatch') {
      ctx.fillStyle = PAGE_COLOR;
      ctx.fillRect(swatch.x, swatch.y, swatch.w, swatch.h);
      ctx.fillStyle = item.color;
      ctx.fillRect(swatch.x, swatch.y, swatch.w, swatch.h);
    } else if (item.kind === 'line') {
      ctx.save();
      ctx.strokeStyle = item.color;
      ctx.lineWidth = Math.max(2, Math.round(m.ring * 0.75));
      ctx.setLineDash([m.radius * 0.75, m.radius * 0.5]);
      ctx.beginPath();
      ctx.moveTo(swatch.x, cy);
      ctx.lineTo(swatch.x + swatch.w, cy);
      ctx.stroke();
      ctx.restore();
    } else {
      circle(ctx, cx, cy, swatch.h / 2 - layout.rule);
      ctx.fillStyle = item.kind === 'dot' ? item.color : PAGE_COLOR;
      ctx.fill();
      ctx.lineWidth = item.kind === 'dot' ? layout.rule : Math.max(2, Math.round(m.ring * 0.75));
      ctx.strokeStyle = item.kind === 'dot' ? MUTED_INK_COLOR : item.color;
      ctx.stroke();
    }
    ctx.font = font(text.px, text.bold);
    ctx.fillStyle = INK_COLOR;
    ctx.fillText(text.text, text.x, text.y);
  }
}

// ── Browser ─────────────────────────────────────────────────────────────────

/** A new canvas with one floor's map drawn on it, sized by its layout. */
export function renderMapCanvas(image: CanvasImageSource, input: MapInput): HTMLCanvasElement {
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('The browser gave no canvas to draw on.');
  const measure: MeasureText = (text, px, bold) => {
    ctx.font = mapFont(px, bold, input.palette.fontFamily);
    return ctx.measureText(text).width;
  };
  const sheet = mapSheet(input);
  const layout = mapLayout(sheet, input.imageSize, measure);
  canvas.width = layout.width;
  canvas.height = layout.height;
  drawMap(ctx, image, input, sheet, layout);
  return canvas;
}

export type MapImageType = 'png' | 'jpeg';

/** JPEG quality of a PDF page: sharp text and lines at a fraction of the PNG size. */
const JPEG_QUALITY = 0.9;

/**
 * The canvas encoded as PNG or JPEG; its pixels are released afterwards (a
 * zero size), so a bulk export holds one large canvas at a time.
 */
export async function encodeAndRelease(canvas: HTMLCanvasElement, type: MapImageType): Promise<Uint8Array<ArrayBuffer>> {
  try {
    const blob = await new Promise<Blob>((resolve, reject) =>
      canvas.toBlob(
        (b) => (b ? resolve(b) : reject(new Error('The browser could not encode the picture.'))),
        `image/${type}`,
        JPEG_QUALITY,
      ),
    );
    return new Uint8Array(await blob.arrayBuffer());
  } finally {
    canvas.width = 0;
    canvas.height = 0;
  }
}
