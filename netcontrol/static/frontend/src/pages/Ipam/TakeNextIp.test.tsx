// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { TakeNextIp } from './TakeNextIp';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));

let root: Root;
let host: HTMLElement;

const render = (subnet = '192.0.2.0/24') =>
  act(async () =>
    root.render(
      <QueryClientProvider client={new QueryClient()}>
        <TakeNextIp subnet={subnet} vrf="blue" onChanged={() => {}} />
      </QueryClientProvider>,
    ),
  );

const button = (name: string) =>
  [...host.querySelectorAll('button')].find((b) => b.textContent === name);

const click = async (name: string) => {
  await act(async () => button(name)!.click());
  // Lets the mutation settle.
  await act(async () => new Promise((r) => setTimeout(r, 0)));
};

const type = (suffix: string, value: string) =>
  act(async () => {
    const input = host.querySelector<HTMLInputElement>(`input[id$="-${suffix}"]`)!;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });

const held = { ok: true, allocation: { id: 7, address: '192.0.2.5' } };

async function takeAddress() {
  request.mockResolvedValueOnce(held);
  await click('Take next free IP');
  await type('hostname', 'printer-01');
  await type('description', 'Lab printer');
  await click('Take address');
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  request.mockReset();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('TakeNextIp', () => {
  it('takes the next free address in the VRF and shows it', async () => {
    await render();
    await takeAddress();
    expect(request).toHaveBeenCalledWith('/ipam/allocate', {
      method: 'POST',
      body: { subnet: '192.0.2.0/24', vrf_name: 'blue', hostname: 'printer-01', description: 'Lab printer' },
    });
    expect(host.textContent).toContain('192.0.2.5');
    expect(button('Allocate')).toBeDefined();
    expect(button('Give back')).toBeDefined();
  });

  it('commits the held address', async () => {
    await render();
    await takeAddress();
    request.mockResolvedValueOnce({ ok: true });
    await click('Allocate');
    expect(request).toHaveBeenLastCalledWith('/ipam/allocate/7/commit', { method: 'POST' });
    expect(host.textContent).toContain('Allocated 192.0.2.5.');
    expect(button('Take next free IP')).toBeDefined();
  });

  it('releases the held address', async () => {
    await render();
    await takeAddress();
    request.mockResolvedValueOnce({ ok: true });
    await click('Give back');
    expect(request).toHaveBeenLastCalledWith('/ipam/allocate/7/release', { method: 'POST' });
    expect(host.textContent).not.toContain('192.0.2.5');
    expect(button('Take next free IP')).toBeDefined();
  });

  it('shows the message of a 409: a full subnet, then a refused commit', async () => {
    const { ApiError } = await import('@/api/client');
    await render();
    request.mockRejectedValueOnce(new ApiError(409, null, 'No available addresses in 192.0.2.0/24'));
    await click('Take next free IP');
    await click('Take address');
    expect(host.textContent).toContain('No available addresses in 192.0.2.0/24');
    expect(button('Allocate')).toBeUndefined();

    request.mockResolvedValueOnce(held);
    await click('Take address');
    expect(host.textContent).not.toContain('No available addresses');
    request.mockRejectedValueOnce(new ApiError(409, null, 'Address already allocated in target IPAM source'));
    await click('Allocate');
    expect(host.textContent).toContain('Address already allocated in target IPAM source');
    expect(button('Give back')).toBeDefined();
  });

  it('is not offered for a single address', async () => {
    for (const subnet of ['192.0.2.1/32', '2001:db8::1/128']) {
      await render(subnet);
      expect(host.textContent).toBe('');
    }
    await render('2001:db8::/64');
    expect(button('Take next free IP')).toBeDefined();
  });
});
