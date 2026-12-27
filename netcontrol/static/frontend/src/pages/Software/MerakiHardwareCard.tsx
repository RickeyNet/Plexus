import { useVendorLifecycle } from '@/api/lifecycle';
import { CardHeader, Dash } from '@/components/CatalogueParts';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { QueryError } from '@/components/QueryError';

import { HardwareEoxBadge } from './HardwareEox';

/**
 * The Lifecycle tab's Meraki devices with a hardware status reported by the
 * Dashboard (they need no device type or notice). Renders nothing when there
 * is none. `search` narrows the list by name, model, serial, site or
 * organization.
 */
export function MerakiHardwareCard({ search }: { search: string }) {
  const q = useVendorLifecycle();
  if (q.isError && !q.data) return <QueryError what="Meraki hardware status" query={q} />;
  const all = q.data ?? [];
  if (all.length === 0) return null;
  const term = search.trim().toLowerCase();
  const rows = term
    ? all.filter((d) => [d.name, d.model, d.serial, d.site, d.org_name].some((v) => v.toLowerCase().includes(term)))
    : all;
  return (
    <div className="card">
      <CardHeader
        title="Meraki hardware"
        sub={`${rows.length.toLocaleString()} device${rows.length === 1 ? '' : 's'}${term ? ' matching the search' : ''} · status and dates from the Meraki Dashboard`}
      />
      {rows.length === 0 ? (
        <EmptyState compact message="No Meraki device matches the search." />
      ) : (
        <DataTable compact aria-label="Meraki hardware lifecycle">
          <thead>
            <tr>
              <th>Device</th>
              <th>Model</th>
              <th>Site</th>
              <th>Status</th>
              <th>End of sale</th>
              <th>End of support</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((d) => (
              <tr key={d.device_key}>
                <td>
                  <DeviceLink hostId={d.host_id} name={d.name} style={{ fontWeight: 600 }} />
                  <div className="text-muted" style={{ fontSize: '0.85em' }}>
                    {d.serial}
                  </div>
                </td>
                <td>{d.model || <Dash />}</td>
                <td>{[d.org_name, d.site].filter(Boolean).join(' · ') || <Dash />}</td>
                <td>
                  <HardwareEoxBadge device={d} />
                </td>
                <td>{d.eox_end_of_sale || <Dash />}</td>
                <td>{d.eox_end_of_support || <Dash />}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </div>
  );
}
