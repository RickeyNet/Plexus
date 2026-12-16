import { useLocation } from 'react-router';

import { useGraphTemplates, useGraphTrees, useHostTemplates } from '@/api/graphTemplates';
import { PageHelp } from '@/components/PageHelp';
import { useScrollToHash } from '@/lib/useScrollToHash';
import { GraphTemplatesTab } from '@/pages/GraphTemplates/GraphTemplatesTab';
import { GraphTreesTab } from '@/pages/GraphTemplates/GraphTreesTab';
import { HostTemplatesTab } from '@/pages/GraphTemplates/HostTemplatesTab';

/**
 * Monitoring > Configure > Graphs: the graph templates, host templates and
 * graph trees, one section each (formerly three sub-tabs; their old paths
 * redirect here with the section's hash, `#graph-trees`, which scrolls to it).
 */
export function GraphsTab() {
  const { hash } = useLocation();
  const graphTemplates = useGraphTemplates();
  const hostTemplates = useHostTemplates();
  const graphTrees = useGraphTrees();

  // All three lists ship in the lazy Graphs tab so the readiness check and
  // the list bodies commit together; each list still has its own loading state.
  const sections = [
    {
      id: 'graph-templates',
      title: 'Graph templates',
      pending: graphTemplates.isPending,
      body: <GraphTemplatesTab query={graphTemplates} />,
      help: 'A graph template is a chart recipe - what to plot, how to aggregate, what colors and units. Define once, apply to many devices.',
    },
    {
      id: 'host-templates',
      title: 'Host templates',
      pending: hostTemplates.isPending,
      body: <HostTemplatesTab query={hostTemplates} />,
      help: 'A host template binds graph templates to device types (e.g., cisco_ios), or to every device when no type is listed. When a matching device is added to inventory, the graphs of its device-scoped templates auto-appear.',
    },
    {
      id: 'graph-trees',
      title: 'Graph trees',
      pending: graphTrees.isPending,
      body: <GraphTreesTab query={graphTrees} />,
      help: 'A graph tree is a named outline you build by hand: header nodes for grouping (by site, role or customer) with device and graph nodes underneath, ordered by sort order. Trees are stored and edited here only - no other page renders them yet.',
    },
  ];

  const target = sections.findIndex((s) => s.id === hash.slice(1));
  // Wait for the lists through the target, including empty or failed results.
  // Lists below the target and background refreshes need not delay scrolling.
  useScrollToHash(target >= 0 && sections.slice(0, target + 1).every((s) => !s.pending));

  return (
    <div className="stack">
      {sections.map((s) => (
        <section key={s.id} id={s.id} aria-labelledby={`${s.id}-title`}>
          <h3 id={`${s.id}-title`} style={{ margin: '0 0 var(--space-2)' }}>{s.title}</h3>
          <PageHelp pageKey={`graph-templates.${s.id}`} title={s.title} text={s.help} />
          {s.body}
        </section>
      ))}
    </div>
  );
}
