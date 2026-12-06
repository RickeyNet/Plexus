import { useId, useMemo, useState, type FormEvent } from 'react';

import { groupLabel, useHostOptions } from '@/api/inventory';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { useDialogs } from '@/components/DialogProvider-context';
import { chosenOrFirst } from '@/lib/selection';
import {
  useComplianceProfiles,
  useCredentials,
  useInventoryGroups,
  useMerakiComplianceOrgs,
  useRunMerakiScan,
  useRunScan,
  useRunScanBulk,
} from '@/api/compliance';

import { HostScanProgress } from './HostScanProgress';
import { MerakiScanProgress } from './MerakiScanProgress';
import { profileHasMerakiRules } from './merakiHelpers';
import { reasonSentence } from './scanHelpers';

type Scope = 'all' | 'group' | 'single' | 'meraki';

const MERAKI_HINT =
  "Reads the organization's configuration with its stored API key (read-only) and evaluates the profile's Meraki rules per organization, network and switch. Runs in the background.";
const BACKGROUND_HINT = 'The scan runs in the background: closing this dialog does not stop it.';

export function RunScanModal({ onClose }: { onClose: () => void }) {
  const { alert } = useDialogs();
  const groups = useInventoryGroups(true);
  const profiles = useComplianceProfiles();
  const credentials = useCredentials();
  const runScan = useRunScan();
  const runBulk = useRunScanBulk();
  const merakiOrgs = useMerakiComplianceOrgs();
  const runMeraki = useRunMerakiScan();
  const fid = useId();

  const [scope, setScope] = useState<Scope>('all');
  const [pickedGroupId, setGroupId] = useState<number | null>(null);
  const [hostId, setHostId] = useState<number | null>(null);
  const [pickedOrgRef, setOrgRef] = useState<number | null>(null);
  const [merakiJobId, setMerakiJobId] = useState<string | null>(null);
  const [hostJobId, setHostJobId] = useState<string | null>(null);
  // Once a background scan started, the dialog's secondary button reads Close:
  // leaving does not cancel anything.
  const [jobStarted, setJobStarted] = useState(false);
  const [pickedProfileId, setProfileId] = useState<number | null>(null);
  const [credentialId, setCredentialId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const hostOptions = useHostOptions();
  const allHosts = hostOptions.data ?? [];

  // A Meraki scan needs a profile with Meraki rules; host scans take any profile
  // (their Meraki rules are skipped).
  const profileList = useMemo(
    () =>
      scope === 'meraki'
        ? (profiles.data || []).filter(profileHasMerakiRules)
        : profiles.data || [],
    [profiles.data, scope],
  );
  const orgList = useMemo(
    () => (merakiOrgs.data || []).filter((o) => o.has_api_key || o.is_sample),
    [merakiOrgs.data],
  );
  const credList = credentials.data || [];
  const groupList = useMemo(() => groups.data || [], [groups.data]);

  // Each select starts on its first option. The ids are read here, not copied
  // into state when a list loads: a list already cached never loads again, and
  // the select would show a first option the form does not hold.
  const profileId = chosenOrFirst(pickedProfileId, profileList);
  const groupId = chosenOrFirst(pickedGroupId, groupList);
  const orgRef = chosenOrFirst(pickedOrgRef, orgList);

  const selectedGroup = groupList.find((g) => g.id === groupId);
  const selectedGroupHostCount = (selectedGroup?.hosts || []).length;

  const hint =
    scope === 'all'
      ? `Scans all ${allHosts.length} host(s) in the inventory. ${BACKGROUND_HINT}`
      : scope === 'group'
        ? `Scans all ${selectedGroupHostCount} host(s) in the selected group. ${BACKGROUND_HINT}`
        : scope === 'meraki'
          ? MERAKI_HINT
          : '';
  const submitLabel =
    scope === 'all'
      ? 'Scan All Hosts'
      : scope === 'group'
        ? 'Scan Group'
        : scope === 'meraki'
          ? 'Scan Organization'
          : 'Run Scan';

  const isPending = runScan.isPending || runBulk.isPending || runMeraki.isPending;
  const jobShown = merakiJobId != null || hostJobId != null;

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (isPending || jobShown) return;
    setError(null);
    if (profileId == null) {
      setError('Select a compliance profile');
      return;
    }
    if (scope === 'meraki') {
      if (orgRef == null) {
        setError('Select a Meraki organization');
        return;
      }
      try {
        const res = await runMeraki.mutateAsync({ profile_id: profileId, org_ref: orgRef });
        setMerakiJobId(res.job_id);
        setJobStarted(true);
      } catch (e) {
        setError(`Scan failed to start: ${(e as Error).message}`);
      }
      return;
    }
    if (credentialId == null) {
      setError('Select a credential');
      return;
    }

    if (scope === 'single') {
      if (hostId == null) {
        setError('Select a host');
        return;
      }
      try {
        const res = await runScan.mutateAsync({
          host_id: hostId,
          profile_id: profileId,
          credential_id: credentialId,
        });
        if (res.status === 'compliant') {
          await alert({
            title: 'Scan complete',
            message: `Host is compliant (${res.passed_rules}/${res.total_rules} rules passed)`,
          });
        } else if (res.status === 'error') {
          await alert({
            title: 'Scan failed',
            message: `The scan could not read the host. ${reasonSentence(res.error) || 'No reason was recorded.'}`,
            variant: 'error',
          });
        } else {
          await alert({
            title: 'Scan complete',
            message: `${res.failed_rules} violation(s) found (${res.passed_rules}/${res.total_rules} passed)`,
          });
        }
        onClose();
      } catch (e) {
        setError(`Scan failed: ${(e as Error).message}`);
      }
      return;
    }

    let hostIds: number[] = [];
    if (scope === 'group') {
      if (groupId == null) {
        setError('Select a group');
        return;
      }
      hostIds = (selectedGroup?.hosts || []).map((h) => h.id);
      if (hostIds.length === 0) {
        setError('No hosts in the selected group');
        return;
      }
    }
    // scope === 'all' - empty hostIds tells the backend "scan everything"

    try {
      const res = await runBulk.mutateAsync({
        profile_id: profileId,
        credential_id: credentialId,
        host_ids: hostIds,
      });
      setHostJobId(res.job_id);
      setJobStarted(true);
    } catch (e) {
      setError(`Scan failed to start: ${(e as Error).message}`);
    }
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Run Compliance Scan"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            {jobStarted ? 'Close' : 'Cancel'}
          </button>
          <button
            type="submit"
            form={fid}
            className="btn btn-primary"
            disabled={isPending || jobShown}
          >
            {runScan.isPending ? 'Scanning…' : isPending ? 'Starting…' : submitLabel}
          </button>
        </>
      }
    >
      <form id={fid} onSubmit={onSubmit}>
        {profiles.isError && !profiles.data && (
          <QueryError what="compliance profiles" query={profiles} />
        )}
        {scope !== 'meraki' && groups.isError && !groups.data && (
          <QueryError what="inventory groups" query={groups} />
        )}
        {scope !== 'meraki' && credentials.isError && !credentials.data && (
          <QueryError what="credentials" query={credentials} />
        )}
        {scope === 'meraki' && merakiOrgs.isError && !merakiOrgs.data && (
          <QueryError what="Meraki organizations" query={merakiOrgs} />
        )}
        <div className="form-group">
          <span className="form-label" id={`${fid}-scope`}>Scope</span>
          <div role="group" aria-labelledby={`${fid}-scope`} style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
            {(['all', 'group', 'single', 'meraki'] as Scope[]).map((s) => (
              <button
                key={s}
                type="button"
                className={`btn btn-sm ${scope === s ? 'btn-primary' : 'btn-secondary'}`}
                aria-pressed={scope === s}
                onClick={() => {
                  setScope(s);
                  setProfileId(null);
                  setError(null);
                }}
              >
                {s === 'all'
                  ? 'All Hosts'
                  : s === 'group'
                    ? 'By Group'
                    : s === 'single'
                      ? 'Single Host'
                      : 'Meraki Organization'}
              </button>
            ))}
          </div>
        </div>

        {scope === 'meraki' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-org`}>Meraki Organization</label>
            <select
              id={`${fid}-org`}
              className="form-select"
              value={orgRef ?? ''}
              onChange={(e) => setOrgRef(e.target.value ? parseInt(e.target.value, 10) : null)}
            >
              {orgList.length === 0 && (
                <option value="">No Meraki organization with an API key (Topology → Sources)</option>
              )}
              {orgList.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                  {o.is_sample ? ' (demo data)' : ''}
                </option>
              ))}
            </select>
          </div>
        )}

        {scope === 'group' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-group`}>Group</label>
            <select
              id={`${fid}-group`}
              className="form-select"
              value={groupId ?? ''}
              onChange={(e) =>
                setGroupId(e.target.value ? parseInt(e.target.value, 10) : null)
              }
            >
              {groupList.map((g) => (
                <option key={g.id} value={g.id}>
                  {groupLabel(g)} ({(g.hosts || []).length} hosts)
                </option>
              ))}
            </select>
          </div>
        )}

        {scope === 'single' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-host`}>Host</label>
            <select
              id={`${fid}-host`}
              className="form-select"
              value={hostId ?? ''}
              onChange={(e) =>
                setHostId(e.target.value ? parseInt(e.target.value, 10) : null)
              }
            >
              <option value="">Select a host…</option>
              {allHosts.map((h) => (
                <option key={h.id} value={h.id}>
                  {h.hostname} ({h.ip_address}) - {h.group_name}
                </option>
              ))}
            </select>
          </div>
        )}

        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-profile`}>Compliance Profile</label>
          <select
            id={`${fid}-profile`}
            className="form-select"
            value={profileId ?? ''}
            onChange={(e) =>
              setProfileId(e.target.value ? parseInt(e.target.value, 10) : null)
            }
          >
            {profileList.length === 0 && (
              <option value="">
                {scope === 'meraki' ? 'No profiles with Meraki rules - load the built-in profiles' : 'No profiles available'}
              </option>
            )}
            {profileList.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </div>

        {scope !== 'meraki' && (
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
              <option value="">Select a credential…</option>
              {credList.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
          </div>
        )}

        {merakiJobId && <MerakiScanProgress jobId={merakiJobId} onDismiss={() => setMerakiJobId(null)} />}
        {hostJobId && <HostScanProgress jobId={hostJobId} onDismiss={() => setHostJobId(null)} />}

        {hint && (
          <div style={{ fontSize: '0.85em', color: 'var(--text-muted)', marginBottom: '0.5rem' }}>
            {hint}
          </div>
        )}
        {error && <Callout tone="danger">{error}</Callout>}
      </form>
    </Modal>
  );
}
