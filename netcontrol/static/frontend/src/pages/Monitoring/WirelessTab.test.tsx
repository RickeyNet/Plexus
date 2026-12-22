import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { AccessPoint, WirelessController } from '@/api/wireless';

import { WirelessTab } from './WirelessTab';

// Invented controllers and access points in the shape of GET /api/monitoring/wireless.
function ap(over: Partial<AccessPoint>): AccessPoint {
  return {
    id: 1,
    source: 'snmp',
    vendor: 'cisco',
    host_id: 3,
    org_ref: null,
    controller: 'wlc-01.example.com',
    name: 'ap-lobby',
    mac: '00:11:22:33:44:01',
    model: 'AP-EXAMPLE',
    serial: 'SN1',
    location: 'Floor 2',
    network: '',
    state: 'up',
    raw_status: 'associated',
    missing: false,
    clients: 7,
    radios: [],
    max_utilization: 20,
    joined_seconds: 3600,
    alerting: [],
    first_seen: null,
    last_seen: null,
    state_since: null,
    ...over,
  };
}

const APS = [
  ap({}),
  ap({ id: 2, name: 'ap-hall', state: 'down', raw_status: 'not joined', alerting: ['down'] }),
  ap({ id: 3, name: 'ap-cafe', max_utilization: 93, alerting: ['util'] }),
];

const CONTROLLER: WirelessController = {
  key: 'host:3',
  source: 'snmp',
  host_id: 3,
  org_ref: null,
  name: 'wlc-01.example.com',
  vendor: 'cisco',
  result: 'ok',
  message: '',
  read_at: null,
  aps_total: 3,
  aps_joined: 2,
  aps_down: 1,
  clients: 21,
  max_utilization: 93,
};

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children }: { isOpen: boolean; title?: string; children: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}</div> : null,
}));
vi.mock('@/lib/echart', () => ({ TimeSeriesChart: () => null }));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: 'admin' } }) }));
vi.mock('@/api/wireless', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/wireless')>()),
  useWireless: () => ({
    isError: false,
    isPending: false,
    data: {
      controllers: [CONTROLLER],
      access_points: APS,
      settings: { enabled: true, interval_seconds: 300, util_threshold: 80, util_consecutive: 3, clients_threshold: 0, down_summary_min: 5 },
    },
  }),
  // The history is still loading: the detail shows the list row.
  useAccessPointHistory: () => ({ isPending: true, error: null, data: undefined }),
  useForgetAccessPoint: () => ({ mutateAsync: async () => ({}) }),
}));

function render(url: string): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <WirelessTab />
    </MemoryRouter>,
  );
}

describe('WirelessTab', () => {
  it('links the controller to its device page and says why an AP is down or busy', () => {
    const html = render('/monitoring/devices/wireless');
    expect(html).toContain('href="/devices/3"');
    expect(html).toContain('Down · controller reports &quot;not joined&quot; · alert open');
    expect(html).toContain('Busiest radio channel utilization 93% against 80% · alert open');
    expect(html).not.toContain('role="dialog"');
  });

  it('opens the AP named by ?ap= with why, its controller and its alerts', () => {
    const html = render('/monitoring/devices/wireless?ap=2');
    expect(html).toContain('role="dialog"');
    expect(html).toContain('Access point: ap-hall');
    expect(html).toContain('href="/monitoring/alerts?subject_kind=ap&amp;subject_ref=2&amp;about=ap-hall&amp;ack=all"');
    expect(html.split('href="/devices/3"').length).toBeGreaterThan(2);
  });

  it('keeps the state filter from the URL and opens an AP it hides', () => {
    const html = render('/monitoring/devices/wireless?state=disabled&ap=3');
    expect(html).toMatch(/aria-pressed="true"[^>]*>Disabled/);
    expect(html).toContain('No access point matches');
    expect(html).toContain('Access point: ap-cafe');
  });
});
