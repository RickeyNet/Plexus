import type { ButtonHTMLAttributes } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { InterfaceTimeSeriesEntry, InterfaceTimeSeriesResult, MonitoringPoll } from '@/api/deviceDetail';
import type { CriticalInterfaces, InterfaceChoices } from '@/api/monitoring';

import { LINK_CRITICAL_REASON } from './criticalInterfaces';
import { InterfaceTab } from './InterfaceTab';

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { busy: boolean; busyLabel?: string };

// Rendered without a DOM: the BusyButton mock records each button's props so
// a test can click it, and pending keys run the task at once.
const state = vi.hoisted(() => ({
  critical: null as unknown,
  choices: null as unknown,
  criticalError: null as unknown,
  role: 'admin',
  featureAccess: [] as string[],
  hostWritable: true,
  pendingKey: null as string | null,
  buttons: [] as ButtonProps[],
  chartProps: [] as Array<Record<string, unknown>>,
  mutateAsync: vi.fn(),
  saveChoice: vi.fn(),
  setMany: vi.fn(),
  undoMany: vi.fn(),
  // The selects and inputs of the rows, by label, as last built.
  fields: new Map<string, (e: { target: { value: string } }) => void>(),
  toggles: new Map<string, () => void>(),
  alert: vi.fn(),
  // Kept state for the tests that type or sort: useState reads these slots by call order.
  slots: null as null | unknown[],
  slotAt: 0,
  searchInput: null as null | { onChange: (e: { target: { value: string } }) => void },
  headers: [] as Array<{ column: string; onSort: (column: string) => void }>,
}));

// With `slots` set, useState keeps its value between renders (the server render has no
// state of its own), so a typed query or a header click shows up in the next render.
vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    useState: (initial: unknown) => {
      if (!state.slots) return actual.useState(initial);
      const at = state.slotAt++;
      if (!(at in state.slots)) state.slots[at] = typeof initial === 'function' ? (initial as () => unknown)() : initial;
      const set = (next: unknown) => {
        const slots = state.slots!;
        slots[at] = typeof next === 'function' ? (next as (v: unknown) => unknown)(slots[at]) : next;
      };
      return [state.slots[at], set];
    },
  };
});
// The search box is a plain input and the headers are components: their handlers are taken as the elements are built.
vi.mock('react/jsx-dev-runtime', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react/jsx-dev-runtime')>();
  return {
    ...actual,
    jsxDEV: (type: unknown, props: Record<string, unknown>, ...rest: unknown[]) => {
      if (type === 'input' && props['aria-label'] === 'Search interfaces') state.searchInput = props as never;
      if ((type === 'input' || type === 'select') && typeof props['aria-label'] === 'string') {
        state.fields.set(props['aria-label'], props.onChange as never);
      }
      if (type === 'button' && typeof props['aria-label'] === 'string') {
        state.toggles.set(props['aria-label'], props.onClick as () => void);
      }
      if (typeof props.sortKey === 'string' && typeof props.onSort === 'function') {
        state.headers.push({ column: props.sortKey, onSort: props.onSort as (column: string) => void });
      }
      return (actual.jsxDEV as (...a: unknown[]) => unknown)(type, props, ...rest);
    },
  };
});

// The alert marks need a time range and a query client, which these server renders have none of.
vi.mock('./HostChart', async () => {
  const { TimeSeriesChart } = await import('@/lib/echart');
  return {
    HostChart: ({ hostId: _hostId, ...props }: { hostId?: number | null } & Record<string, unknown>) => {
      state.chartProps.push(props);
      return <TimeSeriesChart series={[]} {...props} />;
    },
  };
});
vi.mock('@/components/BusyButton', () => ({
  BusyButton: (props: ButtonProps) => {
    state.buttons.push(props);
    const { busy, busyLabel, children, ...rest } = props;
    return (
      <button {...rest} disabled={busy || rest.disabled} aria-busy={busy || undefined}>
        {busy && busyLabel ? busyLabel : children}
      </button>
    );
  },
}));
vi.mock('@/lib/usePendingKeys', () => ({
  usePendingKeys: () => ({
    isPending: (k: string) => state.pendingKey === k,
    anyPending: state.pendingKey != null,
    run: async (_k: string, task: () => Promise<unknown>) => {
      await task();
    },
  }),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ alert: state.alert, confirm: vi.fn() }),
}));
vi.mock('@/api/auth', () => ({
  useAuthStatus: () => ({ data: { role: state.role, feature_access: state.featureAccess } }),
}));
vi.mock('@/pages/Configuration/scopeGating', () => ({ useCanWriteHost: () => () => state.hostWritable }));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useCriticalInterfaces: () => ({
    data: state.critical ?? undefined,
    isError: state.criticalError != null,
    error: state.criticalError,
    isFetching: false,
    refetch: () => {},
  }),
  useSetCriticalInterfaces: () => ({ isPending: false, mutateAsync: state.mutateAsync }),
  useInterfaceChoices: () => ({ data: state.choices ?? undefined, isError: false }),
  useSetInterfaceChoice: () => ({ isPending: false, isError: false, mutate: state.saveChoice }),
}));

vi.mock('@/api/downInterfaces', () => ({
  useSetDownInterfaces: () => ({ isPending: false, mutateAsync: state.setMany }),
  useUndoDownInterfaces: () => ({ isPending: false, mutateAsync: state.undoMany }),
}));

// Invented rows in the shape GET /api/metrics/interfaces/{id}?range=30d returns:
// bucket averages ordered by if_index then time, plus each interface's newest
// raw sample in `latest`.
function point(over: Partial<InterfaceTimeSeriesEntry>): InterfaceTimeSeriesEntry {
  return {
    if_index: 1,
    if_name: 'Gi1/0/1',
    if_speed_mbps: 1000,
    sampled_at: '2026-01-01 00:00:00',
    in_rate_bps: 0,
    out_rate_bps: 0,
    utilization_pct: 0,
    ...over,
  };
}

const BUCKETED: InterfaceTimeSeriesResult = {
  bucket_seconds: 7200,
  data: [
    point({ if_index: 1, sampled_at: '2026-01-01 00:00:00', in_rate_bps: 1000, out_rate_bps: 500 }),
    point({ if_index: 1, sampled_at: '2026-01-30 22:00:00', in_rate_bps: 2000, out_rate_bps: 500 }),
    point({ if_index: 2, if_name: 'Gi1/0/2', sampled_at: '2026-01-01 00:00:00', in_rate_bps: 9_000_000 }),
    point({ if_index: 2, if_name: 'Gi1/0/2', sampled_at: '2026-01-30 22:00:00', in_rate_bps: 1 }),
  ],
  latest: [
    point({ if_index: 1, sampled_at: '2026-01-30 23:55:00', in_rate_bps: 4_500_000, utilization_pct: 0.5 }),
    point({ if_index: 2, if_name: 'Gi1/0/2', sampled_at: '2026-01-30 23:55:00', in_rate_bps: 2500, utilization_pct: 7 }),
  ],
};

function render(ifData: InterfaceTimeSeriesResult): string {
  return renderToStaticMarkup(<InterfaceTab ifData={ifData} latestPoll={null} />);
}

// Invented device: two access ports, an uplink, a port-channel and a VLAN.
const POLL: MonitoringPoll = {
  hostname: 'sw-lab-01.example.com',
  if_details: [
    { if_index: 1, name: 'Gi1/0/1', status: 'up', speed_mbps: 1000 },
    { if_index: 2, name: 'Gi1/0/2', status: 'down', speed_mbps: 1000 },
    { if_index: 3, name: 'Te1/1/1', status: 'down', speed_mbps: 10000 },
    { if_index: 4, name: 'Po1', status: 'up', speed_mbps: 20000 },
    { if_index: 5, name: 'Vlan10', status: 'up', speed_mbps: 1000 },
  ],
};

const CRITICAL: CriticalInterfaces = {
  host_id: 7,
  auto_links: true,
  interfaces: [
    { if_name: 'Te1/1/1', source: 'manual' },
    { if_name: 'Gi1/0/2', source: 'link' },
    { if_name: 'Te1/1/9', source: 'manual' },
  ],
};

const renderDevice = () =>
  renderToStaticMarkup(<InterfaceTab ifData={{ data: [] }} latestPoll={POLL} hostId={7} />);

/** The recorded button with this aria-label. */
function button(label: string): ButtonProps {
  const found = state.buttons.find((b) => b['aria-label'] === label);
  if (!found) throw new Error(`no button ${label}`);
  return found;
}

const click = (label: string) => (button(label).onClick as () => void)();

beforeEach(() => {
  state.critical = CRITICAL;
  state.choices = null;
  state.criticalError = null;
  state.role = 'admin';
  state.featureAccess = [];
  state.hostWritable = true;
  state.pendingKey = null;
  state.buttons = [];
  state.chartProps = [];
  state.slots = null;
  state.slotAt = 0;
  state.searchInput = null;
  state.headers = [];
  state.fields.clear();
  state.toggles.clear();
  state.saveChoice.mockReset();
  state.mutateAsync.mockReset();
  state.mutateAsync.mockResolvedValue(CRITICAL);
  state.alert.mockReset();
});

describe('InterfaceTab', () => {
  it('shows current rates from the newest raw sample, not the last bucket average', () => {
    const html = render(BUCKETED);
    expect(html).toContain('4.50 Mbps');
    expect(html).toContain('2.5 Kbps');
    expect(html).not.toContain('2.0 Kbps');
  });

  it('orders traffic charts by peak activity across the whole series', () => {
    const html = render(BUCKETED);
    const charts = html.slice(html.indexOf('Traffic Charts'));
    expect(charts.indexOf('Gi1/0/2')).toBeGreaterThan(-1);
    expect(charts.indexOf('Gi1/0/2')).toBeLessThan(charts.indexOf('Gi1/0/1'));
  });

  // 90d, 365d and custom dates in the past: the server sends no newest samples.
  it.each([
    ['90d', 21600, '6-hour'],
    ['365d', 86400, '24-hour'],
    ['past dates', 300, '5-minute'],
  ])('shows the last average of the range, labelled, when `latest` is empty (%s)', (_range, bucket_seconds, label) => {
    const data = [
      point({ sampled_at: '2026-01-01 00:00:00', in_rate_bps: 1000 }),
      point({ sampled_at: '2026-01-02 00:00:00', in_rate_bps: 3_000_000, out_rate_bps: 7000, utilization_pct: 12.5 }),
      point({ if_index: 99, if_name: 'Gi9/0/99', in_rate_bps: 8_000_000 }),
    ];
    const html = renderToStaticMarkup(<InterfaceTab ifData={{ bucket_seconds, data, latest: [] }} latestPoll={POLL} />);
    expect(html).toContain('3.00 Mbps');
    expect(html).toContain('7.0 Kbps');
    expect(html).toContain('12.5%');
    expect(html).toContain('Top Interfaces by Utilization');
    expect(html).toContain(`last ${label} average in this time range, not current rates`);
    // Removed since: charted, but not listed as an interface of the device.
    expect(html).toContain('5 Interfaces');

    const unpolled = render({ bucket_seconds, data, latest: [] });
    expect(unpolled).toContain('2 Interfaces');
    expect(unpolled).toContain('3.00 Mbps');
  });

  it('names each traffic chart download after its interface', () => {
    render(BUCKETED);
    const names = state.chartProps.map((p) => p.downloadName);
    expect(names).toContain('Traffic Gi1/0/1');
    expect(names).toContain('Traffic Gi1/0/2');
  });

  it('does not label the newest samples as averages', () => {
    expect(render(BUCKETED)).not.toContain('not current rates');
  });

  it('falls back to the last ordered row per interface without `latest`', () => {
    const html = render({ data: BUCKETED.data });
    expect(html).toContain('2.0 Kbps');
    expect(html).toContain('1 bps');
  });

  it('reads interfaces from if_details sent as JSON text', () => {
    const poll: MonitoringPoll = { hostname: 'sw-lab-02.example.com', if_details: JSON.stringify(POLL.if_details) };
    const html = renderToStaticMarkup(<InterfaceTab ifData={{ data: [] }} latestPoll={poll} />);
    expect(html).toContain('Gi1/0/1');
    expect(html).toContain('Vlan10');
  });

  it('shows no interfaces, rather than failing, when if_details is not a list', () => {
    for (const if_details of ['{"Gi1/0/1": "up"}', 'not json', { name: 'Gi1/0/1' }]) {
      const poll = { hostname: 'sw-lab-02.example.com', if_details } as unknown as MonitoringPoll;
      const html = renderToStaticMarkup(<InterfaceTab ifData={{ data: [] }} latestPoll={poll} />);
      expect(html).not.toContain('Gi1/0/1');
    }
  });

  it('has no critical column without a host', () => {
    expect(render(BUCKETED)).not.toContain('<th>Critical</th>');
  });
});

describe('InterfaceTab trend', () => {
  it('draws a trend for an interface with history and a dash for one without, from the samples already loaded', () => {
    const html = render({
      bucket_seconds: 0,
      data: [
        point({ if_index: 1, sampled_at: '2026-01-01 00:00:00', in_rate_bps: 1000 }),
        point({ if_index: 1, sampled_at: '2026-01-01 01:00:00', in_rate_bps: 2000 }),
        point({ if_index: 2, if_name: 'Gi1/0/2', sampled_at: '2026-01-01 00:00:00', in_rate_bps: 5 }),
      ],
      latest: BUCKETED.latest,
    });
    expect(html).toContain('<th>Trend</th>');
    expect(html.match(/aria-label="Traffic trend:/g)).toHaveLength(1);
    expect(html).toContain('No traffic history in this range');
  });
});

describe('InterfaceTab compare with previous', () => {
  const window = { start: new Date('2026-01-03T00:00:00Z'), end: new Date('2026-01-04T00:00:00Z'), shiftMs: 86_400_000 };

  it('says under each traffic chart whether that interface has samples in the period before', () => {
    const data = [point({ if_index: 1, if_name: 'Gi1/0/1' }), point({ if_index: 2, if_name: 'Gi1/0/2' })];
    const previous = { error: null, data: { ...window, result: { data: [point({ if_index: 1, if_name: 'Gi1/0/1' })] } } };
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <InterfaceTab ifData={{ data }} previous={previous} latestPoll={null} />
      </MemoryRouter>,
    );
    expect(html.match(/Dashed: the period before, /g)).toHaveLength(1);
    expect(html.match(/No samples in the period before, /g)).toHaveLength(1);
  });
});

describe('InterfaceTab critical interfaces', () => {
  it('adds a Critical column to the physical and port-channel tables, not to VLANs', () => {
    const html = renderDevice();
    // Physical and Port-Channel tables.
    expect(html.match(/<th>Critical<\/th>/g)).toHaveLength(2);
    expect(state.buttons.map((b) => b['aria-label'])).not.toContain('Mark Vlan10 as critical');
    expect(state.buttons.map((b) => b['aria-label'])).toContain('Mark Po1 as critical');
  });

  it('makes a down critical interface stand out in text, not colour only', () => {
    const html = renderDevice();
    expect(html).toContain('<span class="badge badge-danger">2 Critical Down</span>');
    expect(html).toContain('<span class="badge badge-danger">Critical, down</span>');
  });

  it('marks an interface by sending the whole manual list', async () => {
    renderDevice();
    click('Mark Gi1/0/1 as critical');
    await vi.waitFor(() => expect(state.mutateAsync).toHaveBeenCalledTimes(1));
    expect(state.mutateAsync).toHaveBeenCalledWith({ hostId: 7, ifNames: ['Te1/1/1', 'Te1/1/9', 'Gi1/0/1'] });
  });

  it('unmarks an interface', async () => {
    renderDevice();
    click('Unmark Te1/1/1 as critical');
    await vi.waitFor(() => expect(state.mutateAsync).toHaveBeenCalledTimes(1));
    expect(state.mutateAsync).toHaveBeenCalledWith({ hostId: 7, ifNames: ['Te1/1/9'] });
  });

  it('shows a linked interface as critical with the reason, and no control', () => {
    const html = renderDevice();
    expect(state.buttons.some((b) => String(b['aria-label']).includes('Gi1/0/2'))).toBe(false);
    const escaped = LINK_CRITICAL_REASON.replace(/"/g, '&quot;').replace(/>/g, '&gt;');
    expect(html).toContain(`title="${escaped}" aria-label="Gi1/0/2: ${escaped}"`);
    expect(html).toContain('>Linked</span>');
  });

  it('keeps a critical name without a table row, with a way to unmark it', async () => {
    const html = renderDevice();
    expect(html).toContain('Other critical interfaces');
    expect(html).toContain('<strong style="overflow-wrap:anywhere">Te1/1/9</strong>');
    click('Unmark Te1/1/9 as critical');
    await vi.waitFor(() => expect(state.mutateAsync).toHaveBeenCalledTimes(1));
    expect(state.mutateAsync).toHaveBeenCalledWith({ hostId: 7, ifNames: ['Te1/1/1'] });
  });

  it('shows the state read only to a user who may not change monitoring', () => {
    state.role = 'viewer';
    state.featureAccess = ['monitoring.read'];
    const html = renderDevice();
    expect(state.buttons).toHaveLength(0);
    expect(html).toContain('You can view critical interfaces of this device but not change them.');
    expect(html).toContain('<span class="badge badge-danger">Critical, down</span>');
    expect(html).toContain('Te1/1/9');
  });

  it('shows the state read only on a device outside the writable groups', () => {
    state.hostWritable = false;
    renderDevice();
    expect(state.buttons).toHaveLength(0);
  });

  it('lets a monitoring writer change it', () => {
    state.role = 'operator';
    state.featureAccess = ['monitoring.write'];
    renderDevice();
    expect(state.buttons.length).toBeGreaterThan(0);
  });

  it('shows a refused save in an error dialog', async () => {
    state.mutateAsync.mockRejectedValue(new ApiError(403, null, 'Not allowed to change this host'));
    renderDevice();
    click('Mark Gi1/0/1 as critical');
    await vi.waitFor(() => expect(state.alert).toHaveBeenCalledTimes(1));
    expect(state.alert.mock.calls[0][0]).toMatchObject({
      variant: 'error',
      message: 'Could not mark Gi1/0/1: Not allowed to change this host',
    });
  });

  it('shows the saving control busy and holds the others', () => {
    state.pendingKey = 'Gi1/0/1';
    const html = renderDevice();
    expect(html).toContain('disabled="" aria-label="Mark Gi1/0/1 as critical" aria-busy="true">Saving…');
    expect(button('Mark Po1 as critical').disabled).toBe(true);
  });

  it('says when the critical interfaces could not be loaded', () => {
    state.critical = null;
    state.criticalError = new Error('Server unavailable');
    const html = renderDevice();
    expect(html).toContain('Failed to load critical interfaces');
    expect(html).not.toContain('<th>Critical</th>');
  });
});

describe('InterfaceTab ports that count when down', () => {
  const ports: CriticalInterfaces['ports'] = [
    { if_name: 'Gi1/0/1', counts: false, reason: 'unknown', neighbor: '' },
    { if_name: 'Po1', counts: true, reason: 'port_channel', neighbor: '' },
  ];

  it('says for each port whether it counts, and which are not classified', () => {
    state.critical = { ...CRITICAL, ports };
    const html = renderDevice();
    expect(html).toContain('<th>Counts when down</th>');
    expect(html).toContain('No: not classified');
    expect(html).toContain('Yes: port-channel');
  });

  it('has no such column with the other choices', () => {
    expect(renderDevice()).not.toContain('Counts when down');
  });

  it('lists the ports of a switch without an interface table', () => {
    state.critical = { ...CRITICAL, ports: [{ if_name: '24', counts: true, reason: 'network', neighbor: 'core-a' }] };
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <InterfaceTab ifData={{ data: [] }} latestPoll={null} hostId={7} />
      </MemoryRouter>,
    );
    expect(html).toContain('Switch Ports (1)');
    expect(html).toContain('Yes: links to core-a');
  });
});

describe('InterfaceTab row detail links', () => {
  it('makes each name a link to its detail and marks the open one', () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <InterfaceTab ifData={{ data: [] }} latestPoll={POLL} hostId={7} linkFor={(n) => `/x?if=${n}`} selected="Gi1/0/1" />
      </MemoryRouter>,
    );
    expect(html).toContain('title="Open the detail of Gi1/0/1" href="/x?if=Gi1/0/1" data-discover="true"><strong>Gi1/0/1</strong></a>');
    expect(html).toContain('href="/x?if=Po1"');
    expect(html).toMatch(/<tr aria-current="true"[^>]*><td><a [^>]*href="\/x\?if=Gi1\/0\/1"/);
  });

  it('shows plain names without links', () => {
    expect(renderDevice()).not.toContain('Open the detail of');
  });
});

describe('InterfaceTab polling choices', () => {
  const CHOICES: InterfaceChoices = {
    host_id: 7,
    type_names: { '6': 'ethernetCsmacd', '24': 'softwareLoopback' },
    interfaces: [
      {
        if_index: 1,
        name: 'Gi1/0/1',
        alias: 'uplink to core',
        if_type: 6,
        if_type_name: 'ethernetCsmacd',
        status: 'up',
        speed_mbps: 1000,
        monitored: true,
        skip_reason: '',
        rule_reason: '',
        setting_monitored: null,
        in_bandwidth_mbps: 100,
        out_bandwidth_mbps: null,
      },
      {
        if_index: 9,
        name: 'Loopback0',
        alias: '',
        if_type: 24,
        if_type_name: 'softwareLoopback',
        status: 'up',
        speed_mbps: 0,
        monitored: false,
        skip_reason: 'type',
        rule_reason: '',
        setting_monitored: null,
        in_bandwidth_mbps: null,
        out_bandwidth_mbps: null,
      },
    ],
  };

  it('shows each interface description in its own column and the type under its name', () => {
    state.choices = CHOICES;
    const poll: MonitoringPoll = {
      if_details: [{ if_index: 1, name: 'Gi1/0/1', status: 'up', speed_mbps: 1000, alias: 'uplink to core', if_type: 6 }],
    };
    const html = renderToStaticMarkup(<InterfaceTab ifData={{ data: [] }} latestPoll={poll} hostId={7} />);
    expect(html).toContain('ethernetCsmacd (6)');
    expect(html).toContain('<td>uplink to core</td>');
    expect(html).toContain('aria-label="Search interfaces"');
    expect(html).toContain('aria-sort="ascending"');
  });

  it('tells an empty description from one that was not read', () => {
    const port = (if_index: number) => ({ if_index, name: `Gi1/0/${if_index}`, status: 'up', speed_mbps: 1000 });
    const cells = (rows: NonNullable<Exclude<MonitoringPoll['if_details'], string>>) => {
      const html = renderToStaticMarkup(
        <InterfaceTab ifData={{ data: [] }} latestPoll={{ if_details: rows }} hostId={7} />,
      );
      expect(html).toContain('>Description');
      return [html.split('>No description<').length - 1, html.split('>Not read<').length - 1];
    };
    expect(cells([{ ...port(1), alias: 'uplink to core', alias_read: true }])).toEqual([0, 0]);
    expect(cells([{ ...port(2), alias: '', alias_read: true }])).toEqual([1, 0]);
    expect(cells([{ ...port(3), alias: '', alias_read: false }])).toEqual([0, 1]);
    // A poll stored before the description was marked as read, or with none.
    expect(cells([{ ...port(4), alias: '' }, port(5)])).toEqual([0, 2]);
  });

  // The newest sample of an interface the poll now leaves out, still inside the range.
  const STALE: InterfaceTimeSeriesResult = {
    data: [],
    latest: [point({ if_index: 9, if_name: 'Loopback0', in_rate_bps: 4_500_000, utilization_pct: 61 })],
  };
  const GONE = {
    ...CHOICES.interfaces[1],
    if_index: null,
    name: 'Gi1/0/48',
    if_type: null,
    if_type_name: null,
    status: '',
    speed_mbps: null,
    monitored: null,
    skip_reason: '' as const,
    rule_reason: '',
    setting_monitored: false,
  };
  const ONE_PORT: MonitoringPoll = { if_details: [{ if_index: 1, name: 'Gi1/0/1', status: 'up', speed_mbps: 1000 }] };
  const renderChoices = () => {
    state.slotAt = 0;
    state.buttons = [];
    return renderToStaticMarkup(<InterfaceTab ifData={STALE} latestPoll={ONE_PORT} hostId={7} />);
  };
  const rowsNamed = (html: string, name: string) => html.split(`<strong>${name}</strong>`).length - 1;
  const type = (label: string, value: string) => state.fields.get(label)!({ target: { value } });

  it('lists each interface once, the left out and unreported ones marked and without figures', () => {
    state.choices = { ...CHOICES, interfaces: [...CHOICES.interfaces, GONE] };
    const html = renderChoices();
    for (const name of ['Gi1/0/1', 'Loopback0', 'Gi1/0/48']) expect(rowsNamed(html, name)).toBe(1);
    expect(html).not.toContain('Polling choices');
    expect(html).toContain('>Left out by type rule</span>');
    expect(html).toContain('>Not reported now</span>');
    expect(html).toContain('softwareLoopback (24)');
    expect(html).not.toContain('4.50 Mbps</td>');
    expect(html).not.toContain('61.0%');
    expect(html).toContain('>1 Up</span>');
    expect(html).not.toContain('Down</span>');
    expect(html).toContain('>1 Left out</span>');
    expect(html).toContain('>1 Not reported</span>');
  });

  it('turns a left out interface back on from its row', () => {
    state.choices = CHOICES;
    state.slots = [];
    renderChoices();
    expect(state.buttons.some((b) => b['aria-label'] === 'Save Loopback0')).toBe(false);
    type('Monitored: Loopback0', 'always');
    renderChoices();
    click('Save Loopback0');
    expect(state.saveChoice).toHaveBeenCalledWith({
      hostId: 7,
      choice: { if_name: 'Loopback0', monitored: true, in_bandwidth_mbps: null, out_bandwidth_mbps: null },
    });
  });

  it('saves a bandwidth from its row, keeping the stored choice and the other direction', () => {
    state.choices = CHOICES;
    state.slots = [];
    expect(renderChoices()).not.toContain('Bandwidth out, Mbit/s: Gi1/0/1');
    state.toggles.get('Bandwidth of Gi1/0/1')!();
    expect(renderChoices()).toContain('value="100"');
    type('Bandwidth out, Mbit/s: Gi1/0/1', '20');
    renderChoices();
    click('Save Gi1/0/1');
    expect(state.saveChoice).toHaveBeenCalledWith({
      hostId: 7,
      choice: { if_name: 'Gi1/0/1', monitored: null, in_bandwidth_mbps: 100, out_bandwidth_mbps: 20 },
    });
  });

  const settle = () => new Promise((resolve) => setTimeout(resolve));
  const tick = (label: string) => state.fields.get(label)!({ target: { checked: true } } as never);
  /** The last recorded button with this text, for those without a label of their own. */
  const press = (text: string) => {
    const found = state.buttons.filter((b) => [b.children].flat().join('') === text).at(-1);
    if (!found) throw new Error(`no button ${text}`);
    (found.onClick as () => void)();
  };
  const UNDO = [{ host_id: 7, if_name: 'Gi1/0/1' }];
  const startMute = (choices: InterfaceChoices = CHOICES) => {
    state.choices = choices;
    state.slots = [];
    state.setMany.mockReset().mockResolvedValue({ changed: 1, skipped: 0, undo: UNDO });
    state.undoMany.mockReset().mockResolvedValue({ restored: 1, left: 0 });
    return renderChoices();
  };
  const sentFor = (...names: string[]) => names.map((if_name) => ({ host_id: 7, if_name }));

  it('mutes one interface in one click and undoes it', async () => {
    startMute();
    expect(button('Mute Gi1/0/1').title).toContain('Applies from the next poll');
    click('Mute Gi1/0/1');
    await settle();
    expect(state.setMany).toHaveBeenCalledWith({ action: 'never', interfaces: sentFor('Gi1/0/1') });
    expect(state.saveChoice).not.toHaveBeenCalled();
    expect(renderChoices()).toContain('Gi1/0/1 muted. Applies from the next poll.');
    press('Undo');
    await settle();
    expect(state.undoMany).toHaveBeenCalledWith(UNDO);
    expect(renderChoices()).toContain('1 interface put back.');
  });

  it('mutes several ticked interfaces in one action', async () => {
    startMute();
    tick('Select Gi1/0/1');
    renderChoices();
    tick('Select Loopback0');
    renderChoices();
    press('Mute 2');
    await settle();
    expect(state.setMany).toHaveBeenCalledTimes(1);
    expect(state.setMany).toHaveBeenCalledWith({ action: 'never', interfaces: sentFor('Gi1/0/1', 'Loopback0') });
  });

  it('says which rule still leaves an unmuted interface out and offers Always', async () => {
    const muted = { ...CHOICES.interfaces[1], skip_reason: 'setting' as const, rule_reason: 'type' as const, setting_monitored: false };
    startMute({ ...CHOICES, interfaces: [CHOICES.interfaces[0], muted] });
    click('Unmute Loopback0');
    await settle();
    expect(state.setMany).toHaveBeenCalledWith({ action: 'rules', interfaces: sentFor('Loopback0') });
    expect(renderChoices()).toContain('Still left out: Loopback0 (by the type rule).');
    press('Set to Always');
    await settle();
    expect(state.setMany).toHaveBeenLastCalledWith({ action: 'always', interfaces: sentFor('Loopback0') });
  });

  it('has no mute controls for a user who may not change this device', () => {
    state.choices = CHOICES;
    state.hostWritable = false;
    const html = renderChoices();
    expect(html).not.toContain('type="checkbox"');
    expect(html).not.toContain('Mute');
  });

  it('shows the state without controls to a user without Modify', () => {
    state.choices = CHOICES;
    state.role = 'user';
    const html = renderChoices();
    expect(html).toContain('By rules');
    expect(html).toContain('Bandwidth in 100 / out - Mbit/s');
    expect(html).toContain('>Left out by type rule</span>');
    expect(html).not.toContain('<select');
    expect(html).not.toContain('aria-label="Bandwidth of');
    expect(html).not.toContain('type="checkbox"');
    expect(html).not.toContain('Mute');
  });
});

describe('InterfaceTab search and sort in the rendered tab', () => {
  // Which of the two access ports comes first in the physical table.
  const firstPort = (html: string) => {
    const table = html.slice(html.indexOf('<table'));
    return table.indexOf('Gi1/0/1') < table.indexOf('Gi1/0/2') ? 'Gi1/0/1' : 'Gi1/0/2';
  };
  const renderKept = () => {
    state.slotAt = 0;
    state.buttons = [];
    state.headers = [];
    return renderDevice();
  };

  it('narrows the tables to what is typed in the search box and says when nothing matches', () => {
    state.slots = [];
    const first = renderKept();
    expect(first).toContain('Gi1/0/2');
    state.searchInput!.onChange({ target: { value: 'Te1/1' } });
    const narrowed = renderKept();
    expect(narrowed).toContain('Te1/1/1');
    expect(narrowed).not.toContain('Gi1/0/2');
    expect(narrowed).toContain('value="Te1/1"');
    state.searchInput!.onChange({ target: { value: 'zzz' } });
    expect(renderKept()).toContain('No interface matches &quot;zzz&quot;.');
  });

  it('reorders the rows when a column header is clicked, and flips on the second click', () => {
    state.slots = [];
    const first = renderKept();
    expect(first).toContain('aria-sort="ascending"');
    expect(firstPort(first)).toBe('Gi1/0/1');
    // Name is already the sort key, so a second click on it reverses the order.
    const clickHeader = (column: string) => state.headers.find((h) => h.column === column)!.onSort(column);
    clickHeader('name');
    const nameDesc = renderKept();
    expect(nameDesc).toContain('aria-sort="descending"');
    expect(firstPort(nameDesc)).toBe('Gi1/0/2');
    // A different column: it becomes the sorted one, ascending first.
    clickHeader('status');
    const byStatus = renderKept();
    expect(byStatus).toMatch(/<th aria-sort="ascending"[^>]*><button[^>]*>Status/);
    expect(byStatus).toMatch(/<th aria-sort="none"[^>]*><button[^>]*>Name/);
  });
});
