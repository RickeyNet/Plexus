import type { PollerChoice } from '@/api/remotePollers';
import { polledByOptions, type PolledByValue } from '@/lib/remotePollers';

/** The "Polled by" select of a host or group form (state: ``usePolledByDraft``). */
interface Props {
  id: string;
  kind: 'host' | 'group';
  value: PolledByValue;
  onChange: (next: PolledByValue) => void;
  choices: PollerChoice[];
  canEdit: boolean;
  /** A host's group poller, named in the "its group's" option. */
  groupPollerId?: number | null;
}

export function PolledByField({ id, kind, value, onChange, choices, canEdit, groupPollerId = null }: Props) {
  const options = polledByOptions(kind, choices, groupPollerId);
  const help =
    kind === 'group'
      ? 'Central: this Plexus server polls the hosts. A remote poller polls them at its site over SNMP and ping (no SSH reads). Sub-groups do not inherit it.'
      : "A remote poller polls the host at its site over SNMP and ping (no SSH reads). Its group's: whatever the group uses.";
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>
        Polled by
      </label>
      <select
        id={id}
        className="form-select"
        value={value}
        disabled={!canEdit}
        aria-describedby={`${id}-help`}
        onChange={(e) => onChange(e.target.value)}
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      <div className="form-help" id={`${id}-help`}>
        {help}
        {canEdit ? '' : ' Only an admin can change it.'}
      </div>
    </div>
  );
}
