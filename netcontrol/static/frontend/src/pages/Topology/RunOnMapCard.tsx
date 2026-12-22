import { useEffect, useMemo, useRef, type ReactNode } from 'react';
import { Link } from 'react-router';

import { usePathTestRun, usePathTests, type PathHop } from '@/api/serviceMonitoring';
import type { TopologyEdge, TopologyNode } from '@/api/topology';
import { StatusBadge } from '@/components/Badge';
import { DeviceLink } from '@/components/DeviceLink';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { pathTestPath } from '@/lib/serviceMonitoringPaths';
import { pathTestTrace, tracePath } from '@/lib/tracePath';

import type { TraceHighlight } from './pathTrace';
import { placeHops, runHighlight } from './runHops';

interface MapProps {
  /** The devices and links drawn on the map. */
  nodes: TopologyNode[];
  edges: TopologyEdge[];
  /** Called with what to highlight for the run, null when no hop is on the map. */
  onHighlight: (highlight: TraceHighlight | null) => void;
}

/** The hops of the run, each with its map device, highlighted on the map while shown. */
function RunHops({ hops, nodes, edges, onHighlight }: MapProps & { hops: PathHop[] }) {
  const placed = useMemo(() => placeHops(hops, nodes), [hops, nodes]);
  const highlight = useMemo(() => {
    const found = runHighlight(placed, edges);
    return found.nodeIds.size ? found : null;
  }, [placed, edges]);

  const onHighlightRef = useRef(onHighlight);
  useEffect(() => {
    onHighlightRef.current = onHighlight;
  });
  useEffect(() => {
    onHighlightRef.current(highlight);
  }, [highlight]);
  useEffect(() => () => onHighlightRef.current(null), []);

  const onMap = placed.filter((p) => p.node).length;
  return (
    <>
      <div className="text-muted">
        {onMap
          ? `${onMap} of ${hops.length} hops are devices of this map. Between two hops in a row the map draws the shortest way over the links that are up; nothing is drawn across a hop that is not on it.`
          : 'None of the hops is a device of this map.'}
      </div>
      <ol style={{ listStyle: 'none', margin: '0.35rem 0 0 0', padding: 0 }}>
        {placed.map(({ hop, node }) => (
          <li key={hop.ttl}>
            {hop.ttl}. {hop.address ? <code>{hop.address}</code> : 'no answer'}
            {node ? (
              <> · {hop.host_id != null ? <DeviceLink hostId={hop.host_id} name={hop.hostname ?? node.label} /> : node.label}</>
            ) : (
              hop.address && <span className="text-muted"> · {hop.hostname ? `${hop.hostname}, ` : ''}not on this map</span>
            )}
            {hop.rtt_ms != null && <span className="text-muted"> · {hop.rtt_ms.toFixed(1)} ms</span>}
          </li>
        ))}
      </ol>
    </>
  );
}

/**
 * A path test run over the map (`?path_test=&path_run=`, lib/tracePath.ts):
 * the devices that answered are highlighted on the map, and every hop is
 * listed here with its device, or that the map has none.
 */
export function RunOnMapCard({
  testId,
  runId,
  onClose,
  ...map
}: MapProps & {
  testId: number;
  /** null: the newest run. */
  runId: number | null;
  onClose: () => void;
}) {
  const tests = usePathTests();
  const oneRun = usePathTestRun(testId, runId);
  const test = tests.data?.path_tests.find((t) => t.id === testId);
  const hops = runId === null ? test?.hops : oneRun.data?.hops;

  let body: ReactNode;
  if (tests.error && !tests.data) body = <QueryError what="path tests" query={tests} />;
  else if (runId !== null && oneRun.error && !oneRun.data) body = <QueryError what="path test run" query={oneRun} />;
  else if (tests.isPending || (runId !== null && oneRun.isPending)) body = <LoadingState text="Loading the run…" />;
  else if (!test) body = <div className="text-muted">This path test is gone, or is not yours to see.</div>;
  else if (!hops?.length) body = <div className="text-muted">The run has no hops.</div>;
  else body = <RunHops hops={hops} {...map} />;

  const status = runId === null ? test?.status : oneRun.data?.status;
  const at = runId === null ? test?.last_run_at : oneRun.data?.started_at;
  return (
    <section
      className="card card-sm topology-path-card"
      aria-label="Path test run"
      style={{ borderLeft: '3px solid var(--primary)', fontSize: '0.85rem' }}
    >
      <div className="toolbar" style={{ marginBottom: 0 }}>
        <strong>{test ? `Path test ${test.name}` : 'Path test run'}</strong>
        {status && <StatusBadge status={status} size="sm" />}
        {at && (
          <span className="text-muted">
            {runId === null ? 'newest run, ' : 'run of '}
            {formatBackendDateTime(at)}
          </span>
        )}
        <span className="toolbar-spacer" />
        {test && (
          <>
            <Link className="btn btn-sm btn-secondary" to={pathTestPath(test.id)}>
              Open path test
            </Link>
            <Link
              className="btn btn-sm btn-secondary"
              to={tracePath(pathTestTrace(test, hops).trace)}
              title="Trace the same way through the routes, policies and NAT Plexus collected, to compare with the hops that answered"
            >
              Trace path
            </Link>
          </>
        )}
        <button type="button" className="btn btn-sm btn-secondary" onClick={onClose}>
          Close
        </button>
      </div>
      {body}
    </section>
  );
}
