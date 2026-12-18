import { useQueries } from '@tanstack/react-query';

import { apiRequest } from './client';
import type { MetricsQueryResponse } from './dashboard';
import type { InterfaceTimeSeriesResult } from './deviceDetail';
import { type CompareSeries } from '@/lib/metricCompare';
import { rangeQuery } from '@/lib/timeRangeMap';

/**
 * What each series of the comparison page reads, in the order of `series`: a
 * device metric from `/metrics/query`, an interface from the host's
 * `/metrics/interfaces` listing. Series of one device and range share a
 * query (and the cache of the device page's own charts), and a failed read
 * of one series leaves the others drawn.
 */
export function useCompareData(series: readonly CompareSeries[], range: string) {
  return useQueries({
    queries: series.map((s) =>
      s.kind === 'metric'
        ? {
            queryKey: ['metrics-query', s.metric, String(s.hostId), range, 'auto', null],
            queryFn: ({ signal }: { signal: AbortSignal }) =>
              apiRequest<MetricsQueryResponse>(
                `/metrics/query?${new URLSearchParams({ metric: s.metric, host: String(s.hostId), ...rangeQuery(range), step: 'auto' })}`,
                { signal },
              ),
          }
        : {
            queryKey: ['interface-timeseries', s.hostId, range],
            queryFn: ({ signal }: { signal: AbortSignal }) =>
              apiRequest<InterfaceTimeSeriesResult>(
                `/metrics/interfaces/${s.hostId}?${new URLSearchParams(rangeQuery(range))}`,
                { signal },
              ),
          },
    ),
  });
}
