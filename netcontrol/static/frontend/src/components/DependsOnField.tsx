import type { DependencyHost } from '@/api/hostDependencies';
import { useHostOptions } from '@/api/inventory';
import { FieldError } from '@/components/FieldError';
import { addParent, MAX_PARENTS, parentChoices, parentLabel, removeParent } from '@/lib/dependsOn';

/** The "Depends on" parents of a host or group form (state: ``useDependsOnDraft``). */
interface Props {
  id: string;
  /** The host being edited (left out of the choices); null for a group or a new host. */
  selfId: number | null;
  value: number[];
  onChange: (next: number[]) => void;
  /** Parents rows the server sent (labels of hosts outside the listing). */
  savedRows?: DependencyHost[];
  /** A host's group parents, shown when it names none of its own. */
  groupParents?: DependencyHost[];
  help: string;
  error?: string | null;
}

export function DependsOnField({ id, selfId, value, onChange, savedRows = [], groupParents = [], help, error }: Props) {
  const optionsQ = useHostOptions();
  const options = optionsQ.data ?? [];
  const known = [...options, ...savedRows.map((r) => ({ id: r.id, label: r.hostname || r.ip_address }))];
  const choices = parentChoices(options, value, selfId);
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>
        Depends on
      </label>
      {value.length > 0 && (
        <ul className="list-plain" style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-2)', margin: '0 0 var(--space-2)', padding: 0 }}>
          {value.map((parentId) => {
            const label = parentLabel(known, parentId);
            return (
              <li key={parentId} className="badge badge-secondary" style={{ display: 'inline-flex', alignItems: 'center', gap: 'var(--space-1)' }}>
                {label}
                <button
                  type="button"
                  className="btn btn-sm btn-link"
                  aria-label={`Remove ${label}`}
                  title={`Remove ${label}`}
                  onClick={() => onChange(removeParent(value, parentId))}
                >
                  ×
                </button>
              </li>
            );
          })}
        </ul>
      )}
      <select
        id={id}
        className="form-select"
        value=""
        disabled={value.length >= MAX_PARENTS}
        onChange={(e) => onChange(addParent(value, Number(e.target.value)))}
        aria-describedby={`${id}-help`}
        aria-invalid={!!error}
      >
        <option value="">{optionsQ.isPending ? 'Loading hosts…' : 'Add a host…'}</option>
        {choices.map((o) => (
          <option key={o.id} value={o.id}>
            {o.label}
          </option>
        ))}
      </select>
      <div className="form-help" id={`${id}-help`}>
        {help}
        {value.length === 0 && groupParents.length > 0 && (
          <> Now: its group&apos;s, {groupParents.map((p) => p.hostname || p.ip_address).join(', ')}.</>
        )}
      </div>
      <FieldError>{error}</FieldError>
    </div>
  );
}
