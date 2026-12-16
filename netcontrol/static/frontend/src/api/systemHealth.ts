import { useQuery } from '@tanstack/react-query';

import { apiRequest } from './client';

/** Whether Plexus's own poll loop is behind (`netcontrol.poller_health`). */
export interface PollLoopState {
  enabled: boolean;
  /** The global interval, or the loop's last planned sleep when longer. */
  interval_seconds: number;
  behind_after_intervals: number;
  last_sweep_finished_at: string | null;
  seconds_since_sweep: number | null;
  behind: boolean;
  /** The open `poller_behind` alert, if any. */
  alert_id: number | null;
}

/** One stored monitoring sweep. */
export interface PollSweep {
  id: number;
  finished_at: string | null;
  duration_seconds: number;
  manual: boolean;
  targets: number;
  due: number;
  polled: number;
  failed: number;
  backed_off: number;
  late: number;
  not_due: number;
  remote: number;
  alerts_created: number;
}

/** One background loop: its task in this process and its stored heartbeat. */
export interface LoopHeartbeat {
  name: string;
  /** `unknown`: not started by the process that answered. */
  task: 'running' | 'died' | 'stopped' | 'unknown';
  died_with: string;
  /** False: the loop does not store its passes (only its task is known). */
  reports_passes: boolean;
  last_finished_at: string | null;
  last_duration_seconds: number | null;
  last_failed_at: string | null;
  last_error: string;
  passes: number;
  failures: number;
}

export type ReceiverCounters = Record<string, number | boolean>;

export interface DeliveryQueue {
  kind: 'notification' | 'siem' | 'webhook';
  id: string;
  name: string;
  depth: number;
  size: number;
  dropped_queue_full: number;
}

export interface SystemHealth {
  poll_loop: PollLoopState;
  sweeps: PollSweep[];
  loops: LoopHeartbeat[];
  receivers: Record<'syslog' | 'trap' | 'events' | 'flow', ReceiverCounters>;
  queues: DeliveryQueue[];
}

/** Settings > System > System health (admin only). */
export function useSystemHealth() {
  return useQuery<SystemHealth>({
    queryKey: ['admin', 'system-health'],
    queryFn: ({ signal }) => apiRequest('/admin/system-health', { signal }),
    refetchInterval: 30_000,
  });
}
