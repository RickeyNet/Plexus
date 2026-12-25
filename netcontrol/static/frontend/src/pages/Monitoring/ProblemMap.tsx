// The problem map of an alert or incident: the affected device in the middle,
// its neighbors and what is down (GET .../{id}/topology), with a link to the
// Topology map on the same device, and beside it what changed before the first
// alert. Nothing for a user who may not open the map.
import { Suspense, lazy } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useProblemTopology } from '@/api/monitoring';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { TracePathLink } from '@/components/TracePathLink';
import { deviceMapPath } from '@/lib/mapPath';
import { canUseFeature } from '@/lib/tabGating';

import { ProblemChanges } from './ProblemChanges';
import { centerNodes, downSummary } from './problemMapLayout';

const ProblemMapCanvas = lazy(() => import('./ProblemMapCanvas'));

export function ProblemMap({
  kind,
  id,
  centerHostId,
}: {
  kind: 'alerts' | 'incidents';
  id: number;
  centerHostId: number | null | undefined;
}) {
  const allowed = canUseFeature('topology', useAuthStatus().data);
  const query = useProblemTopology(kind, id, allowed);
  if (!allowed) return null;
  const data = query.data;
  const center = data ? centerNodes(data.nodes, centerHostId)[0] : undefined;
  // The map focuses on inventory devices only (their node id is a number).
  const hostId = typeof center?.id === 'number' ? center.id : (centerHostId ?? null);
  const mapLink = (
    <TracePathLink to={hostId == null ? '/topology' : deviceMapPath(hostId, !!data?.links.length)}>
      Open the full topology map
    </TracePathLink>
  );

  return (
    <section className="card" aria-label="Problem map">
      <h3 style={{ marginBottom: '0.5rem' }}>Problem map</h3>
      {query.isError && !data ? (
        <QueryError what="the problem map" query={query} />
      ) : !data ? (
        <LoadingState />
      ) : (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-4)', alignItems: 'flex-start' }}>
          <div style={{ flex: '3 1 420px', minWidth: 0 }}>
            {data.links.length === 0 ? (
              <p style={{ margin: 0 }}>No links to the affected device are known. {mapLink}</p>
            ) : (
              <>
                <p style={{ margin: '0 0 var(--space-2)', overflowWrap: 'anywhere' }}>{downSummary(data.nodes)}</p>
                <Suspense fallback={<LoadingState />}>
                  <ProblemMapCanvas data={data} centerHostId={centerHostId} label={`Map around ${center?.label ?? 'the problem'}`} />
                </Suspense>
                {data.truncated && (
                  <p className="text-muted" style={{ margin: 'var(--space-1) 0 0', fontSize: 'var(--text-sm)' }}>
                    Showing the nearest {data.nodes.length} of {data.total} devices.
                  </p>
                )}
                <p style={{ margin: 'var(--space-2) 0 0' }}>{mapLink}</p>
              </>
            )}
          </div>
          <div style={{ flex: '1 1 260px', minWidth: 0 }}>
            <ProblemChanges data={data} />
          </div>
        </div>
      )}
    </section>
  );
}
