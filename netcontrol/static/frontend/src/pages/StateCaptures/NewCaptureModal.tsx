import { useId, useState } from 'react';

import { useInventoryGroupsFull } from '@/api/inventory';
import { useStartStateCapture } from '@/api/stateCaptures';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { runTargetBody } from '@/pages/Jobs/commandRuns';
import { HostTargetPicker } from '@/pages/Jobs/HostTargetPicker';
import { RunCredentialField } from '@/pages/Jobs/RunCredentialField';

/** Take a capture on demand: the devices, the credential and a name. */
export function NewCaptureModal({ onClose, onStarted }: { onClose: () => void; onStarted: (id: number) => void }) {
  const fid = useId();
  const groupsQuery = useInventoryGroupsFull(true);
  const start = useStartStateCapture();
  const [name, setName] = useState('');
  const [hostIds, setHostIds] = useState<Set<number>>(new Set());
  const [credentialId, setCredentialId] = useState('');
  const [targetsError, setTargetsError] = useState<string | null>(null);
  const groups = groupsQuery.data ?? [];

  function capture() {
    if (hostIds.size === 0) {
      setTargetsError('Select at least one device');
      return;
    }
    start.mutate(
      {
        ...runTargetBody(groups, hostIds),
        name: name.trim() || undefined,
        credential_id: credentialId ? Number(credentialId) : undefined,
      },
      {
        onSuccess: (started) => {
          onClose();
          onStarted(started.id);
        },
      },
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Capture State"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Capture state"
          formId={fid}
          primaryBusy={start.isPending}
          primaryBusyLabel="Starting…"
        />
      }
    >
      <ModalForm id={fid} onSubmit={capture} disabled={start.isPending}>
        {start.error && <Callout tone="danger">{(start.error as Error).message}</Callout>}
        <div className="form-group">
          <span className="form-label" id={`${fid}-targets`}>Devices</span>
          <HostTargetPicker
            groups={groups}
            selected={hostIds}
            onChange={(next) => { setHostIds(next); setTargetsError(null); }}
            labelledBy={`${fid}-targets`}
            loadError={groupsQuery.isError ? 'Inventory could not be loaded. You may not have access to Inventory.' : undefined}
          />
          <FieldError>{targetsError}</FieldError>
        </div>
        <RunCredentialField id={`${fid}-credential`} value={credentialId} onChange={setCredentialId} />
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-name`}>Name (optional)</label>
          <input
            id={`${fid}-name`}
            className="form-input"
            maxLength={100}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Before the core upgrade"
          />
        </div>
      </ModalForm>
    </Modal>
  );
}
