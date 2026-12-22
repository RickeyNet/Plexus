import { useMemo } from 'react';

import { useBaselineChart } from '@/api/baselines';

import { baselineBandCaption, baselineBandForPoints } from './baselineBand';
import { parseBackendDate } from './datetime';
import type { ChartBand, TimeSeries } from './echart';

/**
 * The learned normal band of a device's metric over the span of `series`
 * (`lib/baselineBand.ts`), with the caption that says what it is. Nothing
 * (an empty band, a null caption) while it loads, when the metric has no
 * baseline, or when the caller may not read it.
 */
export function useBaselineBand(
  hostId: number | null | undefined,
  metric: string | null,
  series: readonly TimeSeries[],
  enabled = true,
): { band: ChartBand[]; caption: string | null } {
  const chart = useBaselineChart(hostId, metric, enabled);
  return useMemo(() => {
    const data = chart.data;
    if (!data) return { band: [], caption: null };
    const times = series.flatMap((s) => s.data.map((p) => parseBackendDate(p.time)?.getTime() ?? NaN));
    const band = baselineBandForPoints(data.bands, times);
    return { band, caption: band.length ? baselineBandCaption(data.sensitivity, data.rule?.name) : null };
  }, [chart.data, series]);
}
