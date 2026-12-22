// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { AddSourceContext } from './AddSourceProvider-context';
import { TopBar } from './TopBar';
import type { TopItem } from './navItems';

// The page list holds no classic-UI page today; the top bar must still support one.
const nav = vi.hoisted(() => ({ items: [] as TopItem[] }));
vi.mock('./useVisibleNav', () => ({ useVisibleNav: () => nav.items }));

let root: Root;
let host: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.append(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('TopBar classic UI pages', () => {
  it('links an href page out with the tooltip "Open in classic UI", in the tab and the section row', async () => {
    const icon = null;
    nav.items = [
      {
        id: 'assets',
        label: 'Assets',
        icon,
        children: [
          { label: 'Old page', icon, href: '/#old-page' },
          { label: 'Inventory', icon, to: '/inventory' },
        ],
      },
    ];
    await act(async () => {
      root.render(
        <QueryClientProvider client={new QueryClient()}>
          <AddSourceContext.Provider value={{ available: false, open: vi.fn() }}>
            <MemoryRouter initialEntries={['/inventory']}>
              <TopBar username="Sam Example" onOpenUserMenu={vi.fn()} />
            </MemoryRouter>
          </AddSourceContext.Provider>
        </QueryClientProvider>,
      );
    });
    const tab = host.querySelector<HTMLAnchorElement>('nav[aria-label="Main navigation"] a');
    expect(tab?.getAttribute('href')).toBe('/#old-page');
    expect(tab?.title).toBe('Open in classic UI');
    const page = [...host.querySelectorAll<HTMLAnchorElement>('nav[aria-label="Section pages"] a')].find(
      (a) => a.textContent === 'Old page',
    );
    expect(page?.getAttribute('href')).toBe('/#old-page');
    expect(page?.title).toBe('Open in classic UI');
  });
});
