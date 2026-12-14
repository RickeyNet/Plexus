// Tests of the integration entity detail view, rendered without a DOM: the
// same parts for a Meraki tunnel, a Cato site and an AWS VPN connection
// (vendor parity): state and why, the inventory device, the mute, a missed
// SLA target with its outages link, outages, state changes, measurements
// and related alerts.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { TopologyAvailabilityEntity, TopologyEntityDetail as Detail } from '@/api/monitoring';

import { TopologyEntityDetail } from './TopologyEntityDetail';
import { MUTE_FIELDS, tunnelEntity } from './topologyEntitiesTesting';

const state = vi.hoisted(() => ({ detail: undefined as unknown, outageArgs: [] as unknown[] }));

vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children }: { title?: string; children: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
    </div>
  ),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ alert: vi.fn(), confirm: vi.fn() }),
}));
vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: { role: 'admin' } }),
}));
vi.mock('@/api/compliance', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/compliance')>()),
  useInventoryGroups: () => ({ data: undefined }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/api/monitoring')>();
  const loaded = (data: unknown) => ({ data, error: null, isPending: false });
  const idle = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };
  return {
    ...real,
    useTopologyEntityDetail: () => loaded(state.detail),
    useTopologyAvailabilityOutages: (args: unknown) => {
      state.outageArgs.push(args);
      return loaded({
        outages: [{ started_at: '2026-12-01 10:00:00', ended_at: '2026-12-01 11:00:00', duration_seconds: 3600 }],
      });
    },
    useTopologyAvailabilityTransitions: () =>
      loaded({ transitions: [{ id: 1, transition_at: '2026-12-01 10:00:00', old_state: 'up', new_state: 'down' }] }),
    useTopologyEntityMetrics: () => loaded({ samples: [], summary: { avg_latency_ms: 31.5 } }),
    useUnmuteTopologyEntity: () => idle,
    useMuteTopologyEntity: () => idle,
    useBulkMuteTopologyEntities: () => idle,
  };
});

/** The detail of `entity` as the server sends it: matched to host 5, one missed uptime target, one alert. */
function detailOf(entity: TopologyAvailabilityEntity): Detail {
  return {
    period_days: 7,
    window_start: '2026-12-01 00:00:00',
    window_end: '2026-12-08 00:00:00',
    entity,
    sla: [
      {
        target_id: 3,
        target_name: 'Branch uptime',
        metric: 'uptime',
        value: 98.5,
        target_value: 99.9,
        warning_value: 99,
        status: 'breach',
        sample_count: 40,
        window_days: 30,
        window_start: '2026-11-08 00:00:00',
        window_end: '2026-12-08 00:00:00',
        evaluated_at: '2026-12-08 00:00:00',
        status_since: '2026-12-02 00:00:00',
      },
    ],
    host: { id: 5, hostname: 'branch-fw-1', ip_address: '192.0.2.5' },
    alerts: [
      {
        id: 77,
        host_id: 5,
        metric: `topology ${entity.entity_type}`,
        severity: 'critical',
        message: `${entity.name} is down (was up)`,
        acknowledged: false,
        created_at: '2026-12-01 10:00:00',
      },
    ],
  };
}

const PROVIDERS: { label: string; vendor: string; type: string; entity: TopologyAvailabilityEntity }[] = [
  { label: 'a Meraki tunnel', vendor: 'Meraki', type: 'tunnel', entity: tunnelEntity(1, { host_id: 5 }) },
  {
    label: 'a Cato site',
    vendor: 'Cato',
    type: 'site',
    entity: tunnelEntity(2, {
      provider: 'cato',
      org_ref: 3,
      entity_type: 'site',
      entity_id: '1001',
      name: 'Branch-2',
      raw_status: 'offline',
      host_id: 5,
      behind: { keys: ['host:5'], names: ['branch-fw-1'], hosts: [5] },
    }),
  },
  {
    label: 'an AWS VPN connection',
    vendor: 'AWS',
    type: 'VPN connection',
    entity: tunnelEntity(3, {
      provider: 'aws',
      org_ref: -1,
      entity_type: 'vpn_connection',
      entity_id: 'vpn-0abc',
      name: 'vpn-to-branch-3',
      raw_status: 'DOWN',
      host_id: 5,
      avg_latency_ms: 31.5,
      muted: true,
      mute: { ...MUTE_FIELDS, id: 4, scope: 'entity' },
    }),
  },
];

function render(entity: TopologyAvailabilityEntity): string {
  state.detail = detailOf(entity);
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={['/monitoring/availability/integrations?entity=x']}>
      <TopologyEntityDetail entity={entity} days={7} onClose={() => {}} />
    </MemoryRouter>,
  );
}

describe('TopologyEntityDetail', () => {
  for (const p of PROVIDERS) {
    it(`shows ${p.label} with the same parts as every provider`, () => {
      const html = render(p.entity);
      // State and why: what the vendor reports.
      expect(html).toContain(`${p.vendor} reports the ${p.type.toLowerCase()} &quot;${p.entity.raw_status}&quot;: down`);
      expect(html).toContain('<dt class="text-muted" style="overflow-wrap:anywhere">Status reported</dt>');
      // The inventory device it is matched to.
      expect(html).toContain('<a href="/devices/5" data-discover="true">branch-fw-1</a>');
      // The mute, and the button that changes it.
      expect(html).toContain('<section aria-label="Mute">');
      expect(html).toMatch(p.entity.muted ? /aria-label="Unmute / : /aria-label="Mute /);
      // A missed SLA target: by how much, against which target, and the outages behind it.
      expect(html).toContain('Uptime 98.500% is 1.400% below the target 99.900% of Branch uptime over 30 days');
      expect(html).toContain('days=30" data-discover="true">Outages over the 30 days</a>');
      // Outages and state changes of the period, and the related alert.
      expect(html).toContain('Outages (7d)');
      expect(html).toContain('State changes (7d)');
      expect(html).toContain('1h');
      expect(html).toContain(`<a href="/monitoring/alerts/77" data-discover="true">${p.entity.name} is down (was up)</a>`);
      expect(state.outageArgs.at(-1)).toMatchObject({
        provider: p.entity.provider,
        orgRef: p.entity.org_ref,
        entityType: p.entity.entity_type,
        entityId: p.entity.entity_id,
        includeMuted: true,
      });
    });
  }

  it('names the root cause an entity is down behind', () => {
    expect(render(PROVIDERS[1].entity)).toContain('Down behind branch-fw-1, which is down');
  });

  it('shows the measurements only of an entity its vendor measures', () => {
    expect(render(PROVIDERS[0].entity)).not.toContain('aria-label="Measurements"');
    expect(render(PROVIDERS[2].entity)).toContain('aria-label="Measurements"');
  });

  it('says when an entity is not matched to an inventory device and has raised no alert', () => {
    const entity = tunnelEntity(9, { current_state: 'up', raw_status: 'up' });
    state.detail = { ...detailOf(entity), host: null, alerts: [], sla: [] };
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <TopologyEntityDetail entity={entity} days={7} onClose={() => {}} />
      </MemoryRouter>,
    );
    expect(html).toContain('Not matched to an inventory device');
    expect(html).toContain('No alert has been raised about it.');
    expect(html).toContain('Up: nothing wrong reported.');
    // Every alert about it, its feeds' too, by its key: not a name search.
    const key = encodeURIComponent(`${entity.provider}:${entity.org_ref}:${entity.entity_type}:${entity.entity_id}`);
    expect(html).toContain(`href="/monitoring/alerts?subject_kind=entity&amp;subject_ref=${key}&amp;about=`);
    expect(html).toContain(`>All alerts of ${entity.name}</a>`);
  });
});
