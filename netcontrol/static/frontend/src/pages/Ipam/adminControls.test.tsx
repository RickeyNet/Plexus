import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { DhcpServer, IpamSource } from '@/api/ipam';

import { DhcpCard } from './DhcpCard';
import { Ipam } from './Ipam';
import { SourcesCard } from './SourcesCard';

const auth = vi.hoisted(() => ({ role: 'admin' }));

vi.mock('@/api/auth', () => ({
  useAuthStatus: () => ({ data: { role: auth.role } }),
  useIsAdmin: () => auth.role === 'admin',
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: vi.fn(), alert: vi.fn() }),
}));

const render = (node: ReactNode): string =>
  renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={['/ipam']}>{node}</MemoryRouter>
    </QueryClientProvider>,
  );

const SOURCE: IpamSource = { id: 4, name: 'ipam-example', provider: 'netbox', base_url: 'https://ipam.example.com', enabled: true };
const SERVER: DhcpServer = { id: 7, name: 'dhcp-example', provider: 'kea', enabled: true };

const sourcesCard = (sources: IpamSource[]) =>
  render(
    <SourcesCard
      sources={sources}
      syncConfig={{ enabled: true, interval_seconds: 1800 }}
      sourcesError={null}
      syncConfigError={null}
      onAddSource={() => {}}
      onEditSource={() => {}}
    />,
  );

const dhcpCard = (servers: DhcpServer[]) =>
  render(
    <DhcpCard
      servers={servers}
      serversError={null}
      exhaustionError={null}
      correlationError={null}
      exhaustion={{ exhausted: [], near_exhaustion: [] } as never}
      correlation={{ totals: { known: 0, unknown: 0 }, unknown: [] } as never}
      onAdd={() => {}}
      onEdit={() => {}}
    />,
  );

describe('admin-only IPAM controls', () => {
  beforeEach(() => {
    auth.role = 'admin';
  });

  it('offers Define Subnet and Import on the subnet list to an admin only', () => {
    const admin = render(<Ipam />);
    expect(admin).toContain('+ Define Subnet');
    expect(admin).toContain('>Import<');
    expect(admin).not.toContain('Next Free Block');
    auth.role = 'user';
    const user = render(<Ipam />);
    expect(user).not.toContain('+ Define Subnet');
    expect(user).not.toContain('>Import<');
    // Their way to the free blocks of a range, which every IPAM user may see.
    expect(user).toContain('Next Free Block');
    expect(user).toContain('aria-label="Search subnets"');
  });

  it('offers the source controls to an admin only', () => {
    const admin = sourcesCard([SOURCE]);
    expect(admin).toContain('+ Add Source');
    expect(admin).toContain('Sync Now');
    expect(admin).toContain('Actions for ipam-example');
    auth.role = 'user';
    const user = sourcesCard([SOURCE]);
    expect(user).toContain('ipam-example');
    expect(user).not.toContain('+ Add Source');
    expect(user).not.toContain('Sync Now');
    expect(user).not.toContain('Actions for ipam-example');
    expect(user).not.toContain('>Save<');
    expect(sourcesCard([])).toContain('An admin can add one');
  });

  it('offers the DHCP server controls to an admin only', () => {
    const admin = dhcpCard([SERVER]);
    expect(admin).toContain('+ Add DHCP Server');
    expect(admin).toContain('>Sync<');
    expect(admin).toContain('Actions for dhcp-example');
    auth.role = 'user';
    const user = dhcpCard([SERVER]);
    expect(user).toContain('dhcp-example');
    expect(user).not.toContain('+ Add DHCP Server');
    expect(user).not.toContain('>Sync<');
    expect(user).not.toContain('Actions for dhcp-example');
    expect(dhcpCard([])).toContain('An admin can add one');
  });
});
