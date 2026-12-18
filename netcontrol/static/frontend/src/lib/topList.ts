// The Top lists page: the chosen count and period live in the address, so a
// copied link shows the same list. Anything else falls back to the default.

export const TOP_LIST_COUNTS = [5, 10, 20, 50, 100] as const;
export const DEFAULT_TOP_COUNT = 10;

export const TOP_LIST_PERIODS = ['1h', '6h', '24h'] as const;
export type TopListPeriod = (typeof TOP_LIST_PERIODS)[number];
export const DEFAULT_TOP_PERIOD: TopListPeriod = '6h';

/** The count of `?count=`: one of the offered counts, else 10. */
export function parseTopCount(raw: string | null | undefined): number {
  const n = Number(raw);
  return (TOP_LIST_COUNTS as readonly number[]).includes(n) ? n : DEFAULT_TOP_COUNT;
}

/** The period of `?period=`: 1h, 6h or 24h, else 6h. */
export function parseTopPeriod(raw: string | null | undefined): TopListPeriod {
  return (TOP_LIST_PERIODS as readonly string[]).includes(raw ?? '') ? (raw as TopListPeriod) : DEFAULT_TOP_PERIOD;
}

/** Utilization percent with one decimal: "42.5%"; a value under 0.05 shows "<0.1%". */
export function formatUtilization(pct: number): string {
  if (pct > 0 && pct < 0.05) return '<0.1%';
  return `${pct.toFixed(1)}%`;
}

/** An interface link speed: "10 Gbps", "100 Mbps", "-" when unknown. */
export function formatSpeed(mbps: number | null | undefined): string {
  if (!mbps || mbps <= 0) return '-';
  return mbps >= 1000 ? `${Number((mbps / 1000).toPrecision(3))} Gbps` : `${mbps} Mbps`;
}

/** A stored UTC time ("2026-12-18 03:20:37") in the viewer's local time; the text itself when it is not a time. */
export function formatChangeTime(stored: string | null | undefined): string {
  if (!stored) return '-';
  const at = new Date(`${stored.replace(' ', 'T').replace(/Z$/, '')}Z`);
  return Number.isNaN(at.getTime()) ? stored : at.toLocaleString();
}

/** Packet loss percent with one decimal: "12.5%"; a value under 0.05 shows "<0.1%". */
export const formatLoss = formatUtilization;

/** A response time in milliseconds: "42 ms", "1.5 s" from 1000 ms, "<1 ms" under one. */
export function formatResponseTime(ms: number): string {
  if (ms >= 1000) return `${Number((ms / 1000).toPrecision(3))} s`;
  if (ms > 0 && ms < 1) return '<1 ms';
  return `${Math.round(ms)} ms`;
}
