import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ListenerSourcesState } from '@/api/settings';

import { listenerSourceSettings, policyWarning, validateListenerSources } from './listenerSources';
import { ListenerSourcesTab } from './ListenerSourcesTab';

const state = vi.hoisted(() => ({ query: null as unknown }));

vi.mock('@/api/settings', () => ({
  useListenerSources: () => state.query,
  useUpdateListenerSources: () => ({ isPending: false, mutate: () => {} }),
}));

const stats = { dropped_source: 0, dropped_rate: 0, dropped_community: 0, dropped_v3: 0, tracked_sources: 0 };

const PAYLOAD: ListenerSourcesState = {
  policy: 'inventory',
  extra_cidrs: ['198.51.100.0/24', '2001:db8:10::/48'],
  trap_rate_limit: 100,
  syslog_rate_limit: 1000,
  flow_rate_limit: 5000,
  telemetry_rate_limit: 1000,
  inventory_addresses: 42,
  listeners: {
    trap: { ...stats, dropped_community: 3, tracked_sources: 2 },
    syslog: { ...stats, dropped_source: 1234 },
    flow: stats,
    telemetry: { ...stats, dropped_source: 2 },
  },
};

const draft = (overrides: Partial<ListenerSourcesState> = {}): ListenerSourcesState => ({ ...PAYLOAD, ...overrides });

describe('listener source helpers', () => {
  it('sends the settings only, with blank and repeated networks dropped', () => {
    expect(
      listenerSourceSettings(draft({ extra_cidrs: [' 192.0.2.7 ', '', '198.51.100.0/24', '198.51.100.0/24'] })),
    ).toEqual({
      policy: 'inventory',
      extra_cidrs: ['192.0.2.7', '198.51.100.0/24'],
      trap_rate_limit: 100,
      syslog_rate_limit: 1000,
      flow_rate_limit: 5000,
      telemetry_rate_limit: 1000,
    });
  });

  it('accepts addresses and networks the server accepts', () => {
    expect(validateListenerSources(draft({ extra_cidrs: ['192.0.2.7', '192.0.2.5/24', '2001:db8::1', ''] }))).toEqual({});
  });

  it('names the first entry that is no address or network', () => {
    const errors = validateListenerSources(draft({ extra_cidrs: ['192.0.2.0/24', 'gw.example.com', '192.0.2.0/33'] }));
    expect(errors.extra_cidrs).toContain('"gw.example.com" is not an IP address or network');
  });

  it('refuses more than 256 networks', () => {
    const many = Array.from({ length: 257 }, (_, i) => `2001:db8:${i.toString(16)}::/48`);
    expect(validateListenerSources(draft({ extra_cidrs: many })).extra_cidrs).toContain('At most 256');
  });

  it('refuses a rate limit that is negative, fractional or over the maximum', () => {
    const errors = validateListenerSources(draft({ trap_rate_limit: -1, syslog_rate_limit: 1.5, flow_rate_limit: 1_000_001, telemetry_rate_limit: -5 }));
    expect(Object.keys(errors).sort()).toEqual(['flow_rate_limit', 'syslog_rate_limit', 'telemetry_rate_limit', 'trap_rate_limit']);
    expect(validateListenerSources(draft({ trap_rate_limit: 0, flow_rate_limit: 1_000_000 }))).toEqual({});
  });

  it('warns when every source is accepted, or none can be', () => {
    expect(policyWarning(draft())).toBeNull();
    expect(policyWarning(draft({ policy: 'any' }))).toContain('Every source address is accepted');
    expect(policyWarning(draft({ inventory_addresses: 0, extra_cidrs: [''] }))).toContain('every syslog message');
    expect(policyWarning(draft({ inventory_addresses: 0 }))).toBeNull();
  });
});

describe('ListenerSourcesTab', () => {
  beforeEach(() => {
    state.query = { data: PAYLOAD, isError: false };
  });

  const render = () => renderToStaticMarkup(<ListenerSourcesTab />);

  it('shows the saved policy, networks and rate limits', () => {
    const html = render();
    expect(html).toContain('<option value="inventory" selected="">Inventory hosts and extra networks</option>');
    expect(html).toContain('198.51.100.0/24\n2001:db8:10::/48</textarea>');
    expect(html).toContain('value="100"');
    expect(html).toContain('value="1000"');
    expect(html).toContain('value="5000"');
    expect(html).toContain('Streaming telemetry (messages)');
    expect(html).toContain('Inventory host addresses known now: 42');
    expect(html).toContain('Save Listener Sources');
  });

  it('lists the drops per listener, with community and SNMPv3 drops for traps only', () => {
    const html = render();
    expect(html).toContain('<td>Syslog</td><td><span class="badge badge-warning badge-sm">1,234</span></td>');
    expect(html).toContain('<td>SNMP traps</td><td>0</td><td>0</td><td><span class="badge badge-warning badge-sm">3</span></td><td>0</td><td>2</td>');
    expect(html).toContain('<td>NetFlow / IPFIX / sFlow</td><td>0</td><td>0</td><td>-</td><td>-</td><td>0</td>');
    expect(html).toContain('<td>Streaming telemetry</td><td><span class="badge badge-warning badge-sm">2</span></td>');
  });

  it('warns under the any policy', () => {
    state.query = { data: { ...PAYLOAD, policy: 'any' }, isError: false };
    expect(render()).toContain('Every source address is accepted');
  });

  it('shows a load error', () => {
    state.query = { data: undefined, isError: true, error: new Error('403 Admin access required'), refetch: () => {} };
    expect(render()).toContain('listener source settings');
  });
});
