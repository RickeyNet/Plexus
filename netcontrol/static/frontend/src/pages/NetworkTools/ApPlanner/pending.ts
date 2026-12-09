// APs that need a location, as the server counts them for the Dashboard
// (GET /api/geo/aps/pending): new from Meraki (`needs_review`), or imported,
// not placed and not put aside by hand (not locked); and the words the page
// uses for them (a failed floor move, the APs an import added).
import type { ApPlacement, PendingApSite, PendingAps } from '@/api/apPlanner';
import { ApiError } from '@/api/client';

export function isPendingAp(ap: Pick<ApPlacement, 'needs_review' | 'org_ref' | 'x_pct' | 'y_pct' | 'locked'>): boolean {
  if (ap.needs_review) return true;
  return ap.org_ref !== null && (ap.x_pct == null || ap.y_pct == null) && !ap.locked;
}

/** A floor's APs split into those that need a location (new first) and the rest, each in list order. */
export function splitPending<T extends ApPlacement>(aps: readonly T[]): { pending: T[]; rest: T[] } {
  const pending: T[] = [];
  const rest: T[] = [];
  for (const ap of aps) (isPendingAp(ap) ? pending : rest).push(ap);
  pending.sort((a, b) => Number(b.needs_review) - Number(a.needs_review));
  return { pending, rest };
}

export interface OtherFloorsPending {
  /** APs of the site that need a location on floors other than the open one. */
  count: number;
  /** The floors named in the server's list (it names the first few APs), in list order. */
  floors: { floor_id: number; floor_name: string }[];
}

/**
 * What the pending list says about the site's other floors. The site's
 * `count` covers every floor; the open floor's share is taken off it: the
 * larger of `pendingHere` (from the open floor's APs) and the APs the list
 * names on it (the list may be older than an AP placed since). The list
 * names only a few APs, so the count may be larger than the floors named.
 */
export function otherFloorsPending(
  pending: PendingAps | undefined,
  siteId: number | null,
  floorId: number | null,
  pendingHere: number,
): OtherFloorsPending | null {
  const site: PendingApSite | undefined = pending?.sites.find((s) => s.site_id === siteId);
  if (!site) return null;
  const elsewhere = site.aps.filter((ap) => ap.floor_id !== floorId);
  const listedHere = site.aps.length - elsewhere.length;
  const count = Math.max(site.count - Math.max(pendingHere, listedHere), elsewhere.length);
  if (count <= 0) return null;
  const floors: OtherFloorsPending['floors'] = [];
  for (const ap of elsewhere) {
    if (!floors.some((f) => f.floor_id === ap.floor_id)) floors.push({ floor_id: ap.floor_id, floor_name: ap.floor_name });
  }
  return { count, floors };
}

/** The Floor field's message when moving an AP to another floor failed. */
export function floorMoveError(e: unknown): string {
  if (e instanceof ApiError && e.status === 409) return 'An AP with this serial is already on that floor.';
  if (e instanceof ApiError && e.status === 403) return 'You may not change that floor.';
  return `Not moved: ${e instanceof Error ? e.message : String(e)}`;
}

/**
 * The note on the APs an import added (`reimport` of the job result). A run
 * of a network linked before marks them New; a first import marks none.
 */
export function newApsNote(reimport: boolean): string {
  return reimport ? 'marked New: they need a location' : 'first import of this network: none is marked New';
}
