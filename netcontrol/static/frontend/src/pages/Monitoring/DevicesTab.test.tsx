import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { MONITORING_PAGE_SIZE, type MonitoringPoll, monitoringPollsExportPath, monitoringPollsPath } from '@/api/monitoring';

import { DevicesTab } from './DevicesTab';
import { monitoringModeConfirm, monitoringModeResult } from './devicesList';
import { resolvedByText } from './helpers';

// The tests render without a DOM, so the URL stands in for typing and
// clicking: the search, filters and page are read from the query string, and
// the Pager mock records the props the tab gives it.
const state = vi.hoisted(() => ({
  pollArgs: [] as unknown[],
  pager: null as null | Record<string, unknown>,
  total: 450,
  polls: [] as unknown[],
}));

// The signed-in user: an administrator unless a test makes them read-only.
const auth = vi.hoisted(() => ({ current: { role: 'admin' } as Record<string, unknown> }));
const READ_ONLY = { role: 'viewer', feature_access: ['monitoring'] };
vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: auth.current }),
}));

vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: vi.fn(), alert: vi.fn() }),
}));

vi.mock('@/lib/useDebouncedValue', () => ({ useDebouncedValue: (v: unknown) => v }));
vi.mock('@/components/Pager', () => ({
  Pager: (props: Record<string, unknown>) => {
    state.pager = props;
    return null;
  },
}));

// Invented hosts in the shape of GET /api/monitoring/polls.
const POLL: MonitoringPoll = {
  host_id: 7,
  hostname: 'edge-sw-09.example.com',
  ip_address: '192.0.2.9',
  device_type: 'cisco_ios',
  if_up_count: 4,
  if_down_count: 0,
  if_admin_down: 0,
  vpn_tunnels_up: 0,
  vpn_tunnels_down: 0,
  route_count: 3,
  poll_status: 'ok',
  health: {
    state: 'ok',
    top_reason: null,
    reason_count: 0,
    alerts_open: 0,
    alerts_acked: 0,
    suppressed: false,
    maintenance: false,
  },
};

const FLAGGED: MonitoringPoll = {
  ...POLL,
  host_id: 8,
  hostname: 'core-rt-02.example.com',
  ip_address: '192.0.2.10',
  health: {
    state: 'warning',
    top_reason: {
      kind: 'alert',
      severity: 'warning',
      since: null,
      message: 'CPU 95%',
      subject: null,
      alert_id: 41,
      alert_type: 'threshold',
      metric: 'cpu',
      value: 95,
      threshold: 90,
      rule_id: 3,
      rule_name: 'High CPU',
      acknowledged: false,
    },
    reason_count: 3,
    alerts_open: 2,
    alerts_acked: 1,
    suppressed: false,
    maintenance: false,
  },
};

vi.mock('@/api/monitoring', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/api/monitoring')>();
  return {
    ...real,
    useMonitoringPolls: (q: unknown) => {
      state.pollArgs.push(q);
      return { data: { polls: state.polls, total: state.total }, isPending: false, error: null };
    },
    useMonitoringSummary: () => ({
      data: { monitored_hosts: 12, interfaces_up: 40, interfaces_down: 3, vpn_tunnels_up: 2, vpn_tunnels_down: 1, open_alerts: 5 },
    }),
  };
});

function render(url = '/monitoring'): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[url]}>
        <DevicesTab />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.pollArgs = [];
  state.pager = null;
  state.total = 450;
  state.polls = [POLL];
  auth.current = { role: 'admin' };
});

describe('DevicesTab', () => {
  it('sends the search of the URL to the server as q', () => {
    const html = render('/monitoring?q=edge-sw-09');
    expect(state.pollArgs.at(-1)).toEqual({
      q: 'edge-sw-09',
      offset: 0,
      all_hosts: true,
      monitored_by: null,
      down: null,
      problems: null,
    });
    expect(html).toContain('edge-sw-09.example.com');
    expect(monitoringPollsPath({ q: 'edge-sw-09', limit: MONITORING_PAGE_SIZE, offset: 0 })).toBe(
      '/monitoring/polls?q=edge-sw-09&limit=200&offset=0&with_total=true',
    );
  });

  it('keeps the page, Problems only and the down filter in the URL', () => {
    const html = render('/monitoring?offset=200&problems=1&down=if_down&by=remote');
    expect(state.pollArgs.at(-1)).toEqual({
      q: '',
      offset: 200,
      all_hosts: true,
      monitored_by: 'remote',
      down: 'if_down',
      problems: true,
    });
    expect(state.pager).toMatchObject({ offset: 200, pageSize: MONITORING_PAGE_SIZE, total: 450 });
    expect(html).toMatch(/<input type="checkbox" checked=""\/>Problems only/);
    expect(html).toContain('With an interface down ×');
  });

  it('ignores a filter value the URL should not hold', () => {
    render('/monitoring?offset=-5&problems=yes&down=cpu&by=nobody');
    expect(state.pollArgs.at(-1)).toMatchObject({ offset: 0, problems: null, down: null, monitored_by: null });
  });

  it('opens the device page from the whole card and from the name', () => {
    const html = render();
    expect(html).toContain('href="/devices/7"');
    expect(html).toContain('aria-label="Open device page of edge-sw-09.example.com"');
    expect(html).toMatch(/class="card card-clickable"[^>]*role="button"[^>]*tabindex="0"/);
    // The History modal moved to the device page (Overview, Poll history).
    expect(html).not.toContain('>History<');
    expect(html).not.toContain('>Detail<');
  });

  it('shows the state, the top reason line and the open alert count, which opens the alerts', () => {
    state.polls = [FLAGGED];
    const html = render();
    expect(html).toContain('>Warning<');
    expect(html).toContain('CPU 95% · cpu 95 against 90 · raised by');
    expect(html).toContain('2 more reasons');
    expect(html).toContain('href="/monitoring/alerts?host=8"');
    expect(html).toContain('3 open alerts');
  });

  it('a clean device shows OK and no reason line or alert link', () => {
    const html = render();
    expect(html).toContain('>OK<');
    expect(html).not.toContain('alerts?host=');
    expect(html).not.toContain('raised by');
  });

  it('says so when no device has a problem', () => {
    state.polls = [];
    state.total = 0;
    expect(render('/monitoring?problems=1')).toContain('No device has a problem open.');
  });

  it('makes the summary counts buttons that open what they count', () => {
    const html = render();
    expect(html).toContain('title="Show the devices with an interface down"');
    expect(html).toContain('title="Show the devices with a VPN tunnel down"');
    expect(html).toContain('title="Show the open alerts"');
    expect(html).toContain('title="Show every device"');
  });

  it('offers Poll Now only to a user who may change monitoring', () => {
    expect(render()).toContain('Poll Now');
    auth.current = { role: 'viewer', feature_access: ['monitoring', 'monitoring.write'] };
    expect(render()).toContain('Poll Now');
    auth.current = READ_ONLY;
    expect(render()).not.toContain('Poll Now');
  });

  it('offers the list as a CSV file with the same search and filters, not the page', () => {
    const html = render('/monitoring?q=edge&offset=200&problems=1&down=vpn_down&by=remote');
    expect(html).toContain(
      'href="/api/monitoring/polls/export?q=edge&amp;all_hosts=true&amp;monitored_by=remote&amp;down=vpn_down&amp;problems=true"',
    );
    expect(html).toContain('download="devices.csv"');
    expect(monitoringPollsExportPath({ all_hosts: true })).toBe('/api/monitoring/polls/export?all_hosts=true');
  });
});

describe('setting the monitoring mode of many devices', () => {
  it('offers ticking devices and all matching only to a user who may change inventory', () => {
    const html = render();
    expect(html).toContain('aria-label="Select edge-sw-09.example.com"');
    expect(html).toContain('Select all matching (450)');
    auth.current = READ_ONLY;
    expect(render()).not.toContain('aria-label="Select edge-sw-09.example.com"');
    expect(render()).not.toContain('Select all matching');
  });

  it('confirms with the count, what Off does and the devices left out', () => {
    expect(monitoringModeConfirm(450, 2, 'off')).toBe(
      'Set monitoring of 450 devices to Off (inventory only)? Off devices are never polled or reported down and are not counted in availability. Their open poll alerts are closed without a recovery notice. 2 selected devices you may not change are left as they are.',
    );
    expect(monitoringModeConfirm(1, 0, 'ping')).toBe('Set monitoring of 1 device to Ping only?');
    expect(monitoringModeConfirm(3, 1, null)).toContain('A device whose group is Off is no longer polled');
    expect(monitoringModeResult(3, 1, 2)).toBe(
      'Monitoring was set on 3 devices. 2 open alerts were closed. 1 selected device you may not change is left as it is.',
    );
  });

  it('says Plexus closed an alert of a device turned off, not its source', () => {
    expect(resolvedByText('auto-resolved (monitoring off)')).toBe('Plexus (monitoring of the device was turned off)');
  });
});
