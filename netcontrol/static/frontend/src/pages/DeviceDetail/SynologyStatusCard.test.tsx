import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { VendorStatus } from '@/api/deviceDetail';

import { diskClass, nasTone, problemSummary, volumeState, worstClass } from './synology';
import { SynologyStatusCard } from './SynologyStatusCard';

// Invented values in the shape GET /api/monitoring/hosts/{id}/vendor-status returns.
const NAS: VendorStatus = {
  host_id: 9,
  kind: 'synology_dsm',
  polled_at: '2026-01-01 12:00:00',
  status: {
    model: 'DS1621+',
    serial: 'EXAMPLE0001',
    version: 'DSM 7.2.1-69057 Update 5',
    dsm_version: '7.2.1-69057-5',
    upgrade_available: 1,
    upgrade_available_label: 'Update available',
    temperature_c: 41,
    system_status_label: 'Normal',
    system_status_class: 'ok',
    power_status_label: 'Failed',
    power_status_class: 'failed',
    system_fan_status_label: 'Normal',
    system_fan_status_class: 'ok',
    cpu_fan_status_label: 'Normal',
    cpu_fan_status_class: 'ok',
    thermal_status_label: 'Normal',
    thermal_status_class: 'ok',
    disks: [
      { index: '0', name: 'Drive 1', temperature_c: 36, status_label: 'Normal', status_class: 'ok', health_label: 'Normal', health_class: 'ok' },
      { index: '1', name: 'Drive 2', temperature_c: 44, status_label: 'Normal', status_class: 'ok', health_label: 'Warning', health_class: 'degraded' },
    ],
    volumes: [
      { index: '0', name: 'Volume 1', is_volume: true, free_bytes: 25 * 1024 ** 3, total_bytes: 100 * 1024 ** 3, used_pct: 75, status: 2, status_label: 'Repairing', status_class: 'action' },
    ],
  },
};

describe('SynologyStatusCard', () => {
  it('shows the system, disks, volumes and identity', () => {
    const html = renderToStaticMarkup(<SynologyStatusCard vendor={NAS} />);
    expect(html).toContain('NAS status');
    expect(html).toContain('badge-danger'); // the failed power supply
    expect(html).toContain('41 °C');
    expect(html).toContain('1 degraded');
    expect(html).toContain('Drive 2');
    expect(html).toContain('health warning');
    expect(html).toContain('44 °C');
    expect(html).toContain('Repairing');
    expect(html).toContain('75% used of 100.0 GB');
    expect(html).toContain('DS1621+');
    expect(html).toContain('DSM 7.2.1-69057 Update 5');
    expect(html).toContain('Update available');
    // Not an HA cluster: no HA row.
    expect(html).not.toContain('HA cluster');
  });

  it('shows the HA cluster and unread tables', () => {
    const vendor: VendorStatus = {
      ...NAS,
      status: { ...NAS.status, disks: null, ha_cluster_status_label: 'Warning', ha_cluster_status_class: 'degraded', ha_heartbeat_status_label: 'Normal', ha_heartbeat_status_class: 'ok' },
    };
    const html = renderToStaticMarkup(<SynologyStatusCard vendor={vendor} />);
    expect(html).toContain('HA cluster');
    expect(html).toContain('Warning, heartbeat normal');
    expect(html).toContain('N/A');
  });

  it('shows a storage system of another maker without the Synology-only rows', () => {
    const vendor: VendorStatus = {
      ...NAS,
      status: {
        reader: 'netapp',
        disks: null,
        volumes: [
          { index: '1', name: 'aggr1', is_volume: true, free_bytes: 40 * 1024 ** 3, total_bytes: 100 * 1024 ** 3, used_pct: 60, status_label: '', status_class: '' },
          { index: '2', name: 'tank', is_volume: true, free_bytes: 10 * 1024 ** 3, total_bytes: 100 * 1024 ** 3, used_pct: 90, status_label: 'Degraded', status_class: 'degraded' },
        ],
      },
    };
    const html = renderToStaticMarkup(<SynologyStatusCard vendor={vendor} />);
    expect(html).toContain('aggr1');
    expect(html).toContain('60% used of 100.0 GB');
    expect(html).toContain('Degraded');
    // A volume with space and no state gets no "Unknown" badge.
    expect(html).not.toContain('Unknown');
    expect(html).not.toContain('DSM version');
    expect(html).not.toContain('Thermal');
    const many = Array.from({ length: 32 }, (_unused, i) => ({ index: String(i), name: `vol${i}`, used_pct: 10, total_bytes: 1024 ** 3 }));
    const long = renderToStaticMarkup(<SynologyStatusCard vendor={{ ...vendor, status: { reader: 'netapp', volumes: many } }} />);
    expect(long).toContain('2 more not shown');
    expect(long).not.toContain('vol31');
  });

  it('renders nothing before the first poll or for another kind', () => {
    expect(renderToStaticMarkup(<SynologyStatusCard vendor={undefined} />)).toBe('');
    expect(renderToStaticMarkup(<SynologyStatusCard vendor={{ ...NAS, kind: 'apc_ups' }} />)).toBe('');
  });
});

describe('NAS state tones', () => {
  it('maps the server classes to tones', () => {
    expect(nasTone('ok')).toBe('success');
    expect(nasTone('degraded')).toBe('warning');
    expect(nasTone('failed')).toBe('danger');
    expect(nasTone('action')).toBe('info');
    expect(nasTone(undefined)).toBe('neutral');
  });

  it('picks the worst class', () => {
    expect(worstClass('ok', 'failed', 'degraded')).toBe('failed');
    expect(worstClass('ok', 'action')).toBe('action');
    expect(worstClass(undefined, '')).toBe('');
    expect(diskClass({ index: '0', name: 'Drive 1', status_class: 'ok', health_class: 'degraded', role_class: 'ok' })).toBe('degraded');
    expect(problemSummary(['failed', 'degraded', 'degraded', 'ok'])).toBe('1 failed, 2 degraded');
    expect(problemSummary(['ok'])).toBe('');
  });

  it('prefers the DSM Enterprise summary', () => {
    expect(volumeState({ index: '0', name: 'Volume 1', status_label: 'Normal', status_class: 'ok', summary: 3, summary_label: 'Read only', summary_class: 'failed' })).toEqual({ label: 'Read only', kind: 'failed' });
    expect(volumeState({ index: '0', name: 'Volume 1', status_label: 'Degraded', status_class: 'degraded' })).toEqual({ label: 'Degraded', kind: 'degraded' });
  });
});
