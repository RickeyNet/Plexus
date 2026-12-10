// The AP planner's map export, run: the floors a scope covers (this floor,
// every floor of the site, every site), drawn one at a time (a canvas is
// large: never two at once) and packed as one PNG, a zip of PNGs or one PDF
// with a page per floor. A floor that cannot be drawn is skipped with its
// reason and the others go on; a cancel (the AbortSignal) stops after the
// floor being drawn. The server is only read: the export changes nothing.
import type { QueryClient } from '@tanstack/react-query';

import { type ApBand, type ApPlacement, floorApsQueryOptions } from '@/api/apPlanner';
import { floorImageUrl, type GeoFloor, geoSiteQueryOptions, geoSitesQueryOptions } from '@/api/floorPlan';
import { safeFileName, safeFileStem } from '@/lib/csv';
import { toLocalInputValue } from '@/lib/datetime';
import { loadImage } from '@/lib/floorImage';
import { buildPdf } from '@/lib/pdf';
import { themeColorReader } from '@/lib/themeColors';
import { buildZip } from '@/lib/zip';

import { encodeAndRelease, exportImageSize, mapFont, renderMapCanvas, resolveMapPalette } from './exportMap';
import { type PlannerView, VIEW_OPTIONS } from './plannerState';
import type { EnvironmentKey, ImageSize } from './planning';
import { BAND_LABELS } from './radios';

export type ExportScope = 'floor' | 'site' | 'all';
export type ExportFormat = 'png' | 'pdf';

export interface ExportSettings {
  scope: ExportScope;
  format: ExportFormat;
  band: ApBand;
  view: PlannerView;
  environment: EnvironmentKey;
}

export interface ExportRequest extends ExportSettings {
  /** The site and floor on screen. */
  site: { id: number; name: string };
  floor: GeoFloor;
}

/** One floor to draw, with the name of its site. */
export interface ExportTarget {
  siteName: string;
  floor: GeoFloor;
}

/** A floor drawing as loaded: the picture and its natural size (0 for an SVG without one). */
export interface LoadedImage {
  image: CanvasImageSource;
  natural: ImageSize | null;
}

/** One floor's map, encoded (PNG, or JPEG for a PDF), with its pixel size. */
export interface DrawnFloor {
  bytes: Uint8Array<ArrayBuffer>;
  width: number;
  height: number;
}

export interface ExportPage extends DrawnFloor {
  siteName: string;
  floorName: string;
}

export interface SkippedFloor {
  siteName: string;
  floorName: string;
  reason: string;
}

export interface ExportProgress {
  /** Floors finished (drawn or skipped). */
  done: number;
  /** Floors in the export; 0 while they are being listed. */
  total: number;
  /** "Site · Floor" being drawn, or what is being read. */
  current: string | null;
}

/** What the run needs from the outside: the reads and the drawing (injected so the run is testable). */
export interface ExportDeps {
  sites(): Promise<readonly { id: number; name: string }[]>;
  siteFloors(siteId: number): Promise<readonly GeoFloor[]>;
  floorAps(floorId: number): Promise<readonly ApPlacement[]>;
  loadImage(floor: GeoFloor): Promise<LoadedImage>;
  /** Draws and encodes one floor's map and releases its canvas before it resolves. */
  draw(image: LoadedImage, target: ExportTarget, aps: readonly ApPlacement[], settings: ExportSettings): Promise<DrawnFloor>;
}

export interface ExportRun {
  pages: ExportPage[];
  skipped: SkippedFloor[];
  /** Floors the scope covers (drawn, skipped, or left by a cancel). */
  total: number;
  cancelled: boolean;
}

export interface ExportFile {
  name: string;
  blob: Blob;
}

/** Skip reasons, as the dialog lists them. */
export const SKIP_NO_IMAGE = 'No floor plan image.';
export const SKIP_IMAGE_FAILED = 'The floor image did not load.';
export const EVERY_FLOOR = 'Every floor';

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function floorLabel(target: ExportTarget): string {
  return target.siteName ? `${target.siteName} · ${target.floor.name}` : target.floor.name;
}

/** The floors `request.scope` covers, in site then floor order; sites whose floors could not be read are skipped. */
async function exportTargets(
  request: ExportRequest,
  deps: ExportDeps,
  skipped: SkippedFloor[],
  signal: AbortSignal | undefined,
  progress: (p: ExportProgress) => void,
): Promise<ExportTarget[] | null> {
  if (request.scope === 'floor') return [{ siteName: request.site.name, floor: request.floor }];
  const sites = request.scope === 'site' ? [request.site] : await deps.sites();
  const targets: ExportTarget[] = [];
  for (const site of sites) {
    if (signal?.aborted) return null;
    progress({ done: 0, total: 0, current: `Reading the floors of ${site.name}` });
    try {
      const floors = await deps.siteFloors(site.id);
      targets.push(...floors.map((floor) => ({ siteName: site.name, floor })));
    } catch (e) {
      skipped.push({ siteName: site.name, floorName: EVERY_FLOOR, reason: `The floors could not be read: ${errorText(e)}` });
    }
  }
  return targets;
}

/**
 * Draws every floor `request` covers, one after the other, reporting
 * progress. A floor without an image, whose APs or image cannot be read, or
 * that cannot be drawn is skipped with its reason. When `signal` aborts, the
 * floor being drawn finishes and the run stops there (`cancelled`).
 */
export async function runMapExport(
  request: ExportRequest,
  deps: ExportDeps,
  { onProgress = () => {}, signal }: { onProgress?: (p: ExportProgress) => void; signal?: AbortSignal } = {},
): Promise<ExportRun> {
  const skipped: SkippedFloor[] = [];
  const pages: ExportPage[] = [];
  const targets = await exportTargets(request, deps, skipped, signal, onProgress);
  if (targets === null) return { pages, skipped, total: 0, cancelled: true };
  const total = targets.length;
  for (const [index, target] of targets.entries()) {
    if (signal?.aborted) return { pages, skipped, total, cancelled: true };
    const label = floorLabel(target);
    onProgress({ done: index, total, current: label });
    const skip = (reason: string) => skipped.push({ siteName: target.siteName, floorName: target.floor.name, reason });
    if (!target.floor.image_filename) {
      skip(SKIP_NO_IMAGE);
      continue;
    }
    let aps: readonly ApPlacement[];
    try {
      aps = await deps.floorAps(target.floor.id);
    } catch (e) {
      skip(`The APs could not be read: ${errorText(e)}`);
      continue;
    }
    let image: LoadedImage;
    try {
      image = await deps.loadImage(target.floor);
    } catch {
      skip(SKIP_IMAGE_FAILED);
      continue;
    }
    try {
      const drawn = await deps.draw(image, target, aps, request);
      pages.push({ ...drawn, siteName: target.siteName, floorName: target.floor.name });
    } catch (e) {
      skip(`The map could not be drawn or saved: ${errorText(e)}`);
    }
  }
  onProgress({ done: total, total, current: null });
  // A cancel during the last floor still saves nothing.
  return { pages, skipped, total, cancelled: !!signal?.aborted };
}

// ── Packing ─────────────────────────────────────────────────────────────────

function viewLabel(view: PlannerView): string {
  return VIEW_OPTIONS.find((o) => o.key === view)?.label ?? view;
}

/** The file extension of an export: a single floor's PNG is a bare picture, more PNGs a zip. */
export function exportExtension(scope: ExportScope, format: ExportFormat): 'png' | 'zip' | 'pdf' {
  if (format === 'pdf') return 'pdf';
  return scope === 'floor' ? 'png' : 'zip';
}

/**
 * The saved file's name: `<site>-<floor>-ap-map-<band>-<view>.png|pdf` for a
 * floor, `<site>-ap-maps-<band>-<view>.zip|pdf` for a site, and
 * `ap-maps-<band>-<view>-<yyyy-mm-dd>.zip|pdf` for every site.
 */
export function exportFileName(
  settings: Pick<ExportSettings, 'scope' | 'format' | 'band' | 'view'>,
  siteName: string,
  floorName: string,
  date: Date,
): string {
  const ext = exportExtension(settings.scope, settings.format);
  const band = `${settings.band}GHz`;
  if (settings.scope === 'floor') return safeFileName([siteName, floorName, 'ap-map', band, settings.view], ext);
  if (settings.scope === 'site') return safeFileName([siteName, 'ap-maps', band, settings.view], ext);
  return safeFileName(['ap-maps', band, settings.view, toLocalInputValue(date).slice(0, 10)], ext);
}

/** Zip entry names `<site>/<floor>.png`, made safe and unique (a repeat gets -2, -3; case is ignored). */
export function zipEntryNames(pages: readonly Pick<ExportPage, 'siteName' | 'floorName'>[]): string[] {
  const taken = new Set<string>();
  return pages.map(({ siteName, floorName }) => {
    const dir = safeFileStem([siteName]) || 'site';
    const stem = safeFileStem([floorName]) || 'floor';
    let name = `${dir}/${stem}.png`;
    for (let i = 2; taken.has(name.toLowerCase()); i += 1) name = `${dir}/${stem}-${i}.png`;
    taken.add(name.toLowerCase());
    return name;
  });
}

/** The PDF's title: what it shows, as its header does. */
export function exportTitle(request: Pick<ExportRequest, 'scope' | 'band' | 'view' | 'site' | 'floor'>): string {
  const what = `${BAND_LABELS[request.band]}, ${viewLabel(request.view)} view`;
  if (request.scope === 'floor') return `AP map: ${request.site.name} · ${request.floor.name} (${what})`;
  if (request.scope === 'site') return `AP maps: ${request.site.name} (${what})`;
  return `AP maps: every site (${what})`;
}

/** The one file of an export (a PNG, a zip of PNGs or a PDF); null when no floor was drawn. */
export function packExport(request: ExportRequest, pages: readonly ExportPage[], date: Date = new Date()): ExportFile | null {
  if (pages.length === 0) return null;
  const name = exportFileName(request, request.site.name, request.floor.name, date);
  if (request.format === 'pdf') {
    const pdf = buildPdf(pages.map((p) => ({ jpeg: p.bytes, width: p.width, height: p.height })), {
      title: exportTitle(request),
      created: date,
    });
    return { name, blob: new Blob([pdf], { type: 'application/pdf' }) };
  }
  if (request.scope === 'floor') return { name, blob: new Blob([pages[0].bytes], { type: 'image/png' }) };
  const names = zipEntryNames(pages);
  const zip = buildZip(pages.map((p, i) => ({ name: names[i], data: p.bytes, modified: date })), date);
  return { name, blob: new Blob([zip], { type: 'application/zip' }) };
}

/** Runs the export and packs it; no file when cancelled or when nothing could be drawn. */
export async function exportMaps(
  request: ExportRequest,
  deps: ExportDeps,
  options: { onProgress?: (p: ExportProgress) => void; signal?: AbortSignal } = {},
): Promise<{ run: ExportRun; file: ExportFile | null }> {
  const run = await runMapExport(request, deps, options);
  return { run, file: run.cancelled ? null : packExport(request, run.pages) };
}

// ── Dialog choices ──────────────────────────────────────────────────────────

export const FORMAT_OPTIONS: readonly { key: ExportFormat; label: string; title: string }[] = [
  { key: 'png', label: 'PNG', title: 'A picture per floor (a zip of them for more than one floor)' },
  { key: 'pdf', label: 'PDF', title: 'One document with a page per floor' },
];

/** What the chosen scope and format save, in a sentence. */
export function formatHelp(scope: ExportScope | null, format: ExportFormat): string {
  if (format === 'pdf') return 'One PDF with a page per floor. Each page is a picture of the map, not selectable text.';
  if (scope === 'floor') return 'One PNG picture of the floor.';
  return 'A zip with one PNG picture per floor, in a folder per site.';
}

export interface ScopeChoice {
  key: ExportScope;
  label: string;
  /** Why it cannot be chosen; null when it can. */
  disabledReason: string | null;
}

/** The dialog's scope options, each off with its reason when it has nothing to export. */
export function scopeChoices({
  floor,
  siteName,
  siteFloors,
  siteCount,
}: {
  floor: Pick<GeoFloor, 'name' | 'image_filename'>;
  siteName: string;
  siteFloors: readonly Pick<GeoFloor, 'image_filename'>[];
  siteCount: number;
}): ScopeChoice[] {
  const withImage = siteFloors.filter((f) => !!f.image_filename).length;
  return [
    {
      key: 'floor',
      label: `This floor (${floor.name})`,
      disabledReason: floor.image_filename ? null : 'This floor has no floor plan image.',
    },
    {
      key: 'site',
      label: `Every floor of ${siteName}`,
      disabledReason: withImage > 0 ? null : `No floor of ${siteName} has a floor plan image.`,
    },
    {
      key: 'all',
      label: 'Every site',
      disabledReason:
        siteCount > 1 || withImage > 0 ? null : `${siteName} is the only site and none of its floors has an image.`,
    },
  ];
}

/** The first scope that can be chosen; null when none can. */
export function defaultScope(choices: readonly ScopeChoice[]): ExportScope | null {
  return choices.find((c) => !c.disabledReason)?.key ?? null;
}

// ── Browser ─────────────────────────────────────────────────────────────────

function pageFontFamily(): string {
  return (typeof document !== 'undefined' && getComputedStyle(document.body).fontFamily) || 'sans-serif';
}

/**
 * The run's reads and drawing in the browser: sites, floors and APs through
 * the React Query client (the page's keys and requests), the drawing from
 * the floor image URL, colors from the current theme read once.
 */
export function browserExportDeps(qc: QueryClient): ExportDeps {
  const palette = resolveMapPalette(themeColorReader(), pageFontFamily());
  // Canvas text falls back to another font until the page's is loaded.
  let fonts: Promise<unknown> | null = null;
  const fontsReady = () => {
    fonts ??= Promise.all([false, true].map((bold) => document.fonts?.load(mapFont(20, bold, palette.fontFamily)))).catch(
      () => undefined,
    );
    return fonts;
  };
  return {
    sites: () => qc.fetchQuery(geoSitesQueryOptions()),
    siteFloors: async (siteId) => (await qc.fetchQuery(geoSiteQueryOptions(siteId))).floors ?? [],
    floorAps: (floorId) => qc.fetchQuery(floorApsQueryOptions(floorId)),
    loadImage: async (floor) => {
      const img = await loadImage(floorImageUrl(floor.id, floor.image_filename ?? undefined));
      return { image: img, natural: { width: img.naturalWidth, height: img.naturalHeight } };
    },
    draw: async (loaded, target, aps, settings) => {
      await fontsReady();
      const { floor } = target;
      const imageSize = exportImageSize(loaded.natural, {
        width: floor.image_width ?? 0,
        height: floor.image_height ?? 0,
      });
      const canvas = renderMapCanvas(loaded.image, {
        siteName: target.siteName,
        floor,
        aps,
        band: settings.band,
        view: settings.view,
        environment: settings.environment,
        imageSize,
        date: new Date(),
        palette,
      });
      const { width, height } = canvas;
      const bytes = await encodeAndRelease(canvas, settings.format === 'pdf' ? 'jpeg' : 'png');
      return { bytes, width, height };
    },
  };
}
