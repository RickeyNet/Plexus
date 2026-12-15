import { useId, useState } from 'react';

import { useCommandCatalog, useStartCommandRun } from '@/api/commandRuns';
import { useInventoryGroupsFull } from '@/api/inventory';
import { useJobCredentials } from '@/api/jobs';
import { Callout } from '@/components/Callout';
import { Disclosure } from '@/components/Disclosure';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';

import { platformsOf, runTargetBody, typedCommands } from './commandRuns';
import { HostTargetPicker } from './HostTargetPicker';

/** Bring what needs attention into view: the dialog is longer than the screen. */
function reveal(el: HTMLElement | null) {
  el?.scrollIntoView?.({ block: 'nearest' });
}

/** Start a command run: the devices, the commands and the credential. */
export function RunCommandsModal({ onClose, onStarted }: { onClose: () => void; onStarted: (id: number) => void }) {
  const fid = useId();
  const groupsQuery = useInventoryGroupsFull(true);
  const credsQuery = useJobCredentials();
  const catalogQuery = useCommandCatalog();
  const start = useStartCommandRun();

  const [name, setName] = useState('');
  const [hostIds, setHostIds] = useState<Set<number>>(new Set());
  const [sets, setSets] = useState<Set<string>>(new Set());
  const [text, setText] = useState('');
  const [credentialId, setCredentialId] = useState('');
  const [targetsError, setTargetsError] = useState<string | null>(null);
  const [commandsError, setCommandsError] = useState<string | null>(null);

  const groups = groupsQuery.data ?? [];
  const catalog = catalogQuery.data;

  function toggleSet(key: string, on: boolean) {
    const next = new Set(sets);
    if (on) next.add(key);
    else next.delete(key);
    setSets(next);
    setCommandsError(null);
  }

  function run() {
    const commands = typedCommands(text);
    const noTarget = hostIds.size === 0 ? 'Select at least one device' : null;
    const noCommand = sets.size === 0 && commands.length === 0 ? 'Select a command set or type a command' : null;
    setTargetsError(noTarget);
    setCommandsError(noCommand);
    if (noTarget || noCommand) {
      reveal(document.getElementById(noTarget ? `${fid}-targets` : `${fid}-commands`));
      return;
    }
    start.mutate(
      {
        ...runTargetBody(groups, hostIds),
        name: name.trim() || undefined,
        sets: [...sets],
        commands,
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
      title="Run Show Commands"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Run commands"
          formId={fid}
          primaryBusy={start.isPending}
          primaryBusyLabel="Starting…"
        />
      }
    >
      <ModalForm id={fid} onSubmit={run} disabled={start.isPending}>
        {start.error && (
          <div ref={reveal}>
            <Callout tone="danger">{(start.error as Error).message}</Callout>
          </div>
        )}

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

        <div className="form-group">
          <span className="form-label" id={`${fid}-sets`}>Command sets</span>
          <div role="group" aria-labelledby={`${fid}-sets`} style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem 1.25rem' }}>
            {(catalog?.sets ?? []).map((s) => (
              <label key={s.key} style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', cursor: 'pointer' }}>
                <input type="checkbox" checked={sets.has(s.key)} onChange={(e) => toggleSet(s.key, e.target.checked)} />
                {s.label}
              </label>
            ))}
          </div>
          <small className="text-muted">
            {catalogQuery.isError
              ? 'Command sets could not be loaded. You can still type commands below.'
              : 'Each device gets its own platform’s commands of a set.'}
          </small>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-commands`}>Other commands (optional)</label>
          <textarea
            id={`${fid}-commands`}
            className="form-input"
            rows={4}
            value={text}
            onChange={(e) => { setText(e.target.value); setCommandsError(null); }}
            aria-invalid={!!commandsError}
            aria-describedby={`${fid}-commands-help`}
            placeholder={'One per line\ne.g. show ip route 192.0.2.0'}
            style={{ fontFamily: 'monospace', fontSize: '0.85rem' }}
          />
          <small className="text-muted" id={`${fid}-commands-help`}>
            Spelled out in full, without pipes. A device whose type does not allow a command is not sent it.
          </small>
          <FieldError>{commandsError}</FieldError>
        </div>

        {catalog && (
          <div className="form-group">
            <Disclosure title="Allowed commands" summary="What each device type accepts">
              {platformsOf(catalog, groups, hostIds).map((p) => (
                <div key={p.label} style={{ marginBottom: '0.75rem' }}>
                  <div style={{ fontWeight: 600 }}>{p.label}</div>
                  <div className="text-muted" style={{ fontSize: '0.85rem' }}>{p.allowed.join(', ')}</div>
                </div>
              ))}
            </Disclosure>
          </div>
        )}

        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-credential`}>Credential</label>
          <select
            id={`${fid}-credential`}
            className="form-select"
            value={credentialId}
            onChange={(e) => setCredentialId(e.target.value)}
            disabled={credsQuery.isError}
          >
            <option value="">Default credential</option>
            {(credsQuery.data ?? []).map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
          {credsQuery.isError && (
            <small className="text-muted">Credentials could not be loaded. You may not have access to Credentials.</small>
          )}
        </div>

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
