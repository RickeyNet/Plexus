import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { GraphTemplatesSection } from './GraphTemplatesSection';
import { deviceGraphs, templateSeries } from './graphTemplateCharts';

const state = vi.hoisted(() => ({
  graphs: { data: undefined as unknown, error: null as unknown, isLoading: false },
  template: undefined as unknown,
  templateError: null as unknown,
  samples: {} as Record<string, unknown[]>,
}));

vi.mock('./useDeviceName', () => ({ useDeviceName: () => 'edge-sw1' }));
vi.mock('@/api/graphTemplates', () => ({ useHostGraphs: () => state.graphs }));
vi.mock('@tanstack/react-query', async (orig) => ({
  ...(await orig<typeof import('@tanstack/react-query')>()),
  useQueries: ({ queries }: { queries: unknown[] }) => queries.map(() => ({ data: state.template, error: state.templateError })),
}));
vi.mock('@/api/dashboard', () => ({
  useExtraMetricsQueries: (metrics: string[]) => metrics.map((m) => ({ data: { data: state.samples[m] ?? [] }, isLoading: false })),
}));
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: ({ series, downloadName }: { series: { name: string }[]; downloadName?: string }) => <div data-chart data-download={downloadName}>{series.map((s) => s.name).join('|')}</div>,
}));

const item = (id: number, metric: string, label: string) => ({
  id, sort_order: id, label, metric_name: metric, line_type: 'line', color: '#10b981', consolidation: 'avg',
});
const GRAPH = { id: 1, host_id: 7, graph_template_id: 3, title: 'Branch CPU', instance_key: '', enabled: 1 };

function render(): string {
  return renderToStaticMarkup(<GraphTemplatesSection hostId={7} range="6h" />);
}

describe('GraphTemplatesSection', () => {
  it('draws a chart for a host graph whose metrics have samples', () => {
    state.graphs = { data: { host_graphs: [GRAPH] }, error: null, isLoading: false };
    state.template = { id: 3, name: 'CPU', items: [item(1, 'cpu_percent', 'CPU')] };
    state.samples = { cpu_percent: [{ sampled_at: '2026-12-18 10:00:00', value: 12 }] };
    const html = render();
    expect(html).toContain('Branch CPU');
    expect(html).toContain('data-download="Branch CPU edge-sw1">CPU</div>');
  });

  it('draws the series it has and names a metric with no samples', () => {
    state.template = { id: 3, name: 'Both', items: [item(1, 'cpu_percent', 'CPU'), item(2, 'route_count', 'Routes')] };
    state.samples = { cpu_percent: [{ sampled_at: '2026-12-18 10:00:00', value: 12 }] };
    const html = render();
    expect(html).toContain('>CPU</div>');
    expect(html).toContain('No data in this range for route_count.');
  });

  it('says so when no metric of the template has samples', () => {
    state.samples = {};
    expect(render()).toContain('Nothing is recorded for cpu_percent, route_count yet.');
  });

  it('says the template could not load instead of loading forever', () => {
    state.graphs = { data: { host_graphs: [GRAPH] }, error: null, isLoading: false };
    state.template = undefined;
    state.templateError = new Error('Template not found');
    const html = render();
    state.templateError = null;
    expect(html).toContain("Could not load this graph&#x27;s template");
    expect(html).toContain('Template not found');
    expect(html).not.toContain('Loading this graph');
  });

  it('says no template applies when the host has no graphs', () => {
    state.graphs = { data: { host_graphs: [] }, error: null, isLoading: false };
    expect(render()).toContain('No graph template applies to this device');
  });
});

describe('graph template helpers', () => {
  it('leaves out interface graphs and disabled graphs', () => {
    const graphs = [GRAPH, { ...GRAPH, id: 2, instance_key: '10' }, { ...GRAPH, id: 3, enabled: 0 }];
    expect(deviceGraphs(graphs).map((g) => g.id)).toEqual([1]);
  });

  it('plots the last value for a Last value series', () => {
    const { series } = templateSeries(
      [{ ...item(1, 'cpu_percent', 'CPU'), consolidation: 'last' }],
      { cpu_percent: [{ sampled_at: 't', val_avg: 5, value: 9 }] },
    );
    expect(series[0].data[0].value).toBe(9);
  });

  it('draws one line per row of a metric recorded per row', () => {
    const rows = [
      { sampled_at: '2026-12-18 10:01:00', value: 3, labels_json: '{"name": "Gi0/2"}' },
      { sampled_at: '2026-12-18 10:01:00', value: 1, labels_json: '{"name": "Gi0/1"}' },
      { sampled_at: '2026-12-18 10:00:00', value: 2, labels_json: '{"name": "Gi0/1"}' },
    ];
    const { series } = templateSeries([item(1, 'if_in_errors', 'Errors') as never], { if_in_errors: rows });
    expect(series.map((s) => s.name)).toEqual(['Errors (Gi0/2)', 'Errors (Gi0/1)']);
    expect(series[1].data.map((p) => p.value)).toEqual([2, 1]);
  });
});
