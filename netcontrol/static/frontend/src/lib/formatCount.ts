/** Above this a count no longer fits a stat tile with separators (and is past exact integers). */
const SCIENTIFIC_FROM = 1e15;

/**
 * A count with thousands separators: 65536 -> "65,536". Counts too large to
 * show in full (an IPv6 /64 holds 1.8e19 addresses) use scientific notation:
 * "1.84E19". Missing or non-numeric values read as 0.
 */
export function formatCount(value: unknown): string {
  const n = Number(value ?? 0);
  if (!Number.isFinite(n)) return '0';
  if (Math.abs(n) >= SCIENTIFIC_FROM) {
    return n.toLocaleString(undefined, { notation: 'scientific', maximumFractionDigits: 2 });
  }
  return n.toLocaleString();
}

/** A count and its noun: 1 -> "1 host", 1200 -> "1,200 hosts". */
export function countLabel(n: number, one: string, many: string): string {
  return `${formatCount(n)} ${n === 1 ? one : many}`;
}

/** The first `max` names, then how many more: "A", "A and B", "A, B and C", "A, B, C and 4 more". */
export function joinNames(names: readonly string[], max = 3): string {
  if (names.length <= 1) return names[0] ?? '';
  if (names.length <= max) return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  return `${names.slice(0, max).join(', ')} and ${formatCount(names.length - max)} more`;
}
