// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { NextIp } from './NextIp';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));

let root: Root;
let host: HTMLElement;
let holds: Record<string, unknown>[];
const onChanged = vi.fn();

const LIST = '/ipam/allocate/pending?state=pending&subnet=192.0.2.0%2F24&vrf=blue';

const settle = () => act(async () => new Promise((r) => setTimeout(r, 0)));

const render = async (isAdmin = true) => {
  await act(async () =>
    root.render(
      <QueryClientProvider client={new QueryClient()}>
        <NextIp subnet="192.0.2.0/24" vrf="blue" isAdmin={isAdmin} onChanged={onChanged} />
      </QueryClientProvider>,
    ),
  );
  await settle();
};

const button = (label: string) =>
  [...host.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent) === label);

const click = async (label: string) => {
  await act(async () => button(label)!.click());
  await settle();
  await settle();
};

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  holds = [
    { id: 7, address: '192.0.2.5', hostname: 'printer-01', created_by: 'alex', expires_at: '2030-01-02T12:00:00' },
  ];
  onChanged.mockReset();
  request.mockReset();
  // The server: a settled hold leaves the list.
  request.mockImplementation(async (path: string) => {
    if (path === LIST) return { allocations: holds };
    holds = holds.filter((h) => !path.startsWith(`/ipam/allocate/${h.id}/`));
    return { ok: true };
  });
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('held addresses', () => {
  it('lists the holds of the subnet and VRF', async () => {
    await render();
    expect(request).toHaveBeenCalledWith(LIST, expect.anything());
    for (const text of ['Held Addresses', '192.0.2.5', 'printer-01', 'Taken by alex', '2030']) {
      expect(host.textContent).toContain(text);
    }
    expect(button('Allocate 192.0.2.5')).toBeDefined();
    expect(button('Give back 192.0.2.5')).toBeDefined();
  });

  it.each([
    ['Allocate', 'commit'],
    ['Give back', 'release'],
  ])('%s settles the hold and hides the empty list', async (label, action) => {
    await render();
    await click(`${label} 192.0.2.5`);
    expect(request).toHaveBeenCalledWith(`/ipam/allocate/7/${action}`, { method: 'POST' });
    expect(onChanged).toHaveBeenCalled();
    expect(host.textContent).not.toContain('Held Addresses');
  });

  it('keeps the message of a refused allocation after the hold is gone', async () => {
    await render();
    request.mockImplementationOnce(async () => {
      holds = [];
      throw new Error('The hold ran out.');
    });
    await click('Allocate 192.0.2.5');
    expect(host.textContent).toContain('192.0.2.5: The hold ran out.');
    expect(host.textContent).not.toContain('Held Addresses');
  });

  it('shows nothing without holds', async () => {
    holds = [];
    await render(false);
    expect(host.textContent).toBe('');
  });

  it('gives no actions to a reader', async () => {
    await render(false);
    expect(host.textContent).toContain('192.0.2.5');
    expect(host.querySelectorAll('button')).toHaveLength(0);
  });

  it('leaves out the hold the take panel is showing', async () => {
    holds = [];
    await render();
    request.mockImplementationOnce(async () => {
      holds = [{ id: 8, address: '192.0.2.6' }];
      return { ok: true, allocation: holds[0] };
    });
    await click('Take next free IP');
    await click('Take address');
    expect(host.textContent).toContain('192.0.2.6');
    expect(host.textContent).not.toContain('Held Addresses');
  });
});
