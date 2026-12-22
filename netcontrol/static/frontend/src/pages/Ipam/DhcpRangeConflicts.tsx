import { type DhcpRangeConflict, useDhcpRangeConflicts } from '@/api/ipam';
import { DataTable } from '@/components/DataTable';
import { QueryError } from '@/components/QueryError';

const SHOWN = 25;

/** What holds a fixed address, in words. */
function holder({ record }: DhcpRangeConflict): string {
  if (record.kind === 'inventory') return `Device ${record.hostname}`.trim();
  if (record.kind === 'interface') {
    return [`Device ${record.hostname}`.trim(), record.interface].filter(Boolean).join(', ');
  }
  const name = record.hostname || record.description;
  const source = record.source_name ? ` (from ${record.source_name})` : '';
  return `IPAM allocation${name ? ` ${name}` : ''}${source}`;
}

/** Fixed addresses a DHCP server could also lease out; nothing when there are none. */
export function DhcpRangeConflicts() {
  const query = useDhcpRangeConflicts();
  const failed = query.isError && query.data === undefined;
  const conflicts = query.data?.conflicts ?? [];
  if (!failed && conflicts.length === 0) return null;
  const more = conflicts.length - SHOWN;

  return (
    <div style={{ marginBottom: '0.75rem' }}>
      <div style={{ fontWeight: 600, marginBottom: '0.4rem' }}>Fixed addresses in a DHCP range</div>
      {failed ? (
        <QueryError what="fixed addresses in a DHCP range" query={query} />
      ) : (
        <>
          <div className="text-muted" style={{ fontSize: '0.88em', marginBottom: '0.5rem' }}>
            The DHCP server can lease these to another device. Move the address, or exclude it on the
            DHCP server.
          </div>
          <DataTable>
            <thead>
              <tr>
                <th>Address</th>
                <th>Held by</th>
                <th>Scope</th>
                <th>Server</th>
              </tr>
            </thead>
            <tbody>
              {conflicts.slice(0, SHOWN).map((c, i) => (
                <tr key={i}>
                  <td>{c.address}</td>
                  <td>{holder(c)}</td>
                  <td>{c.scope.name ? `${c.scope.name} (${c.scope.subnet})` : c.scope.subnet}</td>
                  <td>{c.server.name}</td>
                </tr>
              ))}
            </tbody>
          </DataTable>
          {more > 0 && (
            <div className="text-muted" style={{ fontSize: '0.8em', marginTop: '0.4rem' }}>
              …and {more} more.
            </div>
          )}
        </>
      )}
    </div>
  );
}
