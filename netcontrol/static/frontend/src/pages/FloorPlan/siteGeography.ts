// The geography of the Site map: which sites have a place, where each one
// falls on the drawing and which part of the world the drawing shows.
//
// The projection is equirectangular: x = longitude, y = -latitude, both in
// degrees, so a coordinate is a point of the SVG without scaling.

import type { GeoSiteSummary } from '@/api/floorPlan';
import { healthState } from '@/lib/healthReason';
import type { Tone } from '@/lib/severity';

export interface LocatedSite {
  site: GeoSiteSummary;
  x: number;
  y: number;
}

export interface MapView {
  x: number;
  y: number;
  width: number;
  height: number;
}

const WORLD: MapView = { x: -180, y: -90, width: 360, height: 180 };

/** The narrowest span shown, in degrees of longitude, so one site keeps its surroundings. */
const MIN_WIDTH = 60;

/** Worst first, as the server picks a site's state; `null` (no host) last. */
const SEVERITY = ['down', 'unreachable', 'critical', 'warning', 'ok', 'unknown'];

function rank(site: GeoSiteSummary): number {
  const at = SEVERITY.indexOf(site.health_state ?? '');
  return at === -1 ? SEVERITY.length : at;
}

function within(value: number | null | undefined, limit: number): value is number {
  return typeof value === 'number' && Number.isFinite(value) && Math.abs(value) <= limit;
}

/**
 * The sites with both a latitude and a longitude, and the rest. Both lists
 * are worst first, then by name.
 */
export function placeSites(sites: readonly GeoSiteSummary[]): {
  located: LocatedSite[];
  unlocated: GeoSiteSummary[];
} {
  const located: LocatedSite[] = [];
  const unlocated: GeoSiteSummary[] = [];
  for (const site of [...sites].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name))) {
    const { lat, lng } = site;
    if (within(lat, 90) && within(lng, 180)) located.push({ site, x: lng, y: -lat });
    else unlocated.push(site);
  }
  return { located, unlocated };
}

const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));

/** The 2:1 part of the world that holds every point with a margin; the world when there is none. */
export function mapView(points: readonly { x: number; y: number }[]): MapView {
  if (points.length === 0) return WORLD;
  const xs = points.map((p) => p.x);
  const ys = points.map((p) => p.y);
  const [left, right] = [Math.min(...xs), Math.max(...xs)];
  const [top, bottom] = [Math.min(...ys), Math.max(...ys)];
  const width = clamp(Math.max((right - left) * 1.3, (bottom - top) * 2.6), MIN_WIDTH, WORLD.width);
  const height = width / 2;
  return {
    x: clamp((left + right - width) / 2, WORLD.x, WORLD.x + WORLD.width - width),
    y: clamp((top + bottom - height) / 2, WORLD.y, WORLD.y + WORLD.height - height),
    width,
    height,
  };
}

/** The badge of a site's state. */
export function siteState(site: GeoSiteSummary): { label: string; tone: Tone } {
  return site.health_state ? healthState(site.health_state) : { label: 'No devices', tone: 'neutral' };
}

/** "2 down, 1 warning, 4 OK": the site's hosts by state, worst first; empty with no host. */
export function siteCounts(site: Pick<GeoSiteSummary, 'health_counts'>): string {
  return SEVERITY.filter((state) => (site.health_counts?.[state] ?? 0) > 0)
    .map((state) => `${site.health_counts?.[state]} ${state === 'ok' ? 'OK' : state}`)
    .join(', ');
}
