import { useMemo } from 'react';
import { useQueries } from '@tanstack/react-query';

import { useExtraMetricsQueries } from '@/api/dashboard';
import { ApiError, apiRequest } from '@/api/client';
import { type GraphTemplate, type HostGraph, useHostGraphs } from '@/api/graphTemplates';
import { ChartNote } from '@/components/ChartNote';
import { EmptyState } from '@/components/EmptyState';
import { TimeSeriesChart } from '@/lib/echart';
import { useDeviceName } from './useDeviceName';
import { deviceGraphs, itemMetrics, orderedItems, templateSeries } from './graphTemplateCharts';

const GRID = {
  display: 'grid',
  gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
  gap: 'var(--space-3)',
} as const;

function GraphCard({ graph, template, templateError, hostId, range }: { graph: HostGraph; template: GraphTemplate | undefined; templateError?: Error | null; hostId: number; range: string }) {
  const deviceName = useDeviceName(hostId);
  const items = useMemo(() => orderedItems(template?.items), [template]);
  const metrics = useMemo(() => itemMetrics(items), [items]);
  const queries = useExtraMetricsQueries(metrics, { host: String(hostId), range });
  const rows = Object.fromEntries(metrics.map((m, i) => [m, queries[i]?.data?.data]));
  const { series, missing } = templateSeries(items, rows);
  const loading = (!template && !templateError) || queries.some((q) => q.isLoading);
  const title = graph.title || graph.template_name || 'Graph';
  let body: React.ReactNode;
  if (templateError && !template) {
    body = <EmptyState compact message="Could not load this graph's template" description={templateError.message} />;
  } else if (loading) {
    body = <EmptyState compact message="Loading this graph" />;
  } else if (items.length === 0) {
    body = <EmptyState compact message="This template has no data series" description="Add a series to the template on the Graphs page." />;
  } else if (series.length === 0) {
    body = <EmptyState compact message="No data in this time range" description={`Nothing is recorded for ${missing.join(', ')} yet.`} />;
  } else {
    body = (
      <>
        <TimeSeriesChart series={series} downloadName={`${title} ${deviceName}`} area={template?.area_fill !== false} yAxisName={template?.y_axis_label || undefined} />
        {missing.length > 0 && <ChartNote text={`No data in this range for ${missing.join(', ')}.`} />}
      </>
    );
  }
  return (
    <div>
      <h5 style={{ margin: '0 0 var(--space-2)' }}>{title}</h5>
      {body}
    </div>
  );
}

/**
 * Device Overview: the graphs the host's graph templates created, one chart
 * each. Hidden for an account without the graph templates feature; says so
 * when no template applies to the device.
 */
export function GraphTemplatesSection({ hostId, range }: { hostId: number; range: string }) {
  const graphsQuery = useHostGraphs(hostId);
  const graphs = useMemo(() => deviceGraphs(graphsQuery.data?.host_graphs), [graphsQuery.data]);
  const templateIds = useMemo(() => [...new Set(graphs.map((g) => g.graph_template_id))], [graphs]);
  const templates = useQueries({
    queries: templateIds.map((id) => ({
      queryKey: ['graph-template', id],
      queryFn: ({ signal }: { signal: AbortSignal }) => apiRequest<GraphTemplate>(`/graph-templates/${id}`, { signal }),
    })),
  });
  const byId = new Map(templateIds.map((id, i) => [id, templates[i]?.data]));
  const errorById = new Map(templateIds.map((id, i) => [id, templates[i]?.error ?? null]));

  if (graphsQuery.error instanceof ApiError && graphsQuery.error.status === 403) return null;
  if (graphsQuery.isLoading) return null;
  return (
    <div className="card">
      <h4 style={{ marginTop: 0 }}>Graph templates</h4>
      {graphsQuery.error ? (
        <EmptyState compact message="Could not load the graph templates of this device" description={graphsQuery.error.message} />
      ) : graphs.length === 0 ? (
        <EmptyState
          compact
          message="No graph template applies to this device"
          description="A host template adds graphs to the devices of its platforms when they are added. See Monitoring, Configure, Graphs."
        />
      ) : (
        <div style={GRID}>
          {graphs.map((g) => (
            <GraphCard key={g.id} graph={g} template={byId.get(g.graph_template_id)} templateError={errorById.get(g.graph_template_id)} hostId={hostId} range={range} />
          ))}
        </div>
      )}
    </div>
  );
}
