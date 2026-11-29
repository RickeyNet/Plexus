import { Suspense } from 'react';

import { useAuthStatus } from '@/api/auth';
import { PageHelp } from '@/components/PageHelp';
import { PageLoader } from '@/components/PageLoader';
import { TabBar } from '@/components/TabBar';
import { lazyNamed } from '@/lib/lazyNamed';
import { visibleTabs } from '@/lib/tabGating';
import { usePathTab } from '@/lib/usePathTab';

import { RulesTab } from './RulesTab';
import { CONFIGURE_TABS, type ConfigureSubTab } from './configureTabs';

// Alert Rules, the first sub-tab, ships with Configure; the others are their
// own chunks, fetched when first opened.
const SuppressionsTab = lazyNamed(() => import('./SuppressionsTab'), 'SuppressionsTab');
const SyslogRulesTab = lazyNamed(() => import('./SyslogRulesTab'), 'SyslogRulesTab');
const SlaTargetsTab = lazyNamed(() => import('./SlaTargetsTab'), 'SlaTargetsTab');
const OidProfilesTab = lazyNamed(() => import('./OidProfilesTab'), 'OidProfilesTab');
const GraphTemplatesTab = lazyNamed(() => import('@/pages/GraphTemplates/GraphTemplatesTab'), 'GraphTemplatesTab');
const HostTemplatesTab = lazyNamed(() => import('@/pages/GraphTemplates/HostTemplatesTab'), 'HostTemplatesTab');
const GraphTreesTab = lazyNamed(() => import('@/pages/GraphTemplates/GraphTreesTab'), 'GraphTreesTab');

const TAB_KEYS = CONFIGURE_TABS.map((t) => t.key);

// The graph sub-tabs carry their own help; the monitoring ones explain
// themselves inline.
const GRAPH_HELP: Partial<Record<ConfigureSubTab, { title: string; text: string }>> = {
  'graph-templates': {
    title: 'Reusable Graph Definitions',
    text: 'A graph template is a chart recipe - what to plot, how to aggregate, what colors and units. Define once, apply to many devices.',
  },
  'host-templates': {
    title: 'Map Device Types to Graphs',
    text: 'A host template binds graph templates to device types (e.g., cisco_ios), or to every device when no type is listed. When a matching device is added to inventory, the graphs of its device-scoped templates auto-appear.',
  },
  'graph-trees': {
    title: 'Graph Trees',
    text: 'A graph tree is a named outline you build by hand: header nodes for grouping (by site, role or customer) with device and graph nodes underneath, ordered by sort order. Trees are stored and edited here only - no other page renders them yet.',
  },
};

export function ConfigureTab() {
  const { data: auth } = useAuthStatus();
  const shownTabs = visibleTabs(CONFIGURE_TABS, auth);
  const [tab, selectTab] = usePathTab(
    '/monitoring/configure',
    TAB_KEYS,
    'rules',
    auth ? shownTabs.map((t) => t.key) : undefined,
  );
  const help = GRAPH_HELP[tab];

  return (
    <div>
      <TabBar tabs={shownTabs} active={tab} onChange={selectTab} size="sm" aria-label="Monitoring configuration" />

      {/* The help shows while a sub-tab's chunk loads, so it sits outside the Suspense. */}
      {help && <PageHelp pageKey={`graph-templates.${tab}`} title={help.title} text={help.text} />}

      <Suspense fallback={<PageLoader />}>
        {tab === 'rules' && <RulesTab />}
        {tab === 'suppressions' && <SuppressionsTab />}
        {tab === 'syslog-rules' && <SyslogRulesTab />}
        {tab === 'sla-targets' && <SlaTargetsTab />}
        {tab === 'oid-profiles' && <OidProfilesTab />}
        {tab === 'graph-templates' && <GraphTemplatesTab />}
        {tab === 'host-templates' && <HostTemplatesTab />}
        {tab === 'graph-trees' && <GraphTreesTab />}
      </Suspense>
    </div>
  );
}
