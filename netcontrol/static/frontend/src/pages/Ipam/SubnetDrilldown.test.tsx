import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { IpamSubnetDetail, IpamUtilizationSnapshot } from '@/api/ipam';

import { SubnetDrilldown } from './SubnetDrilldown';
import { UtilizationTrend } from './UtilizationTrend';

const state = vi.hoisted(() => ({
  role: 'admin',
  utilization: {} as Record<string, unknown>,
  snapshotConfig: {} as Record<string, unknown>,
}));

const query = (over: Record<string, unknown>) => ({
  isError: false,
  isPending: false,
  isFetching: false,
  data: undefined,
  error: null,
  refetch: () => {},
  ...over,
});
const mutation = { isPending: false, mutate: () => {}, mutateAsync: async () => ({}) };

vi.mock('@/api/auth', () => ({
  useAuthStatus: () => ({ data: { role: state.role } }),
  useIsAdmin: () => state.role === 'admin',
}));
vi.mock('@/api/customData', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/customData')>()),
  useObjectData: () => query({ data: { tags: [], fields: {} } }),
  useCustomFields: () => query({ data: [] }),
  useSaveObjectData: () => mutation,
}));
vi.mock('@/api/ipam', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/ipam')>()),
  useCreateIpamAllocation: () => mutation,
  useUpdateIpamPrefix: () => mutation,
  useDeleteIpamPrefix: () => mutation,
  useDeleteIpamAllocation: () => mutation,
  useCreateIpamReservation: () => mutation,
  useDeleteIpamReservation: () => mutation,
  useIpamUtilization: () => state.utilization,
  useIpamSnapshotConfig: () => state.snapshotConfig,
  useTakeUtilizationSnapshot: () => mutation,
  useTakeNextIp: () => mutation,
  useCommitNextIp: () => mutation,
  useReleaseNextIp: () => mutation,
  usePendingNextIps: () => query({ data: { allocations: [] } }),
}));
vi.mock('@/api/organization', () => ({
  useSetIpamTenant: () => mutation,
  useTenants: () => query({ data: [] }),
}));
// The object change list has its own tests.
vi.mock('@/components/ChangelogPanel', () => ({ ChangelogPanel: () => null }));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
// ECharts draws on a canvas the node test environment has none of.
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: ({ series }: { series: { data: unknown[] }[] }) => (
    <div data-chart="time-series" data-points={series[0]?.data.length ?? 0} />
  ),
}));

const DETAIL: IpamSubnetDetail = {
  subnet: '192.0.2.0/24',
  summary: { total_addresses: 256, usable_address_count: 254, utilization_pct: 1.2 },
  allocations: [
    { ip_address: '192.0.2.20', source_type: 'inventory', hostname: 'printer-01', vrf_name: 'blue' },
    { ip_address: '192.0.2.30', source_type: 'local', hostname: 'nas-01', allocation_id: 9, vrf_name: '' },
    {
      ip_address: '192.0.2.4',
      source_type: 'seen',
      hostname: 'laptop-04',
      last_seen: '2026-07-07T12:00:00',
      seen_via: ['arp', 'dhcp'],
    },
  ],
};

function snap(id: number, capturedAt: string, pct: number): IpamUtilizationSnapshot {
  return {
    id,
    subnet: '192.0.2.0/24',
    vrf_name: '',
    total: 254,
    used: Math.round((pct / 100) * 254),
    reserved: 0,
    pending: 0,
    free: 254 - Math.round((pct / 100) * 254),
    utilization_pct: pct,
    in_use_pct: pct,
    captured_at: capturedAt,
  };
}

function drilldown(vrf = '', detail: IpamSubnetDetail = DETAIL, addressQuery = ''): string {
  return renderToStaticMarkup(
    <SubnetDrilldown
      subnet="192.0.2.0/24"
      vrf={vrf}
      detail={detail}
      isLoading={false}
      loadError={null}
      onRefresh={() => {}}
      addressQuery={addressQuery}
    />,
  );
}

function trend(): string {
  return renderToStaticMarkup(<UtilizationTrend subnet="192.0.2.0/24" vrf="" />);
}

describe('SubnetDrilldown address rows', () => {
  beforeEach(() => {
    state.role = 'admin';
    state.utilization = query({ data: { snapshots: [], count: 0 } });
    state.snapshotConfig = query({});
  });

  it('lists only the addresses the list search named a part of the subnet with', () => {
    const html = drilldown('', DETAIL, '192.0.2.16/29');
    expect(html).toContain('aria-label="History of 192.0.2.20"');
    expect(html).not.toContain('aria-label="History of 192.0.2.30"');
    expect(html).not.toContain('aria-label="History of 192.0.2.4"');
    expect(html).toContain('value="192.0.2.16/29"');
    expect(html).toContain('Allocations (1 of 3)');
  });

  it('says so when no address matches the filter, and lists all without one', () => {
    expect(drilldown('', DETAIL, '192.0.2.200-210')).toContain('No address of this subnet matches');
    const all = drilldown();
    expect(all).toContain('aria-label="Filter the addresses of this subnet"');
    expect(all).not.toContain(' of 3)');
  });

  it('gives every address row a History action, seen addresses included', () => {
    const html = drilldown();
    for (const ip of ['192.0.2.20', '192.0.2.30', '192.0.2.4']) {
      expect(html).toContain(`aria-label="History of ${ip}"`);
    }
  });

  it('keeps the sighting line and the local allocation remove button', () => {
    const html = drilldown();
    expect(html).toContain('Seen ');
    expect(html).toContain('aria-label="Remove allocation 192.0.2.30"');
    expect(html).not.toContain('aria-label="Remove allocation 192.0.2.20"');
  });

  it('offers Take next free IP to an admin only', () => {
    expect(drilldown()).toContain('Take next free IP');
    state.role = 'user';
    expect(drilldown()).not.toContain('Take next free IP');
  });

  it('offers Edit on local allocation rows to an admin only', () => {
    const html = drilldown();
    expect(html).toContain('aria-label="Edit allocation 192.0.2.30"');
    expect(html).not.toContain('aria-label="Edit allocation 192.0.2.20"');
    expect(html).not.toContain('aria-label="Edit allocation 192.0.2.4"');
    state.role = 'user';
    expect(drilldown()).not.toContain('aria-label="Edit allocation');
  });

  it('offers the add and remove controls of allocations and reservations to an admin only', () => {
    const detail: IpamSubnetDetail = {
      ...DETAIL,
      reservations: [{ id: 3, start_ip: '192.0.2.100', end_ip: '192.0.2.110', kind: 'custom', address_count: 11 }],
    };
    const admin = drilldown('', detail);
    expect(admin).toContain('+ Add Reservation');
    expect(admin).toContain('+ Add IP Allocation');
    expect(admin).toContain('aria-label="Delete reservation 192.0.2.100"');
    expect(admin).toContain('aria-label="Remove allocation 192.0.2.30"');
    state.role = 'user';
    const user = drilldown('', detail);
    expect(user).toContain('192.0.2.100');
    expect(user).not.toContain('+ Add Reservation');
    expect(user).not.toContain('+ Add IP Allocation');
    expect(user).not.toContain('aria-label="Delete reservation');
    expect(user).not.toContain('aria-label="Remove allocation');
  });

  it('has a Utilization trend section', () => {
    expect(drilldown()).toContain('Utilization trend');
  });

  it('names the cloud resources that hold the range', () => {
    expect(drilldown()).not.toContain('Cloud Resources');
    const held = [{ provider: 'aws', resource_type: 'vpc', name: 'core', account_name: 'Example Account' }];
    const html = drilldown('', { ...DETAIL, cloud_resources: held });
    expect(html).toContain('Cloud Resources');
    expect(html).toContain('AWS VPC core (Example Account)');
  });

  it('names the VRF it lists under the subnet', () => {
    expect(drilldown('blue')).toContain('VRF blue · 256 total addresses');
    expect(drilldown()).toContain('No VRF · 256 total addresses');
  });
});

const SCHEDULE = {
  enabled: true,
  interval_hours: 24,
  alerts_enabled: true,
  warning_pct: 80,
  critical_pct: 90,
  forecast_days: 30,
};

describe('UtilizationTrend', () => {
  beforeEach(() => {
    state.role = 'admin';
    state.snapshotConfig = query({ data: { config: SCHEDULE } });
  });

  it('says no snapshot was taken yet and offers an admin Take snapshot', () => {
    state.utilization = query({ data: { snapshots: [], count: 0 } });
    const html = trend();
    expect(html).toContain('No snapshots yet.');
    expect(html).toContain('Plexus takes one every 24 hours. Take one now to start the trend.');
    expect(html).toContain('Take snapshot');
  });

  it('shows no Take snapshot to a user who is not an admin', () => {
    state.role = 'user';
    state.utilization = query({ data: { snapshots: [], count: 0 } });
    const html = trend();
    expect(html).toContain('Plexus takes one every 24 hours.');
    expect(html).not.toContain('Take one now');
    expect(html).not.toContain('Take snapshot');
    state.utilization = query({ data: { snapshots: [snap(1, '2026-07-07T12:00:00', 10)], count: 1 } });
    expect(trend()).not.toContain('Take snapshot');
  });

  it('shows the latest values as text when there is one snapshot', () => {
    state.utilization = query({ data: { snapshots: [snap(1, '2026-07-07T12:00:00', 10)], count: 1 } });
    const html = trend();
    expect(html).not.toContain('data-chart');
    expect(html).toContain('the chart appears from the second');
    expect(html).toContain('10% in use · 25 used, 0 reserved, 0 pending, 229 free of 254');
    expect(html).toContain('No forecast yet: it needs two weeks of snapshots in the last 30 days.');
    expect(html).toContain('Take snapshot');
  });

  it('draws the percent used over time from two snapshots on', () => {
    state.utilization = query({
      data: {
        snapshots: [snap(2, '2026-07-08T12:00:00', 20), snap(1, '2026-07-07T12:00:00', 10)],
        count: 2,
      },
    });
    const html = trend();
    expect(html).toContain('data-chart="time-series"');
    expect(html).toContain('data-points="2"');
    // The latest is the newest snapshot (the API lists newest first).
    expect(html).toContain('20% in use');
  });

  it('shows the forecast, the schedule and an open fill alert', () => {
    state.utilization = query({
      data: {
        snapshots: [snap(2, '2026-07-08T12:00:00', 85), snap(1, '2026-07-07T12:00:00', 80)],
        count: 2,
        forecast: {
          basis: 'in_use_pct',
          target_pct: 90,
          lookback_days: 30,
          points: 15,
          current_pct: 85,
          slope_pct_per_day: 5,
          days_to_target: 1,
          projected_at: '2026-07-09T12:00:00',
          reached: false,
        },
        alert: { level: 'warning', reason: 'threshold', in_use_pct: 85, days_to_target: 1, since: null },
      },
    });
    const html = trend();
    expect(html).toContain('Reaches 90% in about 1 day');
    expect(html).toContain('from 15 snapshots over 30 days. Plexus takes one every 24 hours.');
    expect(html).toContain('class="badge badge-warning"');
    expect(html).toContain('Warning fill alert: 85% in use.');
  });

  it('says when scheduled snapshots are off', () => {
    state.snapshotConfig = query({ data: { config: { ...SCHEDULE, enabled: false } } });
    state.utilization = query({ data: { snapshots: [], count: 0 } });
    expect(trend()).toContain('Scheduled snapshots are off.');
  });

  it('reports a failed load', () => {
    state.utilization = query({ isError: true, error: new Error('boom') });
    expect(trend()).toContain('utilization snapshots');
  });
});

describe('SubnetDrilldown prefix records', () => {
  const record = { vrf: '', description: '', site: '', vlan: '', tenant_id: null, tenant_name: null };
  const detail: IpamSubnetDetail = {
    ...DETAIL,
    prefixes: [
      { ...record, id: 1, provider: 'plexus', source_name: 'Plexus (Built-in)' },
      { ...record, id: 2, provider: 'netbox', source_name: 'Example NetBox', site: 'Example Lab', vlan: '120' },
    ],
  };
  const html = () =>
    renderToStaticMarkup(
      <SubnetDrilldown subnet="192.0.2.0/24" detail={detail} isLoading={false} loadError={null} onRefresh={() => {}} />,
    );

  it('offers Edit subnet to an admin on the Plexus record only', () => {
    state.role = 'admin';
    expect(html().match(/Edit subnet/g)).toHaveLength(1);
    expect(html()).toContain('Site Example Lab · VLAN 120');
    state.role = 'viewer';
    expect(html()).not.toContain('Edit subnet');
  });

  it('offers Delete subnet to an admin on the Plexus record only', () => {
    state.role = 'admin';
    expect(html().match(/Delete subnet/g)).toHaveLength(1);
    state.role = 'viewer';
    expect(html()).not.toContain('Delete subnet');
  });
});
