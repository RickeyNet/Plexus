// The device Flow tab rendered without a DOM: the view, the window and the
// interface it is cut to come from the URL (MP-07), and an interface of the
// Interfaces view links to its own top talkers.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { FlowTab } from './FlowTab';

const { calls, ok, record } = vi.hoisted(() => {
  const ok = (data: unknown) => ({ data, isPending: false, error: null });
  const calls: Record<string, unknown[]> = {};
  const record = (name: string, data: unknown) => (args: unknown) => {
    (calls[name] ??= []).push(args);
    return ok(data);
  };
  return { calls, ok, record };
});

vi.mock('@/api/networkTools', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/networkTools')>()),
  useFlowExporters: () => ok({ exporters: [] }),
  useFlowInterface: record('interface', { interface: { if_index: 2, if_name: 'GigabitEthernet0/2' }, hours: 48 }),
  useFlowViewTalkers: record('talkers', []),
  useFlowTopApplications: record('applications', []),
  useFlowTopConversations: record('conversations', []),
  useFlowTopInterfaces: record('interfaces', [
    { host_id: 5, exporter_ip: '192.0.2.5', if_index: 1, if_name: 'Gi0/1', if_device: null, in_bytes: 10, out_bytes: 5, total_bytes: 15, flow_count: 2 },
    { host_id: 5, exporter_ip: '192.0.2.5', if_index: 7, if_name: null, if_device: null, in_bytes: 1, out_bytes: 1, total_bytes: 2, flow_count: 1 },
  ]),
  useFlowTimeline: record('timeline', []),
}));
vi.mock('@/lib/echart', () => ({ BarChart: () => null, TimeSeriesChart: () => null }));

const render = (url: string) =>
  renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <FlowTab hostId={5} range="6h" />
    </MemoryRouter>,
  );

describe('FlowTab', () => {
  beforeEach(() => {
    for (const key of Object.keys(calls)) delete calls[key];
  });

  it('shows the top talkers of the page range with no parameters', () => {
    const html = render('/devices/5/flow');
    expect(calls.talkers).toEqual([{ hostId: 5, hours: 6, ifName: null, ifIndex: null, direction: 'src' }]);
    expect(html).not.toContain('Show all interfaces');
    expect(html).toMatch(/aria-checked="true"[^>]*>6h</);
  });

  it('cuts every view to the interface and window of the URL', () => {
    const html = render('/devices/5/flow?if=Gi0%2F2&window=7d');
    expect(calls.talkers).toEqual([{ hostId: 5, hours: 168, ifName: 'Gi0/2', ifIndex: null, direction: 'src' }]);
    expect(html).toContain('Interface <strong>GigabitEthernet0/2</strong>');
    // The server kept 48 hours per interface: the window shown is said.
    expect(html).toContain('for the last 48 hours only');
    expect(html).toContain('href="/devices/5/flow?window=7d" data-discover="true">Show all interfaces</a>');
    expect(html).toMatch(/aria-checked="true"[^>]*>7d</);
  });

  it('opens the view of ?view= and links each interface to its talkers', () => {
    const html = render('/devices/5/flow?view=interfaces&window=24h');
    expect(calls.interfaces).toEqual([{ hostId: 5, hours: 24, ifName: null, ifIndex: null }]);
    expect(calls.talkers).toBeUndefined();
    expect(html).toContain('href="/devices/5/flow?if=Gi0%2F1&amp;window=24h"');
    expect(html).toContain('href="/devices/5/flow?if_index=7&amp;window=24h"');
  });

  it('reads an interface by index when it has no name', () => {
    render('/devices/5/flow?if_index=7');
    expect(calls.talkers).toEqual([{ hostId: 5, hours: 6, ifName: null, ifIndex: 7, direction: 'src' }]);
  });
});
