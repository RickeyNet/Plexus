import { type FormEvent, useId, useState } from 'react';

import { useUpdateIpamAllocation } from '@/api/ipam';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { serverFieldErrors } from '@/lib/serverFieldErrors';

/** Inline form buttons: Cancel then the primary action, right-aligned like a modal footer. */
const FORM_ACTIONS_STYLE = {
  display: 'flex',
  justifyContent: 'flex-end',
  gap: 'var(--space-2)',
} as const;

interface Props {
  /** The local allocation's id: the PATCH target. */
  allocationId: number;
  address: string;
  hostname: string;
  description: string;
  /** Runs after a saved change, so the list shows it. */
  onSaved: () => void;
  /** Closes the form: after a save, or on Cancel (which sends nothing). */
  onDone: () => void;
}

/**
 * Edits the host name and description of a local IP allocation on its row of
 * the subnet drilldown. The address stays the same, so its history is kept.
 * A refused save keeps the form open and shows the reason.
 */
export function AllocationEditForm({ allocationId, address, hostname, description, onSaved, onDone }: Props) {
  const fid = useId();
  const update = useUpdateIpamAllocation();
  const [hostnameValue, setHostnameValue] = useState(hostname);
  const [descriptionValue, setDescriptionValue] = useState(description);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaveError(null);
    setFieldErrors({});
    try {
      await update.mutateAsync({
        id: allocationId,
        payload: { hostname: hostnameValue.trim(), description: descriptionValue.trim() },
      });
      onSaved();
      onDone();
    } catch (err) {
      // A value a data validation rule refuses is a 422 naming its field.
      setFieldErrors(serverFieldErrors(err));
      setSaveError((err as Error).message);
    }
  };

  return (
    <form
      onSubmit={submit}
      aria-label={`Edit allocation ${address}`}
      style={{ display: 'grid', gap: '0.6rem', marginTop: '0.65rem' }}
    >
      {saveError && <Callout tone="danger">{saveError}</Callout>}
      <div>
        <label className="form-label" htmlFor={`${fid}-hostname`}>
          Hostname / Label <span className="text-muted">(optional)</span>
        </label>
        <input
          id={`${fid}-hostname`}
          className="form-input"
          value={hostnameValue}
          onChange={(e) => {
            setHostnameValue(e.target.value);
            setFieldErrors((prev) => ({ ...prev, hostname: '' }));
          }}
          maxLength={255}
          // The Edit button that opened this form is gone: focus moves here.
          autoFocus
          aria-invalid={!!fieldErrors.hostname}
        />
        <FieldError>{fieldErrors.hostname}</FieldError>
      </div>
      <div>
        <label className="form-label" htmlFor={`${fid}-description`}>
          Description <span className="text-muted">(optional)</span>
        </label>
        <input
          id={`${fid}-description`}
          className="form-input"
          value={descriptionValue}
          onChange={(e) => {
            setDescriptionValue(e.target.value);
            setFieldErrors((prev) => ({ ...prev, description: '' }));
          }}
          maxLength={255}
          aria-invalid={!!fieldErrors.description}
        />
        <FieldError>{fieldErrors.description}</FieldError>
      </div>
      <div style={FORM_ACTIONS_STYLE}>
        <button type="button" className="btn btn-secondary btn-sm" onClick={onDone}>
          Cancel
        </button>
        <button type="submit" className="btn btn-primary btn-sm" disabled={update.isPending}>
          {update.isPending ? 'Saving…' : 'Save changes'}
        </button>
      </div>
    </form>
  );
}
