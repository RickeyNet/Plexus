// @vitest-environment jsdom
// Settings > Outage sources: adding, testing, a refused key, replacing and
// removing a key, a user without permission, and a source this page was not
// written for. The API is faked at apiRequest.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { OutageSource, OutageSourceUpdate } from '@/api/outageSources';

import { OutageSourcesTab } from './OutageSourcesTab';

const request = vi.hoisted(() => vi.fn());
const confirm = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ confirm }) }));

const RADAR: OutageSource = {
  source: 'cloudflare_radar',
  asks_country: true,
  test_sends: 'A test sends the same request.',
  name: 'Cloudflare Radar',
  covers: 'Known outages of a network or a country.',
  paid: false,
  cost: 'It needs a Cloudflare account.',
  sends: ['The network number of the ISP.', 'A two-letter country code.'],
  token_help: 'Create a token.',
  check_country: 'US',
  enabled: false,
  has_api_token: false,
  country: '',
};

let root: Root;
let host: HTMLElement;
let sources: OutageSource[];
// The keys the fake server holds, by source.
let keys: Record<string, string>;

const server = async (path: string, options?: { method?: string; body?: OutageSourceUpdate }) => {
  const [, , , name, action] = path.split('/');
  const body = options?.body;
  if (action === 'test') {
    const key = body?.api_token ?? keys[name!];
    return key?.startsWith('good')
      ? { ok: true, message: 'The source accepted the API key and answered.' }
      : { ok: false, message: 'The source refused the API key.' };
  }
  if (options?.method === 'PUT') {
    sources = sources.map((s) => {
      if (s.source !== name) return s;
      if (body!.api_token !== undefined) keys[s.source] = body!.api_token;
      const has = Boolean(keys[s.source]);
      return {
        ...s,
        has_api_token: has,
        enabled: has && (body!.enabled ?? s.enabled),
        country: body!.country ?? s.country,
      };
    });
  }
  return { sources };
};

// Lets the query or mutation settle.
const settle = () => act(async () => new Promise((r) => setTimeout(r, 0)));

const render = async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <OutageSourcesTab />
      </QueryClientProvider>,
    ),
  );
  await settle();
};

const button = (label: string) => [...host.querySelectorAll('button')].find((b) => b.textContent === label);
const keyInput = () => host.querySelector<HTMLInputElement>('input[type="password"]')!;
const toggle = () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!;

const click = async (element: HTMLElement) => {
  await act(async () => element.click());
  await settle();
};

const type = (value: string) =>
  act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(keyInput(), value);
    keyInput().dispatchEvent(new Event('input', { bubbles: true }));
  });

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  sources = [RADAR];
  keys = {};
  confirm.mockReset();
  confirm.mockResolvedValue(true);
  request.mockReset();
  request.mockImplementation(server);
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('OutageSourcesTab', () => {
  it('says what a source covers, what it costs and what is sent to it', async () => {
    await render();
    for (const text of [RADAR.covers, 'Free', RADAR.cost, ...RADAR.sends, 'or US when there is none']) {
      expect(host.textContent).toContain(text);
    }
    expect(toggle().disabled).toBe(true);
    expect(button('Test Cloudflare Radar key')!.disabled).toBe(true);
    expect(button('Remove Cloudflare Radar key')).toBeUndefined();
  });

  it('adds a key, never shows it again, and turns the source on and off', async () => {
    await render();
    await type('good-key');
    await click(button('Save Cloudflare Radar settings')!);
    expect(keys.cloudflare_radar).toBe('good-key');
    expect(keyInput().value).toBe('');
    expect(host.innerHTML).not.toContain('good-key');
    expect(host.textContent).toContain('A key is saved. It is never shown again.');

    await click(toggle());
    expect(toggle().checked).toBe(true);
    await click(toggle());
    expect(toggle().checked).toBe(false);
    expect(keys.cloudflare_radar).toBe('good-key');
  });

  it('tests an entered key without saving it, and then the saved one', async () => {
    await render();
    await type('good-key');
    await click(button('Test Cloudflare Radar key')!);
    expect(request).toHaveBeenCalledWith('/admin/outage-sources/cloudflare_radar/test', {
      method: 'POST',
      body: { api_token: 'good-key', country: undefined },
    });
    expect(host.textContent).toContain('accepted the API key and answered. The entered key is not saved yet.');
    expect(keys).toEqual({});

    await click(button('Save Cloudflare Radar settings')!);
    expect(host.textContent).not.toContain('accepted the API key');
    await click(button('Test Cloudflare Radar key')!);
    expect(host.textContent).toContain('accepted the API key and answered.');
    expect(host.textContent).not.toContain('not saved yet');
  });

  it('says when the key is refused, and drops that answer once the key is edited', async () => {
    await render();
    await type('bad-key');
    await click(button('Test Cloudflare Radar key')!);
    expect(host.textContent).toContain('refused the API key');
    expect(keyInput().value).toBe('bad-key');
    await type('good-key');
    expect(host.textContent).not.toContain('refused the API key');
  });

  it('replaces a saved key and leaves the source on', async () => {
    sources = [{ ...RADAR, has_api_token: true, enabled: true }];
    keys = { cloudflare_radar: 'good-old' };
    await render();
    await type('good-new');
    await click(button('Save Cloudflare Radar settings')!);
    expect(keys.cloudflare_radar).toBe('good-new');
    expect(toggle().checked).toBe(true);
    expect(keyInput().value).toBe('');
  });

  it('removes a saved key only once confirmed, and turns the source off', async () => {
    sources = [{ ...RADAR, has_api_token: true, enabled: true }];
    keys = { cloudflare_radar: 'good-old' };
    await render();
    confirm.mockResolvedValueOnce(false);
    await click(button('Remove Cloudflare Radar key')!);
    expect(keys.cloudflare_radar).toBe('good-old');

    await click(button('Remove Cloudflare Radar key')!);
    expect(keys.cloudflare_radar).toBe('');
    expect(toggle().checked).toBe(false);
    expect(toggle().disabled).toBe(true);
    expect(button('Remove Cloudflare Radar key')).toBeUndefined();
  });

  it('shows a user without permission no settings', async () => {
    request.mockRejectedValue(new ApiError(403, null, 'Admin access required'));
    await render();
    expect(host.textContent).toContain('Only administrators can see and change outage sources.');
    expect(host.querySelector('input')).toBeNull();
    expect(host.querySelector('button')).toBeNull();
  });

  it('shows a source added on the server with no change to the page', async () => {
    sources = [RADAR, { ...RADAR, source: 'example', name: 'Example Source', paid: true, sends: ["A site's coordinates."] }];
    await render();
    expect(host.textContent).toContain('Example Source');
    expect(host.textContent).toContain('Paid');
    expect(host.textContent).toContain("A site's coordinates.");
    expect(button('Test Example Source key')).toBeDefined();
  });
});
