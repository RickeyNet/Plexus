/** Manage rules separately from the live, reviewer-only queue in Approvals. */
import { useState } from 'react';
import { Link } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { useFixHistory } from '@/api/fixProposals';
import { type FixRule, useChangeFix, useFixRules } from '@/api/fixRules';
import { useSavedJobs } from '@/api/savedJobs';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { FixOutcome } from '@/components/FixNotice';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { deviceTypeName } from '@/lib/deviceTypes';
import { alertDetailLink } from '@/lib/healthReason';
import { canWriteGroup } from '@/lib/objectScope';
import { canUseFeature, canWriteFeature } from '@/lib/tabGating';

import { FixEditor } from './FixEditor';

export function FixesTab() {
  const { data: auth } = useAuthStatus();
  const rules = useFixRules();
  const jobs = useSavedJobs();
  const change = useChangeFix();
  const { confirm, alert } = useDialogs();
  const canWrite = canWriteFeature('jobs', auth);
  // Capture the revision on open. Polling must never rebase an unfinished edit.
  const [editor, setEditor] = useState<{ rule: FixRule | null } | null>(null);
  const mayEdit = (rule: FixRule) => canWrite && rule.owner_name === auth?.username
    && canWriteGroup(auth?.object_scope, rule.inventory_group_id);

  async function act(rule: FixRule, action: 'enable' | 'disable' | 'delete') {
    const label = { enable: 'Enable', disable: 'Disable', delete: 'Delete' }[action];
    if (!await confirm({
      title: `${label} ${rule.name}?`,
      message: action === 'enable'
        ? `New matches can propose saved job #${rule.saved_job_id} version ${rule.saved_job_version}. A different person must approve each live change.`
        : `${label} this rule and withdraw pending proposals? Check any jobs already started for changes.`,
      confirmLabel: `${label} fix`, confirmVariant: 'danger',
    })) return;
    change.mutate({ rule, action }, { onError: e => void alert({ message: e.message, variant: 'error' }) });
  }

  return (
    <div className="stack">
      <div className="toolbar">
        <h3>Fix rules</h3>
        <span className="toolbar-spacer" />
        {canUseFeature('jobs.approve', auth) && <Link to="/approvals">Review waiting fixes</Link>}
        {canWrite && <button type="button" className="btn btn-primary" onClick={() => setEditor({ rule: null })}>New fix</button>}
      </div>
      {rules.isError ? <QueryError what="fix rules" query={rules} /> : rules.isPending ? <LoadingState />
        : !rules.data.length ? <EmptyState message="No fix rules" /> : (
          <DataTable aria-label="Fix rules">
            <thead><tr><th>Rule</th><th>Match</th><th>Saved job</th><th>Status</th><th>Actions</th></tr></thead>
            <tbody>
              {rules.data.map(rule => {
                const t = rule.trigger;
                const edit = mayEdit(rule);
                const blocked = rule.stored_enabled && !rule.enabled;
                const job = jobs.data?.find(j => j.id === rule.saved_job_id && j.version === rule.saved_job_version);
                return (
                  <tr key={rule.id}>
                    <td>
                      <strong>{rule.name}</strong> #{rule.id} · revision {rule.revision}
                      <div>Requested by {rule.owner_name}</div>
                    </td>
                    <td>
                      {t.kind === 'alert'
                        ? `${t.alert_type} · ${t.metric}${t.alert_rule_id ? ` · rule #${t.alert_rule_id}` : ''} · ${t.minimum_severity ?? 'any severity'}`
                        : `Runbook #${t.runbook_id} v${t.runbook_version} · ${t.finding_code}`}
                      <div>Group #{rule.inventory_group_id} · {rule.device_types.map(deviceTypeName).join(', ')}</div>
                    </td>
                    <td>
                      {job?.name ?? `Saved job #${rule.saved_job_id}`} · v{rule.saved_job_version}
                      <details>
                        <summary>Safeguards</summary>
                        <div>Reviewer groups: {rule.approver_group_ids.join(', ') || 'Any eligible reviewer'}</div>
                        <div>{rule.require_change_window ? 'Active change window required' : 'Standard window rules'}</div>
                        <div>{rule.verification.check} must report {rule.verification.success}</div>
                      </details>
                    </td>
                    <td>
                      <Badge tone={blocked ? 'warning' : rule.enabled ? 'success' : 'neutral'}>
                        {blocked ? 'Blocked' : rule.enabled ? 'Enabled' : 'Disabled'}
                      </Badge>
                      {rule.problem && <div className="form-error">{rule.problem}</div>}
                      {blocked && <div>The switch is on. Proposals can resume when the problem clears.</div>}
                    </td>
                    <td>
                      <div className="btn-group">
                        {edit && <button className="btn btn-secondary btn-sm" type="button" onClick={() => setEditor({ rule })}>Edit</button>}
                        {edit && !rule.stored_enabled && !rule.problem && <button type="button" className="btn btn-secondary btn-sm"
                          disabled={change.isPending} onClick={() => void act(rule, 'enable')}>Enable</button>}
                        {(edit || auth?.role === 'admin') && rule.stored_enabled && <button type="button" className="btn btn-secondary btn-sm"
                          disabled={change.isPending} onClick={() => void act(rule, 'disable')}>Disable</button>}
                        {edit && <button type="button" className="btn btn-danger btn-sm" disabled={change.isPending}
                          onClick={() => void act(rule, 'delete')}>Delete</button>}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </DataTable>
        )}
      {editor && canWrite && (!editor.rule || mayEdit(editor.rule)) && (
        <FixEditor rule={editor.rule} onClose={() => setEditor(null)} />
      )}
      <FixHistory />
    </div>
  );
}

function FixHistory() {
  const [offset, setOffset] = useState(0);
  const query = useFixHistory(offset);
  if (query.isError) return <QueryError what="fix history" query={query} />;
  if (query.isPending) return <LoadingState text="Loading fix history…" />;
  const { items, has_more: more } = query.data;
  return (
    <section aria-label="Fix history" className="stack stack-sm">
      <h3>Fix history</h3>
      {!items.length ? <EmptyState message="No past fixes" /> : (
        <DataTable aria-label="Past fixes">
          <thead><tr><th>Device and source</th><th>Change</th><th>Decision and outcome</th></tr></thead>
          <tbody>
            {items.map(item => (
              <tr key={item.id}>
                <td>{item.hostname} (#{item.host_id}){' '}
                  {item.alert_id && <Link to={alertDetailLink(item.alert_id)}>Alert #{item.alert_id}</Link>}
                  {item.run_id && ` Diagnosis #${item.run_id}`}
                </td>
                <td>Rule #{item.rule_id} v{item.revision} · Saved job #{item.saved_job_id} v{item.job_version}</td>
                <td><FixOutcome fix={item} /></td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
      {(more || offset > 0) && (
        <div className="btn-group">
          <button type="button" className="btn btn-secondary btn-sm" disabled={!offset} onClick={() => setOffset(offset - 50)}>Newer</button>
          <button type="button" className="btn btn-secondary btn-sm" disabled={!more} onClick={() => setOffset(offset + items.length)}>Older</button>
        </div>
      )}
    </section>
  );
}
