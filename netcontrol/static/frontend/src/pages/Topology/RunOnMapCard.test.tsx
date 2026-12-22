import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { TopologyNode } from '@/api/topology';

import { RunOnMapCard } from './RunOnMapCard';

const state = vi.hoisted(() => ({ tests: undefined as unknown, run: undefined as unknown, runError: null as Error | null }));
const query = (data: unknown, error: Error | null = null) => ({ data, error, isPending: data === undefined && !error, isFetching: false, refetch: () => {} });
vi.mock('@/api/serviceMonitoring', () => ({
  usePathTests: () => query(state.tests),
  usePathTestRun: () => query(state.run, state.runError),
}));

const hop = (ttl: number, address: string | null, host_id: number | null = null, hostname: string | null = null) => ({ ttl, address, host_id, hostname, rtt_ms: address ? 2 : null, loss_pct: 0 });
const test = {
  id: 4, name: 'To the hub', target: '203.0.113.10', protocol: 'icmp', status: 'reached', last_run_at: '2026-01-01T10:00:00Z',
  trace_source: '192.0.2.50', hops: [hop(1, '192.0.2.1', 1, 'core-1'), hop(2, null), hop(3, '203.0.113.10')],
};
const nodes = [{ id: 1, label: 'core-1', ip: '192.0.2.1', in_inventory: true } as TopologyNode];
const render = (runId: number | null = null) =>
  renderToStaticMarkup(
    <MemoryRouter>
      <RunOnMapCard testId={4} runId={runId} nodes={nodes} edges={[]} onHighlight={() => {}} onClose={() => {}} />
    </MemoryRouter>,
  );

describe('RunOnMapCard', () => {
  it('lists every hop of the newest run with its map device, and links the trace', () => {
    state.tests = { path_tests: [test] };
    const html = render();
    expect(html).toContain('1 of 3 hops are devices of this map');
    expect(html).toContain('href="/devices/1"');
    expect(html).toContain('no answer');
    expect(html).toContain('not on this map');
    expect(html).toContain('trace_src=192.0.2.50&amp;trace_dst=203.0.113.10&amp;trace_traffic=icmp');
  });

  it('shows the run the URL names', () => {
    state.run = { id: 9, status: 'unreached', started_at: '2026-01-01T09:00:00Z', hops: [hop(1, '198.51.100.1')] };
    const html = render(9);
    expect(html).toContain('None of the hops is a device of this map');
    expect(html).toContain('198.51.100.1');
  });

  it('says when the run cannot be read or the test is gone', () => {
    state.run = undefined;
    state.runError = new Error('Path test run not found');
    expect(render(9)).toContain('Path test run not found');
    state.tests = { path_tests: [] };
    expect(render()).toContain('This path test is gone');
  });
});
