/** One destination rule for a launch, a saved job or an individual workflow step. */
import { useId } from 'react';
import type { RunFrom } from '@/api/jobs';

export function RunFromField({ value, onChange }: { value: RunFrom; onChange: (value: RunFrom) => void }) {
  const id = useId();
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>Run from</label>
      <select id={id} className="form-select" value={value} onChange={(e) => onChange(e.target.value as RunFrom)}>
        <option value="auto">Automatic — available assigned pollers, otherwise Central</option>
        <option value="central">Central</option>
        <option value="assigned">Use assigned pollers</option>
      </select>
      <div className="form-help">
        {value === 'central' ? 'All devices run on the central server.' :
          `${value === 'assigned' ? 'An unavailable assigned poller blocks the run. ' : ''}Review each device and site before sending your login. Poller runs need a personal credential and verified device keys.`}
      </div>
    </div>
  );
}
