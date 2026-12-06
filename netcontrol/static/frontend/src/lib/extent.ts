/**
 * Largest and smallest of a list of numbers, without spreading the list into
 * the arguments of `Math.max` / `Math.min` (a long list overflows the call
 * stack there). Values that are not finite are skipped; a list with no
 * finite value gives `fallback`.
 */
export function maxOf(values: Iterable<number>, fallback = 0): number {
  let best: number | null = null;
  for (const v of values) {
    if (Number.isFinite(v) && (best === null || v > best)) best = v;
  }
  return best ?? fallback;
}

export function minOf(values: Iterable<number>, fallback = 0): number {
  let best: number | null = null;
  for (const v of values) {
    if (Number.isFinite(v) && (best === null || v < best)) best = v;
  }
  return best ?? fallback;
}
