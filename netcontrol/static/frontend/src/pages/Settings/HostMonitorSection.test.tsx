import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { HostMonitorStatus } from '@/api/hostMonitor';

import { HostMonitorSection } from './HostMonitorSection';

const state = vi.hoisted(() => ({ data: undefined as HostMonitorStatus | undefined, hostId: null as number | null }));
vi.mock('@/api/hostMonitor', () => ({
  useHostMonitor: () => ({ data: state.data }),
  useHostMonitorSettings: () => ({ data: { host_id: state.hostId, hostname: state.hostId ? 'plexus-a' : null } }),
  useSaveHostMonitorSettings: () => ({}),
}));
vi.mock('@/api/inventory', () => ({
  useHostOptions: () => ({ data: [{ id: 4, label: 'plexus-a', group_name: 'Servers' }] }),
}));
vi.mock('@/pages/DeviceDetail/useDeviceName', () => ({ useDeviceName: () => 'plexus-a' }));
vi.mock('@/api/dashboard', () => ({ useMetricsQuery: () => ({ isSuccess: true, data: { count: 0, data: [] } }) }));
vi.mock('./OsCveFeedStatus', () => ({ OsCveFeedStatus: () => null }));

function render(data: HostMonitorStatus) {
  state.data = data;
  return renderToStaticMarkup(<MemoryRouter><HostMonitorSection /></MemoryRouter>);
}

const report: NonNullable<HostMonitorStatus['report']> = {
  collected_at: '2026-01-01T00:00:00Z', release: '24.04', codename: 'noble', kernel: '6.8', supported: true,
  checks: {
    ufw: { status: 'ok', active: false },
    updates: { status: 'ok', total: 0, reboot_required: true },
    ubuntu_cves: { status: 'error' },
    docker: { status: 'ok', total: 1, containers: [{
      id: '1', name: '<web>', image: 'web:latest', image_id: 'sha256:abcd', state: 'running', restarts: 0,
    }] },
    image_cves: { status: 'disabled' },
  },
};

describe('Ubuntu host monitoring', () => {
  it('gives setup instructions without pretending there is a report', () => {
    const html = render({ status: 'not_configured' });
    expect(html).toContain('Install the host collector');
    expect(html).not.toContain('findings');
  });

  it('distinguishes stale readings and failed checks from clean results', () => {
    const html = render({ status: 'stale', report });
    expect(html).toContain('Stale report');
    expect(html).toContain('UFW is inactive');
    expect(html).toContain('Host reboot required');
    expect(html).toContain('0 eligible package updates');
    expect(html).toContain('Collection failed');
    expect(html).not.toContain('0 findings');
    expect(html).toContain('No health check');
    expect(html).toContain('&lt;web&gt;');
  });

  it('shows the reported package count and the state of the CVE check Plexus makes from it', () => {
    const html = render({ status: 'ok', report: {
      ...report,
      packages: { status: 'ok', manager: 'dpkg', total: 612 },
      checks: { ...report.checks, ubuntu_cves: { status: 'unavailable' } },
    } });
    expect(html).toContain('612 (dpkg)');
    expect(html).toContain('Plexus is still downloading the feed');
    expect(html).not.toContain('Collection failed');
    const assessed = render({ status: 'ok', report: {
      ...report,
      packages: { status: 'ok', manager: 'dpkg', total: 612 },
      checks: { ...report.checks, ubuntu_cves: { status: 'ok', total: 2, counts: { high: 2 }, feed_fetched_at: '2026-01-01T00:00:00Z' } },
    } });
    expect(assessed).toContain('2 findings (2 high)');
    expect(assessed).toContain('Assessed by Plexus against the feed downloaded');
  });

  it('offers the inventory host for alerts and shows its history once linked', () => {
    state.hostId = null;
    const unlinked = render({ status: 'ok', report });
    expect(unlinked).toContain('None (no alerts or history)');
    expect(unlinked).not.toContain('Posture history');
    state.hostId = 4;
    expect(render({ status: 'ok', report })).toContain('Posture history');
    expect(render({ status: 'not_configured' })).not.toContain('Alerts and history');
  });
});
