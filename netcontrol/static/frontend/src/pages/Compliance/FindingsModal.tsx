import { useMemo, useState } from 'react';

import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { LoadingState } from '@/components/LoadingState';
import { Menu, MenuItem } from '@/components/Menu';
import { Modal } from '@/components/Modal';
import { ProgressBar } from '@/components/ProgressBar';
import { QueryError } from '@/components/QueryError';
import { ComplianceFinding, useComplianceScanResult, useCredentials } from '@/api/compliance';
import {
  useRemediateFinding,
  useRemediationHosts,
  useRemediationRules,
  type RemediationRule,
} from '@/api/complianceRemediation';
import { parseJsonArray } from '@/lib/json';
import { chosenOrFirst } from '@/lib/selection';
import { useMountedRef } from '@/lib/useMountedRef';

import { FindingResultCell } from './FindingResultCell';
import { FixAcrossDevices } from './FixAcrossDevices';
import { ConfigLines, RemediationCredentialSelect, RemediationPlan, RiskBadge, UnknownHostCommands } from './RemediationPlan';
import { findPlaceholders } from './remediationHelpers';

/** Where a running Fix All is: the rule being fixed (index of total) and the tally so far. */
interface FixAllProgress {
  index: number;
  total: number;
  rule: string;
  fixed: number;
  failed: number;
}

type View = { kind: 'list' } | { kind: 'fix'; rule: string } | { kind: 'fix-all' } | { kind: 'across'; rule: string };

interface Notice {
  tone: 'success' | 'warning' | 'danger';
  text: string;
}

interface Props {
  resultId: number;
  onClose: () => void;
  /** Called with the new scan id after a remediation rescan replaces the result. */
  onRescan: (newId: number) => void;
}

/** This host's related config lines for one rule (from the failing-hosts listing). */
function HostConfigLines({ profileId, rule, hostId }: { profileId: number; rule: string; hostId: number | undefined }) {
  const hosts = useRemediationHosts(profileId, rule);
  if (hosts.isLoading) return <LoadingState text="Loading config lines…" />;
  const host = hosts.data?.hosts.find((h) => h.host_id === hostId);
  return (
    <div>
      <strong>Related lines in the latest config backup</strong>
      <ConfigLines lines={host?.config_lines ?? null} capturedAt={host?.config_captured_at} />
    </div>
  );
}

export function FindingsModal({ resultId, onClose, onRescan }: Props) {
  const result = useComplianceScanResult(resultId);
  const credentials = useCredentials();
  const remediate = useRemediateFinding();
  const profileId = (result.data as { profile_id?: number } | undefined)?.profile_id ?? null;
  const hostId = (result.data as { host_id?: number } | undefined)?.host_id;
  const guidance = useRemediationRules(profileId);

  const [pickedCredentialId, setCredentialId] = useState<number | null>(null);
  const [view, setView] = useState<View>({ kind: 'list' });
  // A rescan swaps in a new result whose findings may differ; an open fix
  // view would otherwise act on the old one.
  const [viewResultId, setViewResultId] = useState(resultId);
  if (viewResultId !== resultId) {
    setViewResultId(resultId);
    if (view.kind === 'fix') setView({ kind: 'list' });
  }
  const [notice, setNotice] = useState<Notice | null>(null);
  const [fixAll, setFixAll] = useState<FixAllProgress | null>(null);

  // A fix keeps running if the modal is closed, but must not reopen it with
  // its rescan id afterwards.
  const mounted = useMountedRef();

  const findings = useMemo<ComplianceFinding[]>(() => {
    if (!result.data) return [];
    return parseJsonArray<ComplianceFinding>(result.data.findings);
  }, [result.data]);
  const rulesByName = useMemo(
    () => new Map((guidance.data?.rules ?? []).map((r) => [r.name, r] as const)),
    [guidance.data],
  );

  const credentialId = chosenOrFirst(pickedCredentialId, credentials.data);
  const hostname = result.data?.hostname || '?';

  /**
   * The guidance of a failed finding's rule (the profile's current rule; else
   * the finding's own commands), with the commands this host gets.
   */
  const ruleOf = (f: ComplianceFinding): RemediationRule | null => {
    const rule: RemediationRule | null =
      rulesByName.get(f.name) ?? (f.remediation?.length ? { name: f.name, remediation: f.remediation } : null);
    const own = result.data?.host_commands?.[f.name];
    return rule && own ? { ...rule, remediation: own } : rule;
  };
  const fixable = findings.filter((f) => !f.passed && ruleOf(f)?.remediation?.length);
  // Fix All pushes each rule's own commands: one with example values must be fixed on its own.
  const fixAllRules = fixable
    .map((f) => ruleOf(f) as RemediationRule)
    .filter((r) => findPlaceholders(r.remediation ?? []).length === 0);
  const needsOwnFix = fixable.length - fixAllRules.length;

  const applyOne = async (rule: string, commands: string[] | null, saveConfig: boolean) => {
    if (credentialId == null) {
      setNotice({ tone: 'danger', text: 'Select a credential before applying a fix.' });
      return;
    }
    try {
      const res = await remediate.mutateAsync({
        result_id: resultId,
        rule_name: rule,
        credential_id: credentialId,
        dry_run: false,
        ...(commands ? { commands } : {}),
        save_config: saveConfig,
      });
      if (!mounted.current) return;
      setNotice(
        res.rule_now_passes
          ? { tone: 'success', text: `${rule}: fixed. New score ${res.rescan_passed}/${res.rescan_total}.` }
          : {
              tone: 'warning',
              text: `${rule}: applied but the rule still fails. New score ${res.rescan_passed}/${res.rescan_total}.`,
            },
      );
      setView({ kind: 'list' });
      if (res.rescan_id != null) onRescan(res.rescan_id);
    } catch (e) {
      if (mounted.current) setNotice({ tone: 'danger', text: `Remediation failed: ${(e as Error).message}` });
    }
  };

  const applyAll = async (saveConfig: boolean) => {
    if (credentialId == null) {
      setNotice({ tone: 'danger', text: 'Select a credential before applying fixes.' });
      return;
    }
    setView({ kind: 'list' });
    let lastRescanId = resultId;
    let fixed = 0;
    let failed = 0;
    const total = fixAllRules.length;
    for (const [index, rule] of fixAllRules.entries()) {
      setFixAll({ index, total, rule: rule.name, fixed, failed });
      try {
        const res = await remediate.mutateAsync({
          result_id: lastRescanId,
          rule_name: rule.name,
          credential_id: credentialId,
          dry_run: false,
          save_config: saveConfig,
        });
        if (res.rescan_id != null) lastRescanId = res.rescan_id;
        if (res.rule_now_passes) fixed++;
        else failed++;
      } catch {
        failed++;
      }
    }
    setFixAll(null);
    if (!mounted.current) return;
    setNotice(
      failed === 0
        ? { tone: 'success', text: `All ${fixed} rule(s) fixed.` }
        : { tone: 'warning', text: `${fixed} rule(s) fixed, ${failed} still failing or failed - review them.` },
    );
    onRescan(lastRescanId);
  };

  const title = result.data ? `Compliance Findings - ${hostname}` : 'Compliance Findings';
  const fixRule =
    view.kind === 'fix' ? ruleOf(findings.find((f) => f.name === view.rule) ?? { name: view.rule, passed: false }) : null;

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={title}
      size="large"
      footer={
        <button type="button" className="btn btn-secondary" onClick={onClose}>
          Close
        </button>
      }
    >
      {result.isError && !result.data && <QueryError what="scan findings" query={result} />}
      {result.isLoading && <LoadingState text="Loading findings…" />}
      {result.data && view.kind === 'fix' && fixRule && (
        <RemediationPlan
          key={`${resultId}|${fixRule.name}`}
          rules={[fixRule]}
          hostnames={[hostname]}
          canEditCommands={guidance.data?.can_edit_commands ?? false}
          busy={remediate.isPending}
          applyLabel={`Apply fix to ${hostname}`}
          onCancel={() => setView({ kind: 'list' })}
          onApply={({ commands, saveConfig }) => void applyOne(fixRule.name, commands, saveConfig)}
        >
          {result.data.host_commands?.[fixRule.name] === null && <UnknownHostCommands />}
          <RemediationCredentialSelect value={credentialId} onChange={setCredentialId} />
          {profileId != null && <HostConfigLines profileId={profileId} rule={fixRule.name} hostId={hostId} />}
        </RemediationPlan>
      )}
      {result.data && view.kind === 'fix-all' && (
        <RemediationPlan
          rules={fixAllRules}
          hostnames={[hostname]}
          canEditCommands={false}
          busy={fixAll != null}
          applyLabel={`Apply ${fixAllRules.length} fix(es) to ${hostname}`}
          onCancel={() => setView({ kind: 'list' })}
          onApply={({ saveConfig }) => void applyAll(saveConfig)}
        >
          {needsOwnFix > 0 && (
            <Callout tone="info">
              {needsOwnFix} more rule(s) hold example values and are left out: fix each on its own after editing.
            </Callout>
          )}
          <RemediationCredentialSelect value={credentialId} onChange={setCredentialId} />
        </RemediationPlan>
      )}
      {result.data && view.kind === 'across' && profileId != null && (
        <FixAcrossDevices
          profileId={profileId}
          ruleName={view.rule}
          preselectHostId={hostId}
          onDone={() => setView({ kind: 'list' })}
        />
      )}
      {result.data && view.kind === 'list' && (
        <>
          <div style={{ marginBottom: '1rem', fontSize: '0.9em' }}>
            <strong>Profile:</strong> {result.data.profile_name || '?'} · <strong>Status:</strong>{' '}
            {result.data.status} · <strong>Score:</strong> {result.data.passed_rules}/{result.data.total_rules}{' '}
            passed
          </div>
          {fixable.length > 0 && (
            <div className="toolbar">
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={() => {
                  setNotice(null);
                  setView({ kind: 'fix-all' });
                }}
                disabled={fixAll != null || remediate.isPending || fixAllRules.length === 0}
              >
                Fix all on this host…
              </button>
            </div>
          )}
          {fixAll && (
            <Callout tone="info">
              <div>
                Fixing {fixAll.index + 1} of {fixAll.total}: <strong>{fixAll.rule}</strong>
              </div>
              <ProgressBar
                value={(fixAll.index / fixAll.total) * 100}
                label="Remediation progress"
                style={{ margin: '0.4rem 0' }}
              />
              <div style={{ fontSize: '0.85em', color: 'var(--text-muted)' }}>
                {fixAll.fixed} fixed, {fixAll.failed} still failing so far
              </div>
            </Callout>
          )}
          {notice && <Callout tone={notice.tone}>{notice.text}</Callout>}
          <DataTable compact aria-label="Findings">
            <thead>
              <tr>
                <th>Result</th>
                <th>Rule</th>
                <th>Detail</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {findings.map((f, idx) => {
                const rule = !f.passed ? ruleOf(f) : null;
                const hasFix = !!rule?.remediation?.length;
                // Names the rule: every row has the same button.
                const fixLabel = `Fix options for ${f.name || 'this rule'}`;
                return (
                  <tr key={idx}>
                    <FindingResultCell passed={f.passed} notApplicable={f.not_applicable} />
                    <td>
                      {f.name || '-'}
                      {f.type && (
                        <div style={{ fontSize: '0.8em', color: 'var(--text-muted)' }}>
                          <code>{f.type}</code>
                        </div>
                      )}
                      {hasFix && rule && (
                        <div style={{ marginTop: '0.2rem' }}>
                          <RiskBadge rule={rule} />
                          {rule.remediation_needs_edit && (
                            <Badge tone="warning" size="sm" style={{ marginLeft: '0.3rem' }}>
                              Needs edits
                            </Badge>
                          )}
                        </div>
                      )}
                    </td>
                    <td style={{ fontSize: '0.9em' }}>{f.detail || '-'}</td>
                    <td style={{ whiteSpace: 'nowrap' }}>
                      {hasFix ? (
                        <Menu
                          label={fixLabel}
                          width={280}
                          trigger={(isOpen) => (
                            <button
                              type="button"
                              className={`btn btn-sm ${isOpen ? 'btn-primary' : 'btn-secondary'}`}
                              aria-label={fixLabel}
                              disabled={fixAll != null || remediate.isPending}
                            >
                              Fix options ▾
                            </button>
                          )}
                        >
                          <MenuItem
                            description={`Preview the fix and apply it to ${hostname}`}
                            onSelect={() => {
                              setNotice(null);
                              setView({ kind: 'fix', rule: f.name });
                            }}
                          >
                            Fix this host…
                          </MenuItem>
                          {profileId != null && (
                            <MenuItem
                              description="Choose from every host that fails this rule"
                              onSelect={() => {
                                setNotice(null);
                                setView({ kind: 'across', rule: f.name });
                              }}
                            >
                              Fix across devices…
                            </MenuItem>
                          )}
                        </Menu>
                      ) : !f.passed ? (
                        <span style={{ fontSize: '0.85em', color: 'var(--text-muted)' }}>Manual fix required</span>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </DataTable>
        </>
      )}
    </Modal>
  );
}
