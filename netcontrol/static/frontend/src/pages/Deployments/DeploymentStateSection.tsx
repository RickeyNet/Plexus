import type { ReactNode } from 'react';

import type { DeploymentDetail } from '@/api/deployments';
import { useDeploymentState } from '@/api/stateCaptures';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { DesignChecksChange } from '@/pages/StateCaptures/DesignChecksChange';
import { differenceSummary, limitsText } from '@/pages/StateCaptures/stateCaptures';
import { StateHostDiffs } from '@/pages/StateCaptures/StateHostDiffs';

/** Statuses in which a capture is still to come. */
const SETTLING = ['pre-check', 'executing', 'post-check', 'completed', 'verifying'];

/** What the devices held before and after the deployment, and what it lost. */
export function DeploymentStateSection({ deployment }: { deployment: Pick<DeploymentDetail, 'id' | 'status'> }) {
  const settling = SETTLING.includes(deployment.status);
  const query = useDeploymentState(deployment.id, settling);
  const state = query.data;
  const design = state?.design_checks;
  return (
    <div>
      {design?.rule.enabled && (
        <DesignChecksChange
          result={design.result}
          waiting={
            settling
              ? 'The design checks are run just before the commands are sent, and again when they are verified.'
              : 'Not compared: the design checks are run again only when every host took the commands.'
          }
        />
      )}
      <h4 style={{ margin: '0 0 0.5rem' }}>State Before and After</h4>
      {query.isError && !state ? (
        <QueryError what="the state of the devices" query={query} />
      ) : !state ? (
        <LoadingState />
      ) : !state.state_checks.enabled ? (
        <Muted>The state of the devices is not captured for this deployment.</Muted>
      ) : (
        <div className="stack stack-sm">
          <Muted>The most a device may lose: {limitsText(state.state_checks) || 'no limit set'}.</Muted>
          {!state.before ? (
            <Muted>Not captured. The state is read just before the commands are sent, and again when they are verified.</Muted>
          ) : !state.after || state.after.status === 'running' ? (
            <Muted>
              Captured before the change ({formatBackendDateTime(state.before.created_at)}).{' '}
              {settling
                ? 'The capture after it follows.'
                : 'There is no capture after it: the devices are read again only when every host took the commands.'}
            </Muted>
          ) : (
            <>
              <div style={{ fontSize: '0.9em' }}>{differenceSummary(state.hosts)}</div>
              <StateHostDiffs hosts={state.hosts} />
            </>
          )}
        </div>
      )}
    </div>
  );
}

function Muted({ children }: { children: ReactNode }) {
  return <div style={{ color: 'var(--text-muted)', fontSize: '0.85em' }}>{children}</div>;
}
