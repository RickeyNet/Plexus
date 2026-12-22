import { useId } from 'react';

import type { GeoFloor } from '@/api/floorPlan';
import { FieldError } from '@/components/FieldError';

/** The editor's Floor select: choosing another floor moves the AP there. */
export function ApFloorSelect({
  value,
  floors,
  disabled,
  error,
  onChange,
}: {
  value: number;
  floors: readonly Pick<GeoFloor, 'id' | 'name'>[];
  disabled: boolean;
  /** Why the last move failed (a 409: the serial is on that floor already). */
  error: string | null;
  onChange: (floorId: number) => void;
}) {
  const id = useId();
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={`${id}-floor`}>
        Floor
      </label>
      <select
        id={`${id}-floor`}
        className="form-select form-select-sm"
        value={value}
        disabled={disabled}
        aria-invalid={!!error}
        aria-describedby={error ? `${id}-floor-error` : `${id}-floor-help`}
        onChange={(e) => onChange(Number(e.target.value))}
      >
        {floors.map((f) => (
          <option key={f.id} value={f.id}>
            {f.name}
          </option>
        ))}
      </select>
      {error ? (
        <FieldError id={`${id}-floor-error`}>{error}</FieldError>
      ) : (
        <div id={`${id}-floor-help`} className="form-help">
          Moves the AP to that floor, not placed yet; the page follows it.
        </div>
      )}
    </div>
  );
}
