import type { DynamicGroup } from '@/api/dynamicGroups';
import type { InventoryGroupFull } from '@/api/inventory';
import { DynamicGroupFilterBuilder } from '@/components/DynamicGroupFilterBuilder';

import type { SelectionDraft, SelectionMode } from './designChecks';

interface Props {
  id: string;
  label: string;
  hint?: string;
  value: SelectionDraft;
  onChange: (value: SelectionDraft) => void;
  /** Every inventory group, for the group criterion. */
  groups: InventoryGroupFull[];
  dynamicGroups: DynamicGroup[];
  /** Offers "None" too: the backup path of a route path check. */
  optional?: boolean;
}

/**
 * One selection of devices of a design check: every device, a saved dynamic
 * group (followed as it changes) or the criteria of one, written into the
 * check. The same builder and the same matching as a dynamic group.
 */
export function DesignSelectionField({ id, label, hint, value, onChange, groups, dynamicGroups, optional = false }: Props) {
  return (
    <div className="form-group" role="group" aria-labelledby={`${id}-label`}>
      <label className="form-label" id={`${id}-label`} htmlFor={`${id}-mode`}>{label}</label>
      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
        <select
          id={`${id}-mode`}
          className="form-select"
          style={{ flex: '1 1 12rem' }}
          value={value.mode}
          onChange={(e) => onChange({ ...value, mode: e.target.value as SelectionMode })}
          aria-describedby={hint ? `${id}-hint` : undefined}
        >
          {optional && <option value="none">None</option>}
          <option value="criteria">Devices that match criteria</option>
          <option value="group">A saved dynamic group</option>
          <option value="all">Every device</option>
        </select>
        {value.mode === 'group' && (
          <select
            className="form-select"
            style={{ flex: '1 1 12rem' }}
            aria-label={`${label}: dynamic group`}
            value={value.groupId}
            onChange={(e) => onChange({ ...value, groupId: e.target.value })}
          >
            <option value="">Choose a dynamic group</option>
            {dynamicGroups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
          </select>
        )}
      </div>
      {hint && <div id={`${id}-hint`} className="text-muted" style={{ fontSize: '0.78em', marginTop: '0.2rem' }}>{hint}</div>}
      {value.mode === 'criteria' && (
        <div style={{ marginTop: '0.5rem' }}>
          <DynamicGroupFilterBuilder
            formId={id}
            draft={value.criteria}
            groups={groups}
            onChange={(patch) => onChange({ ...value, criteria: { ...value.criteria, ...patch } })}
          />
        </div>
      )}
    </div>
  );
}
