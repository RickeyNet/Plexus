import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { WirelessClient, WirelessClientSearch } from '@/api/wireless';

import { WirelessClientsTab } from './WirelessClientsTab';
import { CLIENT_LIMIT } from './wireless';

// Invented clients in the shape of GET /api/monitoring/wireless/clients.
function client(over: Partial<WirelessClient>): WirelessClient {
  return {
    mac_address: '00:11:22:33:44:aa',
    ip_address: '192.0.2.10',
    ip6_address: '',
    name: 'laptop-01',
    manufacturer: 'Example Co',
    vlan: 20,
    ssid: 'Corp',
    status: 'Online',
    source: 'meraki',
    org_ref: 1,
    org_name: 'Example Org',
    network_name: 'HQ',
    first_seen: '',
    last_seen: '2026-01-02 03:04:05',
    ap_serial: 'AAAA-BBBB-0001',
    ap_name: 'ap-lobby',
    ap_id: 7,
    ap_state: 'up',
    signal_dbm: -61,
    failures: {
      association: 0,
      authentication: 2,
      dhcp: 1,
      last: { step: 'dhcp', type: 'timeout', at: '2026-01-02 02:00:00' },
      window_hours: 24,
      read_at: '2026-01-02 03:00:00',
    },
    wired: { host_id: 4, hostname: 'sw-01.example.com', port_name: 'Gi1/0/7', vlan: 20, last_seen: null },
    ...over,
  };
}

/** A client with nothing the vendor or MAC tracking could tell. */
const UNKNOWN = client({
  mac_address: '00:11:22:33:44:bb',
  name: '',
  ap_id: null,
  ap_state: null,
  signal_dbm: null,
  failures: null,
  wired: null,
});

let result: { data?: WirelessClientSearch; isError: boolean; error?: Error };
let restricted = false;
const asked = vi.fn();

vi.mock('@/api/auth', () => ({
  useAuthStatus: () => ({ data: { role: 'admin', object_scope: { restricted, write_group_ids: [] } } }),
}));
vi.mock('@/api/wireless', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/wireless')>()),
  useWirelessClients: (query: string, limit: number) => {
    asked(query, limit);
    return { ...result, isFetching: false, refetch: () => undefined };
  },
}));

function found(clients: WirelessClient[], query = '') {
  result = { isError: false, data: { clients, total: clients.length, query } };
}

function render(url = '/monitoring/devices/clients'): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <WirelessClientsTab />
    </MemoryRouter>,
  );
}

describe('WirelessClientsTab', () => {
  beforeEach(() => {
    restricted = false;
    asked.mockClear();
    found([client({})]);
  });

  it('shows the AP, wired port, signal and failed joins of a client', () => {
    const html = render();
    expect(html).toContain('href="/monitoring/devices/wireless?ap=7"');
    expect(html).toContain('href="/devices/4"');
    expect(html).toContain('Gi1/0/7');
    expect(html).toContain('-61 dBm');
    expect(html).toContain('Authentication 2');
    expect(html).toContain('DHCP 1');
    expect(html).not.toContain('Association 0');
    expect(html).toContain('Latest: DHCP · timeout');
    expect(html).not.toContain('Showing the newest');
  });

  it('says what is unknown on a partial result, not zero', () => {
    found([UNKNOWN]);
    const html = render();
    expect(html).toContain('<strong>00:11:22:33:44:bb</strong>');
    expect(html).toContain('Not reported');
    expect(html).toContain('Not read');
    expect(html).toContain('Not found');
    expect(html).not.toContain('0 dBm');
    expect(html).not.toContain('>None<');
    expect(html).not.toContain('href=');
  });

  it('says None for a client that was read and had no failure', () => {
    found([client({ failures: { association: 0, authentication: 0, dhcp: 0, last: null, window_hours: 24, read_at: '' } })]);
    expect(render()).toContain('>None<');
  });

  it('searches for the text in ?q= and says when nothing matches', () => {
    found([], 'printer');
    const html = render('/monitoring/devices/clients?q=printer');
    expect(asked).toHaveBeenCalledWith('printer', CLIENT_LIMIT);
    expect(html).toContain('value="printer"');
    expect(html).toContain('No wireless client matches');
  });

  it('says where clients come from when there are none', () => {
    found([]);
    expect(render()).toContain('No wireless clients yet');
  });

  it('says the list is cut at the limit', () => {
    found(Array.from({ length: CLIENT_LIMIT }, (_, i) => client({ mac_address: `m${i}` })));
    expect(render()).toContain(`Showing the newest ${CLIENT_LIMIT}`);
  });

  it('offers a retry when the search fails', () => {
    result = { isError: true, error: new Error('boom') };
    const html = render();
    expect(html).toContain('Failed to load wireless clients');
    expect(html).toContain('Retry');
  });

  it('tells a scoped account why it sees none', () => {
    restricted = true;
    const html = render();
    expect(html).toContain('Wireless clients need access to all devices');
    expect(html).not.toContain('Search wireless clients');
  });
});
