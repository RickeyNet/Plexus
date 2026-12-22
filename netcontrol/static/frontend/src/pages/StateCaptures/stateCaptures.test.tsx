// State Captures: the list, one capture, a comparison, the state section of a
// deployment and the helpers behind them. Rendered without a DOM; the API
// hooks are mocked with invented data.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { DeploymentState, StateAreaDiff, StateCapture, StateHostDiff } from '@/api/stateCaptures';
import { DeploymentStateSection } from '@/pages/Deployments/DeploymentStateSection';
import { NewDeploymentModal } from '@/pages/Deployments/NewDeploymentModal';

import {
  areaResult,
  captureTitle,
  checksFromDraft,
  countChange,
  DEFAULT_CHECKS,
  differenceSummary,
  limitDraft,
  limitError,
  limitsText,
  worstFirst,
} from './stateCaptures';
import { StateCapturesTab } from './StateCapturesTab';

const { query, state } = vi.hoisted(() => ({
  query: (data: unknown) => ({ isError: false, isPending: false, data, error: null, refetch: () => {} }),
  state: { captures: [] as unknown[], auth: {} as Record<string, unknown>, deployment: null as unknown },
}));

const CAPTURE: StateCapture = {
  id: 7,
  name: 'Before recabling',
  group_id: 4,
  group_name: 'Edge',
  deployment_id: null,
  deployment_name: null,
  phase: '',
  created_by: 'operator-a',
  created_at: '2026-12-14 08:00:00',
  finished_at: '2026-12-14 08:01:00',
  status: 'partial',
  hosts_total: 2,
  hosts_ok: 1,
  hosts_partial: 0,
  hosts_failed: 1,
  hosts_skipped: 0,
};
const AFTER: StateCapture = { ...CAPTURE, id: 8, name: '', deployment_id: 3, deployment_name: 'New uplink', phase: 'after' };
const HOSTS = [
  {
    id: 1, host_id: 1, hostname: 'edge-a', ip_address: '192.0.2.1', device_type: 'cisco_xe', status: 'partial',
    error: '', finished_at: '2026-12-14 08:01:00',
    areas: {
      routes: { status: 'ok', error: '', count: 1200 },
      mac: { status: 'failed', error: 'The device did not finish answering in time', count: 0 },
    },
  },
  {
    id: 2, host_id: 2, hostname: 'edge-b', ip_address: '192.0.2.2', device_type: 'cisco_xe', status: 'failed',
    error: 'No answer over SSH', finished_at: '2026-12-14 08:01:00', areas: {},
  },
];

const area = (change: Partial<StateAreaDiff>): StateAreaDiff => ({
  area: 'neighbors', label: 'Routing neighbors', result: 'same', before: 2, after: 2, error: '', total: 0, lost: 0,
  items: [], ...change,
});
const host = (id: number, hostname: string, areas: StateAreaDiff[], reasons?: string[]): StateHostDiff => ({
  host_id: id, hostname, before_error: '', after_error: '', areas, reasons,
});
const LOST = area({
  result: 'changed', after: 1, total: 1, lost: 1,
  items: [{ item: 'BGP 192.0.2.9', before: 'Established', after: null, worse: true }],
});

vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog"><h3>{title}</h3>{children}{footer}</div>
  ),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/inventory', () => ({
  useInventoryGroupsFull: () => query([]),
  useInventoryGroups: () => query([]),
}));
vi.mock('@/api/jobs', () => ({ useJobCredentials: () => query([]) }));
vi.mock('@/api/stateCaptures', () => ({
  STATE_CAPTURE_PAGE: 50,
  useStateCaptures: () => query(state.captures),
  useStateCapture: () => query({ ...CAPTURE, hosts: HOSTS }),
  useCompareStateCaptures: () =>
    query({ before: CAPTURE, after: AFTER, hosts: [host(1, 'edge-a', [area({})]), host(2, 'edge-b', [LOST])] }),
  useStartStateCapture: () => ({ mutate: () => {}, isPending: false, error: null }),
  useDeploymentState: () => query(state.deployment),
}));
vi.mock('@tanstack/react-query', async (original) => ({
  ...(await original<typeof import('@tanstack/react-query')>()),
  useQuery: () => query([]),
  useMutation: () => ({ mutate: () => {}, isPending: false, error: null }),
  useQueryClient: () => ({}),
}));

const render = (node: ReactNode, path = '/') =>
  renderToStaticMarkup(<MemoryRouter initialEntries={[path]}>{node}</MemoryRouter>);

beforeEach(() => {
  state.captures = [AFTER, CAPTURE];
  state.auth = { role: 'admin' };
});

describe('State Captures tab', () => {
  it('lists the captures on demand and those of deployments', () => {
    const html = render(<StateCapturesTab />);
    expect(html).toContain('Before recabling');
    expect(html).toContain('After New uplink');
    expect(html).toContain('Edge (2 devices)');
    expect(html).toContain('+ Capture State');
  });

  it('offers a new capture only to a user who may take one', () => {
    state.auth = { role: 'user', feature_access: ['deployments'] };
    expect(render(<StateCapturesTab />)).not.toContain('+ Capture State');
  });

  it('says when nothing has been captured', () => {
    state.captures = [];
    expect(render(<StateCapturesTab />)).toContain('No state has been captured yet');
  });

  it('opens a capture with its counts and what was not read', () => {
    const html = render(<StateCapturesTab />, '/?capture=7');
    expect(html).toContain('1,200');
    expect(html).toContain('MAC: The device did not finish answering in time');
    expect(html).toContain('No answer over SSH');
  });

  it('opens a comparison, the changed device first', () => {
    const html = render(<StateCapturesTab />, '/?capture=7&compare=8');
    expect(html).toContain('State changed on 1 of 2 devices');
    expect(html).toContain('BGP 192.0.2.9');
    expect(html.indexOf('edge-b')).toBeLessThan(html.indexOf('edge-a'));
  });
});

describe('the state section of a deployment', () => {
  const show = (change: Partial<DeploymentState>, status = 'verified') => {
    state.deployment = { state_checks: DEFAULT_CHECKS, before: CAPTURE, after: AFTER, hosts: [], ...change };
    return render(<DeploymentStateSection deployment={{ id: 3, status }} />);
  };

  it('shows the limits and why a device fails them', () => {
    const reason = 'Routing neighbors lost (1, limit 0): BGP 192.0.2.9';
    const html = show({ hosts: [host(2, 'edge-b', [LOST], [reason])] }, 'verification_failed');
    expect(html).toContain('Routing neighbors lost: 0');
    expect(html).toContain(reason);
    expect(html).toMatch(/<details[^>]*open/);
  });

  it('says why there is nothing to compare', () => {
    expect(show({ before: null, after: null }, 'planning')).toContain('Not captured.');
    expect(show({ after: null }, 'verifying')).toContain('The capture after it follows');
    expect(show({ after: null }, 'failed')).toContain('There is no capture after it');
    expect(show({ state_checks: { ...DEFAULT_CHECKS, enabled: false } })).toContain('is not captured for this deployment');
  });
});

describe('New Deployment', () => {
  it('offers the limits with their defaults', () => {
    const html = render(<NewDeploymentModal isOpen onClose={() => {}} onCreated={() => {}} />);
    expect(html).toContain('Routing neighbors lost');
    expect(html).toMatch(/value="10"/);
  });
});

describe('state capture helpers', () => {
  it('names a capture', () => {
    expect(captureTitle({ ...CAPTURE, name: '' })).toBe('Capture #7');
    expect(captureTitle({ ...AFTER, phase: 'before', deployment_name: null })).toBe('Before deployment #3');
  });

  it('words the result of an area', () => {
    expect(countChange({ before: 1200, after: null })).toBe('1,200 → -');
    expect(areaResult(LOST)).toEqual({ text: '1 lost', tone: 'warning' });
    expect(areaResult(area({ result: 'changed', total: 3 })).text).toBe('3 changed');
    expect(areaResult(area({ result: 'unread' })).tone).toBe('danger');
    expect(areaResult(area({ result: 'not_compared' })).text).toBe('Not compared');
  });

  it('puts failing devices first, then changed ones', () => {
    const hosts = [host(1, 'a', [area({})]), host(2, 'b', [LOST]), host(3, 'c', [LOST], ['lost'])];
    expect(worstFirst(hosts).map((h) => h.hostname)).toEqual(['c', 'b', 'a']);
    expect(differenceSummary(hosts)).toBe('State changed on 2 of 3 devices');
    expect(differenceSummary(hosts.slice(0, 1))).toBe('Nothing changed on 1 device');
  });

  it('turns the limit fields into checks, an empty one into no check', () => {
    const draft = { ...limitDraft(DEFAULT_CHECKS), mac_drop_pct: ' ' };
    const checks = checksFromDraft(true, draft);
    expect(checks).toEqual({ ...DEFAULT_CHECKS, mac_drop_pct: null });
    expect(limitsText(checks)).not.toContain('MAC');
    expect(limitsText(checks)).toContain('Routes lost: 10%');
  });

  it('refuses a limit that is no whole number in range', () => {
    expect(limitError('', true)).toBeUndefined();
    expect(limitError('100', true)).toBeUndefined();
    expect(limitError('101', true)).toContain('0 to 100');
    expect(limitError('-1', false)).toBeDefined();
    expect(limitError('1.5', false)).toBeDefined();
  });
});
