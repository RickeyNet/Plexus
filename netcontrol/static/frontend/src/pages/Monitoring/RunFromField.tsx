import { usePollerChoices } from '@/api/remotePollers';
import { Field } from '@/pages/Routing/RoutingParts';

// Where a probe or path test runs: this Plexus server, or a remote poller at
// a site (docs/remote-pollers.md). Shown only once a poller exists, or when
// the check already names one.
export function RunFromField({
  id,
  value,
  onChange,
  what,
}: {
  id: string;
  value: number | null;
  onChange: (pollerId: number | null) => void;
  what: string;
}) {
  const choices = usePollerChoices();
  const pollers = choices.data ?? [];
  if (!pollers.length && value == null) return null;
  const known = value == null || pollers.some((p) => p.id === value);
  return (
    <Field
      id={id}
      label="Run from"
      help={`A remote poller runs the ${what} from its site, with its own address check, and sends the results here. Its failover setting applies while it is offline.`}
    >
      <select
        id={id}
        className="form-select"
        value={value == null ? '' : String(value)}
        onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))}
      >
        <option value="">This Plexus server</option>
        {pollers.map((p) => (
          <option key={p.id} value={p.id}>
            {p.name}
            {p.enabled ? '' : ' (disabled: runs here)'}
          </option>
        ))}
        {!known && <option value={String(value)}>Poller {value}</option>}
      </select>
    </Field>
  );
}
