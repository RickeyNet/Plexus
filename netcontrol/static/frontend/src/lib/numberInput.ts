/**
 * Parse the text of a number field into an integer clamped to [min, max].
 *
 * Number inputs should hold their raw text in state so the field can be
 * cleared and retyped; coercing on every keystroke (`Number(v) || default`)
 * snaps an empty field back to the default and makes it impossible to edit.
 * Call this when the value is consumed (submit), not on change.
 */
export function parseBoundedInt(
  text: string,
  min: number,
  max: number,
  fallback: number,
): number {
  const n = Number.parseInt(text.trim(), 10);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, n));
}

/**
 * Parse the text of a decimal field that must hold a number: the number, or
 * null when the text is blank, not a finite number, or below `min`. Unlike
 * `parseFloat(text) || 0` it does not turn junk ("12abc", "") into a value,
 * so the caller can refuse the save and say which field is wrong.
 */
export function parseFiniteNumber(text: string, min = -Infinity): number | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) && n >= min ? n : null;
}
