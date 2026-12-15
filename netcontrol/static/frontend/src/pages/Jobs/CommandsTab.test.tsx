// Delegator > Show Commands: the run list, a run's output, a comparison and
// the helpers behind them. Rendered without a DOM; the API hooks are mocked
// with invented data.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CommandCatalog, CommandRun, CompareRow } from '@/api/commandRuns';
import type { InventoryGroupFull } from '@/api/inventory';

import { compareByHost, platformsOf, runCounts, runTarget, runTargetBody, typedCommands } from './commandRuns';
import { OutputBlock } from './CommandRunView';
import { CommandsTab } from './CommandsTab';
import { RunCommandsModal } from './RunCommandsModal';

const { query, state } = vi.hoisted(() => ({
  query: (data: unknown) => ({ isError: false, isPending: false, data, error: null, refetch: () => {} }),
  state: { runs: [] as unknown[], auth: {} as Record<string, unknown>, startError: null as Error | null },
}));

const CATALOG: CommandCatalog = {
  sets: [{ key: 'interfaces', label: 'Interfaces' }],
  platforms: [
    { label: 'Cisco IOS-XE', device_types: ['cisco_xe'], allowed: ['show version', 'show ip route'], sets: {} },
    { label: 'Juniper Junos', device_types: ['juniper_junos'], allowed: ['show route'], sets: {} },
  ],
};
const RUN: CommandRun = {
  id: 7,
  name: 'Before upgrade',
  group_id: 4,
  group_name: 'Edge',
  sets: ['interfaces'],
  commands: ['show version'],
  created_by: 'operator-a',
  created_at: '2026-12-14 08:00:00',
  finished_at: '2026-12-14 08:01:00',
  status: 'partial',
  hosts_total: 3,
  hosts_ok: 1,
  hosts_partial: 1,
  hosts_failed: 0,
  hosts_skipped: 1,
};
const HOSTS = [
  {
    id: 1, host_id: 1, hostname: 'edge-a', ip_address: '192.0.2.1', device_type: 'cisco_xe', status: 'success',
    error: '', started_at: '2026-12-14 08:00:00', finished_at: '2026-12-14 08:01:00',
  },
  {
    id: 2, host_id: 2, hostname: 'ups-a', ip_address: '192.0.2.2', device_type: 'apc_ups', status: 'skipped',
    error: 'This device type has no command line', started_at: null, finished_at: null,
  },
];
const GROUPS = [
  { id: 4, name: 'Edge', hosts: [{ id: 1, device_type: 'cisco_xe' }, { id: 2, device_type: 'cisco_xe' }] },
  { id: 5, name: 'Core', hosts: [{ id: 3, device_type: 'juniper_junos' }] },
] as unknown as InventoryGroupFull[];
const ROWS: CompareRow[] = [
  { host_id: 1, hostname: 'edge-a', command: 'show version', result: 'same' },
  { host_id: 2, hostname: 'edge-b', command: 'show version', result: 'changed' },
];

vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog"><h3>{title}</h3>{children}{footer}</div>
  ),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/jobs', () => ({ useJobCredentials: () => query([{ id: 9, name: 'lab login' }]) }));
vi.mock('@/api/inventory', () => ({ useInventoryGroupsFull: () => query(GROUPS) }));
vi.mock('@/api/commandRuns', () => ({
  COMMAND_RUN_PAGE: 50,
  useCommandCatalog: () => query(CATALOG),
  useCommandRuns: () => query(state.runs),
  useCommandRun: () => query({ ...RUN, hosts: HOSTS }),
  useCompareCommandRuns: () => query({ base: RUN, other: { ...RUN, id: 8, name: '' }, rows: ROWS }),
  useStartCommandRun: () => ({ mutate: () => {}, isPending: false, error: state.startError }),
}));

const render = (path = '/show-commands') =>
  renderToStaticMarkup(<MemoryRouter initialEntries={[path]}><CommandsTab /></MemoryRouter>);

beforeEach(() => {
  state.runs = [RUN];
  state.auth = { role: 'admin' };
  state.startError = null;
});

describe('Show Commands tab', () => {
  it('lists a run with its target, commands and device counts', () => {
    const html = render();
    expect(html).toContain('Before upgrade');
    expect(html).toContain('Edge (3 devices)');
    expect(html).toContain('Interfaces, show version');
    expect(html).toContain('1 ok, 1 partly read, 1 skipped');
    expect(html).toMatch(/disabled=""[^>]*>Compare Runs/);
  });

  it('offers a run only to a user who may start one', () => {
    expect(render()).toContain('+ Run Commands');
    state.auth = { role: 'user', feature_access: ['jobs'] };
    expect(render()).not.toContain('+ Run Commands');
  });

  it('says when nothing has been run', () => {
    state.runs = [];
    expect(render()).toContain('No commands have been run yet');
  });

  it('opens a run from its link, with output only for devices that were read', () => {
    const html = render('/show-commands?run=7');
    expect(html).toContain('edge-a');
    expect(html).toContain('This device type has no command line');
    expect(html.match(/View Output/g)).toHaveLength(1);
  });

  it('opens a comparison from its link', () => {
    const html = render('/show-commands?run=7&compare=8');
    expect(html).toContain('Output changed on 1 device');
    expect(html).toContain('to Run #8');
    expect(html.match(/View Differences/g)).toHaveLength(1);
    expect(html.indexOf('edge-b')).toBeLessThan(html.indexOf('edge-a'));
  });
});

describe('Run Show Commands dialog', () => {
  it('shows the sets, the allow list and why a run was refused', () => {
    state.startError = new Error("Not on the allow list of any chosen device: 'reload'");
    const html = renderToStaticMarkup(<RunCommandsModal onClose={() => {}} onStarted={() => {}} />);
    expect(html).toContain('Interfaces');
    expect(html).toContain('show version, show ip route');
    expect(html).toContain('Not on the allow list of any chosen device');
  });
});

describe('OutputBlock', () => {
  it('tells an empty answer, a failure and a command not sent apart', () => {
    const base = { command: 'show vlan', output: '', error: '', truncated: false };
    expect(renderToStaticMarkup(<OutputBlock output={{ ...base, status: 'ok' }} />)).toContain('printed nothing');
    expect(renderToStaticMarkup(<OutputBlock output={{ ...base, status: 'failed', error: 'late' }} />)).toContain('Failed');
    expect(renderToStaticMarkup(<OutputBlock output={{ ...base, status: 'not_allowed' }} />)).toContain('Not sent');
  });
});

describe('command run helpers', () => {
  it('names the target of a run', () => {
    expect(runTarget({ group_name: null, hosts_total: 1 })).toBe('1 device');
    expect(runCounts({ hosts_ok: 0, hosts_partial: 0, hosts_failed: 2, hosts_skipped: 0 })).toBe('2 failed');
  });

  it('sends the group when exactly one whole group is picked', () => {
    expect(runTargetBody(GROUPS, new Set([1, 2]))).toEqual({ group_id: 4 });
    expect(runTargetBody(GROUPS, new Set([1]))).toEqual({ host_ids: [1] });
    expect(runTargetBody(GROUPS, new Set([1, 2, 3]))).toEqual({ host_ids: [1, 2, 3] });
  });

  it('reads one command per line', () => {
    expect(typedCommands(' show version \n\n\tshow vlan\n')).toEqual(['show version', 'show vlan']);
  });

  it('cuts the allow list to the picked devices', () => {
    expect(platformsOf(CATALOG, GROUPS, new Set([3])).map((p) => p.label)).toEqual(['Juniper Junos']);
    expect(platformsOf(CATALOG, GROUPS, new Set())).toHaveLength(2);
  });

  it('puts changed devices first', () => {
    expect(compareByHost(ROWS).map((h) => [h.hostname, h.changed])).toEqual([['edge-b', 1], ['edge-a', 0]]);
  });
});
