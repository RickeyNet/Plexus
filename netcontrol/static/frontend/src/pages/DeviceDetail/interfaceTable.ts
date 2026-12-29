import { compareNumber, compareText, type Comparator } from '@/lib/useTableSort';

import { isLoopback, isMgmt, isPortChannel, isTunnel, isVlan } from './format';

/** The columns an interface table sorts by. */
export type InterfaceColumn = 'name' | 'alias' | 'status' | 'speed' | 'in' | 'out' | 'util';

/** The fields of an interface row the search and the sort read. */
export interface InterfaceRow {
  if_index: number;
  name: string;
  alias?: string | null;
  status: string;
  /** The mark shown in place of the status (left out, or not reported now). */
  off?: string;
  speed_mbps: number;
  in_rate_bps: number | null;
  out_rate_bps: number | null;
  utilization_pct: number | null;
}

/** Name order: numeric-aware, so Gi1/0/2 comes before Gi1/0/10. */
export const byInterfaceName: Comparator<InterfaceRow> = (a, b) => compareText(a.name, b.name);

/**
 * Ascending comparators. A missing alias sorts as empty (first ascending, last
 * descending); equal values keep the device's own order through `byInterfaceName`
 * and then the interface index.
 */
export const INTERFACE_COMPARATORS: Record<InterfaceColumn, Comparator<InterfaceRow>> = {
  name: byInterfaceName,
  alias: (a, b) => compareText(a.alias?.trim(), b.alias?.trim()),
  status: (a, b) => compareText(a.status, b.status),
  speed: (a, b) => compareNumber(a.speed_mbps, b.speed_mbps),
  in: (a, b) => compareNumber(a.in_rate_bps, b.in_rate_bps),
  out: (a, b) => compareNumber(a.out_rate_bps, b.out_rate_bps),
  util: (a, b) => compareNumber(a.utilization_pct, b.utilization_pct),
};

/** Busiest first for the rate columns, the others ascending. */
export const INTERFACE_FIRST_DIR = { in: 'desc', out: 'desc', util: 'desc' } as const;

export const INTERFACE_TIE_BREAK: Comparator<InterfaceRow> = (a, b) =>
  byInterfaceName(a, b) || a.if_index - b.if_index;

/**
 * The rows whose name, alias or status (or the mark shown in its place) contain every word of `query`
 * (case-insensitive). A blank query keeps all rows; a missing alias matches
 * nothing, so an alias-only search leaves out the interfaces without one.
 */
export function filterInterfaces<T extends InterfaceRow>(rows: readonly T[], query: string): T[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return [...rows];
  return rows.filter((r) => {
    const hay = `${r.name}\n${r.alias ?? ''}\n${r.off ?? r.status}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

/**
 * Names of the interfaces in the tables that have the critical column
 * (physical, port-channel and tunnel). Pass every interface, not the rows a
 * search left: a critical interface the search hides is not missing.
 */
export function criticalTableNames(rows: readonly { name: string }[]): string[] {
  return rows
    .filter((i) => !isVlan(i.name) && (isPortChannel(i.name) || isTunnel(i.name) || !(isLoopback(i.name) || isMgmt(i.name))))
    .map((i) => i.name);
}

/**
 * Status badge counts for the whole device. Pass every interface, not the rows
 * a search left: the badges describe the device, so a search that hides a down
 * critical interface must not hide its badge.
 */
export function statusCounts(
  rows: readonly { name: string; status: string }[],
  criticalNames: { has(name: string): boolean } | null,
): { up: number; down: number; adminDown: number; criticalDown: number } {
  const count = (status: string) => rows.filter((i) => i.status === status).length;
  return {
    up: count('up'),
    down: count('down'),
    adminDown: count('admin_down'),
    criticalDown: criticalNames
      ? rows.filter((i) => i.status === 'down' && criticalNames.has(i.name)).length
      : 0,
  };
}
