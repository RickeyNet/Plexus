import { useQueries } from '@tanstack/react-query';

import { apiRequest } from './client';
import {
  type HostAlertMark,
  type HostConfigChangeMark,
  type HostDeploymentMark,
  type MetricsQueryResponse,
  hostAlertMarksQuery,
  hostConfigChangeMarksQuery,
  hostDeploymentMarksQuery,
} from './dashboard';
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

/** The events of one device inside the range: its alerts, config changes and deployments. */
export interface HostMarkSet {
  hostId: number;
  alerts: HostAlertMark[];
  changes: HostConfigChangeMark[];
  deployments: HostDeploymentMark[];
}

/**
 * The event marks of each device in `hostIds` (the page's devices, once each),
 * from the same queries the device pages use, so their cache is shared. A
 * device whose read fails or is not allowed to the caller has no marks; the
 * lines are still drawn.
 */
export function useCompareMarks(hostIds: readonly number[], range: string): HostMarkSet[] {
  return useQueries({
    queries: hostIds.flatMap((id) => [
      hostAlertMarksQuery(id, range),
      hostConfigChangeMarksQuery(id, range),
      hostDeploymentMarksQuery(id, range),
    ]),
    combine: (results) =>
      hostIds.map((hostId, i) => ({
        hostId,
        alerts: (results[i * 3].data ?? []) as HostAlertMark[],
        changes: (results[i * 3 + 1].data ?? []) as HostConfigChangeMark[],
        deployments: (results[i * 3 + 2].data ?? []) as HostDeploymentMark[],
      })),
  });
}
