import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';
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
export interface AgentSummary {
  host_id: number;
  hostname: string;
  enrolled_at: string;
  last_seen_at: string | null;
  posture_at: string | null;
}
export interface AgentDetail extends AgentSummary {
  health: null | {
    distro: string; release: string; kernel: string; cpu_percent?: number; memory_percent?: number;
    mounts: Record<string, number | null>; services: Record<string, string>; docker: DockerReading;
    storage?: StorageReading;
  };
  posture: null | {
    source?: 'canonical' | 'dnf' | 'arch' | 'debian' | 'windows'; release?: string; codename?: string; kernel?: string;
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
}
export type AgentCredential = { host_id: number; token: string };
const KEY = ['admin', 'server-agents'] as const;
const PATH = '/admin/server-agents';

export function useServerAgents(after: number) {
  return useQuery<{ agents: AgentSummary[]; next: number | null }>({
    queryKey: [...KEY, 'page', after],
    queryFn: ({ signal }) => apiRequest(`${PATH}?after=${after}`, { signal }),
    refetchInterval: 30_000,
  });
}

export function useServerAgent(hostId: number) {
  return useQuery<AgentDetail>({
    queryKey: [...KEY, 'host', hostId],
    queryFn: ({ signal }) => apiRequest(`${PATH}/${hostId}`, { signal }),
    refetchInterval: 30_000,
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
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
    gcTime: 0,
  });
}
