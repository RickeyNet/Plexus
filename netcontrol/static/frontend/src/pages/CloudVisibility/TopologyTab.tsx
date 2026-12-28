import { useId, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';

import { type CloudConnection, type CloudResource, useCloudTopology } from '@/api/cloud';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { ShowMoreButton } from '@/components/ShowMoreButton';
import { StatGrid, StatTile } from '@/components/StatTile';
import { capitalize, cloudTerms } from '@/lib/cloudProviderTerms';
import { useShowMore } from '@/lib/useShowMore';
import { countLabel } from '@/lib/formatCount';
import {
  attachmentBucketLabel,
  attachmentBucketTone,
  connectionMetadataSummary,
  formatCount,
  indexConnectionsByUid,
  isAttachmentConnection,
  isGatewayResourceType,
  isRouteResourceType,
  providerLabel,
  resourceMetadataSummary,
  topologyConnectionLabel,
  topologyResourceTypeLabel,
} from './helpers';
import type { CloudFilterState } from './CloudVisibility';

interface Props {
  filter: CloudFilterState;
}

type RouteFilter = 'all' | 'flagged' | 'public-egress' | 'hybrid-path';

interface RouteHighlight {
  tone: string;
  text: string;
}

interface LinkItem {
  key: string;
  label: string;
  tone: string;
  target: string;
  detail: string;
}

interface LinkGroup {
  label: string;
  tone: string;
  items: { key: string; target: string; detail: string }[];
}

interface RouteRow {
  id: number;
  name: string;
  provider: string;
  type: string;
  destination: string;
  details: string;
  attachmentGroups: LinkGroup[];
  pathGroups: LinkGroup[];
  highlights: RouteHighlight[];
}

interface ProviderGroup {
  provider: string;
  resources: CloudResource[];
  connections: CloudConnection[];
  hybridLinks: { cloud_resource_uid?: string }[];
  routeRows?: RouteRow[];
}

function compactDetail(detail: string, duplicates: (string | undefined)[] = []): string {
  const dups = new Set(duplicates.map((v) => String(v ?? '').trim().toLowerCase()).filter(Boolean));
  const parts = String(detail ?? '')
    .split('|')
    .map((p) => p.trim())
    .filter(Boolean)
    .filter((p, i, all) => {
      const n = p.toLowerCase();
      return n && !dups.has(n) && all.findIndex((c) => c.toLowerCase() === n) === i;
    });
  return parts.join(' | ');
}

function groupLinkItems(items: LinkItem[]): LinkGroup[] {
  const groups = new Map<string, LinkGroup>();
  for (const item of items) {
    const label = item.label || 'Link';
    const tone = item.tone || 'info';
    const key = `${tone}:${label}`;
    let g = groups.get(key);
    if (!g) {
      g = { label, tone, items: [] };
      groups.set(key, g);
    }
    g.items.push({ key: item.key, target: item.target || '-', detail: item.detail || '' });
  }
  return [...groups.values()];
}

function looksPublicNextHop(value: unknown): boolean {
  const n = String(value ?? '').trim().toLowerCase();
  return n.includes('internet') || n.includes('nat') || n.includes('egress');
}

function isPublicRouteDestination(value: unknown): boolean {
  const n = String(value ?? '').trim().toLowerCase();
  return n.includes('0.0.0.0/0') || n.includes('::/0') || n === 'internet';
}

function isHybridConnectionType(t: unknown): boolean {
  const n = String(t ?? '').trim().toLowerCase();
  return n.includes('vpn') || n.includes('ipsec') || n.includes('expressroute') || n.includes('direct_connect') || n.includes('interconnect') || n.includes('router_attachment');
}

function isHybridResourceType(t: unknown): boolean {
  const n = String(t ?? '').trim().toLowerCase();
  return ['direct_connect', 'expressroute', 'virtual_network_gateway', 'local_network_gateway', 'ha_vpn_gateway', 'cloud_router', 'interconnect_attachment', 'vpn_gateway', 'vpn_tunnel'].includes(n);
}

function buildRouteRowsForGroup(group: ProviderGroup, lookup: Map<string, CloudResource>): RouteRow[] {
  // Built once per group: each route row reads its links from the index, and
  // the hybrid-path test does not depend on the row.
  const { bySource, byTarget } = indexConnectionsByUid(group.connections);
  const hybridUids = new Set(group.hybridLinks.map((l) => String(l.cloud_resource_uid ?? '')).filter(Boolean));
  const hybridPath = group.connections.some((c) => {
    const src = String(c.source_resource_uid ?? '');
    const tgt = String(c.target_resource_uid ?? '');
    return (
      hybridUids.has(src) ||
      hybridUids.has(tgt) ||
      isHybridConnectionType(c.connection_type) ||
      isHybridResourceType(lookup.get(src)?.resource_type) ||
      isHybridResourceType(lookup.get(tgt)?.resource_type)
    );
  });

  return group.resources
    .filter((r) => isRouteResourceType(r.resource_type))
    .map((routeResource) => {
      const routeUid = String(routeResource.resource_uid ?? '');
      const destination = String(routeResource.cidr ?? '').trim();
      const incoming = byTarget.get(routeUid) ?? [];
      const outgoing = bySource.get(routeUid) ?? [];

      const attachedTo: LinkItem[] = incoming.map((c) => {
        const sourceUid = String(c.source_resource_uid ?? '');
        const sourceResource = lookup.get(sourceUid);
        const detail = compactDetail(connectionMetadataSummary(c), [c.source_name, sourceResource?.name, destination]);
        return {
          key: String(c.id),
          label: topologyConnectionLabel(c.connection_type, group.provider, c.metadata as Record<string, unknown>),
          tone: attachmentBucketTone(attachmentBucketLabel(c.connection_type)),
          target: c.source_name || sourceResource?.name || sourceUid || '-',
          detail,
        };
      });

      const pathParts: LinkItem[] = outgoing.map((c) => {
        const targetUid = String(c.target_resource_uid ?? '');
        const targetResource = lookup.get(targetUid);
        const targetLabel = c.target_name || targetResource?.name || targetUid || '-';
        const detail = compactDetail(connectionMetadataSummary(c), [targetLabel, destination]);
        return {
          key: String(c.id),
          label: topologyConnectionLabel(c.connection_type, group.provider, c.metadata as Record<string, unknown>),
          tone: attachmentBucketTone(attachmentBucketLabel(c.connection_type)),
          target: targetLabel,
          detail,
        };
      });

      if (!pathParts.length) {
        const md = (routeResource.metadata && typeof routeResource.metadata === 'object'
          ? (routeResource.metadata as Record<string, unknown>)
          : {}) as Record<string, unknown>;
        if (md.next_hop) {
          pathParts.push({
            key: 'next-hop',
            label: 'Next Hop',
            tone: 'secondary',
            target: String(md.next_hop),
            detail: md.destination ? String(md.destination) : '',
          });
        }
      }

      // Highlights
      const highlights: RouteHighlight[] = [];
      const md = (routeResource.metadata && typeof routeResource.metadata === 'object'
        ? (routeResource.metadata as Record<string, unknown>)
        : {}) as Record<string, unknown>;
      const hasPublicDest = isPublicRouteDestination(routeResource.cidr || md.destination || '');
      const hasPublicHop = outgoing.some((c) => {
        const tgt = lookup.get(String(c.target_resource_uid ?? ''));
        return (
          looksPublicNextHop(c.connection_type) ||
          looksPublicNextHop(c.target_name) ||
          looksPublicNextHop(tgt?.name) ||
          looksPublicNextHop(tgt?.resource_type) ||
          looksPublicNextHop((c.metadata as Record<string, unknown> | undefined)?.destination)
        );
      }) || looksPublicNextHop(md.next_hop);

      if (hasPublicDest && hasPublicHop) highlights.push({ tone: 'warning', text: 'Public egress' });
      if (hybridPath) highlights.push({ tone: 'success', text: 'Hybrid path' });

      return {
        id: routeResource.id,
        name: routeResource.name || routeUid || '-',
        provider: group.provider,
        type: String(routeResource.resource_type ?? ''),
        destination: routeResource.cidr || '-',
        details: resourceMetadataSummary(routeResource),
        attachmentGroups: groupLinkItems(attachedTo),
        pathGroups: groupLinkItems(pathParts),
        highlights,
      };
    });
}

export function TopologyTab({ filter }: Props) {
  const topology = useCloudTopology({
    provider: filter.provider || undefined,
    account_id: filter.accountId,
  });
  const { data } = topology;
  const fid = useId();
  const [routeFilter, setRouteFilter] = useState<RouteFilter>('all');

  const resources = useMemo(() => data?.resources ?? [], [data?.resources]);
  const connections = useMemo(() => data?.connections ?? [], [data?.connections]);
  const hybridLinks = useMemo(() => data?.hybrid_links ?? [], [data?.hybrid_links]);
  const summary = data?.summary ?? {};

  const lookup = useMemo(() => {
    const m = new Map<string, CloudResource>();
    for (const r of resources) {
      const uid = String(r.resource_uid ?? '');
      if (uid) m.set(uid, r);
    }
    return m;
  }, [resources]);

  const providerGroups = useMemo<ProviderGroup[]>(() => {
    const ps = new Set<string>();
    resources.forEach((r) => r.provider && ps.add(String(r.provider).toLowerCase()));
    connections.forEach((c) => c.provider && ps.add(String(c.provider).toLowerCase()));
    hybridLinks.forEach((l) => l.provider && ps.add(String(l.provider).toLowerCase()));
    return [...ps].sort().map((provider) => ({
      provider,
      resources: resources.filter((r) => String(r.provider ?? '').toLowerCase() === provider),
      connections: connections.filter((c) => String(c.provider ?? '').toLowerCase() === provider),
      hybridLinks: hybridLinks.filter((l) => String(l.provider ?? '').toLowerCase() === provider),
    }));
  }, [resources, connections, hybridLinks]);

  const routeGroups = useMemo<ProviderGroup[]>(
    () =>
      providerGroups
        .map((g) => ({ ...g, routeRows: buildRouteRowsForGroup(g, lookup) }))
        .filter((g) => g.routeRows && g.routeRows.length),
    [providerGroups, lookup],
  );

  const routeMatches = (row: RouteRow): boolean => {
    if (routeFilter === 'flagged') return row.highlights.length > 0;
    if (routeFilter === 'public-egress') return row.highlights.some((h) => h.text.toLowerCase() === 'public egress');
    if (routeFilter === 'hybrid-path') return row.highlights.some((h) => h.text.toLowerCase() === 'hybrid path');
    return true;
  };

  const filteredRouteGroups = routeGroups
    .map((g) => ({ ...g, routeRows: (g.routeRows ?? []).filter(routeMatches) }))
    .filter((g) => g.routeRows && g.routeRows.length);

  const totalRouteRows = routeGroups.reduce((s, g) => s + (g.routeRows?.length ?? 0), 0);
  const filteredRouteRows = filteredRouteGroups.reduce((s, g) => s + (g.routeRows?.length ?? 0), 0);

  // Header search opens a resource as /cloud-visibility/topology?resource=<id>:
  // that row is highlighted and listed first so the row cap cannot hide it.
  const [searchParams] = useSearchParams();
  const linkedResourceId = Number(searchParams.get('resource'));
  const orderedResources = useMemo(() => {
    const linked = resources.find((r) => r.id === linkedResourceId);
    return linked ? [linked, ...resources.filter((r) => r !== linked)] : resources;
  }, [resources, linkedResourceId]);
  const shownResources = useShowMore(orderedResources);
  const shownConnections = useShowMore(connections);
  const shownHybridLinks = useShowMore(hybridLinks);

  const routeResourceCount = resources.filter((r) => isRouteResourceType(r.resource_type)).length;
  const gatewayResourceCount = resources.filter((r) => isGatewayResourceType(r.resource_type)).length;
  const attachmentLinkCount = connections.filter((c) => isAttachmentConnection(c.connection_type)).length;

  if (topology.isError && !data) {
    return (
      <QueryError what="cloud topology" query={topology} />
    );
  }
  if (topology.isPending) return <LoadingState text="Loading topology…" />;

  return (
    <div className="stack">
      <StatGrid compact>
        <StatTile label={capitalize(cloudTerms(filter.provider).scopeTitlePlural)} value={summary.account_count ?? 0} />
        <StatTile label="Cloud Resources" value={summary.resource_count ?? 0} />
        <StatTile label="Cloud Links" value={summary.connection_count ?? 0} />
        <StatTile label="Route Objects" value={routeResourceCount} />
        <StatTile label="Gateways" value={gatewayResourceCount} />
        <StatTile label="Attachment Links" value={attachmentLinkCount} />
        <StatTile label="Hybrid Links" value={summary.hybrid_link_count ?? 0} />
      </StatGrid>

      {providerGroups.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 'var(--space-3)' }}>
          {providerGroups.map((g) => {
            const routeCount = g.resources.filter((r) => isRouteResourceType(r.resource_type)).length;
            const gatewayCount = g.resources.filter((r) => isGatewayResourceType(r.resource_type)).length;
            const buckets = new Map<string, number>();
            g.connections
              .filter((c) => isAttachmentConnection(c.connection_type))
              .forEach((c) => {
                const label = attachmentBucketLabel(c.connection_type);
                buckets.set(label, (buckets.get(label) ?? 0) + 1);
              });
            return (
              <div key={g.provider} className="card card-sm">
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.5rem', flexWrap: 'wrap', marginBottom: '0.5rem' }}>
                  <strong>{providerLabel(g.provider)}</strong>
                  <span className="text-muted" style={{ fontSize: '0.8rem' }}>
                    {countLabel(g.resources.length, 'resource', 'resources')} / {countLabel(g.connections.length, 'link', 'links')}
                  </span>
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.25rem' }}>
                  {routeCount > 0 && <span className="badge badge-info">{countLabel(routeCount, 'route object', 'route objects')}</span>}
                  {gatewayCount > 0 && <span className="badge badge-success">{countLabel(gatewayCount, 'gateway', 'gateways')}</span>}
                  {g.hybridLinks.length > 0 && <span className="badge badge-secondary">{countLabel(g.hybridLinks.length, 'hybrid link', 'hybrid links')}</span>}
                  {[...buckets.entries()]
                    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
                    .map(([label, count]) => (
                      <span key={label} className={`badge badge-${attachmentBucketTone(label)}`}>
                        {countLabel(count, `${label.toLowerCase()} link`, `${label.toLowerCase()} links`)}
                      </span>
                    ))}
                  {!routeCount && !gatewayCount && !g.hybridLinks.length && !buckets.size && (
                    <span className="text-muted">No route or attachment details</span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {routeGroups.length > 0 && (
        <div className="toolbar" style={{ alignItems: 'flex-end' }}>
          <div className="form-group" style={{ marginBottom: 0 }}>
            <label className="form-label" htmlFor={`${fid}-route-focus`}>Route focus</label>
            <select id={`${fid}-route-focus`} className="form-select" value={routeFilter} onChange={(e) => setRouteFilter(e.target.value as RouteFilter)}>
              <option value="all">All routes</option>
              <option value="flagged">Flagged routes</option>
              <option value="public-egress">Public egress</option>
              <option value="hybrid-path">Hybrid path</option>
            </select>
          </div>
          <span className="toolbar-spacer" />
          <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
            Showing {formatCount(filteredRouteRows)} of {countLabel(totalRouteRows, 'route object', 'route objects')}
          </span>
        </div>
      )}

      {filteredRouteGroups.length > 0 ? (
        <div className="stack stack-sm">
          {filteredRouteGroups.map((g) => (
            // Keyed by the route focus too, so a new focus starts from the first page.
            <RouteGroupCard key={`${g.provider}:${routeFilter}`} group={g} />
          ))}
        </div>
      ) : routeGroups.length > 0 ? (
        <EmptyState message="No route objects match the current route focus." description="Set Route focus to All routes to see every route object." />
      ) : null}

      <div>
        <h4 style={{ margin: '0 0 var(--space-2)' }}>Resources</h4>
        {!resources.length ? (
          <div className="card">
            <p className="text-muted" style={{ margin: 0 }}>No cloud resources yet. Run discovery on an account, subscription or project.</p>
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Provider</th><th>Type</th><th>Name</th><th>Region</th><th>CIDR</th><th>Status</th><th>Details</th>
                </tr>
              </thead>
              <tbody>
                {shownResources.visible.map((r) => (
                  <tr
                    key={r.id}
                    className={r.id === linkedResourceId ? 'row-selected' : undefined}
                    aria-current={r.id === linkedResourceId ? 'true' : undefined}
                  >
                    <td>{providerLabel(r.provider)}</td>
                    <td>{topologyResourceTypeLabel(r.resource_type, r.provider)}</td>
                    <td>{r.name || r.resource_uid}</td>
                    <td>{r.region ?? '-'}</td>
                    <td>{r.cidr ?? '-'}</td>
                    <td>{r.status ?? '-'}</td>
                    <td>{resourceMetadataSummary(r)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <ShowMoreButton hiddenCount={shownResources.hiddenCount} onClick={shownResources.showMore} style={{ marginTop: 'var(--space-2)' }} />
          </div>
        )}
      </div>

      <div>
        <h4 style={{ margin: '0 0 var(--space-2)' }}>Connections</h4>
        {!connections.length ? (
          <div className="card">
            <p className="text-muted" style={{ margin: 0 }}>No cloud-to-cloud links available.</p>
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Provider</th><th>From</th><th>To</th><th>Type</th><th>State</th><th>Details</th>
                </tr>
              </thead>
              <tbody>
                {shownConnections.visible.map((c) => (
                  <tr key={c.id}>
                    <td>{providerLabel(c.provider)}</td>
                    <td>{c.source_name || c.source_resource_uid || ''}</td>
                    <td>{c.target_name || c.target_resource_uid || ''}</td>
                    <td>{topologyConnectionLabel(c.connection_type, c.provider, c.metadata)}</td>
                    <td>{c.state ?? '-'}</td>
                    <td>{connectionMetadataSummary(c)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <ShowMoreButton hiddenCount={shownConnections.hiddenCount} onClick={shownConnections.showMore} style={{ marginTop: 'var(--space-2)' }} />
          </div>
        )}
      </div>

      <div>
        <h4 style={{ margin: '0 0 var(--space-2)' }}>Hybrid Links</h4>
        {!hybridLinks.length ? (
          <div className="card">
            <p className="text-muted" style={{ margin: 0 }}>No on-prem to cloud links mapped yet.</p>
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>On-Prem Host</th><th>Cloud Resource</th><th>Type</th><th>State</th>
                </tr>
              </thead>
              <tbody>
                {shownHybridLinks.visible.map((l) => (
                  <tr key={l.id}>
                    <td>{l.host_hostname || l.host_label || '-'}</td>
                    <td>{l.cloud_resource_name || l.cloud_resource_uid || '-'}</td>
                    <td>{topologyConnectionLabel(l.connection_type, l.provider)}</td>
                    <td>{l.state ?? '-'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <ShowMoreButton hiddenCount={shownHybridLinks.hiddenCount} onClick={shownHybridLinks.showMore} style={{ marginTop: 'var(--space-2)' }} />
          </div>
        )}
      </div>
    </div>
  );
}

function RouteGroupCard({ group }: { group: ProviderGroup }) {
  const rows = group.routeRows ?? [];
  const { visible, hiddenCount, showMore } = useShowMore(rows);
  return (
    <div className="card card-sm">
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 'var(--space-2)', flexWrap: 'wrap', marginBottom: 'var(--space-2)' }}>
        <strong>{providerLabel(group.provider)} Route Paths</strong>
        <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>{countLabel(rows.length, 'route object', 'route objects')}</span>
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table className="data-table">
          <thead>
            <tr>
              <th>Route object</th>
              <th>Attached to</th>
              <th>Path</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => (
              <tr key={row.id}>
                <td>
                  {row.name}
                  <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>
                    {topologyResourceTypeLabel(row.type, row.provider)} | {row.destination}
                  </div>
                  <div className="text-muted" style={{ fontSize: 'var(--text-xs)', marginTop: 'var(--space-1)' }}>{row.details}</div>
                </td>
                <td>
                  <LinkGroups groups={row.attachmentGroups} emptyLabel="No route associations" />
                </td>
                <td>
                  {row.highlights.length > 0 && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-1)', marginBottom: 'var(--space-1)' }}>
                      {row.highlights.map((h) => (
                        <span key={h.text} className={`badge badge-${h.tone}`}>{h.text}</span>
                      ))}
                    </div>
                  )}
                  <LinkGroups groups={row.pathGroups} emptyLabel="No route path details available" />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <ShowMoreButton hiddenCount={hiddenCount} onClick={showMore} style={{ marginTop: 'var(--space-2)' }} />
      </div>
    </div>
  );
}

function LinkGroups({ groups, emptyLabel }: { groups: LinkGroup[]; emptyLabel: string }) {
  if (!groups.length) return <span className="text-muted">{emptyLabel}</span>;
  return (
    <>
      {groups.map((g) => (
        <div key={`${g.tone}:${g.label}`} style={{ marginBottom: '0.45rem' }}>
          <div>
            <span className={`badge badge-${g.tone}`} style={{ marginRight: '0.35rem', marginBottom: '0.35rem' }}>{g.label}</span>
          </div>
          {g.items.map((item) => (
            <div key={item.key} style={{ paddingLeft: '0.15rem', marginTop: '0.1rem' }}>
              <div>{item.target}</div>
              {item.detail && <div className="text-muted" style={{ fontSize: '0.75rem' }}>{item.detail}</div>}
            </div>
          ))}
        </div>
      ))}
    </>
  );
}
