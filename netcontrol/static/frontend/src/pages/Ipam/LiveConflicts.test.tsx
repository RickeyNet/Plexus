// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';

import { LiveConflicts } from './LiveConflicts';

const request = vi.hoisted(() => vi.fn());
const auth = vi.hoisted(() => ({ role: 'user', feature_access: [] as string[] }));
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: auth }) }));

let root: Root;
let host: HTMLElement;

const render = async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <LiveConflicts />
      </QueryClientProvider>,
    ),
  );
  // Lets the query settle.
  await act(async () => new Promise((r) => setTimeout(r, 0)));
};

const seen = (hostname: string, iface: string) => ({
  host_id: 1,
  hostname,
  interface: iface,
  last_seen: '2026-01-02 10:00:00',
});

const conflict = (address: string, vrf_name: string) => ({
  address,
  vrf_name,
  subnet: '192.0.2.0/24',
  holders: [
    { mac_address: '00:00:5e:00:53:01', seen_by: [seen('rtr-example', 'Vlan10')] },
    { mac_address: '00:00:5e:00:53:02', seen_by: [seen('sw-example', 'Vlan20')] },
  ],
});

const answer = (conflicts: object[], mac_visible = true) => ({
  conflicts,
  total: conflicts.length,
  mac_visible,
  window_minutes: 120,
});

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  request.mockReset();
  auth.feature_access = ['ipam', 'mac-tracking'];
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

describe('LiveConflicts', () => {
  it('lists each address with its VRF and each MAC with device, interface and last seen', async () => {
    request.mockResolvedValue(answer([conflict('192.0.2.10', ''), conflict('192.0.2.11', 'lab')]));
    await render();

    expect(request).toHaveBeenCalledWith('/ipam/live-conflicts', expect.anything());
    const text = host.textContent ?? '';
    for (const part of [
      'Seen on the network with two MACs',
      '192.0.2.10VRF: Global',
      '192.0.2.11VRF: lab',
      '00:00:5e:00:53:01rtr-example · Vlan10 · last seen ',
      '00:00:5e:00:53:02sw-example · Vlan20 · last seen ',
      '2026',
    ]) {
      expect(text).toContain(part);
    }
  });

  it('shows the first 25 and the rest on request', async () => {
    request.mockResolvedValue(answer(Array.from({ length: 27 }, (_, i) => conflict(`192.0.2.${i + 1}`, ''))));
    await render();

    expect(host.textContent).not.toContain('192.0.2.26');
    const more = host.querySelector('button')!;
    expect(more.textContent).toBe('Show more (2 hidden)');
    act(() => more.click());
    expect(host.textContent).toContain('192.0.2.27');
  });

  it('says so when there are none', async () => {
    request.mockResolvedValue(answer([]));
    await render();

    expect(host.textContent).toContain('No address was seen with two MACs');
  });

  it('shows a failed load as an error, not as none', async () => {
    request.mockRejectedValue(new ApiError(500, null, 'boom'));
    await render();

    expect(host.textContent).toContain('boom');
    expect(host.textContent).not.toContain('No address was seen');
    expect(host.querySelector('button')).not.toBeNull();
  });

  it('is left out, with no request, without MAC Tracking', async () => {
    auth.feature_access = ['ipam'];
    await render();

    expect(request).not.toHaveBeenCalled();
    expect(host.innerHTML).toBe('');
  });

  it('is left out when the server says MACs are hidden', async () => {
    request.mockResolvedValue(answer([conflict('192.0.2.10', '')], false));
    await render();

    expect(host.innerHTML).toBe('');
  });
});
