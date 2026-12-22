import { useDeviceNeighbors } from '@/api/deviceNeighbors';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { QueryError } from '@/components/QueryError';
import { TracePathLink } from '@/components/TracePathLink';
import { deviceMapPath } from '@/lib/mapPath';

const TITLE = <h3 style={{ margin: '0 0 0.5rem', fontSize: '1rem' }}>Neighbors</h3>;

/**
 * The devices this one hears over CDP and LLDP, one row per port: the
 * neighbor opens its device page (and, for who may open the map, the map on
 * it). Neighbors the user may not read are not sent. Nothing when none.
 */
export function NeighborsSection({ hostId }: { hostId: number }) {
  const query = useDeviceNeighbors(hostId);
  if (query.isError && !query.data) {
    return (
      <section className="card-inset" style={{ minWidth: 0 }} aria-label="Neighbors">
        {TITLE}
        <QueryError what="neighbors" query={query} />
      </section>
    );
  }
  const neighbors = query.data?.neighbors ?? [];
  if (neighbors.length === 0) return null;
  return (
    <section className="card-inset" style={{ minWidth: 0 }} aria-label="Neighbors">
      {TITLE}
      <DataTable compact aria-label="Neighbors of this device" maxHeight={280}>
        <thead>
          <tr>
            <th>This port</th>
            <th>Neighbor</th>
            <th>Its port</th>
            <th>Address</th>
            <th>Protocol</th>
            <th aria-label="Map" />
          </tr>
        </thead>
        <tbody>
          {neighbors.map((n) => (
            <tr key={`${n.local_interface}|${n.neighbor_host_id ?? n.neighbor_name}|${n.neighbor_interface}`}>
              <td>{n.local_interface || '-'}</td>
              <td>
                <DeviceLink hostId={n.neighbor_host_id} name={n.neighbor_name} address={n.neighbor_ip} />
              </td>
              <td>{n.neighbor_interface || '-'}</td>
              <td>{n.neighbor_ip || '-'}</td>
              <td>{n.protocol.toUpperCase() || '-'}</td>
              <td>
                {n.neighbor_host_id != null && (
                  <TracePathLink to={deviceMapPath(n.neighbor_host_id)} className="btn btn-sm btn-ghost" title={`Open the map zoomed in on ${n.neighbor_name}`}>
                    Show on map
                  </TracePathLink>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </DataTable>
    </section>
  );
}
