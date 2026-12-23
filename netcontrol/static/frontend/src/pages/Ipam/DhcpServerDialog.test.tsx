// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { DhcpServer } from '@/api/ipam';

import { DhcpServerDialog } from './DhcpServerDialog';
import { leaseExpiry } from './helpers';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));

let root: Root;
let host: HTMLElement;
let client: QueryClient;
let leaseTotal: number;
let scopes: unknown[];

const server: DhcpServer = {
  id: 7,
  name: 'lab-dhcp',
  provider: 'kea',
  enabled: true,
  last_sync_status: 'success',
  last_sync_at: '2026-01-02T03:04:05+00:00',
};

const lease = (n: number) => ({
  id: n,
  server_id: 7,
  address: `192.0.2.${n}`,
  mac_address: '00:00:5e:00:53:01',
  hostname: `laptop-${n}`,
  state: 'active',
  ends_at: '',
});

const wait = (ms: number) => act(async () => new Promise((r) => setTimeout(r, ms)));

const render = async (props: Partial<DhcpServer> = {}) => {
  await act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <DhcpServerDialog server={{ ...server, ...props }} onClose={() => {}} />
      </QueryClientProvider>,
    ),
  );
  await wait(0);
};

const text = () => document.body.textContent ?? '';
const box = () => document.querySelector<HTMLInputElement>('input[aria-label="Search leases"]');
const button = (label: string) =>
  [...document.querySelectorAll('button')].find((b) => b.textContent === label)!;
const click = async (label: string) => {
  await act(async () => button(label).click());
  await wait(0);
};
// Types in the search box and waits out the debounce.
const search = async (value: string) => {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(box(), value);
    box()!.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await wait(300);
  await wait(0);
};
const leaseCalls = () =>
  request.mock.calls
    .map(([path]) => String(path))
    .filter((p) => p.startsWith('/dhcp/leases'))
    .map((p) => Object.fromEntries(new URLSearchParams(p.split('?')[1])));

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  leaseTotal = 120;
  scopes = [
    {
      id: 1,
      server_id: 7,
      subnet: '192.0.2.0/24',
      name: 'Office',
      range_start: '192.0.2.10',
      range_end: '192.0.2.209',
      total_addresses: 200,
      used_addresses: 50,
      free_addresses: 150,
      utilization_pct: 25,
      exhausted: false,
    },
  ];
  request.mockReset();
  request.mockImplementation(async (path: string) => {
    if (path.startsWith('/dhcp/scopes')) return { scopes };
    const params = new URLSearchParams(path.split('?')[1]);
    const total = params.get('q') === 'nothing' ? 0 : leaseTotal;
    const offset = Number(params.get('offset'));
    const count = Math.max(0, Math.min(50, total - offset));
    return { total, leases: Array.from({ length: count }, (_, i) => lease(offset + i + 1)) };
  });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('DhcpServerDialog', () => {
  it('lists the scopes and the first page of leases of that server', async () => {
    await render();
    expect(request.mock.calls.map(([p]) => p)).toContain('/dhcp/scopes?server_id=7');
    expect(text()).toContain('192.0.2.10 - 192.0.2.209');
    expect(text()).toContain('25%');
    expect(text()).toContain('laptop-50');
    expect(text()).toContain('1-50 of 120');
    expect(leaseCalls()).toEqual([{ server_id: '7', limit: '50', offset: '0' }]);
  });

  it('pages through the leases with offset', async () => {
    await render();
    await click('Next');
    await click('Next');
    expect(text()).toContain('101-120 of 120');
    expect(text()).toContain('laptop-101');
    expect(button('Next').disabled).toBe(true);
    await click('Previous');
    expect(leaseCalls().at(-1)!.offset).toBe('50');
    expect(leaseCalls().map((c) => c.offset).slice(0, 3)).toEqual(['0', '50', '100']);
    expect(text()).toContain('51-100 of 120');
  });

  it('goes back to the last page when a sync leaves fewer leases', async () => {
    await render();
    await click('Next');
    await click('Next');
    leaseTotal = 60;
    await act(async () => client.invalidateQueries());
    await wait(0);
    await wait(0);
    expect(text()).toContain('51-60 of 60');
  });

  it('searches from the first page with q', async () => {
    await render();
    await click('Next');
    await search('  laptop & co ');
    expect(leaseCalls().at(-1)).toEqual({ server_id: '7', limit: '50', offset: '0', q: 'laptop & co' });
  });

  it('says when no lease matches, and keeps the search box', async () => {
    await render();
    await search('nothing');
    expect(text()).toContain('No lease matches “nothing”.');
    expect(box()).not.toBeNull();
    await search('');
    expect(text()).toContain('laptop-1');
  });

  it('says a server that never synced has nothing, and asks for nothing', async () => {
    await render({ last_sync_at: '', last_sync_status: 'never' });
    expect(text()).toContain('This server has never synced');
    expect(text()).toContain('select Sync');
    expect(request).not.toHaveBeenCalled();
  });

  it('points a never synced server of a Map source to that source', async () => {
    await render({ provider: 'opnsense', last_sync_at: '' });
    expect(text()).toContain('Its Map source updates it');
    expect(text()).not.toContain('select Sync');
  });

  it('says when the provider reported no scopes or leases', async () => {
    leaseTotal = 0;
    scopes = [];
    await render();
    expect(text()).toContain('The provider reported no scopes at the last sync.');
    expect(text()).toContain('The provider reported no leases at the last sync.');
    expect(box()).toBeNull();
  });

  it('does not blame the provider for an empty server whose sync failed', async () => {
    leaseTotal = 0;
    await render({ last_sync_status: 'error', last_sync_message: 'connection refused' });
    expect(text()).toContain('The last sync failed: connection refused');
    expect(text()).toContain('Plexus holds no leases for this server.');
    expect(text()).not.toContain('reported no leases');
  });

  it('says when the leases could not be read', async () => {
    request.mockImplementation(async (path: string) => {
      if (path.startsWith('/dhcp/scopes')) return { scopes };
      throw new ApiError(500, null, 'boom');
    });
    await render();
    expect(text()).toContain('Failed to load DHCP leases: boom');
  });
});

describe('leaseExpiry', () => {
  it('reads epoch seconds and timestamps alike, and shows - for none', () => {
    expect(leaseExpiry('1767323045')).toBe(leaseExpiry('2026-01-02T03:04:05+00:00'));
    expect(leaseExpiry('')).toBe('-');
    expect(leaseExpiry(null)).toBe('-');
  });
});
