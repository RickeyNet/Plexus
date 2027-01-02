/** Admin-only choice for an Ansible task or a saved job that can follow its task. */
import { useId } from 'react';

import { useAnsibleEnvironments } from '@/api/ansibleEnvironments';
import { QueryError } from '@/components/QueryError';

interface Props {
  value: number | null;
  onChange: (id: number | null) => void;
  taskDefault?: number;
}

export function AnsibleEnvironmentField({ value, onChange, taskDefault }: Props) {
  const id = useId();
  const query = useAnsibleEnvironments();
  const choices = query.data?.environments ?? [];
  const inherited = choices.find((env) => env.id === taskDefault);
  const selected = choices.find((env) => env.id === (value ?? taskDefault));
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>Environment</label>
      <select
        id={id}
        className="form-select"
        value={value ?? ''}
        onChange={(event) => onChange(event.target.value === '' ? null : Number(event.target.value))}
      >
        {taskDefault !== undefined && (
          <option value="">Task default{inherited ? ` (${inherited.name})` : ''}</option>
        )}
        {value !== null && !selected && (
          <option value={value} disabled>{query.data ? 'Environment removed' : `Environment #${value}`}</option>
        )}
        {choices.map((env) => (
          <option key={env.id} value={env.id}>{env.name} · version {env.version}</option>
        ))}
      </select>
      {query.isError && <QueryError what="Ansible environments" query={query} />}
      {selected && selected.id !== 0 && (
        <small className="text-muted">Requires an isolated runner with the approved image. Check the version in Settings before running.</small>
      )}
    </div>
  );
}
