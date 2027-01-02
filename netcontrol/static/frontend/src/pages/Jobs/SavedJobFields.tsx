import type { DynamicGroup } from '@/api/dynamicGroups';
import type { InventoryGroupFull } from '@/api/inventory';
import type { JobInputField } from '@/api/jobs';
import { useSavedJobSharingGroups, type SavedJobPrompt, type SavedJobVisibility } from '@/api/savedJobs';
import { AccessGroupChecks } from '@/components/AccessGroupChecks';
import { FieldError } from '@/components/FieldError';
import { QueryError } from '@/components/QueryError';
import type { AccessGroupName } from '@/lib/accessGroups';

import { HostTargetPicker } from './HostTargetPicker';
import type { TargetMode, TargetsState } from './savedJobs';

/**
 * The targets of a saved job: chosen hosts, an inventory group or a dynamic
 * group (a group is kept as the group, so each launch runs on its hosts as
 * they are then), plus ad-hoc addresses. Shared by the saved job form and
 * the launch dialog of a saved job that leaves its targets open.
 */
export function SavedJobTargetsField({
  id,
  value,
  onChange,
  groups,
  groupsError,
  dynamicGroups,
  error,
}: {
  id: string;
  value: TargetsState;
  onChange: (next: TargetsState) => void;
  groups: InventoryGroupFull[] | undefined;
  groupsError: boolean;
  dynamicGroups: DynamicGroup[];
  error: string | null;
}) {
  const dynamicGroup = dynamicGroups.find((g) => String(g.id) === value.dynamicGroupId);
  return (
    <>
      <div className="form-group">
        <label className="form-label" htmlFor={`${id}-mode`}>Run on</label>
        <select
          id={`${id}-mode`}
          className="form-select"
          value={value.mode}
          onChange={(e) => onChange({ ...value, mode: e.target.value as TargetMode })}
        >
          <option value="hosts">Chosen hosts</option>
          <option value="group">An inventory group</option>
          {(dynamicGroups.length > 0 || value.mode === 'dynamic') && <option value="dynamic">A dynamic group</option>}
        </select>
      </div>

      {value.mode === 'group' && (
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-group`}>Inventory group</label>
          <select
            id={`${id}-group`}
            className="form-select"
            value={value.groupId}
            onChange={(e) => onChange({ ...value, groupId: e.target.value })}
            disabled={groupsError}
          >
            <option value="">Select a group…</option>
            {(groups ?? []).map((g) => (
              <option key={g.id} value={g.id}>{g.path || g.name}</option>
            ))}
          </select>
          <small className="text-muted">
            {groupsError
              ? 'Inventory could not be loaded.'
              : 'Each launch runs on the hosts the group has at that moment.'}
          </small>
        </div>
      )}

      {value.mode === 'dynamic' && (
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-dynamic-group`}>Dynamic group</label>
          <select
            id={`${id}-dynamic-group`}
            className="form-select"
            value={value.dynamicGroupId}
            onChange={(e) => onChange({ ...value, dynamicGroupId: e.target.value })}
          >
            <option value="">Select a dynamic group…</option>
            {dynamicGroups.map((g) => (
              <option key={g.id} value={g.id}>
                {g.name} ({g.member_count ?? 0} host{g.member_count === 1 ? '' : 's'} now)
              </option>
            ))}
          </select>
          {dynamicGroup && (
            <small className="text-muted">
              Each launch checks membership again. If you review destinations, only the listed devices can run.
            </small>
          )}
        </div>
      )}

      {value.mode === 'hosts' && (
        <div className="form-group">
          <span className="form-label" id={`${id}-hosts`}>Hosts</span>
          <HostTargetPicker
            groups={groups}
            selected={value.hostIds}
            onChange={(next) => onChange({ ...value, hostIds: next })}
            labelledBy={`${id}-hosts`}
            loadError={groupsError ? 'Inventory could not be loaded. Enter ad-hoc IPs below.' : undefined}
          />
        </div>
      )}

      <div className="form-group">
        <label className="form-label" htmlFor={`${id}-adhoc-ips`}>Ad-Hoc IP Addresses</label>
        <textarea
          id={`${id}-adhoc-ips`}
          className="form-input"
          rows={2}
          value={value.adHocIps}
          onChange={(e) => onChange({ ...value, adHocIps: e.target.value })}
          aria-invalid={!!error}
          placeholder="One IP per line or comma-separated&#10;e.g. 192.0.2.50, 198.51.100.100"
        />
        <small className="text-muted">Targets devices not in inventory. Will run as cisco_ios by default.</small>
        <FieldError>{error}</FieldError>
      </div>
    </>
  );
}

/** Fetch choices only when a saved job editor selects group sharing. */
function SavedJobGroupChecks({ value, onChange }: { value: number[]; onChange: (ids: number[]) => void }) {
  const groups = useSavedJobSharingGroups();
  if (groups.isError && !groups.data) return <QueryError what="access groups" query={groups} />;
  if (!groups.data) return <div className="text-muted">Loading access groups…</div>;
  return (
    <>
      {groups.data.length === 0 && <div className="text-muted">There are no access groups yet.</div>}
      <AccessGroupChecks value={value} onChange={onChange} accessGroups={groups.data} showMissing />
    </>
  );
}

/** Saved jobs load their own sharing choices. The workflow editor supplies
 * its list directly, or undefined when the groups are read-only. */
export function SavedJobSharingField({
  id,
  visibility,
  onVisibility,
  accessGroupIds,
  onAccessGroupIds,
  accessGroups,
  error,
}: {
  id: string;
  visibility: SavedJobVisibility;
  onVisibility: (next: SavedJobVisibility) => void;
  accessGroupIds: ReadonlySet<number>;
  onAccessGroupIds: (next: Set<number>) => void;
  accessGroups: 'saved-job' | AccessGroupName[] | undefined;
  error?: string | null;
}) {
  const canPickGroups = accessGroups !== undefined;
  const checks = {
    value: Array.from(accessGroupIds),
    onChange: (ids: number[]) => onAccessGroupIds(new Set(ids)),
  };
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={`${id}-visibility`}>Shared with</label>
      <select
        id={`${id}-visibility`}
        className="form-select"
        value={visibility}
        onChange={(e) => onVisibility(e.target.value as SavedJobVisibility)}
      >
        <option value="private">Nobody: only you and admins</option>
        {(canPickGroups || visibility === 'groups') && <option value="groups">Members of access groups</option>}
        <option value="everyone">Everyone who can see jobs</option>
      </select>
      <small className="text-muted">
        Whoever launches it signs in to the devices with a credential of their own and passes every check of a normal launch.
      </small>
      {visibility === 'groups' && canPickGroups && (
        <div role="group" aria-label="Access groups" style={{ marginTop: '0.5rem' }}>
          {accessGroups === 'saved-job' ? (
            <SavedJobGroupChecks {...checks} />
          ) : (
            <>
              {accessGroups.length === 0 && <div className="text-muted">There are no access groups yet.</div>}
              <AccessGroupChecks {...checks} accessGroups={accessGroups} />
            </>
          )}
        </div>
      )}
      {visibility === 'groups' && !canPickGroups && (
        <div className="text-muted" style={{ marginTop: '0.5rem' }}>
          Shared with {accessGroupIds.size} access group{accessGroupIds.size === 1 ? '' : 's'}. Only an admin can choose the groups.
        </div>
      )}
      <FieldError>{error}</FieldError>
    </div>
  );
}

/** The ticks that leave a field open: whoever launches the saved job is asked for it. */
export function SavedJobPromptField({
  id,
  value,
  onChange,
  schema,
  showTemplate,
  error,
}: {
  id: string;
  value: SavedJobPrompt;
  onChange: (next: SavedJobPrompt) => void;
  /** The task's inputs; each can be left open by itself. */
  schema: JobInputField[];
  /** False for a task that takes no instruction set. */
  showTemplate: boolean;
  error?: string | null;
}) {
  const tick = (label: string, checked: boolean, set: (on: boolean) => void) => (
    <label key={label} style={{ display: 'flex', alignItems: 'center', padding: '0.15rem 0', cursor: 'pointer' }}>
      <input type="checkbox" checked={checked} onChange={(e) => set(e.target.checked)} style={{ marginRight: '0.5rem' }} />
      {label}
    </label>
  );
  return (
    <div className="form-group" role="group" aria-labelledby={`${id}-prompt`}>
      <span className="form-label" id={`${id}-prompt`}>Ask at launch</span>
      <small className="text-muted" style={{ display: 'block' }}>
        A ticked field is asked for at every launch, filled in with the value saved here. The rest is shown and cannot be
        changed at launch. The mode (dry run or commit) and the credential are always the launcher's choice.
      </small>
      {tick('Targets', value.targets, (on) => onChange({ ...value, targets: on }))}
      {showTemplate && tick('Instructions', value.template, (on) => onChange({ ...value, template: on }))}
      {tick('Priority', value.priority, (on) => onChange({ ...value, priority: on }))}
      {schema.map((f) =>
        tick(`Input: ${f.label || f.name}`, value.inputs.includes(f.name), (on) =>
          onChange({ ...value, inputs: on ? [...value.inputs, f.name] : value.inputs.filter((n) => n !== f.name) }),
        ),
      )}
      <FieldError>{error}</FieldError>
    </div>
  );
}
