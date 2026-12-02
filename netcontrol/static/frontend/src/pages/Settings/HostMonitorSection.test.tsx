import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { HostMonitorStatus } from '@/api/hostMonitor';

import { HostMonitorSection } from './HostMonitorSection';

const state = vi.hoisted(() => ({ data: undefined as HostMonitorStatus | undefined }));
vi.mock('@/api/hostMonitor', () => ({ useHostMonitor: () => ({ data: state.data }) }));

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
});
