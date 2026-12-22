import type { DeliveryQueue, LoopHeartbeat, PollLoopState, ReceiverCounters } from '@/api/systemHealth';
import { formatRelativeTime } from '@/lib/datetime';
import type { Tone } from '@/lib/severity';

/** The task state of a background loop as a badge. */
export const LOOP_TASK_LABELS: Record<LoopHeartbeat['task'], { label: string; tone: Tone }> = {
  running: { label: 'Running', tone: 'success' },
  died: { label: 'Died', tone: 'danger' },
  stopped: { label: 'Finished', tone: 'neutral' },
  unknown: { label: 'Other process', tone: 'neutral' },
};

export const QUEUE_KIND_LABELS: Record<DeliveryQueue['kind'], string> = {
  notification: 'Notification channel',
  siem: 'SIEM sink',
  webhook: 'Event webhook',
};

/** A duration in seconds, short: "0.4 s", "12 s", "3m 5s". */
export function formatSeconds(seconds: number | null | undefined): string {
  if (seconds == null) return '-';
  if (seconds < 10) return `${seconds.toFixed(1)} s`;
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}m ${whole % 60}s`;
}

/** The one line that says whether the poll loop keeps up. */
export function pollLoopSummary(loop: PollLoopState, now: number = Date.now()): string {
  if (!loop.enabled) return 'Polling is off.';
  const every = `every ${formatSeconds(loop.interval_seconds)}`;
  if (!loop.last_sweep_finished_at) return `No sweep finished yet (${every}).`;
  return `Last sweep finished ${formatRelativeTime(loop.last_sweep_finished_at, now)} (${every}).`;
}

/** Datagrams a receiver dropped, summed over every reason it counts. */
export function receiverDropped(counters: ReceiverCounters | undefined): number {
  if (!counters) return 0;
  return Object.entries(counters).reduce(
    (sum, [key, value]) => (key.startsWith('dropped') || key === 'decode_dropped') && typeof value === 'number' ? sum + value : sum,
    0,
  );
}
