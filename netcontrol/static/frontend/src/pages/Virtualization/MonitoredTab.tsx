import { useState } from 'react';
import { Link } from 'react-router';

import { type VirtualizationHealth, useVirtualizationHealth } from '@/api/virtualization';
import { CardHeader, CatalogueBody, Dash } from '@/components/CatalogueParts';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { byHealthState, healthProviderLabel, matchesHealthSearch } from '@/lib/virtualizationHealth';

import { HealthAlerts, HealthLine, HealthLinks, HealthLoad, HealthState } from './HealthParts';
import { useIsPhone } from './virtualizationHooks';

const KINDS = {
  hosts: {
    title: 'Hosts',
    one: 'host',
    many: 'hosts',
    empty: 'No hosts are reported yet.',
    how: 'The hosts of a VMware vSphere source (Topology > Sources) and the Windows servers with Hyper-V whose agent reports appear here with their state, load and alerts. A host you add to a cluster by hand is listed in that cluster.',
  },
  datastores: {
    title: 'Datastores',
    one: 'datastore',
    many: 'datastores',
    empty: 'No datastores are reported yet.',
    how: 'Add a VMware vSphere source or install the Windows agent on a Hyper-V server to see datastores, Cluster Shared Volumes and local volumes used by virtual machines.',
  },
} as const;

function sourceText(h: VirtualizationHealth): string {
  const provider = healthProviderLabel(h.provider);
  return h.source && h.source !== provider ? `${provider} · ${h.source}` : provider;
}

function Name({ h }: { h: VirtualizationHealth }) {
  return h.host_id !== null ? <DeviceLink hostId={h.host_id} name={h.name} /> : <>{h.name}</>;
}

function ClusterName({ h }: { h: VirtualizationHealth }) {
  if (!h.cluster) return <Dash />;
  return h.cluster_id !== null ? <Link to={`/virtualization/clusters?cluster=${h.cluster_id}`}>{h.cluster}</Link> : <>{h.cluster}</>;
}

/**
 * The Hosts or the Datastores tab: what the vSphere sources and the Hyper-V
 * servers report, the ones that need attention first, each with its state,
 * load, open alerts and links to its history page, its inventory device and
 * the map. A table at desktop width, one block per record at phone width.
 */
export function MonitoredTab({ kind }: { kind: keyof typeof KINDS }) {
  const words = KINDS[kind];
  const q = useVirtualizationHealth();
  const phone = useIsPhone();
  const [search, setSearch] = useState('');
  const all = q.data?.[kind] ?? [];
  const needle = search.trim().toLowerCase();
  const rows = all.filter((h) => matchesHealthSearch(h, needle)).sort(byHealthState);
  const isHosts = kind === 'hosts';

  return (
    <div className="card">
      <CardHeader title={words.title} sub={q.data && `${all.length.toLocaleString()} ${all.length === 1 ? words.one : words.many}`} />
      {all.length > 0 && (
        <input
          type="search"
          className="form-input"
          placeholder={isHosts ? 'Name, source, cluster or state' : 'Name, source or state'}
          aria-label={`Search ${words.many}`}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          style={{ width: phone ? '100%' : 260, marginBottom: '0.75rem' }}
        />
      )}
      <CatalogueBody
        query={{ ...q, data: q.data?.[kind] }}
        what={words.many}
        rows={rows}
        empty={
          needle ? (
            <EmptyState compact message={`No ${words.one} matches the search.`} />
          ) : (
            <EmptyState compact message={words.empty} description={words.how} />
          )
        }
      >
        {phone ? (
          <ul aria-label={words.title} style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 'var(--space-3)' }}>
            {rows.map((h) => (
              <li key={h.entity} style={{ borderTop: '1px solid var(--border)', paddingTop: 'var(--space-3)', minWidth: 0 }}>
                <div style={{ fontWeight: 600, overflowWrap: 'anywhere' }}>
                  <Name h={h} />
                </div>
                <div className="text-muted" style={{ fontSize: '0.88em', overflowWrap: 'anywhere' }}>
                  {sourceText(h)}
                  {isHosts && h.cluster ? ` · ${h.cluster}` : ''}
                </div>
                <HealthLine health={h} />
                <div style={{ marginTop: '0.35rem' }}>
                  <HealthLinks health={h} />
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <DataTable compact aria-label={words.title}>
            <thead>
              <tr>
                <th>Name</th>
                <th>Source</th>
                {isHosts && <th>Cluster</th>}
                <th>State</th>
                <th>Load</th>
                <th>Alerts</th>
                <th>Open</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((h) => (
                <tr key={h.entity}>
                  <td style={{ fontWeight: 600 }}>
                    <Name h={h} />
                  </td>
                  <td>{sourceText(h)}</td>
                  {isHosts && (
                    <td>
                      <ClusterName h={h} />
                    </td>
                  )}
                  <td>
                    <HealthState health={h} />
                  </td>
                  <td>
                    <HealthLoad health={h} />
                  </td>
                  <td>
                    <HealthAlerts health={h} />
                  </td>
                  <td>
                    <HealthLinks health={h} />
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        )}
      </CatalogueBody>
    </div>
  );
}
