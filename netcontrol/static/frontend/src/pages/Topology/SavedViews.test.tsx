// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { TopologySavedView } from '@/api/topology';
import { DialogContext, type DialogApi } from '@/components/DialogProvider-context';

import { SavedViews } from './SavedViews';

const VIEWS: TopologySavedView[] = [
  { id: 1, name: 'Core overview', state: { group: 'site' }, created_at: '2026-01-02T03:04:00Z' },
  { id: 2, name: 'Edge only', state: { layout: 'hierarchy' }, created_at: '2026-01-02T03:05:00Z' },
];
const STATE = { group: 'site', layout: 'physics', overlay: ['alerts'] };

let root: Root;
let host: HTMLElement;
let views: TopologySavedView[];
let requests: { method: string; url: string; body: unknown }[];
let failSave: boolean;
const confirm = vi.fn(async () => true);
const dialogs: DialogApi = { confirm, alert: vi.fn(async () => {}) } as unknown as DialogApi;
const onApply = vi.fn();

async function settle() {
  for (let i = 0; i < 3; i++) await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
}

async function show(selected?: TopologySavedView) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <DialogContext.Provider value={dialogs}>
          <SavedViews selected={selected} state={STATE} onApply={onApply} />
        </DialogContext.Provider>
      </QueryClientProvider>,
    );
  });
  await settle();
}

const button = (text: string) => [...host.querySelectorAll('button')].find((b) => b.textContent === text) as HTMLButtonElement;
const input = () => host.querySelector('input[aria-label="Name of the saved view"]') as HTMLInputElement;

async function click(el: Element) {
  await act(async () => { el.dispatchEvent(new MouseEvent('click', { bubbles: true })); });
  await settle();
}
async function type(el: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  views = VIEWS;
  requests = [];
  failSave = false;
  confirm.mockClear();
  confirm.mockResolvedValue(true);
  onApply.mockClear();
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    requests.push({ method, url: String(input), body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (method === 'POST' && failSave) {
      return new Response(JSON.stringify({ detail: 'Too many views' }), { status: 400, headers: { 'content-type': 'application/json' } });
    }
    const body = method === 'GET' ? views : {};
    return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } });
  }));
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe('SavedViews', () => {
  it('lists the saved views and applies the one picked', async () => {
    await show();
    const select = host.querySelector('select[aria-label="Saved views"]') as HTMLSelectElement;
    expect([...select.options].map((o) => o.textContent)).toEqual(['Saved views', 'Core overview', 'Edge only']);
    await act(async () => {
      select.value = '2';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(onApply).toHaveBeenCalledWith(VIEWS[1]);
  });

  it('says there are none when nothing is saved, and offers no delete', async () => {
    views = [];
    await show();
    expect(host.querySelector('select option')?.textContent).toBe('No saved views');
    expect(host.querySelector('button[aria-label^="Delete saved view"]')).toBeNull();
  });

  it('asks for a name before saving and keeps the box open', async () => {
    await show();
    await click(button('Save view'));
    await click(button('Save view'));
    expect(host.querySelector('[role="alert"]')?.textContent).toBe('Name the view.');
    expect(requests.some((r) => r.method === 'POST')).toBe(false);
    await type(input(), 'x');
    expect(host.querySelector('[role="alert"]')).toBeNull();
  });

  it('saves the map state under the trimmed name and returns to the list', async () => {
    await show();
    await click(button('Save view'));
    await type(input(), '  Branch map  ');
    await click(button('Save view'));
    const post = requests.find((r) => r.method === 'POST');
    expect(post?.url).toContain('/topology/views');
    expect(post?.body).toEqual({ name: 'Branch map', state: STATE });
    expect(host.querySelector('select[aria-label="Saved views"]')).not.toBeNull();
    expect(input()).toBeNull();
  });

  it('shows why a save failed and keeps the name', async () => {
    failSave = true;
    await show();
    await click(button('Save view'));
    await type(input(), 'Branch map');
    await click(button('Save view'));
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('The view was not saved:');
    expect(input().value).toBe('Branch map');
  });

  it('starts the name from the selected view, and Cancel leaves without saving', async () => {
    await show(VIEWS[0]);
    await click(button('Save view'));
    expect(input().value).toBe('Core overview');
    await click(button('Cancel'));
    expect(input()).toBeNull();
    expect(requests.some((r) => r.method === 'POST')).toBe(false);
  });

  it('deletes the selected view only after it is confirmed', async () => {
    await show(VIEWS[1]);
    const del = host.querySelector('button[aria-label="Delete saved view Edge only"]')!;
    confirm.mockResolvedValueOnce(false);
    await click(del);
    expect(requests.some((r) => r.method === 'DELETE')).toBe(false);
    await click(del);
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(JSON.stringify(confirm.mock.calls[1])).toContain('Edge only');
    expect(requests.find((r) => r.method === 'DELETE')?.url).toMatch(/\/topology\/views\/2$/);
  });
});
