/**
 * QoS class statistics of Cisco IOS / IOS XE hosts read by the monitoring
 * poll (docs/monitoring.md#qos-policy-monitoring): a host's newest read, one
 * class's history, and the classes dropping the most across the fleet.
 */
import { useQuery } from '@tanstack/react-query';

import { apiRequest } from './client';
import { usePreviousPeriod } from '@/lib/compare';
import { rangeQuery } from '@/lib/timeRangeMap';

export interface QosClass {
  if_index: number;
  if_name: string;
  /** "main interface", "subinterface", "VLAN port", ... */
  if_type: string;
  /** The interface as the alert keys and series labels name it. */
  interface: string;
  direction: 'input' | 'output' | string;
  policy: string;
  class: string;
  /** "<parent policy>/<parent class>" of a nested policy; "" at the top. */
  parent: string;
  parent_policy: string;
  parent_class: string;
  path: string;
  /** A priority queue, or a name matching the priority class patterns. */
  priority: boolean;
  priority_queue: boolean;
  policed: boolean;
  offered_bps: number | null;
  post_bps: number | null;
  drop_bps: number | null;
  drop_pps: number | null;
  drop_pct: number | null;
  nobuf_drop_pps: number | null;
  queue_depth_bytes: number | null;
  queue_discard_pps: number | null;
  police_conformed_bps: number | null;
  police_exceeded_bps: number | null;
  police_violated_bps: number | null;
  /** Reads in a row with drops past the class's threshold. */
  streak: number;
  alerting: boolean;
  /** False for class-default when its drops do not alert. */
  watched: boolean;
  /** The labels of the class's samples (JSON text). */
  labels: string;
}

/** GET /api/monitoring/hosts/{host_id}/qos. */
export interface HostQos {
  host_id: number;
  /** Whether the host's platform is read (Cisco IOS, IOS XE). */
  applies: boolean;
  enabled: boolean;
  interval_seconds: number;
  read_at: string | null;
  class_count: number;
  /** Classes past the per-host cap, not read. */
  truncated: number;
  classes: QosClass[];
}

export type QosSeriesMetric =
  | 'qos_class_offered_bps'
  | 'qos_class_post_bps'
  | 'qos_class_drop_bps'
  | 'qos_class_drop_pct'
  | 'qos_class_queue_depth_bytes';

/** GET /api/monitoring/hosts/{host_id}/qos/history. */
export interface QosClassHistory {
  host_id: number;
  range: string;
  source: 'raw' | 'hourly' | 'daily' | string;
  labels: string;
  series: Record<QosSeriesMetric | string, [string, number][]>;
}

export interface QosTopClass extends QosClass {
  host_id: number;
  hostname: string;
  read_at: string | null;
}

export function useHostQos(hostId: number | null) {
  return useQuery<HostQos>({
    queryKey: ['host-qos', hostId],
    queryFn: ({ signal }) => apiRequest<HostQos>(`/monitoring/hosts/${hostId}/qos`, { signal }),
    enabled: hostId != null,
  });
}

export function useQosClassHistory(hostId: number | null, cls: QosClass | null, range: string, compare = false) {
  const queryKey = ['host-qos-history', hostId, cls?.labels ?? null, range];
  const readWindow = (window: Record<string, string>, signal: AbortSignal) => {
    const params = new URLSearchParams({
      if_name: cls!.interface,
      direction: cls!.direction,
      policy: cls!.policy,
      class: cls!.class,
      parent: cls!.parent,
      ...window,
    });
    return apiRequest<QosClassHistory>(`/monitoring/hosts/${hostId}/qos/history?${params.toString()}`, { signal });
  };
  const on = hostId != null && cls != null;
  const current = useQuery<QosClassHistory>({
    queryKey,
    queryFn: ({ signal }) => readWindow(rangeQuery(range), signal),
    enabled: on,
  });
  const previous = usePreviousPeriod(queryKey, range, on && compare, readWindow);
  return { ...current, previous: compare ? previous : undefined };
}

export function useQosTopDrops(limit = 20) {
  return useQuery<{ classes: QosTopClass[] }>({
    queryKey: ['qos-top-drops', limit],
    queryFn: ({ signal }) =>
      apiRequest<{ classes: QosTopClass[] }>(`/monitoring/qos/top-drops?limit=${limit}`, { signal }),
  });
}
