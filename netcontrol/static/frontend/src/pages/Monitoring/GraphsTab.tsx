import { Suspense, useEffect, type ReactNode } from 'react';
import { useLocation } from 'react-router';

import { PageHelp } from '@/components/PageHelp';
import { PageLoader } from '@/components/PageLoader';
import { lazyNamed } from '@/lib/lazyNamed';

import { GRAPH_SECTIONS } from './configureTabs';

const GraphTemplatesTab = lazyNamed(() => import('@/pages/GraphTemplates/GraphTemplatesTab'), 'GraphTemplatesTab');
const HostTemplatesTab = lazyNamed(() => import('@/pages/GraphTemplates/HostTemplatesTab'), 'HostTemplatesTab');
const GraphTreesTab = lazyNamed(() => import('@/pages/GraphTemplates/GraphTreesTab'), 'GraphTreesTab');

// Each section's list and its help (the help of the old sub-tab, same page key).
const SECTIONS: Record<string, { body: () => ReactNode; help: string }> = {
  'graph-templates': {
    body: () => <GraphTemplatesTab />,
    help: 'A graph template is a chart recipe - what to plot, how to aggregate, what colors and units. Define once, apply to many devices.',
  },
  'host-templates': {
    body: () => <HostTemplatesTab />,
    help: 'A host template binds graph templates to device types (e.g., cisco_ios), or to every device when no type is listed. When a matching device is added to inventory, the graphs of its device-scoped templates auto-appear.',
  },
  'graph-trees': {
    body: () => <GraphTreesTab />,
    help: 'A graph tree is a named outline you build by hand: header nodes for grouping (by site, role or customer) with device and graph nodes underneath, ordered by sort order. Trees are stored and edited here only - no other page renders them yet.',
  },
};

/**
 * Monitoring > Configure > Graphs: the graph templates, host templates and
 * graph trees, one section each (formerly three sub-tabs; their old paths
 * redirect here with the section's hash, `#graph-trees`, which scrolls to it).
 */
export function GraphsTab() {
  const { hash } = useLocation();
  useEffect(() => {
    const target = hash.slice(1);
    if (target && GRAPH_SECTIONS.some((s) => s.id === target)) {
      document.getElementById(target)?.scrollIntoView({ block: 'start' });
    }
  }, [hash]);

  return (
    <div className="stack">
      {GRAPH_SECTIONS.map((s) => (
        <section key={s.id} id={s.id} aria-labelledby={`${s.id}-title`}>
          <h3 id={`${s.id}-title`} style={{ margin: '0 0 var(--space-2)' }}>{s.title}</h3>
          <PageHelp pageKey={`graph-templates.${s.id}`} title={s.title} text={SECTIONS[s.id].help} />
          <Suspense fallback={<PageLoader />}>{SECTIONS[s.id].body()}</Suspense>
        </section>
      ))}
    </div>
  );
}
