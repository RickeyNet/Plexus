import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { checkStatus, cveCheckStatus } from '@/lib/hostCheckStatus';

import { CveResults, PackageInventory, StorageResults } from './HostMonitorReadings';
import { ServerAgentsSection } from './ServerAgentsSection';

const state = vi.hoisted(() => ({
  agents: [
    { host_id: 1, hostname: 'rocky-a', enrolled_at: '2026-01-01T00:00:00Z', last_seen_at: '2026-01-01T00:19:00Z' },
    { host_id: 2, hostname: 'ubuntu-b', enrolled_at: '2026-01-01T00:00:00Z', last_seen_at: '2026-01-01T00:14:59Z' },
    { host_id: 3, hostname: 'arch-c', enrolled_at: '2026-01-01T00:19:00Z', last_seen_at: null },
  ],
}));
vi.mock('@/api/serverAgents', () => ({
  useServerAgents: () => ({ data: { agents: state.agents, next: null } }),
  useChangeServerAgent: () => ({}),
}));
vi.mock('@/api/inventory', () => ({ useHostOptions: () => ({}) }));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({}) }));
vi.mock('./OsCveFeedStatus', () => ({ OsCveFeedStatus: () => null }));

afterEach(() => vi.restoreAllMocks());

describe('Server agents', () => {
  it('distinguishes reporting, offline and newly enrolled hosts', () => {
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-01-01T00:20:00Z'));
    const html = renderToStaticMarkup(<MemoryRouter><ServerAgentsSection /></MemoryRouter>);
    expect(html).toMatch(/rocky-a.*Reporting/);
    expect(html).toMatch(/ubuntu-b.*Offline/);
    expect(html).toMatch(/arch-c.*Awaiting first report/);
    expect(html).toContain('Linux-Server-Monitoring');
  });

  it('shows storage problems and never reads a missing tool as healthy', () => {
    const html = renderToStaticMarkup(<StorageResults
      storage={{
        md: { status: 'ok', total: 1, arrays: [{ name: 'md0', state: 'active', read_only: false, level: 'raid1', devices: 2, working: 1, failed: 1, spares: 0, sync: 'recovery', progress: 12.6 }] },
        zfs: { status: 'unavailable' },
      }}
      smart={{ status: 'ok', total: 2, disks: [{ name: '/dev/sda', health: 'failing' }, { name: '/dev/sdb', health: 'unknown' }] }}
    />);
    expect(html).toContain('md0 (raid1): active · 1 of 2 devices working · 1 failed · recovery 12.6%');
    expect(html).toMatch(/ZFS pools:<\/strong> Not available/);
    expect(html).toContain('2 of 2 disks read');
    expect(html).toMatch(/\/dev\/sda: <span[^>]*badge-danger[^>]*>Failing/);
    expect(renderToStaticMarkup(<StorageResults />)).toMatch(/Linux md arrays:<\/strong> Unknown/);
  });

  it('shows Windows storage health including unreadable disks and failed checks', () => {
    const html = renderToStaticMarkup(<StorageResults storage={{
      md: { status: 'unavailable' },
      zfs: { status: 'unavailable' },
      windows: {
        physical_disks: { status: 'ok', total: 3, items: [
          { name: 'Disk 0', health: 'healthy' }, { name: 'Disk 1', health: 'unknown' }, { name: 'Disk 2', health: 'failed' },
        ] },
        pools: { status: 'ok', total: 1, items: [{ name: 'Pool A', health: 'degraded', read_only: true }] },
        virtual_disks: { status: 'error' },
      },
    }} />);
    expect(html).toMatch(/Disk 0: <span[^>]*badge-success[^>]*>Healthy/);
    expect(html).toMatch(/Disk 1: <span[^>]*badge-secondary[^>]*>Unknown/);
    expect(html).toMatch(/Disk 2: <span[^>]*badge-danger[^>]*>Failed/);
    expect(html).toMatch(/Pool A \(read-only\): <span[^>]*badge-warning[^>]*>Degraded/);
    expect(html).toContain('Virtual disks:</strong> Unknown (collection failed)');
    expect(html).not.toContain('SMART');
    expect(renderToStaticMarkup(<StorageResults windows />)).toContain('Physical disks:</strong> Unknown');
  });

  it('labels posture that is not assessed on this distribution', () => {
    expect(checkStatus({ status: 'unsupported' })).toBe('Not assessed on this distribution');
  });

  it('reads the states of a CVE check Plexus makes from a package list', () => {
    expect(cveCheckStatus({ status: 'disabled' })).toBe('CVE feed downloads are turned off');
    expect(cveCheckStatus({ status: 'error' })).toContain('feed is too old');
    expect(renderToStaticMarkup(<CveResults check={{ status: 'unavailable' }} assessed />)).toContain('still downloading the feed');
    // A check the host ran itself keeps the plain labels.
    expect(renderToStaticMarkup(<CveResults check={{ status: 'unavailable' }} />)).toContain('Not available');
    expect(renderToStaticMarkup(<PackageInventory packages={{ status: 'ok', manager: 'pacman', total: 140 }} />)).toContain('140 (pacman)');
    expect(renderToStaticMarkup(<PackageInventory packages={{ status: 'error' }} />)).toContain('Collection failed');
    expect(renderToStaticMarkup(<PackageInventory />)).toBe('');
  });
});
