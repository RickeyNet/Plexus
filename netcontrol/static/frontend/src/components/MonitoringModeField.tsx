import type { MonitoringMode } from '@/api/monitoring';
import { monitoringModeOptions } from '@/lib/monitoringMode';

interface Props {
  id: string;
  kind: 'group' | 'host';
  /** The select value: a mode, or '' (inherit) on a host. */
  value: string;
  onChange: (next: string) => void;
  /** A host's group mode, named in the "Inherit from group" option. */
  groupMode?: MonitoringMode | null;
  /** A host set (or inheriting) `source` with no link to a source device. */
  noSourceLink?: boolean;
}

/**
 * The monitoring mode of an inventory group or host (`lib/monitoringMode`),
 * beside its poll interval.
 */
export function MonitoringModeField({ id, kind, value, onChange, groupMode = null, noSourceLink = false }: Props) {
  const options = monitoringModeOptions(kind, groupMode);
  const help =
    kind === 'group'
      ? 'Full: ping, SNMP when a profile applies, SSH when a credential does. Ping only: ICMP alone. From topology source: not polled; up/down comes from the source the host was imported from. Off: kept in inventory, never polled or alerted on. Sub-groups do not inherit it.'
      : 'Inherit uses the group\'s mode. From topology source needs a host imported from a topology source.';
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>
        Monitoring
      </label>
      <select
        id={id}
        className="form-select"
        value={value}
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
        {noSourceLink ? ' This host has no source link: it is not monitored until it gets one.' : ''}
      </div>
    </div>
  );
}
