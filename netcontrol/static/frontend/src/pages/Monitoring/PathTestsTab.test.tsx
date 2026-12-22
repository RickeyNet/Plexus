import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { PathHop, PathTest, PathTestRun } from '@/api/serviceMonitoring';

import { PathTestDetailModal } from './PathTestDetailModal';
import { PathTestFormModal } from './PathTestFormModal';
import { PathTestsTab } from './PathTestsTab';

const state = vi.hoisted(() => ({
  auth: { role: 'admin', feature_access: [] as string[] } as Record<string, unknown>,
  list: null as unknown,
  runs: null as unknown,
  pollers: [] as { id: number; name: string; enabled: boolean }[],
}));

const query = (data: unknown) => ({
  isError: false,
  isPending: data == null,
  isFetching: false,
  data: data ?? undefined,
  error: null,
  refetch: () => {},
});
const mutation = () => ({ isPending: false, mutate: vi.fn(), mutateAsync: async () => ({}), reset: () => {} });

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children, footer }: { isOpen: boolean; title?: string; children: ReactNode; footer?: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}{footer}</div> : null,
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/remotePollers', () => ({ usePollerChoices: () => ({ data: state.pollers }) }));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useHostOptions: () => query([]),
}));
vi.mock('@/api/serviceMonitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/serviceMonitoring')>()),
  usePathTests: () => query(state.list),
  usePathTestRuns: () => query(state.runs),
  useCreatePathTest: () => mutation(),
  useUpdatePathTest: () => mutation(),
  useDeletePathTest: () => mutation(),
  useRunPathTest: () => mutation(),
}));

const hop = (ttl: number, address: string | null, host?: { id: number; name: string }): PathHop => ({
  ttl,
  address,
  host_id: host?.id ?? null,
  hostname: host?.name ?? null,
  rtt_ms: address ? ttl * 1.2 : null,
  loss_pct: address ? 0 : 100,
});

// Invented path tests in the shape of GET /api/monitoring/path-tests.
function pathTest(over: Partial<PathTest>): PathTest {
  return {
    id: 1,
    name: 'To data centre edge',
    target: '198.51.100.10',
    host_id: null,
    hostname: null,
    protocol: 'icmp',
    port: null,
    max_hops: 30,
    interval_seconds: 900,
    enabled: true,
    alert_on_change: true,
    latency_warn_ms: null,
    failures_to_alert: 2,
    status: 'reached',
    status_since: '2026-11-30T08:00:00Z',
    last_run_at: '2026-11-30T10:00:00Z',
    last_rtt_ms: 12.4,
    last_hop_count: 3,
    last_error: '',
    last_changed_at: null,
    hops: [hop(1, '192.0.2.1', { id: 12, name: 'core-sw-1' }), hop(2, null), hop(3, '198.51.100.10')],
    created_by: 'admin',
    created_at: '2026-11-30T07:00:00Z',
    updated_at: '2026-11-30T07:00:00Z',
    ...over,
  };
}

const list = (supported = true) => ({
  path_tests: [
    pathTest({ id: 1, name: 'A reached' }),
    pathTest({ id: 2, name: 'B unreached', status: 'unreached', protocol: 'udp', port: 33434, last_changed_at: '2026-11-30T09:00:00Z' }),
    pathTest({ id: 3, name: 'C never run', status: 'unknown', last_run_at: null, last_rtt_ms: null, last_hop_count: null, hops: [] }),
  ],
  supported,
  unsupported_reason: supported ? '' : 'No traceroute program was found.',
});

const inRouter = (node: ReactNode, url = '/monitoring/services/path-tests') =>
  renderToStaticMarkup(<MemoryRouter initialEntries={[url]}>{node}</MemoryRouter>);

describe('PathTestsTab', () => {
  beforeEach(() => {
    state.auth = { role: 'admin', feature_access: [] };
    state.list = { path_tests: [], supported: true, unsupported_reason: '' };
    state.pollers = [];
  });

  it('names the remote poller a test runs from and offers no Run now for it', () => {
    state.list = { path_tests: [pathTest({ poller_id: 3, poller_name: 'clinic-poller' })], supported: true, unsupported_reason: '' };
    const html = inRouter(<PathTestsTab />);
    expect(html).toContain('From clinic-poller');
    expect(html).not.toContain('Run now');
  });

  it('shows the empty state and the add button for an admin', () => {
    const html = inRouter(<PathTestsTab />);
    expect(html).toContain('No path tests defined');
    expect(html).toContain('+ Add path test');
    expect(html).not.toContain('cannot run on this server');
  });

  it('lists unreached tests first, with the protocol, hops and last path change', () => {
    state.list = list();
    const html = inRouter(<PathTestsTab />);
    expect(html.indexOf('B unreached')).toBeLessThan(html.indexOf('C never run'));
    expect(html.indexOf('C never run')).toBeLessThan(html.indexOf('A reached'));
    expect(html).toContain('UDP 33434');
    expect(html).toContain('12.4 ms');
    expect(html).toContain('>Never<');
    expect(html).toContain('Run now');
    expect(html).toContain('Delete path test A reached');
  });

  it('says why path tests cannot run when the server has no traceroute', () => {
    state.list = list(false);
    const html = inRouter(<PathTestsTab />);
    expect(html).toContain('Path tests cannot run on this server');
    expect(html).toContain('No traceroute program was found.');
    expect(html).toContain('A reached');
  });

  it('says why a test is flagged and links its inventory device in the row', () => {
    state.list = {
      path_tests: [
        pathTest({ id: 4, name: 'D branch', host_id: 7, hostname: 'branch-rtr-1', status: 'error', last_error: 'traceroute timed out' }),
        pathTest({ id: 5, name: 'E unreached', status: 'unreached', hops: [hop(1, '192.0.2.1', { id: 12, name: 'core-sw-1' }), hop(2, null)] }),
      ],
      supported: true,
      unsupported_reason: '',
    };
    const html = inRouter(<PathTestsTab />);
    expect(html).toContain('href="/devices/7"');
    expect(html).toContain('>branch-rtr-1</a>');
    expect(html).toMatch(/Error since [^<]*: traceroute timed out/);
    expect(html).toContain('198.51.100.10 did not answer; the last answer came from hop 1 (192.0.2.1, core-sw-1) of 2 tried');
    // No detail open without ?path_test=.
    expect(html).not.toContain('Path test: ');
  });

  it('opens the detail the URL names, and says when the test is gone', () => {
    state.list = list();
    state.runs = { path_test_id: 2, hours: 24, runs: [] };
    const html = inRouter(<PathTestsTab />, '/monitoring/services/path-tests?path_test=2');
    expect(html).toContain('Path test: B unreached');
    expect(html).toContain('Last hop that answered');
    expect(html).toContain('href="/monitoring/alerts?subject_kind=path_test&amp;subject_ref=2&amp;about=B+unreached&amp;ack=all"');
    expect(html).toContain('>Alerts of path test B unreached</a>');
    const gone = inRouter(<PathTestsTab />, '/monitoring/services/path-tests?path_test=99');
    expect(gone).toContain('Path test not found');
  });

  it('is read only for a non-admin, with the one-line note', () => {
    state.auth = { role: 'user', feature_access: ['monitoring', 'monitoring.write'] };
    state.list = list();
    const html = inRouter(<PathTestsTab />);
    expect(html).toContain('managed by administrators');
    expect(html).not.toContain('+ Add path test');
    expect(html).not.toContain('Run now');
  });
});

describe('PathTestDetailModal', () => {
  it('shows the newest hops with * for a silent hop and a link to the inventory host', () => {
    const runs: PathTestRun[] = [
      { id: 9, started_at: '2026-11-30T10:00:00Z', status: 'reached', hop_count: 3, rtt_ms: 12.4, changed: true, path_hash: 'b', hops: [] },
      { id: 8, started_at: '2026-11-30T09:45:00Z', status: 'reached', hop_count: 3, rtt_ms: 12.1, changed: false, path_hash: 'a', hops: [] },
    ];
    state.runs = { path_test_id: 1, hours: 24, runs };
    const html = inRouter(<PathTestDetailModal test={pathTest({})} onClose={() => {}} />);
    expect(html).toContain('Path test: To data centre edge');
    expect(html).toContain('<code>*</code>');
    expect(html).toContain('href="/devices/12"');
    expect(html).toContain('core-sw-1');
    expect(html).toContain('Run history');
    expect(html).toContain('Changes only');
    expect(html).toContain('Path changed');
  });

  it('names its inventory device and says nothing is flagged when the target is reached', () => {
    state.runs = { path_test_id: 1, hours: 24, runs: [] };
    const html = inRouter(<PathTestDetailModal test={pathTest({ host_id: 7, hostname: 'branch-rtr-1' })} onClose={() => {}} />);
    expect(html).toContain('Nothing flagged.');
    expect(html).toContain('>branch-rtr-1</a>');
    expect(html).not.toContain('Last hop that answered');
  });

  it('opens the trace of its way and its hops on the map, for a user who has the map', () => {
    state.runs = { path_test_id: 1, hours: 24, runs: [] };
    const shown = () =>
      inRouter(<PathTestDetailModal test={pathTest({ trace_source: '192.0.2.50', hops: [hop(1, '192.0.2.1')] })} onClose={() => {}} />);
    state.auth = { role: 'admin', feature_access: [] };
    const html = shown();
    expect(html).toContain('href="/topology?trace_src=192.0.2.50&amp;trace_dst=198.51.100.10&amp;trace_traffic=icmp"');
    expect(html).toContain('href="/topology?path_test=1"');
    state.auth = { role: 'user', feature_access: ['monitoring'] };
    expect(shown()).not.toContain('/topology');
  });

  it('says when no run is in the period', () => {
    state.runs = { path_test_id: 1, hours: 24, runs: [] };
    const html = inRouter(<PathTestDetailModal test={pathTest({})} onClose={() => {}} />);
    expect(html).toContain('No runs in this period.');
  });
});

describe('PathTestFormModal', () => {
  it('starts with the defaults and shows the port only for UDP', () => {
    let html = inRouter(<PathTestFormModal test={null} onClose={() => {}} />);
    expect(html).toContain('Add path test');
    expect(html).toContain('value="30"');
    expect(html).toContain('value="900"');
    expect(html).not.toContain('>Port<');
    html = inRouter(<PathTestFormModal test={pathTest({ protocol: 'udp', port: 33500 })} onClose={() => {}} />);
    expect(html).toContain('>Port<');
    expect(html).toContain('value="33500"');
  });
});
