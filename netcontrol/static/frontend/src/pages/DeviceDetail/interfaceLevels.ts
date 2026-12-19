/**
 * What an interface's detail says about its load and its optic: utilization
 * percent from the traffic samples of the range, and the light-level alarm
 * the device raised for the port. Plexus holds no light-level reading for an
 * optic inside its thresholds, so that case is told, not drawn as zero.
 */
import type { InterfaceTimeSeriesEntry } from '@/api/deviceDetail';
import type { DeviceNeighbor } from '@/api/deviceNeighbors';
import type { MonitoringAlert } from '@/api/monitoring';
import { normalizeIfaceName } from '@/pages/Topology/helpers';

export interface InterfaceLoad {
  /** The link speed in Mbit/s from the newest sample; null when the device reports none (0 or absent). */
  speedMbps: number | null;
  /** Utilization of the newest sample that has one, in percent (the larger of in and out over the speed); null with no speed or no sample. */
  latestPct: number | null;
  /** The highest utilization among the samples of the range. */
  peakPct: number | null;
  /** The newest sample's rates in bit/s. */
  inBps: number | null;
  outBps: number | null;
  /** The samples of the range (0: nothing to show). */
  samples: number;
}

const finite = (v: number | null | undefined): v is number => typeof v === 'number' && Number.isFinite(v);
const time = (r: InterfaceTimeSeriesEntry) => Date.parse(r.sampled_at) || 0;

/**
 * The load of one interface from its samples (any order). On ranges over 6 h
 * the rows are bucket averages, so `latest` (the server's newest raw sample of
 * this interface, empty for the daily and hourly tiers and for past windows)
 * gives the newest rates when it holds one; the peak stays the highest row.
 */
export function interfaceLoad(
  rows: readonly InterfaceTimeSeriesEntry[],
  latest: readonly InterfaceTimeSeriesEntry[] = [],
): InterfaceLoad {
  const sorted = [...rows].sort((a, b) => time(a) - time(b));
  const raw = [...latest].sort((a, b) => time(a) - time(b));
  const newest = raw[raw.length - 1] ?? sorted[sorted.length - 1];
  const newestFirst = [...sorted, ...raw].reverse();
  const speed = newestFirst.find((r) => finite(r.if_speed_mbps) && r.if_speed_mbps > 0)?.if_speed_mbps ?? null;
  const pcts = sorted.map((r) => r.utilization_pct).filter(finite);
  const newestWithPct = newestFirst.find((r) => finite(r.utilization_pct));
  return {
    // Percent is the server's (max of in and out over the speed); with no speed there is none to show.
    speedMbps: speed,
    latestPct: speed == null ? null : (newestWithPct?.utilization_pct ?? null),
    peakPct: speed == null || pcts.length === 0 ? null : Math.max(...pcts),
    inBps: finite(newest?.in_rate_bps) ? newest.in_rate_bps : null,
    outBps: finite(newest?.out_rate_bps) ? newest.out_rate_bps : null,
    samples: sorted.length,
  };
}

/** The pct as shown: one decimal, a dash for none. */
export function formatPct(pct: number | null): string {
  return pct == null ? '-' : `${pct.toFixed(1)}%`;
}

const escapeRegex = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/**
 * The open optic light-level alarms that name this interface. The alert's
 * message is the sensor's name, its reading in brackets and its state, so the
 * interface is matched by its name as a whole token (Te1/0/1, not Te1/0/10).
 */
export function opticAlarms(alerts: readonly MonitoringAlert[], ifName: string): MonitoringAlert[] {
  const name = ifName.trim();
  if (!name) return [];
  const token = new RegExp(`(^|[^A-Za-z0-9/.-])${escapeRegex(name)}($|[^A-Za-z0-9/.-])`, 'i');
  const key = normalizeIfaceName(name);
  // The message may spell the port in its other form (Te1/0/1 for TenGigabitEthernet1/0/1).
  const spelled = (message: string) =>
    message.split(/[\s(),;[\]]+/).some((word) => normalizeIfaceName(word) === key);
  return alerts.filter(
    (a) => a.metric === 'optic_level_alarm' && !a.cleared_at && (token.test(a.message || '') || spelled(a.message || '')),
  );
}

/**
 * The neighbors heard on one interface (the device's own port name matches
 * whatever its short or long form: `Te1/0/1` and `TenGigabitEthernet1/0/1`).
 * The server already left out neighbors the user may not read, so a peer
 * missing here is also one that is unknown or not readable: nothing tells
 * those apart.
 */
export function interfaceNeighbors(neighbors: readonly DeviceNeighbor[], name: string): DeviceNeighbor[] {
  const key = normalizeIfaceName(name);
  if (!key) return [];
  return neighbors.filter((n) => normalizeIfaceName(n.local_interface) === key);
}
