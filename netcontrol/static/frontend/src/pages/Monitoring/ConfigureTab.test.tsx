// Monitoring > Configure: six sub-tabs (Rules, Suppressions, Not monitored, SLA Targets,
// OID Profiles, Graphs), each shown only to a user with its feature; Rules
// lists the metric, baseline, syslog and trap rules, the running state checks, the vendor alert feeds and the grouping rules by a
// Kind filter (`?kind=`); Graphs holds the graph templates, host templates
// and graph trees as sections. The section bodies are mocked.
import { prerender } from 'react-dom/static';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ConfigureTab } from './ConfigureTab';
import { RULE_KINDS, parseRuleKind, ruleKindPath, showsRuleKind } from './configureTabs';

const state = vi.hoisted(() => ({
  auth: { role: 'admin', feature_access: [] as string[] } as Record<string, unknown>,
  graphLists: [{ isPending: false }, { isPending: false }, { isPending: false }],
  scrollToHash: vi.fn(),
}));

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/graphTemplates', () => ({
  useGraphTemplates: () => state.graphLists[0],
  useHostTemplates: () => state.graphLists[1],
  useGraphTrees: () => state.graphLists[2],
}));
vi.mock('@/lib/useScrollToHash', () => ({ useScrollToHash: state.scrollToHash }));
vi.mock('@/components/PageHelp', () => ({ PageHelp: ({ title }: { title: string }) => `help:${title}` }));
vi.mock('./RulesTab', () => ({ RulesTab: () => 'body:metric-rules' }));
vi.mock('./BaselineRulesTab', () => ({ BaselineRulesTab: () => 'body:baseline-rules' }));
vi.mock('./RunningChecksTab', () => ({ RunningChecksTab: () => 'body:state-checks' }));
vi.mock('./DesignChecksTab', () => ({ DesignChecksTab: () => 'body:design-checks' }));
vi.mock('./SyslogRulesTab', () => ({ SyslogRulesTab: () => 'body:syslog-rules' }));
vi.mock('./TrapRulesSection', () => ({ TrapRulesSection: () => 'body:trap-rules' }));
vi.mock('./AlertFeedsTab', () => ({ AlertFeedsTab: () => 'body:alert-feeds' }));
vi.mock('./GroupingRulesTab', () => ({ GroupingRulesTab: () => 'body:grouping-rules' }));
vi.mock('./SuppressionsTab', () => ({ SuppressionsTab: () => 'body:suppressions' }));
vi.mock('./NotMonitoredTab', () => ({ NotMonitoredTab: () => 'body:not-monitored' }));
vi.mock('./KindRules', () => ({ KindRules: () => 'body:kind-rules' }));
vi.mock('./SlaTargetsTab', () => ({ SlaTargetsTab: () => 'body:sla-targets' }));
vi.mock('./OidProfilesTab', () => ({ OidProfilesTab: () => 'body:oid-profiles' }));
vi.mock('./DeviceDefinitionsTab', () => ({ DeviceDefinitionsTab: () => 'body:device-definitions' }));
vi.mock('@/pages/GraphTemplates/GraphTemplatesTab', () => ({ GraphTemplatesTab: () => 'body:graph-templates' }));
vi.mock('@/pages/GraphTemplates/HostTemplatesTab', () => ({ HostTemplatesTab: () => 'body:host-templates' }));
vi.mock('@/pages/GraphTemplates/GraphTreesTab', () => ({ GraphTreesTab: () => 'body:graph-trees' }));

// prerender waits for every Suspense boundary, so the lazy sections are in the HTML.
async function renderAt(path: string): Promise<string> {
  const { prelude } = await prerender(
    <MemoryRouter initialEntries={[path]}>
      <ConfigureTab />
    </MemoryRouter>,
  );
  return new Response(prelude).text();
}

const tabLabels = (html: string) => [...html.matchAll(/role="tab"[^>]*>([^<]*)</g)].map((m) => m[1]);
const bodies = (html: string) => [...html.matchAll(/body:([a-z-]+)/g)].map((m) => m[1]);

beforeEach(() => {
  state.auth = { role: 'admin', feature_access: [] };
  state.graphLists = [{ isPending: false }, { isPending: false }, { isPending: false }];
  state.scrollToHash.mockClear();
});

describe('Configure sub-tabs and their gates', () => {
  it('shows an administrator the seven sub-tabs, Rules first', async () => {
    const html = await renderAt('/monitoring/configure');
    expect(tabLabels(html)).toEqual(['Rules', 'Suppressions', 'Not monitored', 'SLA Targets', 'OID Profiles', 'Device definitions', 'Graphs']);
  });

  it.each([
    ['monitoring and graph-templates', ['monitoring', 'graph-templates'], ['Rules', 'Suppressions', 'Not monitored', 'SLA Targets', 'OID Profiles', 'Device definitions', 'Graphs']],
    ['monitoring only', ['monitoring'], ['Rules', 'Suppressions', 'Not monitored', 'SLA Targets', 'OID Profiles', 'Device definitions']],
    ['graph-templates only', ['graph-templates'], ['Graphs']],
  ])('shows a user with %s only the sub-tabs of those features', async (_, features, labels) => {
    state.auth = { role: 'user', feature_access: features };
    expect(tabLabels(await renderAt('/monitoring/configure'))).toEqual(labels);
  });

  it('opens each sub-tab a user may open, and lands one without its feature on the first they may', async () => {
    state.auth = { role: 'user', feature_access: ['monitoring', 'graph-templates'] };
    expect(bodies(await renderAt('/monitoring/configure/suppressions'))).toEqual(['suppressions']);
    expect(bodies(await renderAt('/monitoring/configure/not-monitored'))).toEqual(['not-monitored', 'kind-rules']);
    expect(bodies(await renderAt('/monitoring/configure/sla-targets'))).toEqual(['sla-targets']);
    expect(bodies(await renderAt('/monitoring/configure/oid-profiles'))).toEqual(['oid-profiles']);
    expect(bodies(await renderAt('/monitoring/configure/device-definitions'))).toEqual(['device-definitions']);

    // Without monitoring: no Rules, Suppressions, SLA Targets or OID Profiles; Graphs instead.
    state.auth = { role: 'user', feature_access: ['graph-templates'] };
    for (const path of ['/monitoring/configure', '/monitoring/configure/suppressions', '/monitoring/configure/oid-profiles']) {
      const html = await renderAt(path);
      expect(bodies(html)).toEqual(['graph-templates', 'host-templates', 'graph-trees']);
    }

    // Without graph-templates: Graphs is not opened.
    state.auth = { role: 'user', feature_access: ['monitoring'] };
    const graphs = await renderAt('/monitoring/configure/graphs');
    expect(bodies(graphs)).toEqual(['metric-rules', 'baseline-rules', 'state-checks', 'design-checks', 'syslog-rules', 'trap-rules', 'alert-feeds', 'grouping-rules']);
  });
});

describe('Rules: one list by Kind', () => {
  it('shows every kind, one section each, with no Kind set', async () => {
    const html = await renderAt('/monitoring/configure');
    expect(bodies(html)).toEqual(['metric-rules', 'baseline-rules', 'state-checks', 'design-checks', 'syslog-rules', 'trap-rules', 'alert-feeds', 'grouping-rules']);
    for (const k of RULE_KINDS) expect(html).toContain(`>${k.label}</h3>`);
    expect(html).toContain('<option value="" selected="">All kinds</option>');
  });

  it.each([
    ['metric', 'metric-rules'],
    ['baseline', 'baseline-rules'],
    ['state', 'state-checks'],
    ['design', 'design-checks'],
    ['syslog', 'syslog-rules'],
    ['trap', 'trap-rules'],
    ['feed', 'alert-feeds'],
    ['grouping', 'grouping-rules'],
  ])('keeps only the %s section with ?kind=', async (kind, body) => {
    const html = await renderAt(`/monitoring/configure?kind=${kind}`);
    expect(bodies(html)).toEqual([body]);
    expect(html).toContain(`<option value="${kind}" selected="">`);
  });

  it('reads an unknown Kind as every kind', async () => {
    expect(bodies(await renderAt('/monitoring/configure?kind=bogus'))).toHaveLength(8);
    expect(parseRuleKind('bogus')).toBeNull();
    expect(parseRuleKind(null)).toBeNull();
    expect(parseRuleKind('trap')).toBe('trap');
  });

  it('filters by Kind', () => {
    expect(RULE_KINDS.filter((k) => showsRuleKind(null, k.key)).map((k) => k.key)).toEqual(['metric', 'baseline', 'state', 'design', 'syslog', 'trap', 'feed', 'grouping']);
    expect(RULE_KINDS.filter((k) => showsRuleKind('syslog', k.key)).map((k) => k.key)).toEqual(['syslog']);
    expect(ruleKindPath('trap')).toBe('/monitoring/configure?kind=trap');
  });
});

describe('Graphs', () => {
  it('holds the graph templates, host templates and graph trees as sections with their help', async () => {
    const html = await renderAt('/monitoring/configure/graphs');
    expect(bodies(html)).toEqual(['graph-templates', 'host-templates', 'graph-trees']);
    for (const id of ['graph-templates', 'host-templates', 'graph-trees']) expect(html).toContain(`id="${id}"`);
    expect(html).toContain('help:Graph trees');
  });

  it.each([
    ['graph-templates', 0],
    ['host-templates', 1],
    ['graph-trees', 2],
  ])('waits for the lists through %s before scrolling', async (section, target) => {
    const path = `/monitoring/configure/graphs#${section}`;
    for (let pending = 0; pending <= target; pending++) {
      state.graphLists[pending] = { isPending: true };
      await renderAt(path);
      expect(state.scrollToHash).toHaveBeenLastCalledWith(false);
      state.graphLists[pending] = { isPending: false };
    }

    // Requests for sections below the target do not hold up the scroll.
    for (let below = target + 1; below < state.graphLists.length; below++) {
      state.graphLists[below] = { isPending: true };
    }
    await renderAt(path);
    expect(state.scrollToHash).toHaveBeenLastCalledWith(true);
  });

  it.each(['', '#not-a-section'])('does not scroll Graphs without a known anchor (%s)', async (hash) => {
    await renderAt(`/monitoring/configure/graphs${hash}`);
    expect(state.scrollToHash).toHaveBeenLastCalledWith(false);
  });
});
