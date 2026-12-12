// The topology details panes, rendered without a DOM with invented nodes: an
// inventory device's name and status open its device page (whose health
// header says why), a device only an integration knows opens its entity
// view, and a link's ends open their device pages and interface details.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { TopologyEdge, TopologyNode } from '@/api/topology';

import { EdgeDetails } from './EdgeDetails';
import { NodeDetails } from './NodeDetails';

vi.mock('@/api/topology', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/topology')>()),
  useUpdateHostCategory: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

function render(node: ReactNode): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

/** Every link: its target and its text. */
function links(html: string): { href: string; text: string }[] {
  return [...html.matchAll(/<a [^>]*href="([^"]*)"[^>]*>(.*?)<\/a>/g)].map((m) => ({
    href: m[1].replace(/&amp;/g, '&'),
    text: m[2].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim(),
  }));
}

const INVENTORY: TopologyNode = { id: 7, label: 'core-sw-1', ip: '192.0.2.7', status: 'down', in_inventory: true };
const MERAKI: TopologyNode = {
  id: 'meraki:1:d:Q2AA',
  label: 'MX-Branch',
  in_inventory: false,
  meraki: { org_ref: 1, node_id: 'd:Q2AA', site_id: 'N1', site_name: 'Branch A', kind: 'appliance', status: 'offline', provider: 'meraki' },
};

function details(node: TopologyNode): string {
  return render(
    <NodeDetails
      node={node}
      edges={[]}
      allNodes={[node]}
      stpStateByPort={new Map()}
      onClose={vi.fn()}
      onAddToInventory={vi.fn()}
      onCategoryUpdated={vi.fn()}
    />,
  );
}

describe('NodeDetails', () => {
  it("opens an inventory device's page from its name and its status", () => {
    const html = details(INVENTORY);
    const found = links(html);
    expect(found).toContainEqual({ href: '/devices/7', text: 'core-sw-1' });
    expect(html).toMatch(/<a class="badge badge-danger" title="Open the device page: why it is down" aria-label="[^"]*" href="\/devices\/7"/);
  });

  it('opens the entity view of a device only an integration knows', () => {
    expect(links(details(MERAKI))).toContainEqual({
      href: `/monitoring/availability/integrations?entity=${encodeURIComponent('meraki:1:device:d:Q2AA')}`,
      text: 'Open MX-Branch: state, why and history',
    });
  });
});

describe('EdgeDetails', () => {
  it("opens each inventory end's device page and port", () => {
    const edge: TopologyEdge = { id: 1, from: 7, to: 8, from_host_id: 7, to_host_id: 8, source_interface: 'Gi0/1', target_interface: 'Gi0/2' };
    const html = render(
      <EdgeDetails
        edge={edge}
        fromNode={INVENTORY}
        toNode={{ id: 8, label: 'dist-01', in_inventory: true }}
        onClose={vi.fn()}
      />,
    );
    expect(links(html)).toEqual(
      expect.arrayContaining([
        { href: '/devices/7', text: 'core-sw-1' },
        { href: '/devices/7/interfaces?if=Gi0%2F1', text: 'Gi0/1' },
        { href: '/devices/8/interfaces?if=Gi0%2F2', text: 'Gi0/2' },
        { href: '/devices/8', text: 'dist-01' },
      ]),
    );
  });
});
