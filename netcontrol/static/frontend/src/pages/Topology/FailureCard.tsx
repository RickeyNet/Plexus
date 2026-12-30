import { useAuthStatus } from '@/api/auth';
import { useCircuits } from '@/api/circuits';
import { useGeoSites } from '@/api/floorPlan';
import type { TopologyEdge, TopologyNode } from '@/api/topology';
import { canUseFeature } from '@/lib/tabGating';

import { FailureSimulation, type FailureSimulationProps } from './FailureSimulation';
import { pickLabel, type FailurePick } from './failureSim';

const ALL_CIRCUITS = {};

type Props = Omit<FailureSimulationProps, 'labelOf' | 'sites' | 'circuits'> & {
  nodes: TopologyNode[];
  edges: TopologyEdge[];
};

/**
 * The failure simulation card with the sites and circuits that can be picked:
 * the sites this account can read, and the circuits when it has access to them.
 */
export function FailureCard({ nodes, edges, ...rest }: Props) {
  const auth = useAuthStatus().data;
  const withCircuits = canUseFeature('circuits', auth);
  const sites = useGeoSites().data ?? [];
  const circuits = useCircuits(ALL_CIRCUITS, withCircuits).data ?? [];
  const names = { nodes, edges, sites, circuits };
  return (
    <FailureSimulation
      {...rest}
      sites={sites}
      circuits={withCircuits ? circuits : null}
      labelOf={(pick: FailurePick) => pickLabel(pick, names)}
    />
  );
}
