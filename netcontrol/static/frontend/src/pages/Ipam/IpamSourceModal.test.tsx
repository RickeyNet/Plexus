import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { expectFormWiring } from '@/components/modalFormTesting';

import type { IpamSource } from '@/api/ipam';

import { IpamSourceModal } from './IpamSourceModal';

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiRequest: vi.fn().mockResolvedValue({}) };
});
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

function render(source: IpamSource | null): string {
  const client = new QueryClient();
  client.setQueryData(['ipam-providers'], {
    providers: [
      { id: 'netbox', name: 'NetBox', sync_scope_keys: ['site', 'tenant', 'vrf', 'within'], sync_scope_hint: NETBOX_HINT },
      { id: 'phpipam', name: 'phpIPAM', sync_scope_keys: ['section', 'within'], sync_scope_hint: 'section hint' },
    ],
  });
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <IpamSourceModal source={source} onClose={() => {}} />
    </QueryClientProvider>,
  );
}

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
});
