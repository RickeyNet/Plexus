import { AVAILABILITY_PERIODS } from './helpers';

/**
 * The labelled Period select of an Availability sub-tab (Devices,
 * Integrations); `id` names the select. A period a link set that is not
 * one of the choices (an SLA target's window) is listed too.
 */
export function AvailabilityPeriodSelect({
  id,
  days,
  onChange,
}: {
  id: string;
  days: number;
  onChange: (days: number) => void;
}) {
  return (
    <>
      <label className="text-muted" htmlFor={id}>
        Period:
      </label>
      <select id={id} className="form-select" value={days} onChange={(e) => onChange(parseInt(e.target.value, 10))}>
        {(AVAILABILITY_PERIODS.some((p) => p.days === days)
          ? AVAILABILITY_PERIODS
          : [...AVAILABILITY_PERIODS, { days, label: `Last ${days} days` }].sort((a, b) => a.days - b.days)
        ).map((p) => (
          <option key={p.days} value={p.days}>
            {p.label}
          </option>
        ))}
      </select>
    </>
  );
}
