// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { expectFormWiring } from '@/components/modalFormTesting';

import type { IpamSource } from '@/api/ipam';

import { IpamSourceModal } from './IpamSourceModal';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));
// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

const NETBOX_HINT =
  'Comma-separated: site=<slug>, tenant=<slug>, vrf=<name>, within=<cidr> (within may repeat). A value with no key is a site. Empty pulls everything.';

const SOURCE: IpamSource = {
  id: 4,
  name: 'NetBox Lab',
  provider: 'netbox',
  base_url: 'https://netbox.example.com',
  auth_type: 'token',
  sync_scope: 'site=site-a',
  enabled: true,
};

function dialog(source: IpamSource | null) {
  const client = new QueryClient();
  client.setQueryData(['ipam-providers'], {
    providers: [
      { id: 'netbox', name: 'NetBox', sync_scope_keys: ['site', 'tenant', 'vrf', 'within'], sync_scope_hint: NETBOX_HINT },
      { id: 'phpipam', name: 'phpIPAM', sync_scope_keys: ['section', 'within'], sync_scope_hint: 'section hint' },
    ],
  });
  return (
    <QueryClientProvider client={client}>
      <IpamSourceModal source={source} onClose={() => {}} />
    </QueryClientProvider>
  );
}

const render = (source: IpamSource | null) => renderToStaticMarkup(dialog(source));

const LABEL = 'Reconcile after each sync';

/** Opens the dialog, optionally clicks the setting, saves; gives the body sent. */
async function save(source: IpamSource | null, click: boolean) {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(dialog(source)));
  const box = [...host.querySelectorAll('label')]
    .find((l) => l.textContent?.trim() === LABEL)
    ?.querySelector('input');
  const checked = box?.checked;
  if (click) await act(async () => box!.click());
  if (!source) {
    const set = (el: Element, value: string) =>
      act(async () => {
        const proto = el instanceof HTMLSelectElement ? HTMLSelectElement : HTMLInputElement;
        Object.getOwnPropertyDescriptor(proto.prototype, 'value')!.set!.call(el, value);
        el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
      });
    await set(host.querySelector('select[id$="-provider"]')!, 'netbox');
    await set(host.querySelector('input[id$="-name"]')!, 'NetBox New');
    await set(host.querySelector('input[id$="-base-url"]')!, 'https://netbox.example.com');
    await set(host.querySelector('input[id$="-api-token-password"]')!, 'invented-token');
  }
  await act(async () => host.querySelector<HTMLButtonElement>('button[type="submit"]')!.click());
  await act(async () => new Promise((r) => setTimeout(r, 0)));
  await act(async () => root.unmount());
  host.remove();
  const writes = request.mock.calls.filter(([, options]) => options?.method);
  expect(writes).toHaveLength(1);
  return { checked, body: writes[0][1].body };
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  request.mockReset();
  // The dialog refetches the provider list once it is mounted.
  request.mockImplementation(async (path: string) => (path.includes('providers') ? { providers: [{ id: 'netbox', name: 'NetBox' }] } : {}));
});

describe('IpamSourceModal', () => {
  it('saves through a form so Enter in a field saves', () => {
    expectFormWiring(render(SOURCE), 'Save Changes');
  });

  it("shows the selected provider's Sync Scope syntax under the field", () => {
    const html = render(SOURCE);
    expect(html).toContain('site=&lt;slug&gt;, tenant=&lt;slug&gt;, vrf=&lt;name&gt;, within=&lt;cidr&gt;');
    expect(html).not.toContain('section hint');
    expect(html).not.toContain('site/tenant filter');
    expect(html).toMatch(/id="[^"]*-sync-scope"[^>]*aria-describedby="[^"]*-sync-scope-help [^"]*-sync-scope-error"/);
  });

  it('shows no syntax before a provider is chosen', () => {
    expect(render(null)).not.toContain('class="form-help"');
  });

  it('is off for a new source and saves it off', async () => {
    const { checked, body } = await save(null, false);
    expect(checked).toBe(false);
    expect(body.auto_reconcile).toBe(false);
  });

  it('saves a new source with it turned on', async () => {
    expect((await save(null, true)).body.auto_reconcile).toBe(true);
  });

  it('turns it on for an existing source', async () => {
    const { checked, body } = await save(SOURCE, true);
    expect(checked).toBe(false);
    expect(body.auto_reconcile).toBe(true);
  });

  it('turns it off for an existing source', async () => {
    const { checked, body } = await save({ ...SOURCE, auto_reconcile: true }, true);
    expect(checked).toBe(true);
    expect(body.auto_reconcile).toBe(false);
  });

  it('keeps it on when saved untouched', async () => {
    expect((await save({ ...SOURCE, auto_reconcile: true }, false)).body.auto_reconcile).toBe(true);
  });

  it.each(['plexus', 'opnsense', 'meraki'])('is absent for a %s source', (provider) => {
    expect(render({ ...SOURCE, provider })).not.toContain(LABEL);
  });
});
