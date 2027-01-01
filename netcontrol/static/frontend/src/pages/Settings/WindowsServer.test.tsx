// @vitest-environment jsdom
// Windows enrollment and the shared Settings / device overview report, including cache invalidation.
import { notifyManager, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { AgentDetail } from '@/api/serverAgents';

import { ServerAgentReadings, ServerAgentsSection } from './ServerAgentsSection';

const state = vi.hoisted(() => ({ request: vi.fn(), download: vi.fn(), confirm: vi.fn() }));
vi.mock('@/api/client', async (original) => ({
  ...await original<typeof import('@/api/client')>(), apiRequest: state.request,
}));
vi.mock('@/lib/csv', async (original) => ({
  ...await original<typeof import('@/lib/csv')>(), downloadBlob: state.download,
}));
vi.mock('@/api/inventory', () => ({ useHostOptions: () => ({ data: [{ id: 7, label: 'file-7', group_name: 'Servers' }] }) }));
vi.mock('@/api/dashboard', () => ({ useMetricsQuery: () => ({ isSuccess: true, data: { count: 0 } }) }));
vi.mock('@/pages/DeviceDetail/useDeviceName', () => ({ useDeviceName: () => 'file-7' }));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ confirm: state.confirm }) }));
vi.mock('./OsCveFeedStatus', () => ({ OsCveFeedStatus: () => null }));

const now = '2026-01-03T12:00:00Z';
const summary = {
  host_id: 7, hostname: 'file-7', distro: 'windows', release: '2022',
  enrolled_at: '2026-01-01T00:00:00Z', last_seen_at: now, posture_at: now,
};
const report: AgentDetail = {
  ...summary,
  health: {
    distro: 'windows', release: '2022', kernel: '10.0.20348', uptime_seconds: 90000,
    cpu_percent: 0, memory_percent: 36, mounts: { 'C:': 40, 'D:': null }, services: { W32Time: 'active' },
    docker: { status: 'unavailable' },
    storage: {
      md: { status: 'unavailable' }, zfs: { status: 'unavailable' },
      windows: {
        physical_disks: { status: 'ok', total: 1, items: [{ name: 'Disk 0', health: 'healthy' }] },
        pools: { status: 'ok', total: 0, items: [] }, virtual_disks: { status: 'ok', total: 0, items: [] },
      },
    },
  },
  posture: {
    source: 'windows', kernel: '10.0.20348.1234', updates: { status: 'ok', total: 0, reboot_required: false },
    unattended: { status: 'ok', configured: true },
    defender: { status: 'ok', mode: 'active', realtime_enabled: true, antivirus_enabled: true, signature_age_days: 1 },
    firewall: { status: 'ok', profiles: [{ name: 'domain', enabled: true, connected: true, inbound: 'block' }] },
  },
};
const path = '/admin/server-agents/7';
const token = 'sample-token-shown-once';
let client: QueryClient;
let root: Root;

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.spyOn(Date, 'now').mockReturnValue(Date.parse(now));
  notifyManager.setScheduler(queueMicrotask);
  root = createRoot(document.body.appendChild(document.createElement('div')));
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  state.request.mockReset().mockImplementation(async (url: string, options: RequestInit) => {
    if (options.method === 'POST') return { host_id: 7, token };
    if (url === path) return report;
    return { agents: [summary], next: null };
  });
  state.confirm.mockReset().mockResolvedValue(true);
  state.download.mockReset();
});

afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  client.clear();
  notifyManager.setScheduler(callback => setTimeout(callback, 0));
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function render(view: ReactNode) {
  await act(async () => root.render(
    <QueryClientProvider client={client}><MemoryRouter>{view}</MemoryRouter></QueryClientProvider>,
  ));
}
async function click(name: string) {
  const button = [...document.querySelectorAll('button')].find(b => b.textContent === name);
  expect(button?.disabled, name).toBe(false);
  await act(async () => button!.click());
}
async function choose(field: string, value: string) {
  const label = [...document.querySelectorAll('label')].find(l => l.textContent === field);
  const select = label!.control as HTMLSelectElement;
  await act(async () => {
    select.value = value;
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

it('keeps the host when changing OS, downloads the installer and shows the token once outside the commands', async () => {
  const zip = new Blob(['example'], { type: 'application/zip' });
  const fetch = vi.fn().mockResolvedValueOnce({ ok: false }).mockResolvedValue({
    ok: true, headers: new Headers({ 'content-type': 'application/zip' }), blob: async () => zip,
  });
  vi.stubGlobal('fetch', fetch);
  state.request.mockResolvedValueOnce({ agents: [], next: null });
  await render(<ServerAgentsSection />);
  await click('Enroll a server');
  await choose('Inventory host', '7');
  await choose('Operating system', 'windows');
  await click('Download Windows installer (ZIP)');
  expect(document.body.textContent).toContain('Could not download');
  expect(state.download).not.toHaveBeenCalled();
  await click('Download Windows installer (ZIP)');
  expect(fetch).toHaveBeenCalledWith('/api/admin/server-agents/windows/installer.zip');
  expect(state.download).toHaveBeenCalledWith('PlexusServerAgent.zip', zip);
  await click('Enroll');
  expect(state.request).toHaveBeenCalledWith(path, { method: 'POST' });
  const dialog = document.querySelector('[role="dialog"]')!;
  expect(dialog.querySelector('input')?.value).toBe(token);
  expect(dialog.textContent).toContain('shown once');
  expect(dialog.textContent).toContain('Get-AuthenticodeSignature');
  expect(dialog.textContent).toContain('Install-PlexusServerAgent.ps1 -PublisherThumbprint');
  expect(dialog.textContent).not.toMatch(/root-only|sample-token-shown-once/);
  await click('Close');
  expect(document.body.innerHTML).not.toContain(token);
  expect(document.body.textContent).toContain('Windows Server 2022');
  expect(document.querySelector('a[href="/devices/7"]')?.textContent).toBe('file-7');
  await click('Rotate token');
  expect(state.request).toHaveBeenCalledWith(`${path}/token`, { method: 'POST' });
  expect(document.body.textContent).toContain('Set-PlexusServerAgentToken');
});

it('shows healthy Windows readings in Settings and on the device without Linux failures', async () => {
  await render(<ServerAgentsSection />);
  await click('Readings');
  const settings = document.querySelector('[role="dialog"]')!.textContent;
  await render(<ServerAgentReadings hostId={7} />);
  for (const text of [settings, document.body.textContent]) {
    expect(text).toContain('Reporting');
    expect(text).toContain('Windows Server 2022');
    expect(text).toContain('CPU: 0%');
    expect(text).toContain('Memory: 36%');
    expect(text).toContain('Uptime: 1d 1h 0m');
    expect(text).toContain('C: 40%');
    expect(text).toContain('D: Unknown');
    expect(text).toContain('W32Time: active');
    expect(text).toContain('Disk 0: Healthy');
    expect(text).toContain('Windows build: 10.0.20348.1234');
    expect(text).toContain('Windows Firewall');
    expect(text).toContain('Microsoft Defender');
    expect(text).toContain('Automatic updates: Configured');
    expect(text).toContain('Pending updates: 0');
    expect(text).toContain('Not assessed');
    expect(text).not.toMatch(/Docker|systemd|Linux md|SMART|ZFS|APT|Package CVEs|collection failed|Offline|stale/);
  }
});

it('distinguishes manual updates from unread or omitted settings on refresh', async () => {
  const posture = report.posture!;
  state.request.mockResolvedValueOnce({ ...report, posture: { ...posture, unattended: { status: 'ok', configured: false } } });
  await render(<ServerAgentReadings hostId={7} />);
  expect(document.body.textContent).toContain('Automatic updates: Not configured');
  for (const unattended of [{ status: 'error' }, { status: 'ok' }, { status: 'unavailable', configured: true }, undefined]) {
    state.request.mockResolvedValueOnce({ ...report, posture: { ...posture, unattended } });
    await act(async () => { await client.invalidateQueries(); });
    expect(document.body.textContent).toContain('Automatic updates: Unknown');
    expect(document.body.textContent).toContain('Pending updates: 0');
  }
});

it('keeps the Linux APT label and omits it for older reports without the check', async () => {
  const posture = { source: 'debian', updates: { status: 'ok', total: 0 }, firewall: { status: 'unavailable' } };
  const linux = { ...summary, distro: 'debian', release: '12', health: null, posture };
  state.request.mockResolvedValueOnce({ ...linux, posture: { ...posture, unattended: { status: 'ok', configured: false } } });
  await render(<ServerAgentReadings hostId={7} />);
  expect(document.body.textContent).toContain('APT automatic upgrades: Not configured');
  expect(document.body.textContent).not.toContain('Automatic updates:');
  state.request.mockResolvedValueOnce(linux);
  await act(async () => { await client.invalidateQueries(); });
  expect(document.body.textContent).not.toMatch(/APT automatic upgrades|Automatic updates:/);
});

it('marks stale heartbeat and posture at their independent cutoffs', async () => {
  const old = { ...report, posture_at: '2026-01-03T10:00:00Z' };
  state.request.mockResolvedValueOnce(old).mockResolvedValueOnce({ ...old, last_seen_at: '2026-01-03T11:55:00Z' });
  await render(<ServerAgentReadings hostId={7} />);
  expect(document.body.textContent).toContain('Reporting');
  expect(document.body.textContent).toContain('Security posture report is stale');
  await act(async () => { await client.invalidateQueries(); });
  expect(document.body.textContent).toContain('Offline');
  expect(document.body.textContent).toContain('earlier reports');
});

it('drops the cached report on both views when another administrator revokes the server', async () => {
  await render(<><ServerAgentsSection /><ServerAgentReadings hostId={7} /></>);
  await click('Readings');
  expect(document.body.textContent).toContain('W32Time');
  state.request.mockImplementation(async (url: string) => {
    if (url === path) throw new ApiError(404, {}, 'Server agent not enrolled');
    return { agents: [], next: null };
  });
  await act(async () => { await client.invalidateQueries(); });
  expect(document.body.textContent).toContain('no longer enrolled');
  expect(document.body.textContent).not.toMatch(/W32Time|Server agent readings|Windows Firewall|Rotate token|Reporting/);
});
