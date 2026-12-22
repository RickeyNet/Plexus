import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export type BaselineSeverity = 'info' | 'warning' | 'critical';

/**
 * A baseline deviation rule (`/api/baseline-rules`): a polled metric that
 * alerts when a reading leaves the band learned for its hour of the week
 * (`sensitivity` standard deviations either side of the mean).
 */
export interface BaselineRule {
  id: number;
  name: string;
  description: string;
  metric_name: string;
  /** Scope: one device, or an inventory group (null: every device). */
  host_id: number | null;
  group_id: number | null;
  sensitivity: number;
  /** The fewest samples behind an hour's baseline before it is read. */
  min_samples: number;
  learning_days: number;
  enabled: boolean;
  severity: string;
  cooldown_minutes: number;
  created_by?: string;
  created_at?: string;
  updated_at?: string;
}

export interface BaselineRuleBody {
  name: string;
  description?: string;
  metric_name: string;
  host_id: number | null;
  group_id: number | null;
  sensitivity: number;
  min_samples: number;
  learning_days: number;
  enabled: boolean;
  severity: BaselineSeverity;
  cooldown_minutes: number;
}

/** The normal band of one hour: `sensitivity` standard deviations either side of `avg`. */
export interface BaselineBand {
  avg: number;
  stddev: number;
  lower: number;
  upper: number;
  sample_count: number;
  /** Learned from every day at this hour, not this weekday's own baseline. */
  any_day: boolean;
}

/** `GET /api/baselines/{host_id}/{metric}/chart`. */
export interface BaselineChart {
  host_id: number;
  metric: string;
  sensitivity: number;
  min_samples: number;
  /** The enabled rule whose sensitivity the band uses; null: none covers the device (2 sigma). */
  rule: { id: number; name: string } | null;
  /** The 24 any-day hours (UTC). */
  hours: ({ hour: number } & Partial<BaselineBand>)[];
  /** 168 entries, index `day_of_week * 24 + hour` (UTC, Monday 0); null: no baseline for that hour. */
  bands: (BaselineBand | null)[];
}

const RULES_PATH = '/baseline-rules';
const RULES_KEY = ['baseline-rules'];

export function useBaselineRules() {
  return useQuery<BaselineRule[]>({
    queryKey: RULES_KEY,
    queryFn: ({ signal }) => apiRequest(RULES_PATH, { signal }),
  });
}

function useInvalidateRules() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: RULES_KEY });
    void qc.invalidateQueries({ queryKey: ['baseline-chart'] });
  };
}

export function useCreateBaselineRule() {
  const invalidate = useInvalidateRules();
  return useMutation<{ id: number }, Error, BaselineRuleBody>({
    mutationFn: (data) => apiRequest(RULES_PATH, { method: 'POST', body: data }),
    onSuccess: invalidate,
  });
}

export function useUpdateBaselineRule() {
  const invalidate = useInvalidateRules();
  return useMutation<BaselineRule, Error, { id: number; data: Partial<BaselineRuleBody> }>({
    mutationFn: ({ id, data }) => apiRequest(`${RULES_PATH}/${id}`, { method: 'PUT', body: data }),
    onSuccess: invalidate,
  });
}

export function useDeleteBaselineRule() {
  const invalidate = useInvalidateRules();
  return useMutation<{ deleted: boolean }, Error, number>({
    mutationFn: (id) => apiRequest(`${RULES_PATH}/${id}`, { method: 'DELETE' }),
    onSuccess: invalidate,
  });
}

/** The learned normal band of a device's metric (null host or metric: not asked). */
export function useBaselineChart(hostId: number | null | undefined, metric: string | null, enabled = true) {
  return useQuery<BaselineChart>({
    queryKey: ['baseline-chart', hostId, metric],
    queryFn: ({ signal }) =>
      apiRequest(`/baselines/${hostId}/${encodeURIComponent(metric ?? '')}/chart`, { signal }),
    enabled: enabled && hostId != null && !!metric,
    // Baselines are recomputed every few hours: no need to refetch often.
    staleTime: 10 * 60_000,
  });
}
