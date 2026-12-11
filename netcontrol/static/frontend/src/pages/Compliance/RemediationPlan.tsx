import { useId, useState, type ReactNode } from 'react';

import { useCredentials } from '@/api/compliance';
import type { RemediationRule } from '@/api/complianceRemediation';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { QueryError } from '@/components/QueryError';

import {
  commandsEdited,
  confirmPhrase,
  findPlaceholders,
  nameList,
  parseCommands,
  phraseMatches,
  riskLabel,
  riskTone,
  ruleRisk,
  type CommandGroup,
} from './remediationHelpers';

const PRE_STYLE = {
  background: 'var(--bg-secondary)',
  padding: '0.6rem 0.75rem',
  borderRadius: '0.5rem',
  overflowX: 'auto' as const,
  fontSize: '0.85em',
  margin: 0,
};

/** The risk of a fix as a badge. */
export function RiskBadge({ rule, size = 'sm' }: { rule: Pick<RemediationRule, 'remediation_risk'>; size?: 'sm' | 'md' }) {
  const risk = ruleRisk(rule);
  return (
    <Badge tone={riskTone(risk)} size={size} solid={risk === 'high'}>
      {riskLabel(risk)}
    </Badge>
  );
}

/** Config lines as a code block, or a note when there are none. */
export function ConfigLines({ lines, capturedAt }: { lines: string[] | null; capturedAt?: string | null }) {
  if (lines == null) {
    return <div className="text-muted" style={{ fontSize: '0.85em' }}>No config backup to show.</div>;
  }
  if (lines.length === 0) {
    return (
      <div className="text-muted" style={{ fontSize: '0.85em' }}>
        No related lines in the latest config backup{capturedAt ? ` (${capturedAt})` : ''}.
      </div>
    );
  }
  return <pre style={PRE_STYLE}>{lines.join('\n')}</pre>;
}

/** The credential a fix logs in with; the first one until another is picked. */
export function RemediationCredentialSelect({
  value,
  onChange,
}: {
  value: number | null;
  onChange: (id: number | null) => void;
}) {
  const credentials = useCredentials();
  const id = useId();
  if (credentials.isError && !credentials.data) return <QueryError what="credentials" query={credentials} />;
  return (
    <div className="toolbar">
      <label htmlFor={id} style={{ fontWeight: 600, fontSize: '0.9em' }}>
        Credential:
      </label>
      <select
        id={id}
        className="form-select form-select-sm"
        style={{ maxWidth: 300 }}
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value ? parseInt(e.target.value, 10) : null)}
      >
        <option value="">Select credential…</option>
        {(credentials.data || []).map((c) => (
          <option key={c.id} value={c.id}>
            {c.name}
          </option>
        ))}
      </select>
    </div>
  );
}

function RuleGuidance({ rule }: { rule: RemediationRule }) {
  return (
    <div className="stack stack-sm">
      <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
        <strong>{rule.name}</strong>
        <RiskBadge rule={rule} />
      </div>
      <div>
        <strong>What it changes:</strong>{' '}
        {rule.remediation_description || <span className="text-muted">No description for this fix.</span>}
      </div>
      <div>
        <strong>Impact on the device:</strong>{' '}
        {rule.remediation_impact || (
          <span className="text-muted">Not described: read the commands and judge the impact yourself.</span>
        )}
      </div>
    </div>
  );
}

// Groups of hosts whose own commands the preview lists; the rest are counted.
const COMMAND_GROUPS_SHOWN = 10;

/** What a fix pushes to each host, where that differs between them. */
function HostCommands({ groups }: { groups: readonly CommandGroup[] }) {
  const hidden = groups.slice(COMMAND_GROUPS_SHOWN).reduce((n, g) => n + g.hostnames.length, 0);
  return (
    <>
      {groups.slice(0, COMMAND_GROUPS_SHOWN).map((group) => (
        <div key={group.hostnames[0]}>
          <div style={{ fontWeight: 600 }}>{nameList(group.hostnames)}</div>
          {group.commands ? (
            <pre style={PRE_STYLE}>{group.commands.join('\n')}</pre>
          ) : (
            <UnknownHostCommands />
          )}
        </div>
      ))}
      {hidden > 0 && <div className="text-muted">The commands of {hidden} more host(s) are not shown.</div>}
    </>
  );
}

/** Stands in for the commands of a host whose configuration is not known yet. */
export function UnknownHostCommands() {
  return (
    <div className="text-muted" style={{ fontSize: '0.85em' }}>
      The VTY blocks are not known yet: the device is read when the fix is applied, and each block it has is set.
    </div>
  );
}

export interface ApplyOptions {
  /** Edited commands, or null to push the rule's own. */
  commands: string[] | null;
  saveConfig: boolean;
}

/**
 * The preview and confirmation of a fix: for each rule what it changes, its
 * impact and risk, the exact commands (editable for one rule when the caller
 * may edit), the target hosts, a save-to-startup toggle, and a typed
 * confirmation when any fix is high risk. Commands holding example values
 * cannot be applied; ones flagged as needing edits must be checked first.
 * A fix fitted to each host lists every host's own commands instead
 * (`hostCommands`), until the caller edits them.
 */
export function RemediationPlan({
  rules,
  hostCommands,
  hostnames,
  canEditCommands,
  busy,
  applyLabel,
  onApply,
  onCancel,
  children,
}: {
  rules: RemediationRule[];
  /** For one rule whose fix differs per host: what each host gets (groupHostCommands). */
  hostCommands?: readonly CommandGroup[];
  hostnames: string[];
  canEditCommands: boolean;
  busy: boolean;
  applyLabel: string;
  onApply: (opts: ApplyOptions) => void;
  onCancel: () => void;
  /** Shown between the commands and the confirmation (hosts, config lines). */
  children?: ReactNode;
}) {
  const fid = useId();
  const single = rules.length === 1 ? rules[0] : null;
  // One list for every host reads, and is edited, as the rule's own commands would be.
  const shared = hostCommands?.length === 1 ? hostCommands[0].commands : null;
  const groups = shared ? null : hostCommands?.length ? hostCommands : null;
  const original = shared ?? single?.remediation ?? [];
  const editable = single != null && canEditCommands;
  // The edited text; null until the user edits.
  const [typedCommands, setTypedCommands] = useState<string | null>(null);
  const text = typedCommands ?? original.join('\n');
  const [saveConfig, setSaveConfig] = useState(true);
  const [checked, setChecked] = useState(false);
  const [typed, setTyped] = useState('');

  const commands = single ? parseCommands(text) : [];
  const edited = single != null && commandsEdited(original, commands);
  const placeholders = findPlaceholders(single ? commands : rules.flatMap((r) => r.remediation ?? []));
  const needsCheck = rules.some((r) => r.remediation_needs_edit) && placeholders.length === 0;
  const phrase = confirmPhrase(
    rules.map((r) => ruleRisk(r)),
    hostnames,
  );
  const highRisk = rules.some((r) => ruleRisk(r) === 'high');
  const canApply =
    !busy &&
    hostnames.length > 0 &&
    (single == null || commands.length > 0) &&
    placeholders.length === 0 &&
    (!needsCheck || checked) &&
    phraseMatches(phrase, typed);

  return (
    <div className="stack stack-sm" style={{ fontSize: '0.9em' }}>
      {rules.map((rule) => (
        <div key={rule.name} className="stack stack-sm">
          <RuleGuidance rule={rule} />
          {single == null && <pre style={PRE_STYLE}>{(rule.remediation ?? []).join('\n')}</pre>}
        </div>
      ))}

      {single && (
        <div className="form-group" style={{ marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-commands`}>
            Commands pushed in config mode{edited ? ' (edited)' : groups ? ', per host' : ''}
          </label>
          {groups && !edited && (
            <div id={editable && typedCommands != null ? undefined : `${fid}-commands`} className="stack stack-sm">
              <HostCommands groups={groups} />
            </div>
          )}
          {editable && groups && (
            <div className="toolbar" style={{ margin: '0.4rem 0' }}>
              {typedCommands == null ? (
                <button
                  type="button"
                  className="btn btn-sm btn-secondary"
                  onClick={() => setTypedCommands(original.join('\n'))}
                >
                  Edit commands for every host
                </button>
              ) : (
                <>
                  <button type="button" className="btn btn-sm btn-secondary" onClick={() => setTypedCommands(null)}>
                    Use each host’s own commands
                  </button>
                  <span className="text-muted">Once changed, they are pushed to every host as typed.</span>
                </>
              )}
            </div>
          )}
          {editable && (!groups || typedCommands != null) && (
            <textarea
              id={`${fid}-commands`}
              className="form-input form-code"
              spellCheck={false}
              rows={Math.min(12, Math.max(3, commands.length + 1))}
              value={text}
              onChange={(e) => setTypedCommands(e.target.value)}
            />
          )}
          {!editable && !groups && (
            <pre id={`${fid}-commands`} style={PRE_STYLE}>
              {original.join('\n')}
            </pre>
          )}
          {!canEditCommands && (
            <div className="text-muted" style={{ fontSize: '0.85em', marginTop: '0.25rem' }}>
              Editing commands needs the deployments.write permission.
            </div>
          )}
        </div>
      )}

      {placeholders.length > 0 && (
        <Callout tone="danger" title="The commands hold example values">
          {placeholders.join(', ')}{' '}
          {editable
            ? 'must be replaced with your own values before the fix can be applied.'
            : 'must be replaced before this fix can be applied; someone with deployments.write can edit and apply it, or change the rule in its profile.'}
        </Callout>
      )}
      {needsCheck && (
        <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'flex-start' }}>
          <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
          <span>
            This fix needs values or interfaces specific to the device (see its impact). I have checked the commands
            fit {hostnames.length === 1 ? hostnames[0] : 'every chosen host'}.
          </span>
        </label>
      )}

      {children}

      <div>
        <strong>Target{hostnames.length === 1 ? '' : `s (${hostnames.length})`}:</strong>{' '}
        {hostnames.length ? nameList(hostnames) : <span className="text-muted">No host chosen</span>}
      </div>

      <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
        <input type="checkbox" checked={saveConfig} onChange={(e) => setSaveConfig(e.target.checked)} />
        Save to startup-config
      </label>
      {!saveConfig && (
        <div className="text-muted" style={{ fontSize: '0.85em' }}>
          Running config only: a reload of the device reverts the fix.
        </div>
      )}

      {phrase != null && (
        <div className="form-group" style={{ marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-confirm`}>
            High-risk change: this can cut management access or traffic. Type <code>{phrase}</code> to confirm.
          </label>
          <input
            id={`${fid}-confirm`}
            className="form-input"
            autoComplete="off"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
        </div>
      )}

      <div className="toolbar" style={{ justifyContent: 'flex-end', marginBottom: 0 }}>
        <button type="button" className="btn btn-sm btn-secondary" onClick={onCancel} autoFocus>
          Cancel
        </button>
        <BusyButton
          className={`btn btn-sm ${highRisk ? 'btn-danger' : 'btn-primary'}`}
          busy={busy}
          busyLabel="Applying…"
          disabled={!canApply}
          onClick={() => onApply({ commands: edited ? commands : null, saveConfig })}
        >
          {applyLabel}
        </BusyButton>
      </div>
    </div>
  );
}
