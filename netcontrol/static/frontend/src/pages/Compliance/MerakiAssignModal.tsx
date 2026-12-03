import { useId, useMemo, useState } from 'react';

import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { CheckList, type CheckItem } from '@/components/CheckList';
import { useDialogs } from '@/components/DialogProvider-context';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import {
  useBulkCreateMerakiAssignments,
  useComplianceProfiles,
  useMerakiAssignments,
  useMerakiComplianceOrgs,
  useRunMerakiScanBulk,
} from '@/api/compliance';
import { usePendingKeys } from '@/lib/usePendingKeys';

import {
  assignedNote,
  assignedPairSet,
  countAssignedProfiles,
  describeAssignPlan,
  planAssignments,
} from './assignPlan';
import { profileHasMerakiRules } from './merakiHelpers';

/**
 * Bind profiles with Meraki rules to Meraki organizations on a schedule, every
 * selected profile to every selected organization in one request; pairs that
 * already exist are left as they are. The organization's stored API key is
 * used (read-only); no credential is chosen here. Optionally scans the new
 * assignments right away as one background job.
 */
export function MerakiAssignModal({
  profileId: initialProfileId,
  onClose,
  onScanStarted,
}: {
  profileId?: number;
  onClose: () => void;
  /** Receives the job id of the scan started with "Scan now after assigning". */
  onScanStarted?: (jobId: string) => void;
}) {
  const profiles = useComplianceProfiles();
  const orgs = useMerakiComplianceOrgs();
  const existing = useMerakiAssignments();
  const create = useBulkCreateMerakiAssignments();
  const scanBulk = useRunMerakiScanBulk();
  const submitting = usePendingKeys<'assign'>();
  const { alert } = useDialogs();
  const fid = useId();

  const [profileIds, setProfileIds] = useState<Set<number>>(
    () => new Set(initialProfileId != null ? [initialProfileId] : []),
  );
  const [orgRefs, setOrgRefs] = useState<Set<number>>(new Set());
  const [hours, setHours] = useState(24);
  const [scanAfter, setScanAfter] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const merakiProfiles = useMemo(
    () => (profiles.data || []).filter(profileHasMerakiRules),
    [profiles.data],
  );
  const assigned = useMemo(
    () => assignedPairSet(existing.data || [], (a) => a.org_ref),
    [existing.data],
  );
  const plan = useMemo(
    () => planAssignments(profileIds, orgRefs, assigned),
    [profileIds, orgRefs, assigned],
  );

  const orgItems: CheckItem[] = (orgs.data || []).map((o) => {
    const usable = o.has_api_key || o.is_sample;
    const already = countAssignedProfiles(o.id, profileIds, assigned);
    const notes: string[] = [];
    if (o.is_sample) notes.push('(demo data)');
    if (!usable) notes.push('(no API key)');
    const note = assignedNote(already, profileIds.size);
    if (note) notes.push(note);
    return { id: o.id, name: o.name, disabled: !usable, notes };
  });
  const profileItems: CheckItem[] = merakiProfiles.map((p) => ({ id: p.id, name: p.name }));

  const submit = () =>
    void submitting.run('assign', async () => {
      setError(null);
      let createdIds: number[];
      try {
        const res = await create.mutateAsync({
          profile_ids: [...profileIds],
          org_refs: [...orgRefs],
          interval_seconds: hours * 3600,
        });
        createdIds = res.created.map((c) => c.id);
      } catch (e) {
        setError((e as Error).message);
        return;
      }
      if (scanAfter && onScanStarted && createdIds.length > 0) {
        try {
          const job = await scanBulk.mutateAsync(createdIds);
          onScanStarted(job.job_id);
        } catch (e) {
          // The assignments exist; only the scan did not start.
          onClose();
          void alert({ title: 'Scan failed to start', message: (e as Error).message, variant: 'error' });
          return;
        }
      }
      onClose();
    });

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Assign Profiles to Meraki Organizations"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <BusyButton
            className="btn btn-primary"
            busy={submitting.anyPending}
            busyLabel="Assigning…"
            disabled={plan.toCreate.length === 0}
            onClick={submit}
          >
            Assign
          </BusyButton>
        </>
      }
    >
      {existing.isError && !existing.data && (
        <QueryError what="existing Meraki assignments" query={existing} />
      )}
      <CheckList
        label="Compliance Profiles (with Meraki rules)"
        items={profileItems}
        selected={profileIds}
        onChange={setProfileIds}
        placeholder={
          profiles.isError && !profiles.data ? (
            <QueryError what="compliance profiles" query={profiles} />
          ) : profiles.isLoading ? (
            <LoadingState variant="inline" />
          ) : merakiProfiles.length === 0 ? (
            <span className="text-muted">No profiles with Meraki rules. Load the built-in profiles.</span>
          ) : null
        }
      />
      <CheckList
        label="Meraki Organizations"
        items={orgItems}
        selected={orgRefs}
        onChange={setOrgRefs}
        placeholder={
          orgs.isError && !orgs.data ? (
            <QueryError what="Meraki organizations" query={orgs} />
          ) : orgs.isLoading ? (
            <LoadingState variant="inline" />
          ) : orgItems.length === 0 ? (
            <span className="text-muted">
              No Meraki organizations. Register one on the Topology page (Sources).
            </span>
          ) : null
        }
      />
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-interval`}>Scan Interval (hours)</label>
        <input
          id={`${fid}-interval`}
          type="number"
          min={1}
          max={168}
          className="form-input"
          value={hours}
          onChange={(e) => setHours(parseInt(e.target.value, 10) || 24)}
        />
      </div>
      {onScanStarted && (
        <div className="form-group">
          <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', cursor: 'pointer' }}>
            <input type="checkbox" checked={scanAfter} onChange={(e) => setScanAfter(e.target.checked)} />
            Scan now after assigning
          </label>
        </div>
      )}
      <p style={{ margin: '0 0 0.75rem', fontSize: '0.9em' }} aria-live="polite">
        {describeAssignPlan(plan, 'organization')}
      </p>
      {error && <Callout tone="danger">{error}</Callout>}
    </Modal>
  );
}
