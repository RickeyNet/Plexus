import type { ReactNode } from 'react';

import { configBackupDownloadUrl } from '@/api/configuration';
import { useUpgradeDeviceState, type UpgradeDeviceState } from '@/api/upgrades';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { DesignChecksChange } from '@/pages/StateCaptures/DesignChecksChange';
import { differenceSummary } from '@/pages/StateCaptures/stateCaptures';
import { StateHostDiffs } from '@/pages/StateCaptures/StateHostDiffs';

/** What a device held before the reload and holds after it, and what it lost. */
export function UpgradeStateSection({ campaignId, deviceId }: { campaignId: number; deviceId: number }) {
  const query = useUpgradeDeviceState(campaignId, deviceId, true);
  const state = query.data;
  return (
    <div>
      {state?.design_checks && <DesignChecksChange result={state.design_checks} waiting="" />}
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
              Failed comparison accepted by {state.override.by}: {state.override.reason}
            </Muted>
          )}
          <ConfigBackups state={state} />
        </div>
      )}
    </div>
  );
}

function ConfigBackups({ state }: { state: UpgradeDeviceState }) {
  const links = [
    ['before', state.before_backup_id],
    ['after', state.after_backup_id],
  ].filter((row): row is [string, number] => row[1] !== null);
  if (!links.length && state.hosts.some((host) => host.host_id === null)) {
    return <Muted>No config backup: this device is not in the inventory</Muted>;
  }
  return (
    <Muted>
      Config backups:{' '}
      {links.map(([label, id], i) => (
        <span key={label}>
          {i > 0 && ', '}
          <a href={configBackupDownloadUrl(id)}>{label}</a>
        </span>
      ))}
      {!links.length && 'none linked'}
    </Muted>
  );
}

function Muted({ children }: { children: ReactNode }) {
  return <div style={{ color: 'var(--text-muted)', fontSize: '0.85em' }}>{children}</div>;
}
