// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';

import { DhcpRangeConflicts } from './DhcpRangeConflicts';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));

let root: Root;
let host: HTMLElement;

const render = async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <DhcpRangeConflicts />
      </QueryClientProvider>,
    ),
  );
  // Lets the query settle.
  await act(async () => new Promise((r) => setTimeout(r, 0)));
};

const conflict = (address: string, record: object) => ({
  address,
  record,
  scope: { subnet: '192.0.2.0/24', name: 'Example LAN' },
  server: { id: 1, name: 'dhcp-example', provider: 'kea' },
  lease: null,
});

const rows = () =>
  [...host.querySelectorAll('tbody tr')].map((tr) =>
    [...tr.querySelectorAll('td')].map((td) => td.textContent),
  );

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  request.mockReset();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

describe('DhcpRangeConflicts', () => {
  it('lists each address with its holder, scope and server, and what to do', async () => {
    const conflicts = [
      conflict('192.0.2.10', { kind: 'inventory', hostname: 'sw-example' }),
      conflict('192.0.2.11', { kind: 'interface', hostname: 'rtr-example', interface: 'Vlan10' }),
      conflict('192.0.2.12', { kind: 'ipam', hostname: '', description: 'Lobby printer', source_name: 'Lab IPAM' }),
    ];
    request.mockResolvedValue({ conflicts, total: 3 });
    await render();

    expect(request).toHaveBeenCalledWith('/dhcp/range-conflicts', expect.anything());
    expect(host.textContent).toContain('Fixed addresses in a DHCP range');
    expect(host.textContent).toContain('Move the address, or exclude it on the DHCP server.');
    const where = ['Example LAN (192.0.2.0/24)', 'dhcp-example'];
    expect(rows()).toEqual([
      ['192.0.2.10', 'Device sw-example', ...where],
      ['192.0.2.11', 'Device rtr-example, Vlan10', ...where],
      ['192.0.2.12', 'IPAM allocation Lobby printer (from Lab IPAM)', ...where],
    ]);
  });

  it('shows nothing when there are none', async () => {
    request.mockResolvedValue({ conflicts: [], total: 0 });
    await render();

    expect(request).toHaveBeenCalled();
    expect(host.innerHTML).toBe('');
  });

  it('shows a failed load as an error, not as none', async () => {
    request.mockRejectedValue(new ApiError(500, null, 'boom'));
    await render();

    expect(host.textContent).toContain('Fixed addresses in a DHCP range');
    expect(host.textContent).toContain('boom');
    expect(host.querySelector('button')).not.toBeNull();
    expect(host.querySelector('table')).toBeNull();
  });
});
