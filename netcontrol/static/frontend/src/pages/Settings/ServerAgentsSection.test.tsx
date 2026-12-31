import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { checkStatus, cveCheckStatus } from '@/lib/hostCheckStatus';

import { CveResults, PackageInventory, StorageResults, WindowsPosture } from './HostMonitorReadings';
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

  it('shows each Windows posture reading and never shows an unread one as clean', () => {
    const html = renderToStaticMarkup(<WindowsPosture
      updates={{ status: 'ok', total: 2, reboot_required: true, indexes_refreshed_at: '2026-01-03T11:00:00Z', packages: [
        { name: 'KB5099001', candidate: 'Example Cumulative Update (KB5099001)' }, { name: 'Example Driver Update', candidate: 'Example Driver Update' },
      ] }}
      firewall={{ status: 'ok', backend: 'windows', profiles: [
        { name: 'domain', enabled: true, inbound: 'block', connected: true },
        { name: 'private', enabled: false, inbound: 'allow', connected: false },
        { name: 'public', connected: false },
      ] }}
      defender={{ status: 'ok', mode: 'active', antivirus_enabled: true, realtime_enabled: false, signature_age_days: 12 }}
    />);
    expect(html).toMatch(/Domain: <span[^>]*badge-success[^>]*>On<\/span> · Default inbound: <span[^>]*badge-success[^>]*>Block<\/span> · In use/);
    expect(html).toMatch(/Private: <span[^>]*badge-danger[^>]*>Off<\/span> · Default inbound: <span[^>]*badge-danger[^>]*>Allow<\/span> · Not in use/);
    expect(html).toMatch(/Public: <span[^>]*>Unknown<\/span> · Default inbound: <span[^>]*>Unknown<\/span>/);
    expect(html).toMatch(/Antivirus: <span[^>]*badge-success[^>]*>On<\/span> · Real-time protection: <span[^>]*badge-danger[^>]*>Off<\/span> · Definitions: <span[^>]*badge-danger[^>]*>12 days old/);
    expect(html).toMatch(/Pending updates:<\/strong> 2 · Last search for updates: /);
    expect(html).toMatch(/Restart needed to finish updates:<\/strong> <span[^>]*badge-danger[^>]*>Yes/);
    expect(html).toContain('Show 2 of 2 pending updates');
    expect(html).toContain('<li>KB5099001: Example Cumulative Update (KB5099001)</li><li>Example Driver Update</li>');

    const unread = renderToStaticMarkup(<WindowsPosture
      updates={{ status: 'ok', indexes_refreshed_at: '2025-11-01T00:00:00Z' }}
      firewall={{ status: 'error' }}
      defender={{ status: 'ok' }}
    />);
    expect(unread).toContain('Windows Firewall:</strong> Unknown (collection failed)');
    expect(unread).toMatch(/Running mode unknown<\/span> · Antivirus: <span[^>]*>Unknown<\/span> · Real-time protection: <span[^>]*>Unknown<\/span> · Definitions: <span[^>]*>Unknown/);
    expect(unread).toContain('Pending updates:</strong> Unknown: Windows has not completed a search for updates in the last 7 days');
    expect(unread).toMatch(/Restart needed to finish updates:<\/strong> <span[^>]*>Unknown/);
    expect(unread).not.toMatch(/badge-success/);

    const failed = renderToStaticMarkup(<WindowsPosture updates={{ status: 'error' }} firewall={{ status: 'unavailable' }} defender={{ status: 'error' }} />);
    expect(failed).toContain('Pending updates:</strong> Unknown (the update search failed)');
    expect(failed).toContain('Microsoft Defender:</strong> Unknown (collection failed)');
    expect(failed).toMatch(/Restart needed to finish updates:<\/strong> <span[^>]*>Unknown/);
    expect(failed).not.toMatch(/badge-success/);
    const other = { updates: { status: 'unavailable' }, firewall: { status: 'error' } } as const;
    expect(renderToStaticMarkup(<WindowsPosture {...other} defender={{ status: 'unavailable' }} />)).toContain('Microsoft Defender:</strong> Not installed');
    expect(renderToStaticMarkup(<WindowsPosture {...other} defender={{ status: 'ok', mode: 'off' }} />)).toMatch(/badge-danger[^>]*>Not running/);
    expect(renderToStaticMarkup(<WindowsPosture {...other} defender={{ status: 'ok', mode: 'passive', realtime_enabled: false }} />)).toContain('Passive: another antivirus product');
    expect(renderToStaticMarkup(<WindowsPosture {...other} />)).toContain('Microsoft Defender:</strong> Not reported by this agent');
    expect(renderToStaticMarkup(<WindowsPosture {...other} />)).toContain('the Windows Update service is disabled');
  });

  it('shows the known vulnerabilities of a Windows build, and a build that is not judged as not assessed', () => {
    const other = { updates: { status: 'unavailable' }, firewall: { status: 'error' } } as const;
    const packages = { status: 'ok', manager: 'windows', total: 3 } as const;
    const vulnerable = renderToStaticMarkup(<WindowsPosture {...other} packages={packages} cves={{
      status: 'ok', total: 1, counts: { critical: 1 }, incomplete: 1, feed_fetched_at: '2026-01-03T11:00:00Z',
      findings: [{ id: 'CVE-2099-3007', severity: 'critical', package: 'KB5200004', installed: '10.0.30000.250', fixed: '10.0.30000.400' }],
    }} />);
    expect(vulnerable).toContain('1 findings (1 critical)');
    expect(vulnerable).toContain('critical · KB5200004 10.0.30000.250 → 10.0.30000.400');
    expect(vulnerable).toContain('1 advisory checks could not be evaluated');
    expect(vulnerable).toContain('the 3 installed updates');
    const patched = renderToStaticMarkup(<WindowsPosture {...other} packages={packages} cves={{ status: 'ok', total: 0, counts: {} }} />);
    expect(patched).toContain('0 findings');
    // Every other state says "not assessed": none of them may read as "no vulnerabilities".
    for (const [status, text] of [
      ['error', 'does not cover this build'], ['unavailable', 'still downloading'], ['disabled', 'downloads are turned off'],
    ] as const) {
      const html = renderToStaticMarkup(<WindowsPosture {...other} packages={packages} cves={{ status }} />);
      expect(html).toContain('Not assessed');
      expect(html).toContain(text);
      expect(html).not.toContain('findings');
    }
    const unread = renderToStaticMarkup(<WindowsPosture {...other} packages={{ status: 'error' }} cves={{ status: 'error' }} />);
    expect(unread).toContain('Not assessed: the installed updates could not be read');
    const earlier = renderToStaticMarkup(<WindowsPosture {...other} cves={{ status: 'unavailable' }} />);
    expect(earlier).toContain('does not send its exact build and installed updates yet');
    expect(earlier).not.toContain('findings');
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
