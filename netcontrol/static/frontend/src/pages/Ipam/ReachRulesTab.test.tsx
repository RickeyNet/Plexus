import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { CustomDataError } from '@/api/customData';
import type { ReachRule } from '@/api/ipamReach';
import { expectFormWiring } from '@/components/modalFormTesting';

import { ReachRuleModal, ReachRulesTab } from './ReachRulesTab';

const state = vi.hoisted(() => ({
  rules: {} as Record<string, unknown>,
  role: 'admin',
  create: vi.fn(),
  update: vi.fn(),
  // What the last Modal was given as its body.
  modalChildren: null as unknown,
}));

const query = (over: Record<string, unknown>) => ({
  isError: false,
  isPending: false,
  isFetching: false,
  data: undefined,
  error: null,
  refetch: () => {},
  ...over,
});

vi.mock('@/api/ipamReach', () => ({
  useReachRules: () => state.rules,
  useReachRuleSites: () => query({ data: [] }),
  useCreateReachRule: () => ({ isPending: false, mutateAsync: state.create }),
  useUpdateReachRule: () => ({ isPending: false, mutateAsync: state.update }),
  useDeleteReachRule: () => ({ isPending: false, mutateAsync: async () => ({ ok: true }) }),
}));
vi.mock('@/api/auth', () => ({ useIsAdmin: () => state.role === 'admin' }));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('react-router', () => ({ Link: ({ children }: { children: ReactNode }) => <a>{children}</a> }));
// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer, title }: { children: ReactNode; footer?: ReactNode; title?: string }) => {
    state.modalChildren = children;
    return (
      <div role="dialog" aria-label={title}>
        {children}
        <div className="modal-footer">{footer}</div>
      </div>
    );
  },
}));

const rule = (over: Partial<ReachRule>): ReachRule => ({
  id: 1,
  subnet: '192.0.2.0/24',
  site_key: '',
  site_label: '',
  reach: 'local',
  note: '',
  created_by: 'admin',
  updated_by: 'admin',
  created_at: '2026-12-01 09:00:00',
  updated_at: '2026-12-01 09:00:00',
  ...over,
});

const DEFAULT = rule({ id: 1, subnet: '192.0.2.0/24', note: 'Branch template LANs' });
const EXCEPTION = rule({ id: 2, subnet: '192.0.2.64/26', site_key: 'topology:1:N_7', site_label: 'Branch 7', reach: 'routed' });
const SITES = [
  { site_key: 'topology:1:N_2', label: 'Branch 2', provider: 'meraki', org_name: 'Example Org' },
  { site_key: 'topology:1:N_7', label: 'Branch 7', provider: 'meraki', org_name: 'Example Org' },
];

const VNET = {
  site_key: 'cloud:azure:azure:vnet:sub-1:rg-example:hub',
  label: 'hub',
  provider: 'azure',
  org_name: 'Example Subscription',
};

type Form = ReactElement<{ onSubmit: () => void; children: ReactNode }>;

/** The `<option>` values and labels of rendered markup, in order. */
function options(html: string): string[][] {
  return [...html.matchAll(/<option value="([^"]*)"[^>]*>([^<]*)<\/option>/g)].map((m) => [m[1], m[2]]);
}

function submit() {
  (state.modalChildren as Form).props.onSubmit();
}

beforeEach(() => {
  state.role = 'admin';
  state.rules = query({ data: [EXCEPTION, DEFAULT] });
  state.create.mockReset().mockResolvedValue(DEFAULT);
  state.update.mockReset().mockResolvedValue(EXCEPTION);
  state.modalChildren = null;
});

describe('ReachRulesTab', () => {
  it('lists the rules by subnet with their site, reach and note, and the help line', () => {
    const html = renderToStaticMarkup(<ReachRulesTab />);
    expect(html.indexOf('192.0.2.0/24')).toBeLessThan(html.indexOf('192.0.2.64/26'));
    expect(html).toContain('Every site');
    expect(html).toContain('Branch 7');
    expect(html).toContain('>Routed<');
    expect(html).toContain('>Local<');
    expect(html).toContain('Branch template LANs');
    expect(html).toContain('2 rules');
    expect(html).toContain('VPN settings win');
    expect(html).toContain('covers every range inside it');
    expect(html).toContain('Add reach rule');
    expect(html).toContain('aria-label="Delete reach rule 192.0.2.64/26 at Branch 7"');
    expect(html).toContain('aria-label="Edit reach rule 192.0.2.0/24 for every site"');
  });

  it('hides the write actions from non-admins', () => {
    state.role = 'user';
    const html = renderToStaticMarkup(<ReachRulesTab />);
    expect(html).toContain('192.0.2.64/26');
    expect(html).not.toContain('Add reach rule');
    expect(html).not.toContain('Actions');
    expect(html).not.toContain('Delete reach rule');
  });

  it('shows the empty, loading and failed states', () => {
    state.rules = query({ data: [] });
    expect(renderToStaticMarkup(<ReachRulesTab />)).toContain('No reach rules yet.');
    state.rules = query({ isPending: true });
    expect(renderToStaticMarkup(<ReachRulesTab />)).toContain('Loading reach rules…');
    state.rules = query({ isError: true, error: new Error('500 Internal Server Error') });
    const failed = renderToStaticMarkup(<ReachRulesTab />);
    expect(failed).toContain('500 Internal Server Error');
    expect(failed).toContain('Retry');
  });
});

describe('ReachRuleModal', () => {
  it('adds through a form: Every site first, then the sites, and Local or Routed', () => {
    const html = renderToStaticMarkup(<ReachRuleModal rule={null} sites={SITES} sitesState="ready" onClose={() => {}} />);
    expectFormWiring(html, 'Add reach rule');
    expect(html).toContain('aria-label="Add reach rule"');
    expect(options(html)).toEqual([
      ['', 'Every site'],
      ['topology:1:N_2', 'Branch 2 (Example Org)'],
      ['topology:1:N_7', 'Branch 7 (Example Org)'],
      ['local', 'Local'],
      ['routed', 'Routed'],
    ]);
  });

  it('offers the cloud networks in their own group, after the sites', () => {
    const html = renderToStaticMarkup(
      <ReachRuleModal rule={null} sites={[VNET, ...SITES]} sitesState="ready" onClose={() => {}} />,
    );
    const group = /<optgroup label="Cloud networks">(.*?)<\/optgroup>/.exec(html);
    expect(options(group?.[1] ?? '')).toEqual([[VNET.site_key, 'hub (Example Subscription)']]);
    expect(options(html).slice(0, 4).map((o) => o[0])).toEqual([
      '',
      'topology:1:N_2',
      'topology:1:N_7',
      VNET.site_key,
    ]);
    expect(renderToStaticMarkup(<ReachRuleModal rule={null} sites={SITES} sitesState="ready" onClose={() => {}} />)).not.toContain(
      '<optgroup',
    );
  });

  it('saves a rule of a cloud network with its key and name, listed or not', async () => {
    const onClose = vi.fn();
    const cloudRule = rule({ id: 3, site_key: VNET.site_key, site_label: 'hub' });
    renderToStaticMarkup(<ReachRuleModal rule={cloudRule} sites={[VNET]} sitesState="ready" onClose={onClose} />);
    submit();
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(state.update).toHaveBeenCalledWith({
      id: 3,
      body: { subnet: '192.0.2.0/24', site_key: VNET.site_key, site_label: 'hub', reach: 'local', note: '' },
    });
    const gone = renderToStaticMarkup(<ReachRuleModal rule={cloudRule} sites={SITES} sitesState="ready" onClose={onClose} />);
    expect(gone).toMatch(/<optgroup label="Cloud networks"><option value="cloud:[^>]*>hub \(not in the latest discoveries\)/);
  });

  it('refuses an empty subnet or one address before sending anything', () => {
    renderToStaticMarkup(<ReachRuleModal rule={null} sites={SITES} sitesState="ready" onClose={() => {}} />);
    submit();
    renderToStaticMarkup(
      <ReachRuleModal rule={rule({ subnet: '192.0.2.1/32' })} sites={SITES} sitesState="ready" onClose={() => {}} />,
    );
    submit();
    expect(state.create).not.toHaveBeenCalled();
    expect(state.update).not.toHaveBeenCalled();
  });

  it('saves an edited rule with its site, the site name and the reach', async () => {
    const onClose = vi.fn();
    const html = renderToStaticMarkup(<ReachRuleModal rule={EXCEPTION} sites={SITES} sitesState="ready" onClose={onClose} />);
    expectFormWiring(html, 'Save reach rule');
    expect(html).toContain('value="192.0.2.64/26"');
    submit();
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(state.update).toHaveBeenCalledWith({
      id: 2,
      body: { subnet: '192.0.2.64/26', site_key: 'topology:1:N_7', site_label: 'Branch 7', reach: 'routed', note: '' },
    });
  });

  it('keeps the dialog open on a duplicate', async () => {
    const onClose = vi.fn();
    state.update.mockRejectedValue(new CustomDataError('192.0.2.0/24 has a reach rule for every site already.', 409));
    renderToStaticMarkup(<ReachRuleModal rule={DEFAULT} sites={SITES} sitesState="ready" onClose={onClose} />);
    submit();
    await vi.waitFor(() => expect(state.update).toHaveBeenCalled());
    expect(onClose).not.toHaveBeenCalled();
  });

  it('keeps an edited rule’s site a choice when the collections no longer list it', () => {
    const html = renderToStaticMarkup(<ReachRuleModal rule={EXCEPTION} sites={[]} sitesState="failed" onClose={() => {}} />);
    expect(options(html)).toContainEqual(['topology:1:N_7', 'Branch 7 (not in the latest collections)']);
    expect(html).toContain('The sites could not be loaded');
  });
});
