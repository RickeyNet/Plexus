import { useId, useMemo, useState } from 'react';

import { groupLabel } from '@/api/inventory';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { CheckList, type CheckItem } from '@/components/CheckList';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';
import {
  useBulkCreateAssignments,
  useComplianceAssignments,
  useComplianceProfiles,
  useCredentials,
  useInventoryGroups,
} from '@/api/compliance';
import { parseBoundedInt } from '@/lib/numberInput';
import { chosenOrFirst } from '@/lib/selection';
import { useMountedRef } from '@/lib/useMountedRef';
import { usePendingKeys } from '@/lib/usePendingKeys';

import {
  assignedNote,
  assignedPairSet,
  countAssignedProfiles,
  describeAssignPlan,
  planAssignments,
} from './assignPlan';
import { profileHasHostRules } from './merakiHelpers';

/**
 * Bind host profiles (profiles with config rules) to inventory groups on a
 * schedule, every selected profile to every selected group in one request;
 * pairs that already exist are left as they are. Every new assignment signs
 * in with the chosen credential.
 */
export function HostAssignModal({
  profileId: initialProfileId,
  onClose,
}: {
  /** Preselects this profile (the Profiles tab "Assign" button). */
  profileId?: number;
  onClose: () => void;
}) {
  const profiles = useComplianceProfiles();
  const groups = useInventoryGroups(false);
  const credentials = useCredentials();
  const existing = useComplianceAssignments();
  const create = useBulkCreateAssignments();
  const submitting = usePendingKeys<'assign'>();
  const fid = useId();
  const mounted = useMountedRef();

  const [profileIds, setProfileIds] = useState<Set<number>>(
    () => new Set(initialProfileId != null ? [initialProfileId] : []),
  );
  const [groupIds, setGroupIds] = useState<Set<number>>(new Set());
  const [pickedCredentialId, setCredentialId] = useState<number | null>(null);
  const [hoursText, setHoursText] = useState('24');
  const [error, setError] = useState<string | null>(null);

  const hostProfiles = useMemo(
    () => (profiles.data || []).filter(profileHasHostRules),
    [profiles.data],
  );
  // A preselected profile without config rules (Meraki only, or no rules yet)
  // is not listed, so it is not assigned either.
  const chosenProfiles = useMemo(
    () => new Set(hostProfiles.filter((p) => profileIds.has(p.id)).map((p) => p.id)),
    [hostProfiles, profileIds],
  );
  const assigned = useMemo(
    () => assignedPairSet(existing.data || [], (a) => a.group_id),
    [existing.data],
  );
  const plan = useMemo(
    () => planAssignments(chosenProfiles, groupIds, assigned),
    [chosenProfiles, groupIds, assigned],
  );

  const credList = useMemo(() => credentials.data || [], [credentials.data]);

  // The first credential until another is picked.
  const credentialId = chosenOrFirst(pickedCredentialId, credList);

  const profileItems: CheckItem[] = hostProfiles.map((p) => ({ id: p.id, name: p.name }));
  const groupItems: CheckItem[] = (groups.data || []).map((g) => {
    const note = assignedNote(countAssignedProfiles(g.id, chosenProfiles, assigned), chosenProfiles.size);
    return { id: g.id, name: groupLabel(g), notes: note ? [note] : undefined };
  });

  const submit = () =>
    void submitting.run('assign', async () => {
      setError(null);
      if (credentialId == null) {
        setError('Credential is required');
        return;
      }
      try {
        await create.mutateAsync({
          profile_ids: [...chosenProfiles],
          group_ids: [...groupIds],
          credential_id: credentialId,
          interval_seconds: parseBoundedInt(hoursText, 1, 168, 24) * 3600,
        });
      } catch (e) {
        if (mounted.current) setError((e as Error).message);
        return;
      }
      if (mounted.current) onClose();
    });

  const formId = `${fid}-form`;
  const cannotSubmit = plan.toCreate.length === 0 || credentialId == null;

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Assign Profiles to Inventory Groups"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <BusyButton
            type="submit"
            form={formId}
            className="btn btn-primary"
            busy={submitting.anyPending}
            busyLabel="Assigning…"
            disabled={cannotSubmit}
          >
            Assign
          </BusyButton>
        </>
      }
    >
      <ModalForm id={formId} onSubmit={submit} disabled={cannotSubmit || submitting.anyPending}>
        {credentials.isError && !credentials.data && (
          <QueryError what="credentials" query={credentials} />
        )}
        {existing.isError && !existing.data && (
          <QueryError what="existing assignments" query={existing} />
        )}
        <CheckList
          label="Compliance Profiles (with config rules)"
          items={profileItems}
          selected={chosenProfiles}
          onChange={setProfileIds}
          placeholder={
            profiles.isError && !profiles.data ? (
              <QueryError what="compliance profiles" query={profiles} />
            ) : profiles.isLoading ? (
              <LoadingState variant="inline" />
            ) : hostProfiles.length === 0 ? (
              <span className="text-muted">No profiles with config rules. Create one or load the built-in profiles.</span>
            ) : null
          }
        />
        <CheckList
          label="Inventory Groups"
          items={groupItems}
          selected={groupIds}
          onChange={setGroupIds}
          placeholder={
            groups.isError && !groups.data ? (
              <QueryError what="inventory groups" query={groups} />
            ) : groups.isLoading ? (
              <LoadingState variant="inline" />
            ) : groupItems.length === 0 ? (
              <span className="text-muted">No inventory groups found</span>
            ) : null
          }
        />
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-credential`}>Credential</label>
          <select
            id={`${fid}-credential`}
            className="form-select"
            value={credentialId ?? ''}
            onChange={(e) =>
              setCredentialId(e.target.value ? parseInt(e.target.value, 10) : null)
            }
          >
            <option value="">Select credential…</option>
            {credList.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-interval`}>Scan Interval (hours)</label>
          <input
            id={`${fid}-interval`}
            type="number"
            min={1}
            max={168}
            className="form-input"
            value={hoursText}
            onChange={(e) => setHoursText(e.target.value)}
          />
        </div>
        <p style={{ margin: '0 0 0.75rem', fontSize: '0.9em' }} aria-live="polite">
          {describeAssignPlan(plan, 'inventory group')}
        </p>
        {error && <Callout tone="danger">{error}</Callout>}
      </ModalForm>
    </Modal>
  );
}
