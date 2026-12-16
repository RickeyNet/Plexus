// The Watch List, New Addresses and Free Ports tabs of MAC Tracking.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { MacWatch, NewAddressRule, SwitchPort, SwitchPorts } from '@/api/endpointTracking';

import { isMac, parseVlans, ruleScopeText, ruleState } from './endpointTracking';
import { FreePorts, SwitchPortList } from './FreePorts';
import { MacWatchList } from './MacWatchList';
import { NewAddressRules } from './NewAddressRules';

const watch: MacWatch = {
  id: 1,
  mac_address: '00:00:5e:00:53:01',
  name: 'Lobby printer',
  alert_appears: true,
  alert_moves: true,
  absent_hours: 24,
  severity: 'warning',
  location_text: 'access1 port Gi1/0/3',
  location_uplink: false,
  host_id: 5,
  vlan: 10,
  ip_address: '192.0.2.30',
  last_seen_at: '2026-01-02T10:00:00+00:00',
  missing_since: null,
};
const rule: NewAddressRule = {
  id: 1,
  name: 'Campus',
  enabled: true,
  scope: 'groups',
  scope_ids: [2, 9],
  vlans: [10, 20],
  skip_randomized: false,
  severity: 'critical',
  learn_until: null,
};
const sw: SwitchPorts = {
  host_id: 5, hostname: 'access1', ip_address: '192.0.2.1', group_name: 'Campus', ports: 4,
  free: 2, in_use: 1, recent: 1, watching: 0, unknown: 0, read_at: '2026-01-02T10:00:00+00:00',
};
const port: SwitchPort = {
  port: 'Gi1/0/2', description: 'desk', status: 'free', shut_down: true, vlan: 10, speed_mbps: 1000,
  last_used_at: null, watched_since: '2025-11-02T10:00:00+00:00',
};

const data = vi.hoisted(() => ({ watches: {}, rules: {}, switches: {}, ports: {} }) as Record<string, unknown>);
const ok = (value: unknown) => ({ data: value, isPending: false, isError: false, error: null });
const idle = { mutate: () => {}, mutateAsync: async () => {}, isPending: false, error: null };

vi.mock('@/api/endpointTracking', () => ({
  freePortsExportUrl: (days: number) => `/export?days=${days}`,
  useMacWatches: () => ok(data.watches),
  useNewAddressRules: () => ok(data.rules),
  useFreePorts: () => ok(data.switches),
  useSwitchPorts: () => ok(data.ports),
  useSaveMacWatch: () => idle,
  useDeleteMacWatch: () => idle,
  useSaveNewAddressRule: () => idle,
  useDeleteNewAddressRule: () => idle,
}));
vi.mock('@/api/inventory', () => ({
  groupLabel: (g: { name: string }) => g.name,
  useInventoryGroups: () => ok([{ id: 2, name: 'Campus group' }]),
  useHostOptions: () => ok([]),
}));
vi.mock('@/components/useConfirmDelete', () => ({ useConfirmDelete: () => async () => true }));

const render = (node: React.ReactNode) => renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);

beforeEach(() => {
  data.watches = { watches: [watch], available: true };
  data.rules = { rules: [rule], available: true };
  data.switches = { days: 30, switches: [sw] };
  data.ports = { days: 30, switch: sw, ports: [port, { ...port, port: 'Gi1/0/1', status: 'in_use' }] };
});

describe('form helpers', () => {
  it('reads a MAC address in any spelling', () => {
    for (const text of ['00:00:5e:00:53:01', '0000.5e00.5301', ' 00-00-5E-00-53-01 ']) expect(isMac(text)).toBe(true);
    for (const text of ['', '00:00:5e', '00:00:5e:00:53:zz']) expect(isMac(text)).toBe(false);
  });

  it('reads VLANs and ranges', () => {
    expect(parseVlans('20-22, 10 10')).toEqual([10, 20, 21, 22]);
    expect(parseVlans('')).toEqual([]);
    for (const bad of ['0', '4095', '20-10', 'voice', '1-']) expect(parseVlans(bad)).toBeNull();
  });

  it('says what a rule looks at and whether it alerts', () => {
    expect(ruleScopeText(rule, new Map([[2, 'Campus']]))).toBe('Inventory groups Campus, #9, VLAN 10, 20');
    expect(ruleScopeText({ ...rule, scope: 'all', vlans: [] }, new Map())).toBe('Every switch and Meraki network');
    const now = Date.parse('2026-01-02T10:00:00Z');
    expect(ruleState(rule, now).label).toBe('Alerting');
    expect(ruleState({ ...rule, learn_until: '2026-01-02T11:00:00+00:00' }, now).label).toBe('Learning');
    expect(ruleState({ ...rule, enabled: false }, now).label).toBe('Off');
  });
});

describe('Watch List', () => {
  it('shows where a watched address is, and the buttons only to who may change it', () => {
    const html = render(<MacWatchList canWrite />);
    expect(html).toContain('access1 port Gi1/0/3, VLAN 10, 192.0.2.30');
    expect(html).toContain('appears (after 24 h away) or moves');
    expect(html).toContain('Watch address');
    const reader = render(<MacWatchList canWrite={false} />);
    expect(reader).toContain('Lobby printer');
    expect(reader).not.toContain('<button');
  });

  it('marks an address that is away', () => {
    expect(render(<MacWatchList canWrite />)).not.toContain('Away');
    data.watches = { watches: [{ ...watch, missing_since: '2026-01-02T11:00:00+00:00' }], available: true };
    expect(render(<MacWatchList canWrite />)).toContain('Away');
  });

  it('says why it is empty', () => {
    data.watches = { watches: [], available: true };
    expect(render(<MacWatchList canWrite />)).toContain('No address is watched yet.');
    data.watches = { watches: [], available: false };
    expect(render(<MacWatchList canWrite />)).toContain('only users who see the whole inventory');
  });
});

describe('New Addresses', () => {
  it('lists the rules with their scope and state', () => {
    const html = render(<NewAddressRules canWrite={false} />);
    expect(html).toContain('Inventory groups Campus group, #9, VLAN 10, 20');
    expect(html).toContain('Alerting');
    expect(html).not.toContain('<button');
  });
});

describe('Free Ports', () => {
  it('counts the ports of each switch and offers the export', () => {
    const html = render(<FreePorts />);
    expect(html).toContain('<strong>2</strong>');
    expect(html).toContain('href="/export?days=30"');
    expect(html).toContain('Show ports of access1');
  });

  it('lists the free ports first', () => {
    const html = render(<SwitchPortList hostId={5} days={30} />);
    expect(html).toContain('Gi1/0/2');
    expect(html).toContain('Not seen in use');
    expect(html).toContain('Shut down');
    expect(html).not.toContain('Gi1/0/1');
  });

  it('says when nothing was read', () => {
    data.switches = { days: 30, switches: [] };
    expect(render(<FreePorts />)).toContain('No switch ports have been read yet.');
  });
});
