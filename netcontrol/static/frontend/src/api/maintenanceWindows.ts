import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

// ── Types ──────────────────────────────────────────────────────────────────

export type WindowRecurrence = 'none' | 'daily' | 'weekly' | 'monthly';
export type WindowPolicy =
  | 'allow_changes'
  | 'block_outside_window'
  | 'warn_outside_window';

export interface MaintenanceWindowScope {
  group_id: number;
  group_name?: string | null;
}

export interface MaintenanceWindow {
  id: number;
  name: string;
  description: string;
  start_at: string;
  end_at: string;
  recurrence: WindowRecurrence;
  weekday_mask: number;
  policy: WindowPolicy;
  enabled: number;
  /** 1: while in force, the alerts of the hosts it covers are suppressed. */
  silence_alerts?: number;
  /** 1: its time is left out of those hosts' SLA and availability uptime. */
  exclude_from_sla?: number;
  created_by?: string | null;
  created_at?: string | null;
  group_ids: number[];
  scopes: MaintenanceWindowScope[];
  is_active?: boolean;
}

export interface MaintenanceWindowPayload {
  name: string;
  description?: string;
  start_at: string;
  end_at: string;
  recurrence: WindowRecurrence;
  weekday_mask: number;
  policy: WindowPolicy;
  enabled: boolean;
  silence_alerts: boolean;
  exclude_from_sla: boolean;
  group_ids: number[];
}

export interface GateVerdict {
  allowed: boolean;
  reason: string;
  policy: string;
  warning: string;
  window: MaintenanceWindow | null;
}

// ── Queries ────────────────────────────────────────────────────────────────

export function useMaintenanceWindows() {
  return useQuery<MaintenanceWindow[]>({
    queryKey: ['maintenance-windows'],
    queryFn: ({ signal }) => apiRequest('/maintenance-windows', { signal }),
  });
}

export function useMaintenanceWindow(id: number | null) {
  return useQuery<MaintenanceWindow>({
    queryKey: ['maintenance-window', id],
    queryFn: ({ signal }) => apiRequest(`/maintenance-windows/${id}`, { signal }),
    enabled: id != null,
    // Only the edit form reads this, and it must seed from the server's
    // current values: drop the cached copy as soon as the form closes.
    gcTime: 0,
  });
}

// ── Mutations ──────────────────────────────────────────────────────────────

function invalidate(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ['maintenance-windows'] });
}

export function useCreateMaintenanceWindow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: MaintenanceWindowPayload) =>
      apiRequest<{ id: number }>('/maintenance-windows', {
        method: 'POST',
        body: data,
      }),
    onSuccess: () => invalidate(qc),
  });
}

export function useUpdateMaintenanceWindow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<MaintenanceWindowPayload> }) =>
      apiRequest(`/maintenance-windows/${id}`, {
        method: 'PUT',
        body: data,
      }),
    onSuccess: () => invalidate(qc),
  });
}

export function useDeleteMaintenanceWindow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/maintenance-windows/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidate(qc),
  });
}

// ── Weekday mask helpers ────────────────────────────────────────────────────

export const WEEKDAYS: Array<{ bit: number; short: string; label: string }> = [
  { bit: 1 << 0, short: 'Mon', label: 'Monday' },
  { bit: 1 << 1, short: 'Tue', label: 'Tuesday' },
  { bit: 1 << 2, short: 'Wed', label: 'Wednesday' },
  { bit: 1 << 3, short: 'Thu', label: 'Thursday' },
  { bit: 1 << 4, short: 'Fri', label: 'Friday' },
  { bit: 1 << 5, short: 'Sat', label: 'Saturday' },
  { bit: 1 << 6, short: 'Sun', label: 'Sunday' },
];

export function formatWeekdayMask(mask: number): string {
  return WEEKDAYS.filter((d) => mask & d.bit)
    .map((d) => d.short)
    .join(', ');
}

/** The repeat choices of a maintenance window or an alert suppression. */
export const RECURRENCE_LABEL: Record<WindowRecurrence, string> = {
  none: 'One-shot',
  daily: 'Daily',
  weekly: 'Weekly',
  monthly: 'Monthly',
};

/** "Weekly: Mon, Wed", "Monthly", or "" for a one-shot schedule. */
export function describeRecurrence(recurrence: string | null | undefined, mask: number | null | undefined): string {
  if (!recurrence || recurrence === 'none') return '';
  const label = RECURRENCE_LABEL[recurrence as WindowRecurrence] ?? recurrence;
  return recurrence === 'weekly' && mask ? `${label}: ${formatWeekdayMask(mask)}` : label;
}

export function toggleWeekdayBit(mask: number, bit: number): number {
  return mask & bit ? mask & ~bit : mask | bit;
}
