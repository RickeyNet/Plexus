// Configure > Rules (syslog and trap kinds) and Suppressions, rendered without
// a DOM with invented data: a user without `monitoring.write` sees the rules
// and suppressions but no control that changes one (the server would refuse
// it with a 403).
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { SyslogActivity, SyslogRule } from '@/api/syslogRules';

import { SuppressionsTab } from './SuppressionsTab';
import { SyslogActivitySection } from './SyslogActivitySection';
import { SyslogRulesTab } from './SyslogRulesTab';
import { TrapRulesSection } from './TrapRulesSection';

const auth = vi.hoisted(() => ({ current: { role: 'admin' } as Record<string, unknown> }));
const READ_ONLY = { role: 'viewer', feature_access: ['monitoring'] };

const query = (data: unknown) => ({ isPending: false, isFetching: false, isError: false, data, error: null, refetch: () => {} });
const idle = { isPending: false, mutate: () => {}, mutateAsync: async () => ({}) };

vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: auth.current }),
}));
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, children }: { isOpen: boolean; children: ReactNode }) => (isOpen ? <div role="dialog">{children}</div> : null),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([]),
  useHostOptions: () => query([]),
}));

// Invented custom rules, one per source.
function customRule(source: 'syslog' | 'trap'): SyslogRule {
  return {
    id: 3,
    key: `${source}_lab`,
    source,
    metric: `${source}_${source}_lab`,
    name: `Lab ${source} rule`,
    description: '',
    builtin: false,
    enabled: true,
    severity: 'warning',
    match_type: source === 'trap' ? 'trap' : 'contains',
    pattern: 'lab',
    clear_pattern: '',
    tags: [],
    clear_tags: [],
    families: [],
    threshold_count: 1,
    threshold_window_seconds: 0,
    auto_resolve_minutes: 0,
    created_by: 'admin',
  } as unknown as SyslogRule;
}

vi.mock('@/api/syslogRules', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/syslogRules')>()),
  useSyslogRules: () => query([customRule('syslog')]),
  useTrapRules: () => query([customRule('trap')]),
  useSyslogActivity: () => ({ ...query(undefined), isPending: true }),
  useCreateSyslogRule: () => idle,
  useUpdateSyslogRule: () => idle,
  useDeleteSyslogRule: () => idle,
  usePatchBuiltinSyslogRule: () => idle,
  useTestSyslogMessage: () => idle,
  useCreateTrapRule: () => idle,
  useUpdateTrapRule: () => idle,
  useDeleteTrapRule: () => idle,
  usePatchBuiltinTrapRule: () => idle,
  useTestTrap: () => idle,
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useOpenAlertCountsByRule: () => query({ by_rule: {}, by_metric: {} }),
  useAlertSuppressions: () =>
    query([{ id: 2, name: 'Lab window', starts_at: '2026-01-01 00:00:00', ends_at: '2099-01-01 00:00:00', metric: 'cpu' }]),
  useDeleteSuppression: () => idle,
  useCreateSuppression: () => idle,
}));

function render(node: ReactNode): string {
  return renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);
}

const WRITE_LABELS = ['+ New Syslog Rule', '+ New Trap Rule', '>Edit</button>', '>Disable</button>'];

beforeEach(() => {
  auth.current = { role: 'admin' };
});

describe('rule and suppression write controls', () => {
  it('shows a user who may change monitoring every rule control', () => {
    const html = render(<SyslogRulesTab />) + render(<TrapRulesSection />);
    for (const label of WRITE_LABELS) expect(html).toContain(label);
    expect(html).not.toMatch(/<select[^>]*disabled=""[^>]*id="(syslog|trap)-sev-/);
    expect(render(<SuppressionsTab />)).toContain('+ New Suppression');
  });

  it('shows a read-only user the rules without New, Edit, Disable, Delete or a severity to change', () => {
    auth.current = READ_ONLY;
    const html = render(<SyslogRulesTab />) + render(<TrapRulesSection />);
    expect(html).toContain('Lab syslog rule');
    expect(html).toContain('Lab trap rule');
    for (const label of WRITE_LABELS) expect(html).not.toContain(label);
    expect(html).not.toContain('aria-label="Delete');
    for (const id of ['syslog-sev-syslog_lab', 'trap-sev-trap_lab']) {
      expect(html).toMatch(new RegExp(`<select[^>]*id="${id}"[^>]*disabled=""|<select[^>]*disabled=""[^>]*id="${id}"`));
    }
  });

  it('shows a read-only user the suppressions without New or Delete', () => {
    const write = render(<SuppressionsTab />);
    auth.current = READ_ONLY;
    const html = render(<SuppressionsTab />);
    expect(html).toContain('Lab window');
    expect(html).not.toContain('+ New Suppression');
    expect(html.match(/<button/g)?.length ?? 0).toBeLessThan(write.match(/<button/g)?.length ?? 0);
  });

  it('offers Create rule on an unmatched tag only with a handler', () => {
    const activity = {
      data: {
        hours: 24,
        limit: 5000,
        scanned: 3,
        truncated: false,
        oldest_at: '2026-01-01 00:00:00',
        matched: 0,
        unmatched: 3,
        unknown_source: 0,
        rules: [],
        triggers: { config_change: 0, repoll: 0, recollect: 0 },
        unmatched_tags: [
          { tag: 'LAB-EVENT', raw_tag: 'LAB-5-EVENT', program: '', count: 3, hosts: 1, device_types: [], last_at: '2026-01-01 00:00:00', sample: 'lab event', related: '' },
        ],
        unknown_sources: [],
        transports: { udp: 0, tcp: 3, tls: 0 },
      } as unknown as SyslogActivity,
      isPending: false,
      isFetching: false,
      error: null,
      refetch: () => {},
    };
    const props = { hours: 24, onHoursChange: () => {}, activity: activity as never, rules: [] };
    expect(render(<SyslogActivitySection {...props} onCreateRule={() => {}} />)).toContain('>Create rule</button>');
    const readOnly = render(<SyslogActivitySection {...props} />);
    expect(readOnly).toContain('LAB-5-EVENT');
    expect(readOnly).not.toContain('>Create rule</button>');
  });
});
