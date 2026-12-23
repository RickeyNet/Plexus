// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';

import { AllocationEditForm } from './AllocationEditForm';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));

let root: Root;
let host: HTMLElement;
const onSaved = vi.fn();
const onDone = vi.fn();

const render = () =>
  act(async () =>
    root.render(
      <QueryClientProvider client={new QueryClient()}>
        <AllocationEditForm
          allocationId={9}
          address="192.0.2.30"
          hostname="nas-01"
          description="Lab NAS"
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

describe('AllocationEditForm', () => {
  it('moves keyboard focus to the host name field when it opens', async () => {
    await render();
    const hostname = host.querySelector<HTMLInputElement>('input[id$="-hostname"]')!;
    expect(document.activeElement).toBe(hostname);
  });

  it('starts from the current host name and description', async () => {
    await render();
    const hostname = host.querySelector<HTMLInputElement>('input[id$="-hostname"]')!;
    const description = host.querySelector<HTMLInputElement>('input[id$="-description"]')!;
    expect(hostname.value).toBe('nas-01');
    expect(description.value).toBe('Lab NAS');
  });

  it('saves the new host name and description with PATCH, then closes', async () => {
    await render();
    request.mockResolvedValueOnce({ ok: true });
    await type('hostname', 'nas-02');
    await type('description', 'Lab NAS, rack 4');
    await click('Save changes');
    expect(request).toHaveBeenCalledWith('/ipam/allocations/9', {
      method: 'PATCH',
      body: { hostname: 'nas-02', description: 'Lab NAS, rack 4' },
    });
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('cancels without sending anything', async () => {
    await render();
    await type('hostname', 'typo-name');
    await click('Cancel');
    expect(request).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('keeps the form open and shows the field message when a rule refuses the save', async () => {
    await render();
    request.mockRejectedValueOnce(
      new ApiError(422, { detail: { message: 'Validation failed', fields: { hostname: 'Host name must not be empty' } } }, 'Validation failed'),
    );
    await type('hostname', 'x');
    await click('Save changes');
    expect(host.textContent).toContain('Validation failed');
    expect(host.textContent).toContain('Host name must not be empty');
    expect(button('Save changes')).toBeDefined();
    expect(onSaved).not.toHaveBeenCalled();
    expect(onDone).not.toHaveBeenCalled();
  });

  it('keeps the form open with the server message when the allocation is gone', async () => {
    await render();
    request.mockRejectedValueOnce(new ApiError(404, null, 'IPAM allocation not found'));
    await click('Save changes');
    expect(host.textContent).toContain('IPAM allocation not found');
    expect(button('Cancel')).toBeDefined();
    expect(onDone).not.toHaveBeenCalled();
  });
});
