import { useId, useState, type FormEvent } from 'react';

import type { PathTraceQuery } from '@/api/meraki';
import { savedPathBody, useCreateSavedPath, useUpdateSavedPath, type SavedPath, type SavedPathSettings } from '@/api/savedPaths';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';

import { traceEnds } from './pathTrace';
import { flowText, intervalChoices, NAME_MAX, settingsOf, suggestedName } from './savedPaths';

const CHECKBOX_ROW = { display: 'flex', alignItems: 'center', gap: '0.4rem', marginBottom: '0.6rem' } as const;

/**
 * Save the trace `query`, or change the name, schedule and alert of `path`
 * (what it traces stays: its runs answer that). The parent mounts it per open.
 */
export function SavedPathFormModal({
  path,
  query,
  onClose,
  onSaved,
}: {
  path?: SavedPath;
  query?: PathTraceQuery;
  onClose: () => void;
  onSaved?: (path: SavedPath) => void;
}) {
  const fid = useId();
  const create = useCreateSavedPath();
  const update = useUpdateSavedPath();
  const [form, setForm] = useState<SavedPathSettings>(() => settingsOf(path ?? null, query ? suggestedName(query) : ''));
  const [nameError, setNameError] = useState('');
  const set = (patch: Partial<SavedPathSettings>) => setForm((f) => ({ ...f, ...patch }));
  const error = create.error ?? update.error;

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!form.name.trim()) {
      setNameError('Enter a name.');
      return;
    }
    const onSuccess = (saved: SavedPath) => {
      onClose();
      onSaved?.(saved);
    };
    if (path) update.mutate({ id: path.id, data: form }, { onSuccess });
    else if (query) create.mutate(savedPathBody(query, form), { onSuccess });
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={path ? 'Edit saved path' : 'Save path'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <BusyButton type="submit" form={fid} className="btn btn-primary" busy={create.isPending || update.isPending} busyLabel="Saving…">
            Save path
          </BusyButton>
        </>
      }
    >
      <form id={fid} onSubmit={handleSubmit} noValidate>
        {error && <Callout tone="danger">The path was not saved: {error.message}</Callout>}
        <p className="text-muted" style={{ marginTop: 0 }}>
          {path
            ? flowText(path)
            : `${query ? traceEnds(query) : ''}. It is traced once now over today's data; later runs are compared with that result.`}
        </p>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-name`}>Name</label>
          <input
            id={`${fid}-name`}
            className="form-input"
            value={form.name}
            maxLength={NAME_MAX}
            aria-invalid={nameError !== ''}
            aria-describedby={nameError ? `${fid}-name-error` : undefined}
            onChange={(e) => {
              set({ name: e.target.value });
              setNameError('');
            }}
          />
          <FieldError id={`${fid}-name-error`}>{nameError || null}</FieldError>
        </div>
        <label style={CHECKBOX_ROW}>
          <input type="checkbox" checked={form.scheduled} onChange={(e) => set({ scheduled: e.target.checked })} />
          Run on a schedule
        </label>
        {form.scheduled && (
          <>
            <div className="form-group">
              <label className="form-label" htmlFor={`${fid}-interval`}>How often</label>
              <select
                id={`${fid}-interval`}
                className="form-select"
                value={form.interval_seconds}
                onChange={(e) => set({ interval_seconds: Number(e.target.value) })}
              >
                {intervalChoices(form.interval_seconds).map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
              </select>
            </div>
            <label style={CHECKBOX_ROW}>
              <input type="checkbox" checked={form.alert_on_change} onChange={(e) => set({ alert_on_change: e.target.checked })} />
              Alert when the verdict or the hops change
            </label>
          </>
        )}
      </form>
    </Modal>
  );
}
