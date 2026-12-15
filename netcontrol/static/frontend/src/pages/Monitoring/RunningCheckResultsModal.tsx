import { useRunningCheckResults, type RunningCheck } from '@/api/runningChecks';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime, formatRelativeTime } from '@/lib/datetime';

import { RESULT_STATUS, RUN_ON_LABELS, checkExpects, checkReads } from './runningChecks';

// The newest result of a check on each device, failures first.
export function RunningCheckResultsModal({ check, onClose }: { check: RunningCheck; onClose: () => void }) {
  const query = useRunningCheckResults(check.id);
  const results = query.data?.results;
  return (
    <Modal
      isOpen
      onClose={onClose}
      size="large"
      title={`Results: ${check.name}`}
      footer={<button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>}
    >
      <p className="text-muted" style={{ marginTop: 0 }}>
        {checkReads(check)}. Expected: {checkExpects(check).toLowerCase()}.
        {query.data?.check.running && ' Running now…'}
      </p>
      {query.error && !results ? <QueryError what="the results" query={query} /> : query.isPending && <LoadingState />}
      {results && (results.length === 0 ? (
        <EmptyState
          message="No results yet"
          description="They appear after the first run. A device whose type cannot be read for this check has none."
        />
      ) : (
        <DataTable aria-label={`Results of ${check.name}`}>
          <thead>
            <tr>
              <th>Device</th>
              <th>Result</th>
              <th>Found</th>
              <th>Since</th>
              <th>Checked</th>
            </tr>
          </thead>
          <tbody>
            {results.map((r) => (
              <tr key={r.host_id}>
                <td><DeviceLink hostId={r.host_id} name={r.hostname} address={r.ip_address} /></td>
                <td><Badge tone={RESULT_STATUS[r.status].tone}>{RESULT_STATUS[r.status].label}</Badge></td>
                <td>{r.detail}</td>
                <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(r.status_since)}</td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  {formatRelativeTime(r.checked_at)}
                  <div className="text-muted" style={{ fontSize: '0.8em' }}>{RUN_ON_LABELS[r.run_on]}</div>
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      ))}
    </Modal>
  );
}
