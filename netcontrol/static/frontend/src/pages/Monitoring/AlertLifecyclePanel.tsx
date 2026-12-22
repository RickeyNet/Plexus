// The alert detail's handling section: who owns the alert, acknowledging it
// (for a while, or until resolved) and resolving it, each with an optional
// note, and the notes operators kept on it (oldest first).
import { useId, useState } from 'react';

import {
  type MonitoringAlertDetail,
  useAcknowledgeAlert,
  useAddAlertNote,
  useResolveAlert,
  useSetAlertOwner,
} from '@/api/monitoring';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { formatBackendDateTime } from '@/lib/datetime';

import { ACK_EXPIRY_CHOICES, alertState, resolvedByText } from './helpers';

const NOTE_MAX = 4000;
const HEADING = { marginBottom: '0.5rem' } as const;

export function AlertLifecyclePanel({
  detail,
  canWrite,
  username,
}: {
  detail: MonitoringAlertDetail;
  canWrite: boolean;
  username: string;
}) {
  const { alert } = detail;
  const notes = detail.notes ?? [];
  const id = useId();
  const { alert: showDialog } = useDialogs();
  const ackMut = useAcknowledgeAlert();
  const resolveMut = useResolveAlert();
  const ownerMut = useSetAlertOwner();
  const noteMut = useAddAlertNote();
  const [expiry, setExpiry] = useState(0);
  const [note, setNote] = useState('');
  const [assignee, setAssignee] = useState('');
  const state = alertState(alert);
  const owner = alert.owner ?? '';

  async function run(action: () => Promise<unknown>, clear?: () => void) {
    try {
      await action();
      clear?.();
    } catch (e) {
      void showDialog({ message: (e as Error).message, variant: 'error' });
    }
  }

  const acknowledge = () =>
    run(() => ackMut.mutateAsync({ alertId: alert.id, expiresMinutes: expiry, note }), () => setNote(''));
  const resolve = () => run(() => resolveMut.mutateAsync({ alertId: alert.id, note }), () => setNote(''));
  const addNote = () => run(() => noteMut.mutateAsync({ alertId: alert.id, body: note.trim() }), () => setNote(''));
  const setOwner = (next: string) =>
    run(() => ownerMut.mutateAsync({ alertId: alert.id, owner: next }), () => setAssignee(''));

  return (
    <section className="card" aria-label="Handling">
      <h3 style={HEADING}>Handling</h3>
      <p style={{ margin: '0 0 var(--space-2)' }}>
        {state.label === 'Resolved'
          ? `Resolved${resolvedByText(alert.resolved_by) ? ` by ${resolvedByText(alert.resolved_by)}` : ''}${
              alert.resolved_at ? ` at ${formatBackendDateTime(alert.resolved_at)}` : ''
            }.`
          : state.label === 'Acknowledged'
            ? `Acknowledged${alert.acknowledged_by ? ` by ${alert.acknowledged_by}` : ''}${
                alert.ack_expires_at
                  ? `, until ${formatBackendDateTime(alert.ack_expires_at)}: then it opens again unless it is resolved.`
                  : ', until it is resolved.'
              }`
            : 'Open: nobody has acknowledged it yet.'}{' '}
        {owner ? `Owner: ${owner}.` : 'No owner.'}
      </p>

      {canWrite && (
        <div className="stack stack-sm">
          <div className="toolbar">
            {owner !== username && username && (
              <BusyButton className="btn btn-sm btn-secondary" busy={ownerMut.isPending} onClick={() => void setOwner(username)}>
                Take ownership
              </BusyButton>
            )}
            {owner && (
              <BusyButton className="btn btn-sm btn-ghost" busy={ownerMut.isPending} onClick={() => void setOwner('')}>
                Clear owner
              </BusyButton>
            )}
            <label htmlFor={`${id}-assignee`} className="form-label" style={{ margin: 0 }}>
              Assign to
            </label>
            <input
              id={`${id}-assignee`}
              className="form-input form-input-sm"
              placeholder="username"
              value={assignee}
              maxLength={150}
              onChange={(e) => setAssignee(e.target.value)}
              style={{ width: 160 }}
            />
            <BusyButton
              className="btn btn-sm btn-secondary"
              busy={ownerMut.isPending}
              disabled={!assignee.trim()}
              onClick={() => void setOwner(assignee.trim())}
            >
              Assign
            </BusyButton>
          </div>

          <div className="form-group" style={{ margin: 0 }}>
            <label htmlFor={`${id}-note`} className="form-label">
              Note
            </label>
            <textarea
              id={`${id}-note`}
              className="form-textarea"
              rows={2}
              value={note}
              maxLength={NOTE_MAX}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
          <div className="toolbar">
            {state.label !== 'Resolved' && (
              <>
                <label htmlFor={`${id}-expiry`} className="form-label" style={{ margin: 0 }}>
                  Acknowledge
                </label>
                <select
                  id={`${id}-expiry`}
                  className="form-select form-select-sm"
                  value={expiry}
                  onChange={(e) => setExpiry(Number(e.target.value))}
                >
                  {ACK_EXPIRY_CHOICES.map((c) => (
                    <option key={c.minutes} value={c.minutes}>
                      {c.label}
                    </option>
                  ))}
                </select>
                <BusyButton className="btn btn-sm btn-primary" busy={ackMut.isPending} onClick={() => void acknowledge()}>
                  {state.label === 'Acknowledged' ? 'Acknowledge again' : 'Acknowledge'}
                </BusyButton>
                <BusyButton className="btn btn-sm btn-secondary" busy={resolveMut.isPending} onClick={() => void resolve()}>
                  Resolve
                </BusyButton>
              </>
            )}
            <BusyButton
              className="btn btn-sm btn-ghost"
              busy={noteMut.isPending}
              disabled={!note.trim()}
              onClick={() => void addNote()}
            >
              Add note
            </BusyButton>
          </div>
        </div>
      )}

      <h4 style={{ margin: 'var(--space-3) 0 var(--space-2)' }}>Notes</h4>
      {notes.length === 0 ? (
        <EmptyState compact message="No notes on this alert." />
      ) : (
        <ol className="stack stack-sm" aria-label="Notes" style={{ margin: 0, paddingLeft: 'var(--space-4)' }}>
          {notes.map((n) => (
            <li key={n.id}>
              <span className="text-muted">
                {formatBackendDateTime(n.created_at)} · {n.author || 'unknown'}
              </span>
              <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{n.body}</div>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
