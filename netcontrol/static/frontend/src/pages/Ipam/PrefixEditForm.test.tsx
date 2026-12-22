// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';

import { PrefixEditForm } from './PrefixEditForm';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));

let root: Root;
let host: HTMLElement;
const onSaved = vi.fn();
const onDone = vi.fn();

let client: QueryClient;

const render = () =>
  act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <PrefixEditForm
          prefix={{
            id: 5,
            vrf: '',
            description: 'Lab servers',
            site: 'Example Lab',
            vlan: '120',
            source_name: 'Plexus (Built-in)',
            provider: 'plexus',
            tenant_id: null,
            tenant_name: null,
          }}
          onSaved={onSaved}
          onDone={onDone}
        />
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

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  client = new QueryClient();
  request.mockReset();
  onSaved.mockReset();
  onDone.mockReset();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('PrefixEditForm', () => {
  const field = (suffix: string) => host.querySelector<HTMLInputElement>(`input[id$="-${suffix}"]`)!;

  it('starts from the current description, site and VLAN', async () => {
    await render();
    expect([field('description').value, field('site').value, field('vlan').value]).toEqual([
      'Lab servers',
      'Example Lab',
      '120',
    ]);
  });

  it('saves only the changed fields with PATCH, then closes', async () => {
    await render();
    request.mockResolvedValueOnce({ ok: true });
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    await type('site', '');
    await type('vlan', ' 121 ');
    await click('Save changes');
    expect(request).toHaveBeenCalledWith('/ipam/prefixes/5', { method: 'PATCH', body: { site: '', vlan: '121' } });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['object-changes'] });
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('closes without a request when nothing changed or on Cancel', async () => {
    await render();
    await click('Save changes');
    await type('description', 'Other');
    await click('Cancel');
    expect(request).not.toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledTimes(2);
  });

  it('stays open and shows why a save was refused', async () => {
    await render();
    request.mockRejectedValueOnce(new ApiError(400, null, 'This subnet comes from Example NetBox.'));
    await type('description', 'Changed');
    await click('Save changes');
    expect(host.textContent).toContain('This subnet comes from Example NetBox.');
    expect(field('description').value).toBe('Changed');
    expect(onDone).not.toHaveBeenCalled();
  });
});
