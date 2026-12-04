import { useState } from 'react';
import { Link } from 'react-router';

import { useCredentialUsage, type CredentialUsage } from '@/api/jobs';
import {
  CREDENTIAL_EFFECT_HEADINGS,
  CREDENTIAL_USAGE_ROUTES,
  credentialDeleteState,
  credentialUsageText,
} from '@/lib/credentialUsage';

import { BusyButton } from './BusyButton';
import { Callout } from './Callout';
import { LoadingState } from './LoadingState';
import { Modal } from './Modal';
import { QueryError } from './QueryError';

interface CredentialDeleteDialogProps {
  credential: { id: number; name: string };
  /** A service credential (admin endpoints). */
  service?: boolean;
  /** Deletes the credential; a rejection is shown in the dialog. */
  onDelete: () => Promise<unknown>;
  onDeleted?: () => void;
  onClose: () => void;
}

function UsageList({ entries }: { entries: CredentialUsage[] }) {
  return (
    <ul className="usage-list">
      {entries.map((entry) => {
        const route = CREDENTIAL_USAGE_ROUTES[entry.kind];
        const text = credentialUsageText(entry);
        if (entry.kind === 'finished_jobs') return <li key={entry.kind}>{text}</li>;
        return (
          <li key={entry.kind}>
            {route ? <Link to={route}>{entry.label}</Link> : entry.label} ({entry.count}){text ? `: ${text}` : ''}
          </li>
        );
      })}
    </ul>
  );
}

/**
 * Asks to delete a credential after showing where it is used: a credential
 * that queued or running jobs use cannot be deleted yet; otherwise the
 * dialog lists what is deleted with it, what loses it and what stops working.
 */
export function CredentialDeleteDialog({ credential, service = false, onDelete, onDeleted, onClose }: CredentialDeleteDialogProps) {
  const usage = useCredentialUsage(credential.id, service);
  const data = usage.data;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const what = service ? 'service credential' : 'credential';
  const state = data ? credentialDeleteState(data) : null;

  async function handleDelete() {
    setBusy(true);
    setError(null);
    try {
      await onDelete();
      onDeleted?.();
      onClose();
    } catch (err) {
      setError((err as Error).message);
      void usage.refetch();
    } finally {
      setBusy(false);
    }
  }

  const close = (
    <button type="button" className="btn btn-secondary" onClick={onClose}>
      {state === 'blocked' || !data ? 'Close' : 'Cancel'}
    </button>
  );

  return (
    <Modal
      isOpen
      size="small"
      onClose={onClose}
      title={`Delete ${what}`}
      footer={
        <>
          {close}
          {data && state !== 'blocked' && (
            <BusyButton className="btn btn-danger" busy={busy} busyLabel="Deleting…" onClick={() => void handleDelete()}>
              Delete
            </BusyButton>
          )}
        </>
      }
    >
      <div className="stack stack-sm">
        {error && <Callout tone="danger">{error}</Callout>}
        {usage.isError && !data ? (
          <QueryError what={`where this ${what} is used`} query={usage} />
        ) : (
          usage.isPending && <LoadingState text={`Checking where this ${what} is used…`} />
        )}
        {data && state === 'blocked' && (
          <>
            <Callout tone="warning" title={`"${credential.name}" cannot be deleted yet`}>
              Queued or running jobs use it. Cancel them or wait for them to finish, then delete it.
            </Callout>
            <UsageList entries={data.filter((u) => u.effect === 'blocks')} />
          </>
        )}
        {data && state === 'unused' && (
          <p>Delete {what} "{credential.name}"? Nothing uses it. This cannot be undone.</p>
        )}
        {data && state === 'consequences' && (
          <>
            <p>Delete {what} "{credential.name}"? This cannot be undone.</p>
            {CREDENTIAL_EFFECT_HEADINGS.map(({ effect, heading }) => {
              const entries = data.filter((u) => u.effect === effect);
              if (!entries.length) return null;
              return (
                <section key={effect}>
                  <h4 className="custom-data-section-title">{heading}</h4>
                  <UsageList entries={entries} />
                </section>
              );
            })}
          </>
        )}
      </div>
    </Modal>
  );
}
