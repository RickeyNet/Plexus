import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { Service, ServiceDetail, ServiceMember } from '@/api/serviceMonitoring';

import { ServiceDetailModal } from './ServiceDetailModal';
import { ServiceFormModal } from './ServiceFormModal';
import { ServiceListTab } from './ServiceListTab';

const state = vi.hoisted(() => ({
  auth: { role: 'admin', feature_access: [] as string[] } as Record<string, unknown>,
  services: null as unknown,
  detail: null as unknown,
  interfaces: [] as { if_name: string }[],
}));

const query = (data: unknown) => ({
  isError: false,
  isPending: data == null,
  isFetching: false,
  data: data ?? undefined,
  error: null,
  refetch: () => {},
});
const mutation = () => ({ isPending: false, mutate: vi.fn(), mutateAsync: async () => ({}), reset: () => {} });

// Rendered in place (no document.body in the node environment).
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children, footer }: { isOpen: boolean; title?: string; children: ReactNode; footer?: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}{footer}</div> : null,
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/lib/echart', () => ({ TimeSeriesChart: () => <div>uptime-chart</div> }));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useHostOptions: () => query([{ id: 12, hostname: 'edge-rtr-1', ip_address: '192.0.2.1', label: 'edge-rtr-1', group_id: 1, group_name: 'Lab' }]),
}));
vi.mock('@/api/deviceDetail', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/deviceDetail')>()),
  useInterfaceTimeSeries: () => query({ latest: state.interfaces }),
}));
vi.mock('@/api/serviceMonitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/serviceMonitoring')>()),
  useServices: () => query(state.services),
  useService: () => query(state.detail),
  useProbes: () => query({ probes: [{ id: 4, name: 'Portal health' }] }),
  useCreateService: () => mutation(),
  useUpdateService: () => mutation(),
  useDeleteService: () => mutation(),
  useEvaluateServices: () => mutation(),
}));

// Invented services in the shape of GET /api/monitoring/services.
function member(over: Partial<ServiceMember>): ServiceMember {
  return {
    id: 1, member_type: 'host', host_id: 12, hostname: 'edge-rtr-1', if_name: '', probe_id: null, probe_name: null,
    group_name: '', state: 'up', detail: '', ...over,
  };
}

function service(over: Partial<Service>): Service {
  return {
    id: 1,
    name: 'Web front',
    description: '',
    enabled: true,
    status: 'up',
    status_since: '2026-11-30T08:00:00Z',
    members: [member({ id: 1 })],
    sla: { uptime_target_pct: null, uptime_warning_pct: null, latency_target_ms: null, latency_warning_ms: null, window_days: 30 },
    sla_status: { uptime: { status: 'no_data', value: null }, latency: { status: 'no_data', value: null } },
    availability: { days: 30, uptime_pct: 99.5, latency_avg_ms: 12.4, packet_loss_avg_pct: null, down_seconds: 0, degraded_seconds: 0, unknown_seconds: 0 },
    created_by: 'admin',
    created_at: '2026-11-30T07:00:00Z',
    updated_at: '2026-11-30T07:00:00Z',
    ...over,
  };
}

const inRouter = (node: ReactNode, url = '/monitoring/services') =>
  renderToStaticMarkup(<MemoryRouter initialEntries={[url]}>{node}</MemoryRouter>);

const rows = () => [
  service({ id: 1, name: 'Alpha up' }),
  service({
    id: 2,
    name: 'Bravo degraded',
    status: 'degraded',
    members: [member({ id: 2, group_name: 'wan', state: 'down' }), member({ id: 3, group_name: 'wan' })],
    sla: { uptime_target_pct: 99.9, uptime_warning_pct: 99.5, latency_target_ms: null, latency_warning_ms: null, window_days: 30 },
    sla_status: { uptime: { status: 'warn', value: 99.6 }, latency: { status: 'no_data', value: null } },
  }),
  service({ id: 3, name: 'Charlie down', status: 'down', members: [member({ id: 4, state: 'down' })] }),
  service({ id: 4, name: 'Delta unknown', status: 'unknown', members: [], enabled: false }),
];

describe('ServiceListTab', () => {
  beforeEach(() => {
    state.auth = { role: 'admin', feature_access: [] };
    state.services = { services: [] };
  });

  it('shows the empty state, and the add button to a user who may write', () => {
    const html = inRouter(<ServiceListTab />);
    expect(html).toContain('No services defined');
    expect(html).toContain('+ Add service');
    expect(html).toContain('Evaluate now');
  });

  it('lists down and degraded services first, with members down and the SLA badges', () => {
    state.services = { services: rows() };
    const html = inRouter(<ServiceListTab />);
    const order = ['Charlie down', 'Bravo degraded', 'Delta unknown', 'Alpha up'].map((n) => html.indexOf(n));
    expect(order).toEqual([...order].sort((a, b) => a - b));
    expect(html).toContain('(1 down)');
    expect(html).toContain('Uptime: Warning');
    expect(html).not.toContain('Latency: ');
    expect(html).toContain('99.50%');
    expect(html).toContain('12.4 ms');
    expect(html).toContain('(disabled)');
    // The summary strip: 1 of each status.
    for (const label of ['Up', 'Degraded', 'Down', 'Unknown']) expect(html).toContain(`>${label}<`);
    expect(html).toContain('Delete service Charlie down');
  });

  it('says which member or redundancy group brought each service down', () => {
    state.services = { services: rows() };
    const html = inRouter(<ServiceListTab />);
    expect(html).toContain('Degraded: Redundancy group wan: 1 of 2 members down (edge-rtr-1)');
    expect(html).toContain('Down: Required member edge-rtr-1 down');
    expect(html).toContain('Unknown: The service has no members');
    expect(html).not.toContain('Service: ');
  });

  it('keeps the period in the URL and opens the detail the URL names', () => {
    state.services = { services: rows() };
    state.detail = { ...rows()[2], history: [], daily: [] };
    const html = inRouter(<ServiceListTab />, '/monitoring/services?days=90&service=3');
    expect(html).toContain('Uptime (90d)');
    expect(html).toContain('Service: Charlie down');
    expect(inRouter(<ServiceListTab />, '/monitoring/services?days=12')).toContain('Uptime (30d)');
  });

  it('is read only without monitoring.write', () => {
    state.auth = { role: 'user', feature_access: ['monitoring'] };
    state.services = { services: rows() };
    const html = inRouter(<ServiceListTab />);
    expect(html).not.toContain('+ Add service');
    expect(html).not.toContain('Evaluate now');
    expect(html).not.toContain('>Edit<');
  });

  it('lets monitoring.write change services, but leaves Evaluate now to admins', () => {
    state.auth = { role: 'user', feature_access: ['monitoring', 'monitoring.write'] };
    state.services = { services: rows() };
    const html = inRouter(<ServiceListTab />);
    expect(html).toContain('+ Add service');
    expect(html).toContain('>Edit<');
    expect(html).not.toContain('Evaluate now');
  });
});

describe('ServiceFormModal', () => {
  it('edits the members of each type with the redundancy group help', () => {
    state.interfaces = [{ if_name: 'Gi0/2' }, { if_name: 'Gi0/1' }];
    const html = renderToStaticMarkup(
      <ServiceFormModal
        service={service({
          members: [
            member({ id: 1, group_name: 'core' }),
            member({ id: 2, member_type: 'interface', if_name: 'Gi0/1' }),
            member({ id: 3, member_type: 'probe', host_id: null, hostname: null, probe_id: 4, probe_name: 'Portal health' }),
          ],
        })}
        onClose={() => {}}
      />,
    );
    expect(html).toContain('Edit service');
    expect(html).toContain('Members that share a redundancy group name are redundant with each other');
    expect(html).toContain('Members with no group are each required.');
    expect(html).toContain('value="core"');
    expect(html).toContain('<option value="Gi0/1" selected="">Gi0/1</option>');
    expect(html).toContain('<option value="4" selected="">Portal health</option>');
    expect(html).toContain('Uptime target (%)');
    expect(html).toContain('Window (days)');
  });

  it('lets the interface be typed when the host has no interface list', () => {
    state.interfaces = [];
    const html = renderToStaticMarkup(
      <ServiceFormModal service={service({ members: [member({ member_type: 'interface', if_name: 'Te1/0/1' })] })} onClose={() => {}} />,
    );
    expect(html).toMatch(/<input[^>]*aria-label="Interface"[^>]*value="Te1\/0\/1"/);
  });
});

describe('ServiceDetailModal', () => {
  it('groups the members, with the required ones first, and lists the history', () => {
    const detail: ServiceDetail = {
      ...service({
        name: 'Imaging backbone',
        status: 'degraded',
        members: [
          member({ id: 1, group_name: 'core', state: 'down', detail: 'host down' }),
          member({ id: 2, member_type: 'probe', host_id: null, hostname: null, probe_id: 4, probe_name: 'Portal health', detail: 'HTTP 200' }),
        ],
      }),
      history: [{ status: 'degraded', started_at: '2026-11-29T02:00:00Z', ended_at: null }],
      daily: [{ day: '2026-11-29', uptime_pct: 99.1 }, { day: '2026-11-30', uptime_pct: null }],
    };
    state.detail = detail;
    const html = inRouter(<ServiceDetailModal serviceId={1} days={30} onClose={() => {}} />);
    expect(html).toContain('Service: Imaging backbone');
    expect(html.indexOf('>Required<')).toBeLessThan(html.indexOf('Redundancy group: core'));
    expect(html).toContain('host down');
    expect(html).toContain('uptime-chart');
    expect(html).toContain('Status history');
    expect(html).toContain('>now<');
  });

  it('says what brought it down and links each member and its alerts', () => {
    state.detail = {
      ...service({
        name: 'Imaging backbone',
        status: 'down',
        members: [
          member({ id: 1, group_name: 'wan', state: 'down', detail: 'host down' }),
          member({ id: 2, group_name: 'wan', member_type: 'interface', if_name: 'Gi0/1', state: 'down', detail: 'oper down' }),
          member({ id: 3, member_type: 'probe', host_id: null, hostname: null, probe_id: 4, probe_name: 'Portal health' }),
        ],
      }),
      history: [],
      daily: [],
    } satisfies ServiceDetail;
    const html = inRouter(<ServiceDetailModal serviceId={1} days={30} onClose={() => {}} />);
    expect(html).toContain('Redundancy group wan: all 2 members down (edge-rtr-1, edge-rtr-1 Gi0/1)');
    expect(html).toContain('>all down<');
    expect(html).toContain('href="/devices/12"');
    expect(html).toContain('href="/devices/12/interfaces?if=Gi0%2F1"');
    expect(html).toContain('href="/monitoring/services/probes?probe=4"');
    expect(html).toContain('href="/monitoring/alerts?subject_kind=service&amp;subject_ref=1&amp;about=Imaging+backbone&amp;ack=all"');
  });
});
