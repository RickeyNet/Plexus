import { FormEvent, useId, useMemo, useState } from 'react';

import { useSaveObjectData } from '@/api/customData';
import { Callout } from '@/components/Callout';
import { CustomDataSection } from '@/components/CustomDataSection';
import { DependsOnField } from '@/components/DependsOnField';
import { PolledByField } from '@/components/PolledByField';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { MonitoringModeField } from '@/components/MonitoringModeField';
import { PollIntervalField } from '@/components/PollIntervalField';
import {
  groupLabel,
  type InventoryGroupFull,
  useCreateInventoryGroup,
  useUpdateInventoryGroup,
} from '@/api/inventory';
import { monitoringModeToSend, parseMonitoringMode } from '@/lib/monitoringMode';
import { TOP_LEVEL_GROUP_REASON, useObjectScope } from '@/lib/objectScope';
import {
  HARD_MIN_POLL_INTERVAL,
  parsePollInterval,
  pollIntervalText,
  pollIntervalToSend,
} from '@/lib/pollInterval';
import { serverFieldErrors } from '@/lib/serverFieldErrors';
import { saveCustomDataDraft, useCustomDataDraft } from '@/lib/useCustomDataDraft';
import { useDependsOnDraft } from '@/lib/useDependsOnDraft';
import { usePolledByDraft } from '@/lib/usePolledByDraft';

import { descendantIds } from './helpers';

interface Props {
  group: InventoryGroupFull | null;
  isCreate: boolean;
  /** Every inventory group (tree ordered), for the Parent group select. */
  groups: InventoryGroupFull[];
  /** The parent a new group starts under (New Sub-group); null for top level. */
  defaultParentId?: number | null;
  onClose: () => void;
}

export function GroupModal({ group, isCreate, groups, defaultParentId = null, onClose }: Props) {
  const formId = useId();
  const create = useCreateInventoryGroup();
  const update = useUpdateInventoryGroup();
  const saveData = useSaveObjectData();
  const draft = useCustomDataDraft('group', !isCreate && group ? { type: 'group', id: group.id } : null);
  // Manual "depends on" parents of every host of the group, saved after the group.
  const dependsOn = useDependsOnDraft('group', !isCreate && group ? group.id : null);
  // Which remote poller polls the group's hosts (docs/remote-pollers.md), saved after the group.
  const polledBy = usePolledByDraft('group', !isCreate && group ? group.id : null);
  // Set once the group itself is saved; a retry after a failed custom-data
  // save then sends only the custom data.
  const [savedId, setSavedId] = useState<number | null>(null);
  const [name, setName] = useState(group?.name ?? '');
  const [description, setDescription] = useState(group?.description ?? '');
  const [parentId, setParentId] = useState<number | null>(
    group ? (group.parent_id ?? null) : defaultParentId,
  );
  const [nameError, setNameError] = useState<string | null>(null);
  const [descriptionError, setDescriptionError] = useState<string | null>(null);
  const [pollText, setPollText] = useState(pollIntervalText(group?.poll_interval_seconds));
  const [pollError, setPollError] = useState<string | null>(null);
  const [modeText, setModeText] = useState<string>(group?.monitoring_mode ?? 'full');
  const [saveError, setSaveError] = useState<string | null>(null);

  // A group cannot be its own parent or move under one of its sub-groups.
  const allowedParents = useMemo(() => {
    if (!group) return groups;
    const excluded = descendantIds(groups, group.id);
    excluded.add(group.id);
    return groups.filter((g) => !excluded.has(g.id));
  }, [groups, group]);
  // A limited account places a group only under a group it may change (the
  // current parent stays listed so the field shows it), never at the top level.
  const objectScope = useObjectScope();
  const currentParent = group?.parent_id ?? defaultParentId;
  const parentChoices = objectScope.restricted
    ? allowedParents.filter((g) => g.id === currentParent || objectScope.canWriteGroup(g.id))
    : allowedParents;

  const isPending = create.isPending || update.isPending || saveData.isPending;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaveError(null);
    const trimmedName = name.trim();
    if (!trimmedName) {
      setNameError('Group name is required.');
      return;
    }
    // The server checks the minimum interval set in Settings > Monitoring.
    const poll = parsePollInterval(pollText, HARD_MIN_POLL_INTERVAL);
    if (poll.error) {
      setPollError(poll.error);
      return;
    }
    const pollToSend = pollIntervalToSend(group?.poll_interval_seconds, poll.value, !isCreate);
    // A group always has a mode: an edit sends it only when it changed.
    const modeToSend =
      monitoringModeToSend(group?.monitoring_mode ?? 'full', parseMonitoringMode(modeText), !isCreate) ?? undefined;
    const withData = draft.ready && (draft.dirty || (isCreate && draft.hasData));
    if (withData && Object.keys(draft.checkRequired()).length > 0) return;
    let groupId = savedId;
    try {
      if (groupId !== null) {
        // Saved on an earlier try; only the custom data is left.
      } else if (isCreate) {
        const created = await create.mutateAsync({
          name: trimmedName,
          description,
          parent_id: parentId,
          ...(pollToSend != null ? { poll_interval_seconds: pollToSend } : {}),
          ...(modeToSend ? { monitoring_mode: modeToSend } : {}),
        });
        groupId = created.id;
      } else if (group) {
        await update.mutateAsync({
          id: group.id,
          name: trimmedName,
          description,
          parent_id: parentId,
          poll_interval_seconds: pollToSend,
          monitoring_mode: modeToSend,
        });
        groupId = group.id;
      }
    } catch (err) {
      // A value a data validation rule refuses is a 422 naming its field.
      const fields = serverFieldErrors(err);
      if (fields.name) setNameError(fields.name);
      if (fields.description) setDescriptionError(fields.description);
      if (fields.poll_interval_seconds) setPollError(fields.poll_interval_seconds);
      setSaveError((err as Error).message);
      return;
    }
    if (groupId === null) {
      onClose();
      return;
    }
    setSavedId(groupId);
    if (dependsOn.dirty) {
      const failure = await dependsOn.save(groupId);
      if (failure) {
        setSaveError(`The group was saved, but not what its hosts depend on: ${failure}`);
        return;
      }
    }
    if (polledBy.dirty) {
      const failure = await polledBy.save(groupId);
      if (failure) {
        setSaveError(`The group was saved, but not which poller polls it: ${failure}`);
        return;
      }
    }
    if (withData) {
      const failure = await saveCustomDataDraft(saveData, draft, { type: 'group', id: groupId });
      if (failure) {
        setSaveError(`The group was saved, but its tags and custom fields were not: ${failure} Fix them and save again.`);
        return;
      }
    }
    onClose();
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={isCreate ? 'Create Inventory Group' : 'Edit Inventory Group'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={isPending}>
            {isPending ? 'Saving…' : isCreate ? 'Create' : 'Save'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        {/* Once the group is saved only its custom data can still change here. */}
        <fieldset disabled={savedId !== null} className="fieldset-plain">
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-name`}>Group Name</label>
            <input
              id={`${formId}-name`}
              className="form-input"
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                setNameError(null);
              }}
              required
              autoFocus
              aria-invalid={!!nameError}
            />
            <FieldError>{nameError}</FieldError>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="inventory-group-parent">Parent group</label>
            <select
              id="inventory-group-parent"
              className="form-select"
              value={parentId ?? ''}
              onChange={(e) => setParentId(e.target.value ? Number(e.target.value) : null)}
            >
              <option
                value=""
                disabled={objectScope.restricted}
                title={objectScope.restricted ? TOP_LEVEL_GROUP_REASON : undefined}
              >
                None (top level)
              </option>
              {parentChoices.map((g) => (
                <option key={g.id} value={g.id}>
                  {groupLabel(g)}
                </option>
              ))}
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-description`}>Description</label>
            <textarea
              id={`${formId}-description`}
              className="form-textarea"
              value={description ?? ''}
              onChange={(e) => {
                setDescription(e.target.value);
                setDescriptionError(null);
              }}
              aria-invalid={!!descriptionError}
            />
            <FieldError>{descriptionError}</FieldError>
          </div>
          <PollIntervalField
            id={`${formId}-poll-interval`}
            value={pollText}
            onChange={(text) => {
              setPollText(text);
              setPollError(null);
            }}
            onBlur={() => setPollError(parsePollInterval(pollText, HARD_MIN_POLL_INTERVAL).error)}
            error={pollError}
            inherits="the global interval"
          />
          <MonitoringModeField
            id={`${formId}-monitoring-mode`}
            kind="group"
            value={modeText}
            onChange={setModeText}
          />
          <DependsOnField
            id={`${formId}-depends-on`}
            selfId={null}
            value={dependsOn.value}
            onChange={dependsOn.setValue}
            savedRows={dependsOn.savedRows}
            help="Optional. Hosts every host of this group is reached through (a remote site's WAN router), unless a host names its own. When they are all down, the group's hosts are reported unreachable behind them."
          />
          {polledBy.visible && (
            <PolledByField
              id={`${formId}-polled-by`}
              kind="group"
              value={polledBy.value}
              onChange={polledBy.setValue}
              choices={polledBy.choices}
              canEdit={polledBy.canEdit}
            />
          )}
        </fieldset>
        <CustomDataSection objectType="group" draft={draft} canCreateTags />
      </form>
    </Modal>
  );
}
