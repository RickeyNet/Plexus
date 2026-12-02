import { useId, useMemo, useState, type ReactNode } from 'react';

import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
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
  countAssignedProfiles,
  describeMerakiAssignPlan,
  merakiPairSet,
  planMerakiAssignments,
  profileHasMerakiRules,
} from './merakiHelpers';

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
  const assigned = useMemo(() => merakiPairSet(existing.data || []), [existing.data]);
  const plan = useMemo(
    () => planMerakiAssignments(profileIds, orgRefs, assigned),
    [profileIds, orgRefs, assigned],
  );

  const orgItems: CheckItem[] = (orgs.data || []).map((o) => {
    const usable = o.has_api_key || o.is_sample;
    const already = countAssignedProfiles(o.id, profileIds, assigned);
    const notes: string[] = [];
    if (o.is_sample) notes.push('(demo data)');
    if (!usable) notes.push('(no API key)');
    if (profileIds.size > 0 && already === profileIds.size) notes.push('(already assigned)');
    else if (already > 0) notes.push(`(${already} of ${profileIds.size} already assigned)`);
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
        {describeMerakiAssignPlan(plan)}
      </p>
      {error && <Callout tone="danger">{error}</Callout>}
    </Modal>
  );
}

interface CheckItem {
  id: number;
  name: string;
  disabled?: boolean;
  /** Muted remarks after the name, e.g. "(no API key)". */
  notes?: string[];
}

/**
 * A labelled, scrollable checkbox list with a tri-state "Select all" over the
 * enabled items. `placeholder`, when set, replaces the items (loading, error,
 * nothing to choose).
 */
function CheckList({
  label,
  items,
  selected,
  onChange,
  placeholder,
}: {
  label: string;
  items: CheckItem[];
  selected: ReadonlySet<number>;
  onChange: (next: Set<number>) => void;
  placeholder?: ReactNode;
}) {
  const labelId = useId();
  const usable = items.filter((i) => !i.disabled);
  const chosen = usable.filter((i) => selected.has(i.id)).length;
  return (
    <div className="form-group">
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '0.5rem',
        }}
      >
        <span className="form-label" id={labelId}>{label}</span>
        {!placeholder && usable.length > 0 && (
          <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85em', cursor: 'pointer' }}>
            <input
              type="checkbox"
              aria-label={`Select all ${label}`}
              checked={chosen === usable.length}
              ref={(el) => {
                if (el) el.indeterminate = chosen > 0 && chosen < usable.length;
              }}
              onChange={(e) => onChange(new Set(e.target.checked ? usable.map((i) => i.id) : []))}
            />
            Select all
          </label>
        )}
      </div>
      <div
        role="group"
        aria-labelledby={labelId}
        style={{
          maxHeight: 200,
          overflowY: 'auto',
          border: '1px solid var(--border)',
          borderRadius: '0.5rem',
          padding: '0.5rem 0.75rem',
        }}
      >
        {placeholder ||
          items.map((i) => (
            <label
              key={i.id}
              style={{
                display: 'flex',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: '0.5rem',
                padding: '0.35rem 0',
                cursor: i.disabled ? 'default' : 'pointer',
                opacity: i.disabled ? 0.6 : 1,
              }}
            >
              <input
                type="checkbox"
                disabled={i.disabled}
                checked={selected.has(i.id)}
                onChange={(e) => {
                  const next = new Set(selected);
                  if (e.target.checked) next.add(i.id);
                  else next.delete(i.id);
                  onChange(next);
                }}
              />
              <span>{i.name}</span>
              {i.notes?.map((n) => (
                <span key={n} style={{ fontSize: '0.8em', color: 'var(--text-muted)' }}>{n}</span>
              ))}
            </label>
          ))}
      </div>
    </div>
  );
}
