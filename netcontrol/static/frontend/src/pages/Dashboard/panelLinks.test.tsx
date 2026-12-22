// The Dashboard panels outside Active Alerts (AlertsSection.test.tsx),
// rendered without a DOM with invented data: every device a panel names
// links to its device page (monitoring-ux rule 1), and a row listed because
// something is wrong says why (rule 2).
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ConfigBackup } from '@/api/configuration';
import type { Annotation, DashboardPanel, DeviceHealth, MetricSample, TopInterface } from '@/api/dashboard';

import { BackupStatusPanel } from './BackupStatusPanel';
import { BandwidthTrendPanel } from './BandwidthTrendPanel';
import { CriticalIssuesBanner } from './CriticalIssuesBanner';
import { DevicesPanel } from './DevicesPanel';
import { EventsFeedPanel } from './EventsFeedPanel';
import { Panel } from './Panel';
import { TopUsagePanel } from './TopDevicesPanel';

const data = vi.hoisted(() => ({
  backups: [] as ConfigBackup[],
  annotations: [] as Annotation[],
  interfaces: [] as TopInterface[],
  samples: [] as MetricSample[],
}));

vi.mock('@/api/configuration', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/configuration')>()),
  useConfigBackupSummary: () => ({ data: { total_policies: 1 } }),
  useLatestConfigBackupsPerHost: () => ({ data: data.backups, isPending: false }),
}));
vi.mock('@/api/dashboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dashboard')>()),
  useAnnotations: () => ({ data: data.annotations, isPending: false, error: null }),
  useTopInterfaces: () => ({ data: data.interfaces, isPending: false, error: null }),
  useMetricsQuery: () => ({ data: { data: data.samples }, isPending: false, error: null }),
  useExtraMetricsQueries: (metrics: string[]) => metrics.map(() => ({ data: { data: [] } })),
  useDashboardPendingAps: () => ({ data: undefined }),
}));
vi.mock('@/lib/timeRange-context', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/timeRange-context')>()),
  useTimeRange: () => ({ range: '24h', setRange: vi.fn() }),
}));
// Charts draw on a canvas; the tests read the links around them.
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: () => null,
  BarChart: () => null,
  GaugeChart: () => null,
  HeatmapChart: () => null,
}));
// The Devices panel in its table view.
vi.mock('@/lib/appearance', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/appearance')>()),
  safeGet: () => 'table',
  safeSet: vi.fn(),
}));

function render(node: ReactNode, path = '/'): string {
  return renderToStaticMarkup(<MemoryRouter initialEntries={[path]}>{node}</MemoryRouter>);
}

/** Every link: its target and its text. */
function links(html: string): { href: string; text: string }[] {
  return [...html.matchAll(/<a [^>]*href="([^"]*)"[^>]*>(.*?)<\/a>/g)].map((m) => ({
    href: m[1].replace(/&amp;/g, '&'),
    text: m[2].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim(),
  }));
}

// Invented devices.
const DEVICES: DeviceHealth[] = [
  { host_id: 1, hostname: 'core-sw-1', poll_status: 'ok', cpu_percent: 97 },
  { host_id: 2, hostname: 'edge-rtr-1', poll_status: 'error' },
  { host_id: 3, hostname: 'access-sw-1', poll_status: 'ok', cpu_percent: 10 },
];

beforeEach(() => {
  data.backups = [];
  data.annotations = [];
  data.interfaces = [];
  data.samples = [];
});

describe('Needs attention (CriticalIssuesBanner)', () => {
  it('links each named device to its page and says why it is listed', () => {
    const html = render(<CriticalIssuesBanner devices={DEVICES} alerts={[]} />);
    expect(links(html)).toEqual(
      expect.arrayContaining([
        { href: '/devices/2', text: 'edge-rtr-1' },
        { href: '/devices/1', text: 'core-sw-1' },
      ]),
    );
    expect(html).toContain('<span class="dashboard-issue-why">Last poll failed</span>');
    expect(html).toContain('<span class="dashboard-issue-why">CPU 97% (critical from 90%)</span>');
  });

  it('opens a critical alert by its detail page', () => {
    const html = render(
      <CriticalIssuesBanner devices={[]} alerts={[{ id: 5, severity: 'critical', hostname: 'edge-rtr-1', message: 'BGP down' }]} />,
    );
    expect(links(html)).toContainEqual({ href: '/monitoring/alerts/5', text: 'edge-rtr-1: BGP down' });
  });
});

describe('Backup Status', () => {
  it('links each listed host to its device page', () => {
    data.backups = [
      { id: 1, host_id: 2, hostname: 'edge-rtr-1', captured_at: new Date().toISOString(), status: 'failed' } as ConfigBackup,
    ];
    expect(links(render(<BackupStatusPanel devices={DEVICES} />))).toEqual(
      expect.arrayContaining([
        { href: '/devices/2', text: 'edge-rtr-1' },
        { href: '/devices/1', text: 'core-sw-1' },
      ]),
    );
  });
});

describe('Busiest Interfaces', () => {
  it('links each charted device to its page and each port to its interface detail', () => {
    data.interfaces = [
      {
        host_id: 4,
        hostname: 'core-sw-4',
        if_index: 1,
        if_name: 'Gi0/1',
        peak_bps: 10,
        samples: [{ ts: '2026-01-05 10:00:00', in_bps: 5, out_bps: 5 }],
      } as TopInterface,
    ];
    expect(links(render(<BandwidthTrendPanel />))).toEqual([
      { href: '/devices/4', text: 'core-sw-4' },
      { href: '/devices/4/interfaces?if=Gi0%2F1', text: 'Gi0/1' },
    ]);
  });
});

describe('Recent Events', () => {
  it('links the device an event names, and not a deleted one', () => {
    data.annotations = [
      { timestamp: '2026-01-05 10:00:00', category: 'config', title: 'Config pushed', host_id: 6, hostname: 'dist-01' },
      { timestamp: '2026-01-05 09:00:00', category: 'config', title: 'Config pushed', host_id: 7, hostname: null },
      { timestamp: '2026-01-05 08:00:00', category: 'config', title: 'Settings saved' },
    ];
    expect(links(render(<EventsFeedPanel />))).toEqual([{ href: '/devices/6', text: 'dist-01' }]);
  });
});

describe('Devices', () => {
  it('says under each unhealthy device why it is not healthy', () => {
    const html = render(<DevicesPanel devices={DEVICES} groups={[]} />);
    expect(links(html)).toEqual(expect.arrayContaining([{ href: '/devices/1', text: 'core-sw-1' }]));
    expect(html).toContain('<div class="text-muted dashboard-device-why">CPU 97% (critical from 90%)</div>');
    expect(html).toContain('<div class="text-muted dashboard-device-why">Last poll failed</div>');
    expect(html.match(/dashboard-device-why/g)).toHaveLength(2);
  });

  it("puts the server's top reason first", () => {
    const flagged: DeviceHealth = {
      host_id: 8,
      hostname: 'wan-rtr-1',
      poll_status: 'ok',
      health: {
        state: 'warning',
        top_reason: {
          kind: 'interface_down',
          severity: 'warning',
          since: null,
          message: 'Interface Gi0/2 is down',
          subject: { type: 'interface', id: null, name: 'Gi0/2' },
          alert_id: null,
          alert_type: '',
          metric: '',
          value: null,
          threshold: null,
          rule_id: null,
          rule_name: '',
          acknowledged: false,
        },
        reason_count: 1,
        alerts_open: 0,
        alerts_acked: 0,
        suppressed: false,
        maintenance: false,
      },
    };
    const html = render(<DevicesPanel devices={[flagged]} groups={[]} />);
    expect(html).toMatch(/dashboard-device-why">Interface Gi0\/2 is down/);
  });
});

describe('custom dashboard panels', () => {
  const panel = (chart_type: string): DashboardPanel =>
    ({ id: 1, title: 'CPU', chart_type, metric_query_json: '{"metric":"cpu_percent"}', grid_w: 6, grid_h: 4 }) as DashboardPanel;

  it('links the host of each table row', () => {
    data.samples = [{ host_id: 3, hostname: 'access-sw-1', sampled_at: '2026-01-05 10:00:00', value: 12 }];
    const html = render(<Panel panel={panel('table')} variables={{}} range="24h" editing={false} onEdit={vi.fn()} onDelete={vi.fn()} />);
    expect(links(html)).toEqual([{ href: '/devices/3', text: 'access-sw-1' }]);
  });

  it('names each charted host under the chart, a link to its page', () => {
    data.samples = [
      { host_id: 3, hostname: 'access-sw-1', sampled_at: '2026-01-05 10:00:00', value: 12 },
      { host_id: 1, hostname: 'core-sw-1', sampled_at: '2026-01-05 10:00:00', value: 40 },
    ];
    const html = render(<Panel panel={panel('line')} variables={{}} range="24h" editing={false} onEdit={vi.fn()} onDelete={vi.fn()} />);
    expect(links(html)).toEqual([
      { href: '/devices/3', text: 'access-sw-1' },
      { href: '/devices/1', text: 'core-sw-1' },
    ]);
    // A gauge is one number of all hosts: no names under it.
    expect(links(render(<Panel panel={panel('gauge')} variables={{}} range="24h" editing={false} onEdit={vi.fn()} onDelete={vi.fn()} />))).toEqual([]);
  });
});

describe('Top CPU', () => {
  it('links each device and says which threshold a flagged value crossed', () => {
    const html = render(<TopUsagePanel devices={DEVICES} metric="cpu" />);
    expect(links(html)).toEqual(expect.arrayContaining([{ href: '/devices/1', text: 'core-sw-1' }]));
    expect(html).toContain('Critical from 90%');
  });
});
