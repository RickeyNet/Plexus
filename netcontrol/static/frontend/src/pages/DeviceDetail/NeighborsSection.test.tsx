import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { DeviceNeighbors } from '@/api/deviceNeighbors';

import { NeighborsSection } from './NeighborsSection';

const state = vi.hoisted(() => ({ data: undefined as unknown, role: 'admin', features: [] as string[] }));

vi.mock('@/api/auth', () => ({
  useAuthStatus: () => ({ data: { role: state.role, feature_access: state.features } }),
}));
vi.mock('@/api/deviceNeighbors', () => ({
  useDeviceNeighbors: () => ({ data: state.data, isError: false, error: null }),
}));

const DATA: DeviceNeighbors = {
  host_id: 1,
  neighbors: [
    { local_interface: 'Gi0/1', neighbor_host_id: 2, neighbor_name: 'edge-sw', neighbor_ip: '192.0.2.32', neighbor_interface: 'Gi0/2', protocol: 'cdp' },
    { local_interface: 'Gi0/4', neighbor_host_id: null, neighbor_name: 'phone-1', neighbor_ip: '192.0.2.90', neighbor_interface: 'eth0', protocol: 'lldp' },
  ],
};

function render(): string {
  return renderToStaticMarkup(
    <MemoryRouter>
      <NeighborsSection hostId={1} />
    </MemoryRouter>,
  );
}

describe('NeighborsSection', () => {
  it('links an inventory neighbor to its device page and the map, not one outside the inventory', () => {
    state.data = DATA;
    state.role = 'admin';
    const html = render();
    expect(html).toContain('href="/devices/2"');
    expect(html).toContain('href="/topology?host=2"');
    expect(html).toContain('phone-1');
    expect(html).not.toContain('href="/devices/null"');
    expect(html.match(/\/topology\?host=/g)).toHaveLength(1);
  });

  it('hides the map link from a user who may not open the map', () => {
    state.data = DATA;
    state.role = 'user';
    state.features = ['monitoring'];
    const html = render();
    expect(html).toContain('href="/devices/2"');
    expect(html).not.toContain('/topology?host=');
  });

  it('renders nothing with no neighbors', () => {
    state.data = { host_id: 1, neighbors: [] };
    expect(render()).toBe('');
  });
});
