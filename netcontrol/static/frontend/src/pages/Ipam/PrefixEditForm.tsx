import { type FormEvent, useId, useState } from 'react';

import { type IpamPrefixRecord, useUpdateIpamPrefix } from '@/api/ipam';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { serverFieldErrors } from '@/lib/serverFieldErrors';

/** Inline form buttons: Cancel then the primary action, right-aligned like a modal footer. */
const FORM_ACTIONS_STYLE = {
  display: 'flex',
  justifyContent: 'flex-end',
  gap: 'var(--space-2)',
} as const;

const FIELDS = [
  ['description', 'Description'],
  ['site', 'Site'],
  ['vlan', 'VLAN'],
] as const;

interface Props {
  /** A Plexus prefix record: the PATCH target and the form's starting values. */
  prefix: IpamPrefixRecord;
  /** Runs after a saved change, so the record shows it. */
  onSaved: () => void;
  /** Closes the form: after a save, or on Cancel (which sends nothing). */
  onDone: () => void;
}

/**
 * Edits the description, site and VLAN of a Plexus subnet. The CIDR and VRF
 * are fixed. Only the changed fields are sent, so a save does not put back a
 * value someone else changed meanwhile. A refused save keeps the form open.
 */
export function PrefixEditForm({ prefix, onSaved, onDone }: Props) {
  const fid = useId();
  const update = useUpdateIpamPrefix();
  // The values the form opened with: a reload of the record must not turn an
  // untouched box into a change.
  const [initial] = useState({ description: prefix.description, site: prefix.site, vlan: prefix.vlan });
  const [values, setValues] = useState(initial);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaveError(null);
    setFieldErrors({});
    const changed = Object.fromEntries(
      FIELDS.filter(([key]) => values[key] !== initial[key]).map(([key]) => [key, values[key].trim()]),
    );
    if (Object.keys(changed).length === 0) {
      onDone();
      return;
    }
    try {
      await update.mutateAsync({ id: prefix.id, payload: changed });
      onSaved();
      onDone();
    } catch (err) {
      // A value a data validation rule refuses is a 422 naming its field.
      setFieldErrors(serverFieldErrors(err));
      setSaveError((err as Error).message);
    }
  };

  return (
    <form onSubmit={submit} aria-label="Edit subnet" style={{ display: 'grid', gap: '0.6rem', marginTop: '0.65rem' }}>
      {saveError && <Callout tone="danger">{saveError}</Callout>}
      {FIELDS.map(([key, label]) => (
        <div key={key}>
          <label className="form-label" htmlFor={`${fid}-${key}`}>
            {label} <span className="text-muted">(optional)</span>
          </label>
          <input
            id={`${fid}-${key}`}
            className="form-input"
            value={values[key]}
            onChange={(e) => {
              setValues((prev) => ({ ...prev, [key]: e.target.value }));
              setFieldErrors((prev) => ({ ...prev, [key]: '' }));
            }}
            maxLength={255}
            aria-invalid={!!fieldErrors[key]}
          />
          <FieldError>{fieldErrors[key]}</FieldError>
        </div>
      ))}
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
