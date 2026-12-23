import { type StateAreaDiff, type StateHostDiff } from '@/api/stateCaptures';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { Disclosure } from '@/components/Disclosure';
import { formatCount } from '@/lib/formatCount';

import { areaResult, countChange, hasDifference, worstFirst } from './stateCaptures';

/**
 * What differs on each device between two captures, the worst first. Shared
 * by the State Captures tab and a deployment's details, where `reasons` say
 * why a device breaks the deployment's rule.
 */
export function StateHostDiffs({ hosts }: { hosts: StateHostDiff[] }) {
  return (
    <div className="stack stack-sm">
      {worstFirst(hosts).map((host) => (
        <HostDiff key={host.host_id} host={host} />
      ))}
    </div>
  );
}

function HostDiff({ host }: { host: StateHostDiff }) {
  const failed = !!host.reasons?.length;
  return (
    <Disclosure
      title={host.hostname}
      badge={
        failed ? (
          <Badge tone="danger" size="sm">Failed</Badge>
        ) : hasDifference(host) ? (
          <Badge tone="warning" size="sm">Changed</Badge>
        ) : (
          <Badge tone="neutral" size="sm">Same</Badge>
        )
      }
      defaultOpen={failed}
    >
      {failed && (
        <ul style={{ margin: '0 0 0.5rem', paddingLeft: '1.25rem', color: 'var(--danger)', overflowWrap: 'anywhere' }}>
          {host.reasons?.map((reason) => <li key={reason}>{reason}</li>)}
        </ul>
      )}
      {host.before_error && <div className="text-muted">Earlier capture: {host.before_error}</div>}
      {host.after_error && <div className="text-muted">Later capture: {host.after_error}</div>}
      <DataTable>
        <thead>
          <tr><th>State</th><th>Entries</th><th>Result</th></tr>
        </thead>
        <tbody>
          {host.areas.map((row) => {
            const result = areaResult(row);
            return (
              <tr key={row.area}>
                <td>{row.label}</td>
                <td style={{ whiteSpace: 'nowrap' }}>{countChange(row)}</td>
                <td>
                  <Badge tone={result.tone} size="sm">{result.text}</Badge>
                  {row.error && <div className="text-muted" style={{ fontSize: '0.85rem' }}>{row.error}</div>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </DataTable>
      {host.areas.filter((row) => row.items.length > 0).map((row) => <AreaChanges key={row.area} row={row} />)}
      {host.host_id !== null && (
        <div style={{ marginTop: '0.5rem', fontSize: '0.85rem' }}>
          <DeviceLink hostId={host.host_id}>Open device page</DeviceLink>
        </div>
      )}
    </Disclosure>
  );
}

function AreaChanges({ row }: { row: StateAreaDiff }) {
  return (
    <section style={{ marginTop: '0.75rem' }}>
      <h5 style={{ margin: '0 0 0.25rem' }}>{row.label}</h5>
      <DataTable>
        <thead>
          <tr><th>Entry</th><th>Before</th><th>After</th></tr>
        </thead>
        <tbody>
          {row.items.map((change) => (
            <tr key={change.item}>
              <td style={{ overflowWrap: 'anywhere' }}>{change.item}</td>
              <td>{change.before ?? <span className="text-muted">Not there</span>}</td>
              <td style={change.worse ? { color: 'var(--danger)' } : undefined}>{change.after ?? 'Gone'}</td>
            </tr>
          ))}
        </tbody>
      </DataTable>
      {row.total > row.items.length && (
        <div className="text-muted" style={{ fontSize: '0.85rem' }}>
          The first {formatCount(row.items.length)} of {formatCount(row.total)} differences
        </div>
      )}
    </section>
  );
}
