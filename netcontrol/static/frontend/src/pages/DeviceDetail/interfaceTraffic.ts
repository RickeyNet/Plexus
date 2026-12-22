/** The traffic lines of one interface's samples, on the Interfaces tab and in its detail. */
import type { InterfaceTimeSeriesEntry, InterfaceTimeSeriesResult } from '@/api/deviceDetail';
import type { TimeSeries } from '@/lib/echart';

export function interfaceRows(result: InterfaceTimeSeriesResult | undefined, ifIndex: number | null) {
  return (result?.data || result?.interfaces || []).filter((d) => d.if_index === ifIndex);
}

export function trafficSeries(rows: InterfaceTimeSeriesEntry[]): TimeSeries[] {
  return [
    { name: 'In (bps)', data: rows.map((d) => ({ time: d.sampled_at, value: d.in_rate_bps || 0 })), color: 'var(--info)' },
    { name: 'Out (bps)', data: rows.map((d) => ({ time: d.sampled_at, value: d.out_rate_bps || 0 })), color: 'var(--warning)' },
  ];
}
