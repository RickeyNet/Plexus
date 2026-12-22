import type { ReactNode } from 'react';

import { upgradeBackupDownloadUrl, useUpgradeDeviceState } from '@/api/upgrades';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { differenceSummary } from '@/pages/StateCaptures/stateCaptures';
import { StateHostDiffs } from '@/pages/StateCaptures/StateHostDiffs';

/** What a device held before the reload and holds after it, and what it lost. */
export function UpgradeStateSection({ campaignId, deviceId }: { campaignId: number; deviceId: number }) {
  const query = useUpgradeDeviceState(campaignId, deviceId, true);
  const state = query.data;
  return (
    <div>
      <h4 style={{ margin: '0 0 0.5rem' }}>State Before and After</h4>
      {query.isError && !state ? (
        <QueryError what="the state of the device" query={query} />
      ) : !state ? (
        <LoadingState />
      ) : !state.before ? (
        <Muted>Not captured. The state is read just before the reload, and again once the switch is back.</Muted>
      ) : !state.after || state.after.status === 'running' ? (
        <Muted>
          Captured before the reload ({formatBackendDateTime(state.before.created_at)}). The capture after it
          follows once the switch is back.
        </Muted>
      ) : (
        <div className="stack stack-sm">
          <div style={{ fontSize: '0.9em' }}>{differenceSummary(state.hosts)}</div>
          <StateHostDiffs hosts={state.hosts} />
          {state.override && (
            <Muted>
              Committed over a failed comparison by {state.override.by}: {state.override.reason}
            </Muted>
          )}
          <Muted>
            Config backups:{' '}
            {[
              ['before', state.before_backup],
              ['after', state.after_backup],
            ]
              .filter((row): row is [string, string] => !!row[1])
              .map(([label, file], i) => (
                <span key={label}>
                  {i > 0 && ', '}
                  <a href={upgradeBackupDownloadUrl(file)}>{label}</a>
                </span>
              ))}
            {!state.before_backup && !state.after_backup && 'none linked'}
          </Muted>
        </div>
      )}
    </div>
  );
}

function Muted({ children }: { children: ReactNode }) {
  return <div style={{ color: 'var(--text-muted)', fontSize: '0.85em' }}>{children}</div>;
}
