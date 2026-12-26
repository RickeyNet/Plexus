// The drawing of ProblemMap.tsx: one vis-network view kept by the Topology
// map's own wrapper, with its state marks drawn over it. Loaded on demand, so
// the alert and incident pages do not wait for vis-network.
import { useEffect, useRef } from 'react';

import type { ProblemTopology } from '@/api/monitoring';
import { themeColor, useThemeName } from '@/lib/themeColors';
import { getTopoThemeColors, nodeSize } from '@/pages/Topology/helpers';
import { drawNodeMarks } from '@/pages/Topology/monitoringOverlay';
import { TopologyNetwork } from '@/pages/Topology/networkSync';

import { problemItems, problemMark } from './problemMapLayout';

export default function ProblemMapCanvas({
  data,
  centerHostId,
  label,
}: {
  data: ProblemTopology;
  centerHostId: number | null | undefined;
  label: string;
}) {
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<TopologyNetwork | null>(null);
  const drawn = useRef(data);
  const theme = useThemeName();

  useEffect(
    () => () => {
      map.current?.destroy();
      map.current = null;
    },
    [],
  );

  useEffect(() => {
    if (!container.current) return;
    drawn.current = data;
    map.current ??= new TopologyNetwork();
    const { nodes, edges } = problemItems(data, centerHostId, getTopoThemeColors());
    // Another set of devices is another layout: build it again.
    const key = JSON.stringify([centerHostId, data.nodes.map((n) => n.id)]);
    const created = map.current.show(container.current, key, nodes, edges, () => ({
      nodes: { brokenImage: '/static/img/topo/unknown.svg' },
      physics: { enabled: false },
      // The page scrolls over the map; the full map is the place to zoom.
      interaction: { zoomView: false, hover: true, tooltipDelay: 150 },
      edges: { smooth: false },
    }));
    const network = map.current.current!.network;
    if (created) {
      network.on('afterDrawing', (ctx: CanvasRenderingContext2D) => {
        const colors = getTopoThemeColors().status;
        const ink = themeColor('--bg', '#101010');
        const positions = network.getPositions();
        for (const node of drawn.current.nodes) {
          const mark = problemMark(node);
          const at = positions[node.id as never];
          if (mark && at) drawNodeMarks(ctx, at, nodeSize(node), mark, colors, ink);
        }
      });
    }
    network.redraw();
  }, [data, centerHostId, theme]);

  return <div ref={container} role="img" aria-label={label} style={{ height: 320 }} />;
}
