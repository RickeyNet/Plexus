import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export type UpdateChannel = 'release' | 'edge' | 'git' | 'disabled';

export interface UpdatesConfig {
  channel: UpdateChannel;
  repo: string;
  git_remote: string;
  git_branch: string;
  image_repo: string;
}

/** An update request queued or running on the host, as /api/version announces it. */
export interface UpdateAnnouncement {
  action: 'upgrade' | 'rollback';
  target_version: string | null;
}

export interface CurrentVersion {
  version: string;
  git_sha: string | null;
  /** /api/version only, for a signed-in caller: non-null while an update is queued or running. */
  update?: UpdateAnnouncement | null;
}

/**
 * Whether two answers name the same build (version and commit). Without a
 * session /api/version leaves the commit out: an answer without one says
 * nothing about the commit, so only the versions are compared.
 */
export function isSameVersion(a: CurrentVersion, b: CurrentVersion): boolean {
  if (a.version !== b.version) return false;
  return !a.git_sha || !b.git_sha || a.git_sha === b.git_sha;
}

/** "v1.2.3", or "v1.2.3 (abc1234)" when the commit is known. */
export function formatVersion(v: CurrentVersion): string {
  return `v${v.version}${v.git_sha ? ` (${v.git_sha})` : ''}`;
}

export interface CheckResult {
  ok: boolean;
  channel: UpdateChannel;
  current: CurrentVersion;
  is_newer?: boolean;
  latest_version?: string;
  latest_name?: string;
  release_notes?: string;
  published_at?: string | null;
  html_url?: string | null;
  commits_behind?: number;
  local_sha?: string;
  error?: string;
}

export interface UpdatesStatus {
  current: CurrentVersion;
  channel: UpdateChannel;
  repo: string;
  last_check: CheckResult | null;
}

export function useUpdatesStatus() {
  return useQuery<UpdatesStatus>({
    queryKey: ['admin', 'updates', 'status'],
    queryFn: ({ signal }) => apiRequest('/admin/updates/status', { signal }),
  });
}

export function useUpdatesConfig() {
  return useQuery<UpdatesConfig>({
    queryKey: ['admin', 'updates', 'config'],
    queryFn: ({ signal }) => apiRequest('/admin/updates/config', { signal }),
  });
}

export function useSaveUpdatesConfig() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: UpdatesConfig) =>
      apiRequest<UpdatesConfig>('/admin/updates/config', {
        method: 'PUT',
        body: data,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['admin', 'updates'] });
    },
  });
}

export function useCheckForUpdates() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      apiRequest<CheckResult>('/admin/updates/check', { method: 'POST' }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['admin', 'updates', 'status'] });
    },
  });
}

export interface UpdateRequest {
  id: string;
  action: 'upgrade' | 'rollback';
  mode: 'image' | 'git' | '';
  image?: string;
  ref?: string;
  channel: string;
  target_version: string;
  requested_by: string;
  requested_at: string;
}

export interface UpdateResult {
  id: string | null;
  status: 'running' | 'success' | 'failed';
  started_at: string | null;
  finished_at: string | null;
  exit_code: number | null;
  message: string;
  request: UpdateRequest | null;
}

/** The steps deploy/upgrade.sh announces in its log, in the order it may run them. */
export type UpdateStageKey =
  | 'snapshot'
  | 'download'
  | 'host_files'
  | 'build'
  | 'restart'
  | 'health'
  | 'restore';

/** Where the last run's log says the updater is. */
export interface UpdateStage {
  /** The plan of this run, in order. */
  steps: UpdateStageKey[];
  /** The step running now; null before the first one starts. */
  current: UpdateStageKey | null;
  /** The upgrade failed its check and the previous version is being put back. */
  rolling_back: boolean;
}

/** deploy/upgrade.sh: the upgrade failed and the previous version was put back. */
export const UPDATE_EXIT_ROLLED_BACK = 3;

export interface UpdateProgress {
  agent_installed: boolean;
  pending: UpdateRequest | null;
  in_progress: UpdateRequest | null;
  result: UpdateResult | null;
  log_tail: string;
  rollback_available: boolean;
  rollback: { mode: string | null; target: string | null; recorded_at: string | null } | null;
  current: CurrentVersion;
  /** Null when the host's upgrade script predates step markers, or nothing has run. */
  stage?: UpdateStage | null;
}

export function isUpdateBusy(p: UpdateProgress | undefined): boolean {
  return !!p && (p.pending != null || p.in_progress != null || p.result?.status === 'running');
}

export function useUpdateProgress() {
  return useQuery<UpdateProgress>({
    queryKey: ['admin', 'updates', 'progress'],
    queryFn: ({ signal }) => apiRequest('/admin/updates/progress', { signal }),
    // The host updater runs outside the app; poll fast only while it works.
    refetchInterval: (query) => (isUpdateBusy(query.state.data) ? 3000 : 15000),
  });
}

/**
 * The running build, polled for the shell's update banner and the System
 * tab. /api/version does not refresh the session's idle timer, so polling it
 * in the background is safe; poll no other endpoint for this.
 *
 * Every 15 s normally; every 3 s when `fast` (the System tab watches an
 * update it started) or while the last answer announced an update (react
 * query keeps that answer while the restarting server does not reply).
 */
export function useAppVersion({
  fast = false,
  enabled = true,
}: { fast?: boolean; enabled?: boolean } = {}) {
  return useQuery<CurrentVersion>({
    queryKey: ['app-version'],
    queryFn: ({ signal }) => apiRequest('/version', { signal }),
    enabled,
    refetchInterval: (query) => (fast || query.state.data?.update != null ? 3000 : 15000),
    retry: false,
  });
}

export function useApplyUpdate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (target: string) =>
      apiRequest<UpdateRequest>('/admin/updates/apply', {
        method: 'POST',
        body: { target },
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['admin', 'updates', 'progress'] });
    },
  });
}

export function useRollbackUpdate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      apiRequest<UpdateRequest>('/admin/updates/rollback', { method: 'POST' }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['admin', 'updates', 'progress'] });
    },
  });
}
