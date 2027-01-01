/**
 * Design checks: checks that compare several devices with each other on the
 * stored data (`/api/monitoring/design-checks`), their results, history and
 * exceptions, and the checks Plexus suggests from the network as it is read
 * now (`/api/monitoring/design-suggestions`). Guide: docs/design-checks.md.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import type { DynamicGroupFilter } from '@/lib/dynamicGroupFilter';

import { ApiError, apiRequest, queryString } from './client';
import type { DynamicGroupMembers } from './dynamicGroups';

/** Every kind a check can have (`netcontrol/design_checks.py` `KINDS`). */
export type DesignCheckKind =
  | 'link_speed_duplex'
  | 'link_vlans'
  | 'link_native_vlan'
  | 'link_subnet'
  | 'link_ospf'
  | 'link_port_channel'
  | 'link_mtu'
  | 'gateway_group'
  | 'bgp_session'
  | 'same_value'
  | 'root_in_set'
  | 'linked_to'
  | 'routing_neighbors'
  | 'unique_router_id'
  | 'ospf_area'
  | 'route_path'
  | 'default_route'
  | 'gateway_active'
  | 'pair_health'
  | 'pair_alike'
  | 'traffic_allowed'
  | 'traffic_denied';

export type DesignCheckSeverity = 'info' | 'warning' | 'critical';
export type DesignResult = 'fail' | 'not_read' | 'excepted' | 'pass';

/** The devices compared: every device, a saved dynamic group, or the criteria of one. */
export type DesignSelection = { all: true } | { dynamic_group_id: number } | DynamicGroupFilter;

/** The settings of a kind; only the ones of its kind are there. */
export interface DesignCheckParams {
  one_end?: boolean;
  require_defined?: boolean;
  same_cost?: boolean;
  at_least_two?: boolean;
  value?: string;
  pattern?: string;
  split_by?: string;
  vlans?: number[];
  min_links?: number;
  protocol?: string;
  min_neighbors?: number;
  network?: string;
  backup_via?: DesignSelection | null;
  learned?: string;
  compare?: string[];
  port?: number | null;
  from_zone?: string;
  to_zone?: string;
  from_networks?: string[];
  to_networks?: string[];
}

/** What a check compares and on which devices. */
export interface DesignQuestion {
  kind: DesignCheckKind;
  params: DesignCheckParams;
  selection: DesignSelection;
  second_selection: DesignSelection | null;
}

export interface DesignCheckBody extends DesignQuestion {
  name: string;
  description: string;
  enabled: boolean;
  /** Oldest reading accepted. */
  max_age_hours: number;
  severity: DesignCheckSeverity;
  /** 0: only by hand. */
  interval_minutes: number;
  /** Devices that could not be read raise the check's alert too. */
  alert_not_read: boolean;
}

export type DesignCounts = Record<DesignResult, number>;

/** `GET /api/monitoring/design-checks`: a check as the caller may see it. */
export interface DesignCheck extends DesignCheckBody {
  id: number;
  /** Counts every change; a change is sent with the revision it was made from. */
  revision: number;
  alert_metric: string;
  /** The selection names a group, tag, role or site since deleted: it covers nothing. */
  selection_deleted: boolean;
  device_count: number;
  second_device_count: number | null;
  last_run_at: string | null;
  /** Only in the list: false for a kind that is saved but not evaluated yet. */
  evaluated?: boolean;
  /** Only in the list: the stored results, as the caller may see them. */
  counts?: DesignCounts;
  warnings?: string[];
}

/** One device of a result: what was read there, when, or why not. */
export interface DesignEnd {
  host_id: number;
  device?: string;
  port?: string;
  value?: unknown;
  read_at?: string | null;
  /** Why this device was not read; empty when it was. */
  reason?: string;
}

/** One device a traffic check's path crosses. */
export interface DesignHop {
  device: string;
  /** 0: no inventory device. */
  host_id: number;
  in: string;
  out: string;
  status: string;
  decided: string;
}

export interface DesignCheckResult {
  subject_key: string;
  subject_kind: string;
  host_ids: number[];
  result: DesignResult;
  summary: string;
  /** What an exception for this failure names. */
  difference_key: string;
  ends: DesignEnd[];
  path: DesignHop[];
  reply_path: DesignHop[];
  to_confirm: boolean;
  /** Since when no run finds the subject any more. */
  absent_since: string | null;
  checked_at: string;
  status_since: string;
  differing_since: string | null;
}

export interface DesignCheckResults {
  id: number;
  evaluated: boolean;
  last_run_at: string | null;
  counts: DesignCounts;
  results: DesignCheckResult[];
}

/** `POST .../{id}/run`: the results as stored by this run. */
export interface DesignCheckRun extends DesignCheckResults {
  cut_short: boolean;
  /** Another run of the check was under way: nothing was evaluated. */
  running: boolean;
  warnings: string[];
}

export interface DesignHistoryRow {
  subject_key: string;
  subject_kind: string;
  host_ids: number[];
  result: DesignResult;
  summary: string;
  difference_key: string;
  began_at: string;
  /** null: the subject still has this result. */
  ended_at: string | null;
  differing_since: string | null;
}

export interface DesignDifferingDevice {
  host_id: number;
  device: string;
  since: string;
  subjects: number;
  /** None of its differing subjects can be read now. */
  not_read?: boolean;
}

export interface DesignCheckHistory {
  id: number;
  last_run_at: string | null;
  devices: DesignDifferingDevice[];
  history: DesignHistoryRow[];
}

export interface DesignException {
  id: number;
  check_id: number;
  subject_key: string;
  difference_key: string;
  reason: string;
  granted_by: string;
  granted_at: string;
  ends_at: string;
  ended_at: string | null;
  ended_by: string;
  holds: boolean;
  ends_soon: boolean;
}

/** `POST .../preview`: the devices a check not yet saved would cover now. */
export interface DesignCheckPreview extends DesignQuestion {
  devices: DynamicGroupMembers;
  second_devices: DynamicGroupMembers | null;
  warnings: string[];
}

export interface DesignSuggestion extends DesignQuestion {
  key: string;
  family: string;
  name: string;
  /** The set the selection covers, in words ("Role Access"). */
  devices: string;
  second_devices: string | null;
  counts: Record<'pass' | 'fail' | 'not_read', number>;
  /** False: some subjects already differ from what is suggested. */
  consistent: boolean;
  standing: string;
  differs: { subject_key: string; host_ids: number[]; summary: string }[];
  differs_truncated: boolean;
}

export interface DesignSuggestions {
  suggestions: DesignSuggestion[];
  inconsistent: number;
  truncated: boolean;
  rejected: number;
  read_at: string;
}

export interface RejectedSuggestion {
  key: string;
  name: string;
  kind: DesignCheckKind;
  rejected_by: string;
  rejected_at: string;
}

export interface SuggestionsAccepted {
  accepted: { key: string; check_id: number; name: string; kind: DesignCheckKind }[];
  skipped: { key: string; reason: string }[];
}

const PATH = '/monitoring/design-checks';
const SUGGESTIONS_PATH = '/monitoring/design-suggestions';

export const designCheckKeys = {
  all: ['design-checks'] as const,
  list: ['design-checks', 'list'] as const,
  results: (id: number | null) => ['design-checks', 'results', id] as const,
  history: (id: number | null, hostId: number | null) => ['design-checks', 'history', id, hostId] as const,
  exceptions: (id: number | null) => ['design-checks', 'exceptions', id] as const,
  preview: (key: string | null) => ['design-checks', 'preview', key] as const,
  suggestions: ['design-checks', 'suggestions'] as const,
  rejected: ['design-checks', 'suggestions', 'rejected'] as const,
};

/** Every query of monitoring alerts (`api/monitoring.ts`): runs and edits raise and resolve them. */
const ALERTS_KEY = ['monitoring-alerts'];
/** The schedule stores new results in the background. */
const LIST_REFETCH_MS = 60_000;

export function useDesignChecks() {
  return useQuery<DesignCheck[]>({
    queryKey: designCheckKeys.list,
    queryFn: ({ signal }) => apiRequest(PATH, { signal }),
    refetchInterval: LIST_REFETCH_MS,
  });
}

/** The stored results of one check (null: not asked). */
export function useDesignCheckResults(checkId: number | null) {
  return useQuery<DesignCheckResults>({
    queryKey: designCheckKeys.results(checkId),
    queryFn: ({ signal }) => apiRequest(`${PATH}/${checkId}/results`, { signal }),
    enabled: checkId != null,
  });
}

/** What each subject's result was and when; `hostId`: the subjects of that device only. */
export function useDesignCheckHistory(checkId: number | null, hostId: number | null = null, enabled = true) {
  return useQuery<DesignCheckHistory>({
    queryKey: designCheckKeys.history(checkId, hostId),
    queryFn: ({ signal }) => apiRequest(`${PATH}/${checkId}/history${queryString({ host_id: hostId })}`, { signal }),
    enabled: enabled && checkId != null,
  });
}

export function useDesignCheckExceptions(checkId: number | null, enabled = true) {
  return useQuery<DesignException[]>({
    queryKey: designCheckKeys.exceptions(checkId),
    queryFn: ({ signal }) => apiRequest(`${PATH}/${checkId}/exceptions`, { signal }),
    enabled: enabled && checkId != null,
  });
}

/**
 * The devices an unsaved check would cover now. `questionKey` is the
 * serialised question (null: no preview); the last answer stays on screen
 * while the next loads. A refusal (400) is the answer, so it is not retried.
 */
export function useDesignCheckPreview(question: DesignQuestion | null, questionKey: string | null) {
  return useQuery<DesignCheckPreview>({
    queryKey: designCheckKeys.preview(questionKey),
    queryFn: ({ signal }) => apiRequest(`${PATH}/preview`, { method: 'POST', body: question, signal }),
    enabled: question != null && questionKey != null,
    placeholderData: keepPreviousData,
    retry: false,
  });
}

function useCheckMutation<Data, Vars>(mutationFn: (vars: Vars) => Promise<Data>) {
  const qc = useQueryClient();
  return useMutation<Data, Error, Vars>({
    mutationFn,
    // Also after a failure: a 409 means the check is not what this page shows.
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: designCheckKeys.all });
      void qc.invalidateQueries({ queryKey: ALERTS_KEY });
    },
  });
}

export function useCreateDesignCheck() {
  return useCheckMutation((body: DesignCheckBody) => apiRequest<DesignCheck>(PATH, { method: 'POST', body }));
}

/** The fields changed, the revision they were changed from and, once confirmed, `end_exceptions`. */
export type DesignCheckChange = Partial<DesignCheckBody> & { revision: number; end_exceptions?: boolean };

export function useUpdateDesignCheck() {
  return useCheckMutation(({ id, data }: { id: number; data: DesignCheckChange }) =>
    apiRequest<DesignCheck & { exceptions_ended: number; alerts_resolved: number }>(`${PATH}/${id}`, {
      method: 'PUT',
      body: data,
    }),
  );
}

export function useCopyDesignCheck() {
  return useCheckMutation((id: number) => apiRequest<DesignCheck>(`${PATH}/${id}/copy`, { method: 'POST', body: {} }));
}

export function useDeleteDesignCheck() {
  return useCheckMutation((id: number) => apiRequest<{ ok: boolean }>(`${PATH}/${id}`, { method: 'DELETE' }));
}

export function useRunDesignCheck() {
  return useCheckMutation((id: number) => apiRequest<DesignCheckRun>(`${PATH}/${id}/run`, { method: 'POST' }));
}

export interface ExceptionInput {
  subject_key: string;
  difference_key: string;
  reason: string;
  /** ISO time. */
  ends_at: string;
}

export function useGrantDesignException(checkId: number) {
  return useCheckMutation((body: ExceptionInput) =>
    apiRequest<DesignException>(`${PATH}/${checkId}/exceptions`, { method: 'POST', body }),
  );
}

export function useEndDesignException(checkId: number) {
  return useCheckMutation((exceptionId: number) =>
    apiRequest<DesignException>(`${PATH}/${checkId}/exceptions/${exceptionId}`, { method: 'DELETE' }),
  );
}

/** The suggested checks; worked out anew at every call, so asked only by a user who may accept one. */
export function useDesignSuggestions(enabled: boolean) {
  return useQuery<DesignSuggestions>({
    queryKey: designCheckKeys.suggestions,
    queryFn: ({ signal }) => apiRequest(SUGGESTIONS_PATH, { signal }),
    enabled,
    staleTime: 5 * 60_000,
  });
}

export function useRejectedSuggestions(enabled: boolean) {
  return useQuery<RejectedSuggestion[]>({
    queryKey: designCheckKeys.rejected,
    queryFn: ({ signal }) => apiRequest(`${SUGGESTIONS_PATH}/rejected`, { signal }),
    enabled,
  });
}

export function useAcceptSuggestions() {
  return useCheckMutation((keys: string[]) =>
    apiRequest<SuggestionsAccepted>(`${SUGGESTIONS_PATH}/accept`, { method: 'POST', body: { keys } }),
  );
}

export function useRejectSuggestions() {
  return useCheckMutation((keys: string[]) =>
    apiRequest<{ rejected: { key: string; name: string }[]; skipped: { key: string; reason: string }[] }>(
      `${SUGGESTIONS_PATH}/reject`,
      { method: 'POST', body: { keys } },
    ),
  );
}

export function useOfferSuggestionAgain() {
  return useCheckMutation((key: string) =>
    apiRequest<{ key: string; offered: boolean }>(`${SUGGESTIONS_PATH}/rejected/${encodeURIComponent(key)}`, {
      method: 'DELETE',
    }),
  );
}

/**
 * What a refused change (409) says beside its message: `check` when someone
 * else changed the check meanwhile (the check as it is now), `exceptions`
 * when the change would end that many exceptions and must be confirmed.
 */
export function designConflict(err: unknown): { check?: DesignCheck; exceptions?: number } | null {
  if (!(err instanceof ApiError) || err.status !== 409) return null;
  const detail = (err.body as { detail?: unknown } | null)?.detail;
  if (!detail || typeof detail !== 'object') return null;
  const { check, exceptions } = detail as { check?: DesignCheck; exceptions?: unknown };
  return { check, exceptions: typeof exceptions === 'number' ? exceptions : undefined };
}
