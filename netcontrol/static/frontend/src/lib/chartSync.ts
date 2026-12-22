import { echarts } from './echart-core';

/** The part of an ECharts instance the cursor sync needs. */
export interface SyncableChart {
  group: string;
}

/**
 * Put `chart` in a cursor group, or take it out (`group` undefined). Charts in
 * one group show the hover cursor and tooltip at the same time on each:
 * ECharts hands the pointer's x value, not its pixel, to the other charts.
 */
export function setCursorGroup(chart: SyncableChart, group: string | undefined): void {
  chart.group = group ?? '';
  if (group) echarts.connect(group);
}

/**
 * The time window (ms since the epoch) that holds every point of every series,
 * given as `[min, max]`; undefined when there is no point. Charts given the
 * same window put one timestamp at the same place, whatever each one plots.
 */
export function sharedTimeWindow(
  charts: readonly { series: readonly { data: readonly { time: string }[] }[] }[],
  toMs: (time: string) => number | string,
): [number, number] | undefined {
  let min = Infinity;
  let max = -Infinity;
  for (const c of charts) {
    for (const s of c.series) {
      for (const p of s.data) {
        const t = toMs(p.time);
        if (typeof t !== 'number' || !Number.isFinite(t)) continue;
        if (t < min) min = t;
        if (t > max) max = t;
      }
    }
  }
  return min <= max ? [min, max] : undefined;
}
