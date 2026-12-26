// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, type NavigateFunction, useLocation, useNavigate } from 'react-router';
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
// The subnet index and the known users, for the tests of the Path card.
let SUBNETS: object[] = [];
let USERS: object[] = [];
// Holds the user lookup's answer back until it resolves.
let USERS_GATE: Promise<void> | null = null;

const dialogs: DialogApi = { confirm: async () => true, alert: async () => {} } as unknown as DialogApi;

let go: NavigateFunction;

function Where() {
  const { search } = useLocation();
  const navigate = useNavigate();
  useEffect(() => {
    go = navigate;
  }, [navigate]);
  return <output data-testid="search">{search}</output>;
}

let root: Root;
let host: HTMLElement;

async function open(url: string, state?: unknown) {
  const [pathname, search] = url.split('?');
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <DialogContext.Provider value={dialogs}>
          <MemoryRouter initialEntries={[{ pathname, search: search ? `?${search}` : '', state }]}>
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
  SUBNETS = [];
  USERS = [];
  USERS_GATE = null;
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (USERS_GATE && /\/path\/users/.test(url)) await USERS_GATE;
    const body = /\/topology(\?|$)/.test(url) ? MAP
      : /\/topology\/changes\?/.test(url) ? { changes: [{ id: 4, change_type: 'removed', source_hostname: 'core-1', target_ip: '192.0.2.9', detected_at: '2026-01-02 03:04:05', acknowledged: true }] }
      : /\/sources\/subnets/.test(url) ? { subnets: SUBNETS }
      : /\/path\/users/.test(url) ? { items: USERS }
      : /\/path\/apps/.test(url) ? { items: [] }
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

describe('a link to a topology change', () => {
  it('opens the Changes window for ?changes= and drops it from the address on close', async () => {
    await open('/topology?layout=circular&changes=4');
    // The window is a portal into the body, not into the test's own element.
    const dialog = () => document.body.querySelector<HTMLElement>('[role="dialog"][aria-label="Topology Changes"]');
    expect(dialog()?.textContent).toContain('192.0.2.9');

    await act(async () => dialog()!.querySelector<HTMLButtonElement>('.modal-close')!.click());
    expect(dialog()).toBeNull();
    const search = host.querySelector('[data-testid="search"]')!.textContent!;
    expect(search).not.toContain('changes=');
    expect(search).toContain('layout=circular');
  });
});

async function settle() {
  for (let i = 0; i < 6; i++) await act(async () => { await new Promise((r) => setTimeout(r, 60)); });
}

describe('a link to a trace', () => {
  const user = () => host.querySelector<HTMLInputElement>('input[aria-label^="User name (optional)"]')!.value;
  const trace = '/topology?trace_src=192.0.2.10&trace_dst=198.51.100.20&trace_traffic=tcp%2F443';

  it('traces it as the user the link names, whose name stays out of the address', async () => {
    await open(trace, { traceUser: 'Dana Reyes' });
    expect(user()).toBe('Dana Reyes');
    expect(host.querySelector('[data-testid="search"]')!.textContent).toBe(trace.slice('/topology'.length));
    // Nor is it traced without the user first, as while a name is typed.
    const asked = vi.mocked(fetch).mock.calls
      .map(([url]) => new URLSearchParams(String(url).split('/topology/path?')[1]))
      .filter((query) => query.get('source') === '192.0.2.10');
    expect(asked.map((query) => query.get('source_user'))).toEqual(['Dana Reyes']);
  });

  it('traces it as nobody in particular when the link names none', async () => {
    await open(trace);
    expect(user()).toBe('');
  });

  it('traces it as that user again when it is followed over the same trace', async () => {
    async function type(text: string) {
      const input = host.querySelector<HTMLInputElement>('input[aria-label^="User name (optional)"]')!;
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, text);
        input.dispatchEvent(new Event('input', { bubbles: true }));
      });
    }
    await open(trace, { traceUser: 'Dana Reyes' });
    for (const traceUser of ['Dana Reyes', '']) {
      await type('Sam Okafor');
      await act(async () => go(trace, { state: { traceUser } }));
      await settle();
      expect(user()).toBe(traceUser);
    }
    // Any other change of the address leaves the user as typed.
    await type('Sam Okafor');
    await act(async () => go(`${trace}&layout=circular`, { replace: true }));
    await settle();
    expect(user()).toBe('Sam Okafor');
  });
});

describe('remote users in the Path card', () => {
  const userNode = {
    id: 'meraki:4:cato:user:9004',
    label: 'Lee Park',
    in_inventory: false,
    source: 'meraki',
    meraki: { org_ref: 4, node_id: 'cato:user:9004', site_id: 'pop', site_name: 'PoP New York', kind: 'user', status: 'online' },
  };
  const userSubnet = {
    org_ref: 4, cidr: '10.88.0.14/32', name: 'Cato Client Lee Park', kind: 'user', site_id: 'pop', site_name: 'PoP New York',
    node_id: 'cato:user:9004', in_vpn: null, user: { name: 'Lee Park', email: 'lee.park@example.com', device: 'LT-LEE' },
  };
  const away = {
    name: 'Morgan Ellis', email: 'morgan.ellis@example.com', device: '', connected: false, address: '', last_seen: '',
    org_ref: 4, org_name: 'Cato example', provider: 'cato',
  };

  const box = () => host.querySelector<HTMLInputElement>('input[aria-label^="Add a subnet"]')!;

  async function openPathCard() {
    MAP = { ...BASE_MAP, nodes: [...BASE_MAP.nodes, userNode] } as unknown as typeof BASE_MAP;
    SUBNETS = [userSubnet];
    await open('/topology?layout=circular');
    const button = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Path Mode')!;
    await act(async () => button.click());
    await settle();
  }

  async function type(text: string) {
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
    await act(async () => {
      box().focus();
      setValue.call(box(), text);
      box().dispatchEvent(new Event('input', { bubbles: true }));
    });
  }

  async function press(key: string) {
    await act(async () => {
      box().dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
    });
    await settle();
  }

  const enter = () => press('Enter');

  /** The rows found for the typed name, which are not in the card: it scrolls, and would cut them off. */
  const rows = () => {
    expect(host.querySelector('[role="option"]')).toBeNull();
    return [...document.querySelectorAll<HTMLElement>('[role="listbox"] [role="option"]')];
  };

  const picks = () =>
    [...host.querySelectorAll('button[title="Remove from the path"]')].map((b) => b.textContent);

  it.each(['Lee Park', 'lee.park@example.com', 'LT-LEE', '10.88.0.14'])('picks the user by %s', async (typed) => {
    await openPathCard();
    await type(typed);
    await enter();
    expect(picks()).toEqual(['Lee Park (10.88.0.14) · PoP New York ×']);
  });

  it('does not take part of a name as a user or an application', async () => {
    await openPathCard();
    await type('Park');
    await enter();
    expect(picks()).toEqual([]);
    expect(host.textContent).toContain('Users or hosts on the map have names holding "Park"');
    expect(rows()[0].textContent).toContain('Lee Park · 10.88.0.14');
  });

  it('picks a row with the mouse', async () => {
    await openPathCard();
    await type('lee');
    // The user, and the text as typed.
    expect(rows().map((row) => row.firstChild!.textContent)).toEqual(['Lee Park · 10.88.0.14', 'Application or domain: lee']);
    expect(rows()[0].textContent).toContain('lee.park@example.com · LT-LEE · PoP New York');
    await act(async () => { rows()[0].dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true })); });
    expect(picks()).toEqual(['Lee Park (10.88.0.14) · PoP New York ×']);
    expect(rows()).toEqual([]);
    expect(document.activeElement).toBe(box());
  });

  it('picks a row with the arrow keys and Enter, and closes the list with Escape', async () => {
    await openPathCard();
    await type('lee');
    expect(box().getAttribute('aria-expanded')).toBe('true');
    expect(box().getAttribute('aria-activedescendant')).toBeNull();
    await press('Escape');
    expect(rows()).toEqual([]);
    // Closed, not cleared: an arrow key opens it again at a row.
    expect(box().value).toBe('lee');
    await press('ArrowDown');
    expect(rows()[0].getAttribute('aria-selected')).toBe('true');
    expect(document.getElementById(box().getAttribute('aria-activedescendant')!)).toBe(rows()[0]);
    await enter();
    expect(picks()).toEqual(['Lee Park (10.88.0.14) · PoP New York ×']);
  });

  it('says a known user is not connected instead of adding an application, before and after the list shows them', async () => {
    await openPathCard();
    USERS = [away];
    // Enter before the lookup for this text has answered.
    await type('Morgan Ellis');
    await enter();
    expect(picks()).toEqual([]);
    expect(host.textContent).toContain('Morgan Ellis is not connected now, so there is no address to trace from.');

    const [row] = rows();
    expect(row.getAttribute('aria-disabled')).toBe('true');
    expect(row.textContent).toContain('Morgan Ellis · not connected');
    expect(row.textContent).toContain('Cato example');
    const down = new MouseEvent('mousedown', { bubbles: true, cancelable: true });
    await act(async () => { row.dispatchEvent(down); });
    expect(down.defaultPrevented).toBe(true);
    expect(picks()).toEqual([]);
    await enter();
    expect(picks()).toEqual([]);
  });

  it('takes part of the name of a user who is not connected as an application only when it is picked as one', async () => {
    await openPathCard();
    USERS = [away];
    await type('morg');
    await enter();
    expect(picks()).toEqual([]);
    expect(host.textContent).toContain('Known users who are not connected have names holding "morg", and no address to trace from.');
    expect(rows().map((row) => row.firstChild!.textContent)).toEqual(['Morgan Ellis · not connected', 'Application or domain: morg']);
    // The first arrow key passes over the user, who cannot be picked.
    await press('ArrowDown');
    await enter();
    expect(picks()).toEqual(['morg ×']);
  });

  it('does not add the name as an application when the box is left before the lookup answers', async () => {
    await openPathCard();
    USERS = [away];
    let release = () => {};
    USERS_GATE = new Promise<void>((resolve) => { release = resolve; });
    await type('Morgan Ellis');
    // Long enough for the box's own lookup to be waiting on the same answer.
    await settle();
    await enter();
    await act(async () => { box().blur(); });
    await settle();
    await act(async () => release());
    await settle();
    expect(picks()).toEqual([]);
    expect(host.textContent).toContain('Morgan Ellis is not connected now');
  });

  it('keeps the subnet list for an address being typed, whatever device names hold its digits', async () => {
    await openPathCard();
    USERS = [{ ...away, device: 'LT-1042' }];
    await type('10');
    await settle();
    expect(box().getAttribute('list')).toBe('topology-path-subnets');
    expect(rows()).toEqual([]);
  });

  it('still takes a name no user has as an internet application', async () => {
    await openPathCard();
    await type('youtube.com');
    await enter();
    expect(picks()).toEqual(['youtube.com ×']);
  });
});
