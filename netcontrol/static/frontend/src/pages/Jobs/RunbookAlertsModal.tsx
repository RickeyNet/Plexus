import { useId, useState } from 'react';

import { ApiError, errorMessage } from '@/api/client';
import { useSetRunbookAlerts, type Runbook } from '@/api/diagnosis';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { ModalForm } from '@/components/ModalForm';

import { alertNames } from './runbooks';

// The one thing a built-in runbook lets a user change: the alerts that start it.
export function RunbookAlertsModal({ runbook, onClose }: { runbook: Runbook; onClose: () => void }) {
  const formId = useId();
  const save = useSetRunbookAlerts();
  const [text, setText] = useState(() => runbook.on_alerts.join(', '));
  const [error, setError] = useState('');
  const saving = save.isPending;

  function close() {
    if (!saving) onClose();
  }

  function submit() {
    setError('');
    save.mutate(
      { id: runbook.id, version: runbook.version, on_alerts: alertNames(text) },
      {
        onSuccess: onClose,
        // An ApiError's own message begins with the status; the body's does not.
        onError: (err) => setError((err instanceof ApiError && errorMessage(err.body)) || err.message),
      },
    );
  }

  return (
    <Modal
      isOpen
      onClose={close}
      size="medium"
      title={`Alerts That Start ${runbook.name}`}
      footer={(
        <>
          <button type="button" className="btn btn-secondary" onClick={close} disabled={saving}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            {saving ? 'Saving…' : 'Save Alerts'}
          </button>
        </>
      )}
    >
      <ModalForm id={formId} onSubmit={submit} disabled={saving}>
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-on_alerts`}>Start on alerts</label>
          <input
            id={`${formId}-on_alerts`}
            className="form-input"
            value={text}
            disabled={saving}
            onChange={(e) => setText(e.target.value)}
            aria-describedby={`${formId}-hint`}
          />
          <small id={`${formId}-hint`} className="text-muted">
            Alert rule names, metrics or alert types, separated by commas, such as host_unreachable. Leave empty
            so that no alert starts it. Runs only while an admin has diagnosis on new alerts turned on in
            Settings, under Monitoring.
          </small>
        </div>
      </ModalForm>
    </Modal>
  );
}
