import { useId, useMemo, useState } from 'react';

import { useComplianceProfiles, useCredentials } from '@/api/compliance';
import {
  useBulkRemediate,
  useRemediationHosts,
  useRemediationJob,
  useRemediationRules,
  type RemediationHost,
} from '@/api/complianceRemediation';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ProgressBar } from '@/components/ProgressBar';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { chosenOrFirst } from '@/lib/selection';

import { profileHasHostRules } from './merakiHelpers';
import { ConfigLines, RemediationCredentialSelect, RemediationPlan, RiskBadge } from './RemediationPlan';
import { groupHostCommands, outcomeLabel, outcomeSummary, outcomeTone, ruleRisk } from './remediationHelpers';

// Hosts whose config lines the confirmation shows; the rest are named only.
const CONFIG_PREVIEW_HOSTS = 10;

/**
 * Fix one failed rule on chosen devices: list every host whose latest scan
 * for the profile fails the rule, pick the ones to fix (writable hosts
 * only), preview and confirm, then follow the background job to its
 * per-host outcomes.
 */
export function FixAcrossDevices({
  profileId,
  ruleName,
  preselectHostId,
  onDone,
  doneLabel = 'Back',
}: {
  profileId: number;
  ruleName: string;
  /** A host to start with ticked (the host the findings were opened for). */
  preselectHostId?: number;
  onDone: () => void;
  doneLabel?: string;
}) {
  const hosts = useRemediationHosts(profileId, ruleName);
  const credentials = useCredentials();
  const bulk = useBulkRemediate();
  const [picked, setPicked] = useState<Set<number> | null>(null);
  const [pickedCredentialId, setCredentialId] = useState<number | null>(null);
  const [step, setStep] = useState<'choose' | 'confirm'>('choose');
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const job = useRemediationJob(jobId);

  const rows = useMemo(() => hosts.data?.hosts ?? [], [hosts.data]);
  const writable = rows.filter((h) => h.writable);
  const selected = picked ?? new Set(preselectHostId != null && writable.some((h) => h.host_id === preselectHostId) ? [preselectHostId] : []);
  const chosen = writable.filter((h) => selected.has(h.host_id));
  const credentialId = chosenOrFirst(pickedCredentialId, credentials.data);

  const toggle = (hostId: number) => {
    const next = new Set(selected);
    if (next.has(hostId)) next.delete(hostId);
    else next.add(hostId);
    setPicked(next);
  };
  const allPicked = writable.length > 0 && chosen.length === writable.length;

  if (hosts.isError && !hosts.data) return <QueryError what="the hosts failing this rule" query={hosts} />;
  if (hosts.isLoading || !hosts.data) return <LoadingState text="Loading hosts that fail this rule…" />;
  const rule = hosts.data.rule;

  if (jobId) {
    const data = job.data;
    const progress = data?.progress;
    const settled = data && data.status !== 'running';
    return (
      <div className="stack stack-sm">
        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
          <strong>{rule.name}</strong>
          <RiskBadge rule={rule} />
        </div>
        {job.isError && !data && <QueryError what="the fix job" query={job} />}
        {progress && !settled && (
          <Callout tone="info">
            Fixing {progress.hosts_done} of {progress.hosts_total} host(s)…
            <ProgressBar
              value={progress.hosts_total ? (progress.hosts_done / progress.hosts_total) * 100 : 0}
              label="Fix progress"
              style={{ margin: '0.4rem 0' }}
            />
          </Callout>
        )}
        {settled && data.error && <Callout tone="danger">{data.error}</Callout>}
        {settled && data.result && (
          <>
            <Callout tone={data.result.failed || data.result.still_failing ? 'warning' : 'success'}>
              {outcomeSummary(data.result.results)}. Each fixed host was re-scanned.
            </Callout>
            <DataTable compact aria-label="Fix outcome per host">
              <thead>
                <tr>
                  <th>Host</th>
                  <th>Outcome</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {data.result.results.map((r) => (
                  <tr key={r.host_id}>
                    <td>
                      <strong>{r.hostname}</strong>
                    </td>
                    <td>
                      <Badge tone={outcomeTone(r.outcome)} size="sm">
                        {outcomeLabel(r.outcome)}
                      </Badge>
                    </td>
                    <td style={{ fontSize: '0.9em' }}>
                      {r.error ||
                        (r.rescan_total != null ? `New score: ${r.rescan_passed}/${r.rescan_total} passed` : '-')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
          </>
        )}
        <div className="toolbar" style={{ justifyContent: 'flex-end', marginBottom: 0 }}>
          <button type="button" className="btn btn-sm btn-secondary" onClick={onDone} disabled={!settled}>
            {doneLabel}
          </button>
        </div>
      </div>
    );
  }

  if (step === 'confirm') {
    return (
      <RemediationPlan
        rules={[rule]}
        hostCommands={hosts.data.commands_per_host ? groupHostCommands(chosen) : undefined}
        hostnames={chosen.map((h) => h.hostname)}
        canEditCommands={hosts.data.can_edit_commands}
        busy={bulk.isPending}
        applyLabel={`Apply fix to ${chosen.length} host(s)`}
        onCancel={() => setStep('choose')}
        onApply={({ commands, saveConfig }) => {
          setError(null);
          if (credentialId == null) {
            setError('Select a credential before applying the fix.');
            return;
          }
          bulk.mutate(
            {
              profile_id: profileId,
              rule_name: ruleName,
              host_ids: chosen.map((h) => h.host_id),
              credential_id: credentialId,
              ...(commands ? { commands } : {}),
              save_config: saveConfig,
              acknowledge_risk: ruleRisk(rule) === 'high',
            },
            {
              onSuccess: (res) => setJobId(res.job_id),
              onError: (e) => setError((e as Error).message),
            },
          );
        }}
      >
        <RemediationCredentialSelect value={credentialId} onChange={setCredentialId} />
        <div className="stack stack-sm">
          <strong>Related lines in each host’s latest config backup</strong>
          {chosen.slice(0, CONFIG_PREVIEW_HOSTS).map((h) => (
            <div key={h.host_id}>
              <div style={{ fontWeight: 600 }}>{h.hostname}</div>
              <ConfigLines lines={h.config_lines} capturedAt={h.config_captured_at} />
            </div>
          ))}
          {chosen.length > CONFIG_PREVIEW_HOSTS && (
            <div className="text-muted">Config lines are shown for the first {CONFIG_PREVIEW_HOSTS} hosts.</div>
          )}
        </div>
        {error && <Callout tone="danger">{error}</Callout>}
      </RemediationPlan>
    );
  }

  return (
    <div className="stack stack-sm">
      <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
        <strong>{rule.name}</strong>
        <RiskBadge rule={rule} />
        <span className="text-muted">
          {rows.length} host(s) fail this rule in their latest {hosts.data.profile_name} scan
        </span>
      </div>
      {rule.remediation_description && <div style={{ fontSize: '0.9em' }}>{rule.remediation_description}</div>}
      {!rule.remediation?.length && (
        <Callout tone="info">This rule has no fix commands: change the devices by hand.</Callout>
      )}
      {rows.length === 0 ? (
        <EmptyState compact message="No host fails this rule in its latest scan." />
      ) : (
        <DataTable compact stickyHeader maxHeight={360} aria-label="Hosts failing the rule">
          <thead>
            <tr>
              <th style={{ width: 32 }}>
                <input
                  type="checkbox"
                  aria-label="Choose every host you may change"
                  checked={allPicked}
                  disabled={writable.length === 0}
                  onChange={() => setPicked(new Set(allPicked ? [] : writable.map((h) => h.host_id)))}
                />
              </th>
              <th>Host</th>
              <th>IP</th>
              <th>Detail</th>
              <th>Scanned</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((h: RemediationHost) => (
              <tr key={h.host_id}>
                <td>
                  <input
                    type="checkbox"
                    aria-label={`Fix ${h.hostname}`}
                    checked={h.writable && selected.has(h.host_id)}
                    disabled={!h.writable}
                    title={h.writable ? undefined : 'Read-only access to this host'}
                    onChange={() => toggle(h.host_id)}
                  />
                </td>
                <td>
                  <strong>{h.hostname}</strong>
                  {!h.writable && (
                    <div className="text-muted" style={{ fontSize: '0.8em' }}>
                      Read only
                    </div>
                  )}
                </td>
                <td className="text-muted">{h.ip_address || '-'}</td>
                <td style={{ fontSize: '0.9em' }}>{h.detail || '-'}</td>
                <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(h.scanned_at)}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
      <div className="toolbar" style={{ justifyContent: 'flex-end', marginBottom: 0 }}>
        <button type="button" className="btn btn-sm btn-secondary" onClick={onDone}>
          {doneLabel === 'Back' ? 'Back' : 'Cancel'}
        </button>
        <button
          type="button"
          className="btn btn-sm btn-primary"
          disabled={chosen.length === 0 || !rule.remediation?.length}
          onClick={() => setStep('confirm')}
        >
          Preview fix for {chosen.length} host(s)
        </button>
      </div>
    </div>
  );
}

/**
 * From the Compliance page: pick a profile and one of its fixable rules,
 * then fix it across the devices that fail it.
 */
export function FixAcrossDevicesModal({ onClose }: { onClose: () => void }) {
  const fid = useId();
  const profiles = useComplianceProfiles();
  const hostProfiles = useMemo(() => (profiles.data ?? []).filter((p) => profileHasHostRules(p)), [profiles.data]);
  const [pickedProfileId, setProfileId] = useState<number | null>(null);
  const profileId = chosenOrFirst(pickedProfileId, hostProfiles);
  const rules = useRemediationRules(profileId);
  const [pickedRule, setRule] = useState<string | null>(null);
  const ruleNames = rules.data?.rules.map((r) => r.name) ?? [];
  const ruleName = pickedRule && ruleNames.includes(pickedRule) ? pickedRule : (ruleNames[0] ?? null);

  return (
    <Modal isOpen onClose={onClose} title="Fix a finding across devices" size="large">
      <div className="stack stack-sm">
        <div className="toolbar">
          <label htmlFor={`${fid}-profile`} style={{ fontWeight: 600 }}>
            Profile
          </label>
          <select
            id={`${fid}-profile`}
            className="form-select form-select-sm"
            style={{ maxWidth: 280 }}
            value={profileId ?? ''}
            onChange={(e) => {
              setProfileId(e.target.value ? parseInt(e.target.value, 10) : null);
              setRule(null);
            }}
          >
            {hostProfiles.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
          <label htmlFor={`${fid}-rule`} style={{ fontWeight: 600 }}>
            Rule
          </label>
          <select
            id={`${fid}-rule`}
            className="form-select form-select-sm"
            style={{ maxWidth: 360 }}
            value={ruleName ?? ''}
            onChange={(e) => setRule(e.target.value || null)}
            disabled={!ruleNames.length}
          >
            {rules.data?.rules.map((r) => (
              <option key={r.name} value={r.name}>
                {r.name} ({(r.remediation_risk ?? 'unrated')} risk)
              </option>
            ))}
          </select>
        </div>
        {profiles.isError && !profiles.data && <QueryError what="compliance profiles" query={profiles} />}
        {rules.isError && !rules.data && <QueryError what="the profile's fixable rules" query={rules} />}
        {rules.data && ruleNames.length === 0 && (
          <EmptyState compact message="This profile has no rules with fix commands." />
        )}
        {profileId != null && ruleName && (
          <FixAcrossDevices
            key={`${profileId}|${ruleName}`}
            profileId={profileId}
            ruleName={ruleName}
            onDone={onClose}
            doneLabel="Close"
          />
        )}
      </div>
    </Modal>
  );
}
