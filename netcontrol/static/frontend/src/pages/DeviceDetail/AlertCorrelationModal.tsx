import { useState } from 'react';

import {
  type AlertCorrelation,
  useAlertCorrelation,
} from '@/api/deployments';
import { AlertCorrelationLists } from '@/components/AlertCorrelationLists';
import { Callout } from '@/components/Callout';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { DeploymentCorrelationModal } from '@/pages/Deployments/DeploymentCorrelationModal';
import { formatBackendDateTime } from '@/lib/datetime';

interface Props {
  isOpen: boolean;
  onClose: () => void;
  alertId: number | null;
}

export function AlertCorrelationModal({ isOpen, onClose, alertId }: Props) {
  const query = useAlertCorrelation(isOpen ? alertId : null);
  const [deploymentId, setDeploymentId] = useState<number | null>(null);

  const title = query.data
    ? `Alert Correlation - ${
        query.data.alert.metric ||
        query.data.alert.alert_type ||
        'Alert'
      }`
    : 'Alert Correlation';

  return (
    <>
      <Modal
        isOpen={isOpen}
        onClose={onClose}
        title={title}
        size="medium"
        footer={
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Close
          </button>
        }
      >
        {query.isPending && <LoadingState />}
        {query.error && (
          <Callout tone="danger">
            Failed to load: {(query.error as Error).message}
          </Callout>
        )}
        {query.data && (
          <Body
            data={query.data}
            onOpenDeployment={(id) => setDeploymentId(id)}
          />
        )}
      </Modal>
      <DeploymentCorrelationModal
        isOpen={deploymentId != null}
        onClose={() => setDeploymentId(null)}
        deploymentId={deploymentId}
      />
    </>
  );
}

function Body({
  data,
  onOpenDeployment,
}: {
  data: AlertCorrelation;
  onOpenDeployment: (id: number) => void;
}) {
  const { alert } = data;
  const sevColor =
    alert.severity === 'critical' ? 'var(--danger)' : 'var(--warning)';

  return (
    <div className="stack">
      <div className="card">
        <div
          style={{
            display: 'flex',
            gap: '1rem',
            flexWrap: 'wrap',
            fontSize: '0.9em',
          }}
        >
          <span>
            <strong>Host:</strong> {alert.hostname || ''}
          </span>
          <span>
            <strong>Severity:</strong>{' '}
            <span style={{ color: sevColor }}>{alert.severity || 'unknown'}</span>
          </span>
          <span>
            <strong>Value:</strong> {alert.value != null ? alert.value : '-'}
          </span>
          <span>
            <strong>Time:</strong> {formatBackendDateTime(alert.created_at, '') || '-'}
          </span>
        </div>
        {alert.message && (
          <div
            style={{
              marginTop: '0.5rem',
              color: 'var(--text-muted)',
              fontSize: '0.85em',
            }}
          >
            {alert.message}
          </div>
        )}
      </div>

      <AlertCorrelationLists data={data} onOpenDeployment={onOpenDeployment} />
    </div>
  );
}
