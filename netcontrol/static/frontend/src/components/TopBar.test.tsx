// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, useNavigate } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { applyNewUi } from '@/lib/appearance';
import { useNewUi } from '@/lib/useNewUi';

import { AddSourceContext } from './AddSourceProvider-context';
import { TopBar } from './TopBar';

const state = vi.hoisted(() => ({
  auth: {} as Record<string, unknown>,
  plugins: [] as { label: string; to: string; feature: string }[],
}));

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/plugins', () => ({
  usePluginManifest: () => ({ data: undefined }),
  pluginNavEntries: () => state.plugins,
}));

let root: Root;
let host: HTMLElement;
const openAddSource = vi.fn();
const openUserMenu = vi.fn();

async function show(path: string, available = true) {
  await act(async () => {
    root.render(
      <QueryClientProvider client={new QueryClient()}>
        <AddSourceContext.Provider value={{ available, open: openAddSource }}>
          <MemoryRouter initialEntries={[path]}>
            <TopBar username="Sam Example" onOpenUserMenu={openUserMenu} />
          </MemoryRouter>
        </AddSourceContext.Provider>
      </QueryClientProvider>,
    );
  });
}

const tabs = () => [...host.querySelectorAll<HTMLAnchorElement>('nav[aria-label="Main navigation"] a')];
const labels = () => tabs().map((a) => a.textContent);
const active = () => tabs().filter((a) => a.classList.contains('active')).map((a) => [a.textContent, a.getAttribute('aria-current')]);
const pageLinks = () => [...host.querySelectorAll<HTMLAnchorElement>('nav[aria-label="Section pages"] a')];
const button = (name: string) => host.querySelector<HTMLButtonElement>(`button[aria-label="${name}"]`);

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  state.auth = { authenticated: true, role: 'admin' };
  state.plugins = [];
  openAddSource.mockClear();
  openUserMenu.mockClear();
  host = document.createElement('div');
  document.body.append(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  document.documentElement.removeAttribute('data-ui');
  localStorage.clear();
});

describe('TopBar', () => {
  it('shows the five sections, each opening its first page', async () => {
    await show('/');
    expect(tabs().map((a) => [a.textContent, a.getAttribute('href')])).toEqual([
      ['Dashboard', '/'],
      ['Assets', '/inventory'],
      ['Observe', '/monitoring'],
      ['Change', '/assignments'],
      ['Settings', '/settings'],
    ]);
  });

  it.each([
    ['/', 'Dashboard', 'page'],
    ['/inventory', 'Assets', 'page'],
    ['/ipam/vlans', 'Assets', 'true'],
    ['/monitoring/alerts/12', 'Observe', 'true'],
    ['/compliance', 'Change', 'true'],
    ['/settings/users', 'Settings', 'true'],
    ['/help/inventory', 'Settings', 'true'],
    // Pages outside the page list.
    ['/devices/7/routes', 'Assets', 'true'],
    ['/tasks', 'Change', 'true'],
    ['/dashboards/3', 'Dashboard', 'true'],
  ])('marks only the section of %s', async (path, label, current) => {
    await show(path);
    expect(active()).toEqual([[label, current]]);
  });

  it('marks Settings on a plugin page', async () => {
    state.plugins = [{ label: 'Widgets', to: '/plugins/demo/widgets', feature: 'plugin:demo' }];
    await show('/plugins/demo/widgets');
    expect(active()).toEqual([['Settings', 'true']]);
    expect(labels()).not.toContain('Plugins');
  });

  it('applies the feature gates and hidden pages, and opens the first page the user may see', async () => {
    state.auth = { authenticated: true, role: 'user', feature_access: ['dashboard', 'federation'], feature_visibility_hidden: ['dashboard'] };
    await show('/federation');
    expect(labels()).toEqual(['Assets', 'Settings']);
    expect(tabs()[0].getAttribute('href')).toBe('/federation');
  });

  it('holds the search, the Add source action and the user menu', async () => {
    await show('/');
    expect(host.querySelector('input[aria-label="Search devices"]')).not.toBeNull();
    await act(async () => button('Add source')!.click());
    expect(openAddSource).toHaveBeenCalledOnce();
    await act(async () => button('Account: Sam Example')!.click());
    expect(openUserMenu).toHaveBeenCalledOnce();
  });

  it('leaves out Add source when the user may not add one', async () => {
    await show('/', false);
    expect(button('Add source')).toBeNull();
  });
});

describe('TopBar section row', () => {
  it('lists the pages of the active section and marks the current one', async () => {
    await show('/ipam/vlans');
    const links = pageLinks();
    expect(links.map((a) => a.textContent)).toContain('IPAM');
    expect(links.filter((a) => a.classList.contains('active')).map((a) => a.textContent)).toEqual(['IPAM']);
    expect(links.map((a) => a.textContent)).not.toContain('Monitoring');
  });

  it('hides a gated page from a user without its feature', async () => {
    state.auth = { authenticated: true, role: 'user', feature_access: ['inventory', 'federation'], feature_visibility_hidden: [] };
    await show('/inventory');
    const names = pageLinks().map((a) => a.textContent);
    expect(names).toContain('Inventory');
    expect(names).toContain('Federation');
    expect(names).not.toContain('IPAM');
  });

  it('hides a page an admin hid for everyone', async () => {
    state.auth = { authenticated: true, role: 'admin', feature_visibility_hidden: ['ipam'] };
    await show('/inventory');
    expect(pageLinks().map((a) => a.textContent)).not.toContain('IPAM');
  });

  it('adds plugin pages and Help to the Settings row', async () => {
    state.plugins = [{ label: 'Widgets', to: '/plugins/demo/widgets', feature: 'plugin:demo' }];
    await show('/settings');
    const links = pageLinks();
    expect(links.map((a) => a.textContent)).toEqual(['Settings', 'Widgets', 'Help']);
    expect(links.filter((a) => a.classList.contains('active')).map((a) => a.textContent)).toEqual(['Settings']);
  });

  it('has no row for the single-page Dashboard section', async () => {
    await show('/');
    expect(pageLinks()).toEqual([]);
  });
});

describe('TopBar phone menu', () => {
  const nav = () => host.querySelector<HTMLElement>('nav[aria-label="Main navigation"]')!;

  it('opens from the menu button, focuses the first section and closes on Escape with focus back', async () => {
    await show('/');
    const btn = button('Menu')!;
    expect(btn.getAttribute('aria-expanded')).toBe('false');
    expect(btn.getAttribute('aria-controls')).toBe(nav().id);
    expect(nav().classList.contains('open')).toBe(false);

    await act(async () => btn.click());
    expect(btn.getAttribute('aria-expanded')).toBe('true');
    expect(nav().classList.contains('open')).toBe(true);
    expect(document.activeElement).toBe(tabs()[0]);

    await act(async () => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    expect(btn.getAttribute('aria-expanded')).toBe('false');
    expect(nav().classList.contains('open')).toBe(false);
    expect(document.activeElement).toBe(btn);
  });

  it('closes when the section whose first page is already open is chosen', async () => {
    await show('/');
    await act(async () => button('Menu')!.click());
    expect(nav().classList.contains('open')).toBe(true);
    await act(async () => tabs()[0].click());
    expect(nav().classList.contains('open')).toBe(false);
  });

  it('closes when the page changes from outside the menu', async () => {
    let go: (to: string) => void = () => {};
    const Nav = () => {
      go = useNavigate();
      return null;
    };
    await act(async () => {
      root.render(
        <QueryClientProvider client={new QueryClient()}>
          <AddSourceContext.Provider value={{ available: true, open: openAddSource }}>
            <MemoryRouter initialEntries={['/']}>
              <Nav />
              <TopBar username="Sam Example" onOpenUserMenu={openUserMenu} />
            </MemoryRouter>
          </AddSourceContext.Provider>
        </QueryClientProvider>,
      );
    });
    await act(async () => button('Menu')!.click());
    expect(nav().classList.contains('open')).toBe(true);
    await act(async () => go('/inventory'));
    expect(nav().classList.contains('open')).toBe(false);
    expect(button('Menu')!.getAttribute('aria-expanded')).toBe('false');
  });

  it('closes on a click outside and toggles shut from the button', async () => {
    await show('/');
    const btn = button('Menu')!;
    await act(async () => btn.click());
    await act(async () => {
      document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    });
    expect(nav().classList.contains('open')).toBe(false);
    await act(async () => btn.click());
    await act(async () => btn.click());
    expect(nav().classList.contains('open')).toBe(false);
  });
});

describe('useNewUi', () => {
  it('follows the switch without a reload', async () => {
    const Probe = () => <p>{useNewUi() ? 'on' : 'off'}</p>;
    await act(async () => root.render(<Probe />));
    expect(host.textContent).toBe('off');
    await act(async () => applyNewUi(true));
    expect(host.textContent).toBe('on');
    await act(async () => applyNewUi(false));
    expect(host.textContent).toBe('off');
  });
});
