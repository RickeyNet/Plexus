import { useQuery } from '@tanstack/react-query';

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
export type Container = {
  id: string; name: string; image: string; image_id: string; state: string; health?: string; restarts: number;
};

export interface HostMonitorStatus {
  status: 'ok' | 'stale' | 'not_configured' | 'missing' | 'invalid';
  report?: {
    collected_at: string;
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
  };
}

export function useHostMonitor() {
  return useQuery<HostMonitorStatus>({
    queryKey: ['admin', 'host-monitor'],
    queryFn: ({ signal }) => apiRequest('/admin/host-monitor', { signal }),
    refetchInterval: 60_000,
  });
}
