import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { ApiError, apiRequest } from './client';
import type { Check, Container, CveCheck, PackagesCheck, UpdateCheck } from './hostMonitor';

export type DockerReading = Check & { total?: number; containers?: Container[] };
type AdvisoryReading = CveCheck & { advisory_total?: number; advisories?: string[]; image?: string };
export interface MdArray {
  name: string; state: 'active' | 'broken' | 'inactive'; read_only: boolean; level?: string;
  devices?: number; working?: number; failed: number; spares: number;
  sync?: 'resync' | 'recovery' | 'reshape' | 'check' | 'delayed' | 'pending'; progress?: number;
}
type WindowsStorageCheck = { status: 'error' } | {
  status: 'ok';
  total: number;
  items: { name: string; health: 'healthy' | 'degraded' | 'failed' | 'unknown'; read_only?: boolean }[];
};
export type StorageReading = {
  md: Check & { total?: number; arrays?: MdArray[] };
  zfs: Check & { total?: number; pools?: { name: string; health: string }[] };
  windows?: Record<'physical_disks' | 'pools' | 'virtual_disks', WindowsStorageCheck>;
};
export type SmartReading = Check & { total?: number; disks?: { name: string; health: 'passed' | 'failing' | 'unknown' }[] };
/** One Windows Firewall profile; a value the agent could not read is absent. */
export type FirewallProfile = {
  name: 'domain' | 'private' | 'public'; enabled?: boolean; inbound?: 'block' | 'allow'; connected?: boolean;
};
export type FirewallReading = Check & {
  backend?: string; active?: boolean; incoming?: string; default_zone?: string;
  active_zones?: string[]; input_policies?: string[]; profiles?: FirewallProfile[];
};
/** Microsoft Defender on a Windows server; a value the agent could not read is absent. */
export type DefenderReading = Check & {
  mode?: 'active' | 'passive' | 'off'; antivirus_enabled?: boolean; realtime_enabled?: boolean;
  signature_age_days?: number;
};
/**
 * The latest Hyper-V report of a Windows server: `absent` without the role,
 * `failed` when the agent could not read it. A count that was not read is null.
 */
export interface HyperVReading {
  received_at: string | null;
  synced_at: string | null;
  status: 'ok' | 'absent' | 'failed';
  machines: { status?: 'ok' | 'partial' | 'failed' | null; total: number | null; running: number | null; complete: boolean };
  storage: { virtual_disks: number | null; provisioned_bytes: number | null };
  switches?: null | { status: 'ok' | 'failed'; rows?: { id: string; name?: string; health: 'ok' | 'degraded' | 'failed' | 'unknown' }[] };
  cluster?: null | {
    status: 'ok' | 'absent' | 'failed'; name?: string;
    nodes?: { name: string; state: 'up' | 'down' | 'paused' | 'joining' | 'unknown' }[];
  };
  /** What the last sync did with the report: counts by outcome. */
  sync?: null | Partial<Record<'created' | 'updated' | 'unchanged' | 'moved' | 'held' | 'offline' | 'skipped' | 'failed' | 'unconfirmed_cluster', number>>;
}
export interface AgentSummary {
  host_id: number;
  hostname: string;
  enrolled_at: string;
  last_seen_at: string | null;
  posture_at: string | null;
  distro?: string | null;
  release?: string | null;
}
export interface AgentDetail extends AgentSummary {
  health: null | {
    distro: string; release: string; kernel: string; cpu_percent?: number | null; memory_percent?: number | null;
    uptime_seconds?: number | null;
    events?: { logs: { log: string; status: 'ok' | 'error'; sent?: number; dropped?: number }[] };
    mounts: Record<string, number | null>; services: Record<string, string>; docker: DockerReading;
    storage?: StorageReading;
  };
  posture: null | {
    distro?: string; source?: 'canonical' | 'dnf' | 'arch' | 'debian' | 'windows'; release?: string; codename?: string; kernel?: string;
    updates: UpdateCheck;
    /** Plexus's assessment of `packages`, or the check a DNF host or an earlier agent sent. */
    cves?: AdvisoryReading;
    packages?: PackagesCheck;
    firewall: FirewallReading;
    defender?: DefenderReading;
    unattended?: Check & { configured?: boolean };
    image_cves?: Check & { total?: number; images?: Record<string, AdvisoryReading> };
    smart?: SmartReading;
  };
  /** Absent or null: the agent sent no Hyper-V report (a Linux server, an earlier agent). */
  virtualization?: HyperVReading | null;
}
export type AgentCredential = { host_id: number; token: string };
const KEY = ['admin', 'server-agents'] as const;
const PATH = '/admin/server-agents';

export async function windowsInstaller(): Promise<Blob> {
  const response = await fetch(`/api${PATH}/windows/installer.zip`);
  if (!response.ok || !response.headers.get('content-type')?.startsWith('application/zip')) {
    throw new Error('Windows installer unavailable');
  }
  return response.blob();
}

export function useServerAgents(after: number) {
  return useQuery<{ agents: AgentSummary[]; next: number | null }>({
    queryKey: [...KEY, 'page', after],
    queryFn: ({ signal }) => apiRequest(`${PATH}?after=${after}`, { signal }),
    refetchInterval: 30_000,
  });
}

export function useServerAgent(hostId: number) {
  return useQuery<AgentDetail | null>({
    queryKey: [...KEY, 'host', hostId],
    queryFn: async ({ signal }) => {
      try {
        return await apiRequest<AgentDetail | null>(`${PATH}/${hostId}`, {
          signal,
          headers: { 'X-Optional-Enrollment': 'true' },
        });
      } catch (error) {
        // Older servers still return 404 for missing or revoked enrollments.
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }
    },
    refetchInterval: (query) => query.state.data === null ? false : 30_000,
    gcTime: 0,
  });
}

export function useChangeServerAgent() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ hostId, action }: { hostId: number; action: 'enroll' | 'rotate' | 'revoke' }) => {
      if (action === 'revoke') {
        await apiRequest(`${PATH}/${hostId}`, { method: 'DELETE' });
        return null;
      }
      return apiRequest<AgentCredential>(`${PATH}/${hostId}${action === 'rotate' ? '/token' : ''}`, { method: 'POST' });
    },
    onSuccess: async (_, { hostId, action }) => {
      if (action === 'revoke') {
        const queryKey = [...KEY, 'host', hostId];
        await qc.cancelQueries({ queryKey });
        qc.setQueryData(queryKey, null);
      }
      await qc.invalidateQueries({ queryKey: KEY });
    },
    gcTime: 0,
  });
}
