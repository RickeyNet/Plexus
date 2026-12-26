// @vitest-environment jsdom
// The links the problem map's change list leads to: each page opens the record
// its address names, and closing that window takes the name out of the address.
// The Topology page's `?changes=` link is tested in Topology.test.tsx.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DialogContext, type DialogApi } from '@/components/DialogProvider-context';
import { DriftTab } from '@/pages/Configuration/DriftTab';
import { CampaignsTab } from '@/pages/Upgrades/CampaignsTab';

const dialogs = { confirm: async () => true, alert: async () => {} } as unknown as DialogApi;

function Where() {
  return <output data-testid="search">{useLocation().search}</output>;
}

let root: Root;
let host: HTMLElement;

async function open(url: string, page: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <DialogContext.Provider value={dialogs}>
          <MemoryRouter initialEntries={[url]}>
            {page}
            <Where />
          </MemoryRouter>
        </DialogContext.Provider>
      </QueryClientProvider>,
    );
  });
  for (let i = 0; i < 4; i++) await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
}

// Modals are portals into the body, not into the test's own element.
const dialog = () => document.body.querySelector<HTMLElement>('[role="dialog"]');
const search = () => host.querySelector('[data-testid="search"]')!.textContent!;
const close = () => act(async () => dialog()!.querySelector<HTMLButtonElement>('.modal-close')!.click());

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal('WebSocket', class { close() {} });
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const body = /\/config-drift\/events\/7$/.test(url)
      ? { id: 7, hostname: 'lab-sw-1', status: 'accepted', detected_at: '2026-01-02 03:04:05', diff_text: '+ntp server 192.0.2.1' }
      : /\/upgrades\/campaigns\/3$/.test(url)
        ? { id: 3, name: 'Lab campaign', status: 'created', image_map: {}, options: {}, devices: [], events: [], operations: [] }
        : /summary|auth/.test(url) ? {}
        : [];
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

describe('a link to one record', () => {
  it('opens the config change named by ?event= and drops it from the address on close', async () => {
    await open('/configuration/drift?event=7&keep=1', <DriftTab onCaptureStarted={() => {}} onRevertStarted={() => {}} />);
    expect(dialog()?.getAttribute('aria-label')).toBe('Configuration change');
    expect(dialog()!.textContent).toContain('lab-sw-1');

    await close();
    expect(dialog()).toBeNull();
    expect(search()).toBe('?keep=1');
  });

  it('opens the campaign named by ?campaign= and drops it from the address on close', async () => {
    await open('/software/upgrades?campaign=3&keep=1', <CampaignsTab />);
    expect(dialog()?.getAttribute('aria-label')).toBe('Campaign: Lab campaign');

    await close();
    expect(dialog()).toBeNull();
    expect(search()).toBe('?keep=1');
  });
});
