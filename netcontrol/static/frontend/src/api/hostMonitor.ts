import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export type Check = { status: 'ok' | 'unavailable' | 'error' | 'disabled' | 'unsupported' };


export type Finding = { id: string; severity: string; package?: string; installed?: string; fixed?: string };
export type CveCheck = Check & {
  total?: number;
  counts?: Record<string, number>;
  findings?: Finding[];
  feed_fetched_at?: string;
  incomplete?: number;
};
export type UpdateCheck = Check & {
  total?: number;
  packages?: { name: string; installed?: string; candidate: string }[];
  reboot_required?: boolean;
  indexes_refreshed_at?: string;
};
/** The installed packages a collector reported; the API gives the count, never the list. */
export type PackagesCheck = Check & { manager?: 'dpkg' | 'pacman' | 'windows'; total?: number };
export type Container = {
  id: string; name: string; image: string; image_id: string; state: string; health?: string; restarts: number;
};

export interface HostMonitorStatus {
  status: 'ok' | 'stale' | 'not_configured' | 'missing' | 'invalid';
  report?: {
    collected_at: string;
    distro?: string;
    release: string;
    codename: string;
    kernel: string;
    supported: boolean;
    checks: {
      updates?: UpdateCheck;
      ufw?: Check & { active?: boolean; incoming?: 'allow' | 'deny' | 'reject' };
      unattended?: Check & { configured?: boolean };
      ubuntu_cves?: CveCheck;
      docker?: Check & { total?: number; containers?: Container[] };
      image_cves?: Check & { total?: number; images?: Record<string, CveCheck> };
    };
    /** Absent from earlier collectors, which assessed CVEs themselves. */
    packages?: PackagesCheck;
  };
}

/** The inventory host this Plexus server is: the local report's alerts and history are kept on it. */
export interface HostMonitorSettings { host_id: number | null; hostname?: string | null }

export function useHostMonitor() {
  return useQuery<HostMonitorStatus>({
    queryKey: ['admin', 'host-monitor'],
    queryFn: ({ signal }) => apiRequest('/admin/host-monitor', { signal }),
    refetchInterval: 60_000,
  });
}

const SETTINGS_KEY = ['admin', 'host-monitor', 'settings'] as const;

export function useHostMonitorSettings() {
  return useQuery<HostMonitorSettings>({
    queryKey: SETTINGS_KEY,
    queryFn: ({ signal }) => apiRequest('/admin/host-monitor/settings', { signal }),
  });
}

export function useSaveHostMonitorSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: { host_id: number | null }) =>
      apiRequest<HostMonitorSettings>('/admin/host-monitor/settings', { method: 'PUT', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: SETTINGS_KEY }),
  });
}
