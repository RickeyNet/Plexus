// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { PossiblyUnused } from './PossiblyUnused';

const request = vi.hoisted(() => vi.fn());
const confirm = vi.hoisted(() => vi.fn());
const alert = vi.hoisted(() => vi.fn());
const auth = vi.hoisted(() => ({ role: 'admin' }));
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: auth }) }));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ confirm, alert }) }));

let root: Root;
let host: HTMLElement;

const settle = () => act(async () => new Promise((r) => setTimeout(r, 0)));

const render = async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <PossiblyUnused />
      </QueryClientProvider>,
    ),
  );
  await settle();
};

const entry = (id: number, address: string, last_seen: string | null) => ({
  id,
  address,
  subnet: '192.0.2.0/24',
  vrf_name: id === 2 ? 'blue' : '',
  hostname: `host-${id}.example.com`,
  allocated_at: '2026-01-02T10:00:00Z',
  last_seen,
});

const answer = (allocations: object[], silent_subnets = 0, days = 30, max_days = 30) => ({
  allocations,
  total: allocations.length,
  days,
  max_days,
  silent_subnets,
});

const removeButton = (address: string) => host.querySelector<HTMLButtonElement>(`button[aria-label="Remove ${address}"]`);

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  auth.role = 'admin';
  request.mockReset();
  confirm.mockReset();
  alert.mockReset();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('PossiblyUnused', () => {
  it('lists each allocation and says how many subnets were left out', async () => {
    request.mockResolvedValue(answer([entry(1, '192.0.2.10', null), entry(2, '192.0.2.11', '2026-01-03T10:00:00Z')], 3));
    await render();
    const rows = [...host.querySelectorAll('li')].map((r) => r.textContent);
    expect(rows).toHaveLength(2);
    for (const part of ['192.0.2.10', 'host-1.example.com', 'Subnet 192.0.2.0/24', 'VRF: Global', 'Allocated on', 'Last seen: No record'])
      expect(rows[0]).toContain(part);
    expect(rows[1]).toContain('VRF: blue');
    expect(rows[1]).toMatch(/Last seen: .*2026/);
    expect(host.textContent).toContain('3 subnets were left out because nothing was seen there.');
    expect(request.mock.calls[0][0]).toBe('/ipam/reclaimable');
  });

  it('asks again for the chosen days, offering none beyond the limit', async () => {
    request.mockResolvedValue(answer([], 0, 10, 10));
    await render();
    const select = host.querySelector('select')!;
    expect([...select.options].map((o) => o.value)).toEqual(['1', '7', '10']);
    expect(host.textContent).not.toContain('left out');
    await act(async () => {
      select.value = '7';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await settle();
    expect(request.mock.calls.at(-1)![0]).toBe('/ipam/reclaimable?days=7');
  });

  it('removes one allocation after a confirmation that names the address', async () => {
    let rows = [entry(1, '192.0.2.10', null), entry(2, '192.0.2.11', null)];
    request.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (options?.method === 'DELETE') {
        rows = rows.filter((r) => path !== `/ipam/allocations/${r.id}`);
        return { ok: true };
      }
      return answer(rows);
    });
    await render();
    const deletes = () => request.mock.calls.filter((c) => c[1]?.method === 'DELETE').map((c) => c[0]);

    confirm.mockResolvedValueOnce(false);
    await act(async () => removeButton('192.0.2.11')!.click());
    expect(deletes()).toEqual([]);

    confirm.mockResolvedValueOnce(true);
    await act(async () => removeButton('192.0.2.11')!.click());
    await settle();
    expect(confirm.mock.calls.at(-1)![0].message).toContain('192.0.2.11 in VRF blue');
    expect(deletes()).toEqual(['/ipam/allocations/2']);
    expect(removeButton('192.0.2.11')).toBeNull();
    expect(removeButton('192.0.2.10')).not.toBeNull();
  });

  it('shows the error and reloads the list when a removal fails', async () => {
    // Someone else removed 192.0.2.11 after the list was loaded.
    let rows = [entry(1, '192.0.2.10', null), entry(2, '192.0.2.11', null)];
    request.mockImplementation(async (_path: string, options?: { method?: string }) => {
      if (options?.method === 'DELETE') {
        rows = rows.filter((r) => r.id !== 2);
        throw new Error('Allocation not found');
      }
      return answer(rows);
    });
    await render();
    const lists = () => request.mock.calls.filter((c) => c[1]?.method !== 'DELETE').length;
    const before = lists();

    confirm.mockResolvedValueOnce(true);
    await act(async () => removeButton('192.0.2.11')!.click());
    await settle();
    expect(request.mock.calls.filter((c) => c[1]?.method === 'DELETE').map((c) => c[0])).toEqual(['/ipam/allocations/2']);
    expect(alert).toHaveBeenCalledTimes(1);
    expect(alert).toHaveBeenCalledWith({ message: 'Allocation not found', variant: 'error' });
    expect(lists()).toBeGreaterThan(before);
    expect(removeButton('192.0.2.11')).toBeNull();
    expect(removeButton('192.0.2.10')!.disabled).toBe(false);
  });

  it('offers no removal to someone who is not an admin', async () => {
    auth.role = 'user';
    request.mockResolvedValue(answer([entry(1, '192.0.2.10', null)]));
    await render();
    expect(host.textContent).toContain('192.0.2.10');
    expect(host.querySelector('button')).toBeNull();
  });
});
