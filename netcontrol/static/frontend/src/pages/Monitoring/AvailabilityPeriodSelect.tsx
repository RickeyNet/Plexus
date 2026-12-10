import { AVAILABILITY_PERIODS } from './helpers';

/** The labelled Period select of an Availability sub-tab (Devices, Integrations); `id` names the select. */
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
        {AVAILABILITY_PERIODS.map((p) => (
          <option key={p.days} value={p.days}>
            {p.label}
          </option>
        ))}
      </select>
    </>
  );
}
