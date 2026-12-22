// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DialogContext, type DialogApi } from '@/components/DialogProvider-context';

import { Topology } from './Topology';

// vis-network needs a canvas; this stand-in records what the page asks of the
// map. Any call it does not list is accepted and does nothing.
const vis = vi.hoisted(() => {
  class FakeDataSet {
    items = new Map<number | string, { id?: number | string }>();
    constructor(items: { id?: number | string }[] = []) {
      for (const item of items) this.items.set(item.id!, item);
    }
    get(id?: number | string) {
      return id === undefined ? [...this.items.values()] : (this.items.get(id) ?? null);
    }
    getIds() { return [...this.items.keys()]; }
    add(items: { id?: number | string }[]) { for (const item of items) this.items.set(item.id!, item); }
    update(items: { id?: number | string }[]) { for (const item of items) this.items.set(item.id!, { ...this.items.get(item.id!), ...item }); }
    remove(ids: (number | string)[]) { for (const id of ids) this.items.delete(id); }
    get length() { return this.items.size; }
    forEach(fn: (item: unknown) => void) { this.items.forEach(fn); }
  }
  const built: { calls: [string, unknown[]][] }[] = [];
  class FakeNetwork {
    calls: [string, unknown[]][] = [];
    constructor() {
      built.push(this);
      return new Proxy(this, {
        get: (target, prop, receiver) => {
          if (prop in target || typeof prop === 'symbol') return Reflect.get(target, prop, receiver);
          return (...args: unknown[]) => {
            target.calls.push([String(prop), args]);
            return String(prop).startsWith('get') ? {} : undefined;
          };
        },
      });
    }
  }
  return { FakeDataSet, FakeNetwork, built };
});
vi.mock('vis-network/standalone', () => ({ DataSet: vis.FakeDataSet, Network: vis.FakeNetwork }));

const node = (id: number, label: string) => ({ id, label, ip: `192.0.2.${id}`, in_inventory: true, status: 'online' });
const BASE_MAP = { nodes: [node(1, 'core-1'), node(2, 'edge-2')], edges: [{ id: 'e1', from: 1, to: 2 }] };

let MAP = BASE_MAP;

const dialogs: DialogApi = { confirm: async () => true, alert: async () => {} } as unknown as DialogApi;

function Where() {
  const { search } = useLocation();
  return <output data-testid="search">{search}</output>;
}

let root: Root;
let host: HTMLElement;

async function open(url: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <DialogContext.Provider value={dialogs}>
          <MemoryRouter initialEntries={[url]}>
            <Topology />
            <Where />
          </MemoryRouter>
        </DialogContext.Provider>
      </QueryClientProvider>,
    );
  });
  // The queries settle, the map is drawn and the pending fit fires.
  for (let i = 0; i < 6; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 60));
    });
  }
}

const calls = (name: string) => vis.built.flatMap((n) => n.calls.filter(([c]) => c === name).map(([, args]) => args));

beforeEach(() => {
  vis.built.length = 0;
  MAP = BASE_MAP;
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const body = /\/topology(\?|$)/.test(url) ? MAP
      : /inventory/.test(url) || /\/views$/.test(url) ? []
      : /positions$/.test(url) ? {}
      : { orgs: [], sources: [] };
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

describe('Topology page', () => {
  it('opens zoomed on the device a reloaded ?host= link names and keeps the link', async () => {
    await open('/topology?layout=circular&host=2');
    expect(calls('focus')[0]?.[0]).toBe(2);
    expect(calls('selectNodes')).toContainEqual([[2]]);
    const search = host.querySelector('[data-testid="search"]')!.textContent!;
    expect(search).toContain('host=2');
    expect(search).toContain('layout=circular');
  });

  it('drops neighbors=1 from the address when the neighbors highlight is cleared, keeping the device', async () => {
    await open('/topology?layout=circular&host=2&neighbors=1');
    const where = () => host.querySelector('[data-testid="search"]')!.textContent!;
    expect(where()).toContain('neighbors=1');
    const clear = [...host.querySelectorAll('button')].find((b) => b.textContent === 'Clear')!;
    await act(async () => clear.click());
    expect(where()).not.toContain('neighbors');
    expect(where()).toContain('host=2');
  });

  it('drops the neighbors banner and neighbors=1 when a refresh of the map data removes the lit devices', async () => {
    await open('/topology?layout=circular&host=2&neighbors=1');
    const where = () => host.querySelector('[data-testid="search"]')!.textContent!;
    expect(host.textContent).toContain('Clear');
    MAP = { nodes: [...BASE_MAP.nodes, node(3, 'new-3')], edges: BASE_MAP.edges };
    const refresh = [...host.querySelectorAll('button')].find((b) => b.textContent === 'Refresh')!;
    await act(async () => refresh.click());
    for (let i = 0; i < 4; i++) await act(async () => { await new Promise((r) => setTimeout(r, 60)); });
    expect([...host.querySelectorAll('button')].some((b) => b.textContent === 'Clear')).toBe(false);
    expect(where()).not.toContain('neighbors');
    expect(where()).toContain('host=2');
  });

  it('says a device that is not on the map is not, and drops it from the address', async () => {
    await open('/topology?layout=circular&host=99');
    expect(calls('focus')).toHaveLength(0);
    expect(host.textContent).toContain('That device is not on the map with the current filters');
    const search = host.querySelector('[data-testid="search"]')!.textContent!;
    expect(search).not.toContain('host=');
    expect(search).toContain('layout=circular');
  });
});
