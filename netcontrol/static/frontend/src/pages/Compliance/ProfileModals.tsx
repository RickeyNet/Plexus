import { useId, useMemo, useState } from 'react';

import { Callout } from '@/components/Callout';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';
import {
  MerakiCheck,
  ProfilePayload,
  useComplianceProfile,
  useCreateProfile,
  useMerakiChecks,
  useUpdateProfile,
} from '@/api/compliance';

import { validateRuleFixFields } from './remediationHelpers';

const SEVERITIES = ['low', 'medium', 'high', 'critical'] as const;

const RULES_PLACEHOLDER =
  '[{"name": "NTP configured", "type": "must_contain", "pattern": "ntp server"}]';
const RULES_HELP = (
  <>
    Rule types: <code>must_contain</code>, <code>must_not_contain</code>,{' '}
    <code>regex_match</code>, <code>regex_not_match</code>, <code>section_match</code> (running config; RE2 syntax, no
    lookarounds or backreferences; <code>section_match</code> also needs <code>section</code>, and may have{' '}
    <code>section_if</code> and <code>section_unless</code>, <code>default_if</code> and{' '}
    <code>default_unless</code>), <code>config_check</code> (a ready-made check of every neighbor, interface,
    community or VTY line), <code>meraki</code> (Dashboard API check)
    <br />
    Config rule: <code>{'{"name": "...", "type": "...", "pattern": "..."}'}</code>
    <br />
    Ready-made check: <code>{'{"name": "...", "type": "config_check", "check": "<id>"}'}</code> - the ids are{' '}
    <code>bgp_neighbor_password</code>, <code>bgp_neighbor_policy</code>, <code>ospf_authentication</code>,{' '}
    <code>eigrp_authentication</code>, <code>snmp_community_acl</code> and <code>vty_access_class</code>
    <br />
    Meraki rule: <code>{'{"name": "...", "type": "meraki", "check": "<id>", "params": {...}}'}</code>{' '}
    - pick one below to insert it. Host scans skip Meraki rules; Meraki scans skip config rules.
    <br />
    Condition (config rules, optional): <code>"applies_if"</code> (a regular expression; a device whose config does
    not match it gets &quot;N/A&quot; instead of a failure), <code>"applies_when"</code> (that condition in words)
    <br />
    Fix (config rules, optional): <code>"remediation"</code> (list of commands),{' '}
    <code>"remediation_description"</code> (what they change), <code>"remediation_impact"</code> (effect
    on the device and traffic), <code>"remediation_risk"</code> (<code>low</code>, <code>medium</code>,{' '}
    <code>high</code>: high can cut management access or traffic), <code>"remediation_needs_edit"</code>{' '}
    (true when the commands hold example values to change before a push).
  </>
);

export function NewProfileModal({ onClose }: { onClose: () => void }) {
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [severity, setSeverity] = useState<(typeof SEVERITIES)[number]>('medium');
  const [rulesText, setRulesText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const create = useCreateProfile();
  const formId = useId();
  const canSubmit = name.trim() !== '' && !create.isPending;

  const handleSubmit = () => {
    setError(null);
    const parsed = parseRules(rulesText);
    if (parsed.error) {
      setError(parsed.error);
      return;
    }
    create.mutate(
      {
        name: name.trim(),
        description: description.trim(),
        severity,
        rules: parsed.rules,
      } as ProfilePayload,
      {
        onSuccess: () => onClose(),
        onError: (e) => setError((e as Error).message),
      },
    );
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Create Compliance Profile"
      footer={
        <ModalActions
          onClose={onClose}
          formId={formId}
          primaryLabel="Create"
          primaryBusy={create.isPending}
          primaryDisabled={!canSubmit}
        />
      }
    >
      <ModalForm id={formId} onSubmit={handleSubmit} disabled={!canSubmit}>
        <FormBody
          name={name}
          setName={setName}
          description={description}
          setDescription={setDescription}
          severity={severity}
          setSeverity={setSeverity}
          rulesText={rulesText}
          setRulesText={setRulesText}
        />
        {error && <Callout tone="danger">{error}</Callout>}
      </ModalForm>
    </Modal>
  );
}

export function EditProfileModal({
  profileId,
  onClose,
}: {
  profileId: number;
  onClose: () => void;
}) {
  const profileQuery = useComplianceProfile(profileId);
  const { data: profile, isLoading } = profileQuery;
  const update = useUpdateProfile();

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [severity, setSeverity] = useState<(typeof SEVERITIES)[number]>('medium');
  const [rulesText, setRulesText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [hydrated, setHydrated] = useState(false);

  // Hydrate the editable fields once the profile loads (one-time latch).
  if (profile && !hydrated) {
    setHydrated(true);
    setName(profile.name);
    setDescription(profile.description || '');
    setSeverity((SEVERITIES.find((s) => s === profile.severity) ?? 'medium') as (typeof SEVERITIES)[number]);
    let pretty: string;
    try {
      pretty = JSON.stringify(JSON.parse(profile.rules || '[]'), null, 2);
    } catch {
      pretty = profile.rules || '[]';
    }
    setRulesText(pretty);
  }

  const formId = useId();
  const canSubmit = hydrated && name.trim() !== '' && !update.isPending;

  const handleSubmit = () => {
    setError(null);
    const parsed = parseRules(rulesText);
    if (parsed.error) {
      setError(parsed.error);
      return;
    }
    update.mutate(
      {
        id: profileId,
        data: {
          name: name.trim(),
          description: description.trim(),
          severity,
          rules: parsed.rules,
        },
      },
      {
        onSuccess: () => onClose(),
        onError: (e) => setError((e as Error).message),
      },
    );
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Edit Compliance Profile"
      footer={
        <ModalActions
          onClose={onClose}
          formId={formId}
          primaryLabel="Save"
          primaryBusy={update.isPending}
          primaryDisabled={!canSubmit}
        />
      }
    >
      <ModalForm id={formId} onSubmit={handleSubmit} disabled={!canSubmit}>
        {profileQuery.isError && !profile ? (
          <QueryError what="the compliance profile" query={profileQuery} />
        ) : isLoading || !hydrated ? (
          <LoadingState />
        ) : (
          <FormBody
            name={name}
            setName={setName}
            description={description}
            setDescription={setDescription}
            severity={severity}
            setSeverity={setSeverity}
            rulesText={rulesText}
            setRulesText={setRulesText}
          />
        )}
        {error && <Callout tone="danger">{error}</Callout>}
      </ModalForm>
    </Modal>
  );
}

// ── Shared form pieces ─────────────────────────────────────────────────────

function FormBody({
  name,
  setName,
  description,
  setDescription,
  severity,
  setSeverity,
  rulesText,
  setRulesText,
}: {
  name: string;
  setName: (v: string) => void;
  description: string;
  setDescription: (v: string) => void;
  severity: (typeof SEVERITIES)[number];
  setSeverity: (v: (typeof SEVERITIES)[number]) => void;
  rulesText: string;
  setRulesText: (v: string) => void;
}) {
  const fid = useId();
  return (
    <>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-name`}>Profile Name</label>
        <input
          id={`${fid}-name`}
          className="form-input"
          placeholder="PCI-DSS Baseline"
          value={name}
          onChange={(e) => setName(e.target.value)}
          autoFocus
        />
      </div>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-description`}>Description</label>
        <input
          id={`${fid}-description`}
          className="form-input"
          placeholder="Describe the compliance standard"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />
      </div>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-severity`}>Severity</label>
        <select
          id={`${fid}-severity`}
          className="form-select"
          value={severity}
          onChange={(e) => setSeverity(e.target.value as (typeof SEVERITIES)[number])}
        >
          {SEVERITIES.map((s) => (
            <option key={s} value={s}>
              {s.charAt(0).toUpperCase() + s.slice(1)}
            </option>
          ))}
        </select>
      </div>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-rules`}>Rules (JSON array)</label>
        <textarea
          id={`${fid}-rules`}
          className="form-input form-code"
          spellCheck={false}
          rows={8}
          placeholder={RULES_PLACEHOLDER}
          value={rulesText}
          onChange={(e) => setRulesText(e.target.value)}
        />
        <div style={{ marginTop: '0.5rem', fontSize: '0.8em', color: 'var(--text-muted)' }}>
          {RULES_HELP}
        </div>
        <MerakiCheckPicker rulesText={rulesText} setRulesText={setRulesText} />
      </div>
    </>
  );
}

/**
 * Appends the rule JSON of a Meraki check (with its default parameters) to the
 * rules editor, so a Meraki rule never has to be typed by hand.
 */
function MerakiCheckPicker({
  rulesText,
  setRulesText,
}: {
  rulesText: string;
  setRulesText: (v: string) => void;
}) {
  const checks = useMerakiChecks();
  const [category, setCategory] = useState('');
  const [checkId, setCheckId] = useState('');
  const [error, setError] = useState<string | null>(null);

  const all = useMemo(() => checks.data?.checks || [], [checks.data]);
  const categories = useMemo(() => {
    const seen = new Map<string, string>();
    for (const c of all) if (!seen.has(c.category)) seen.set(c.category, c.category_label);
    return [...seen.entries()];
  }, [all]);
  const visible = useMemo(
    () => (category ? all.filter((c) => c.category === category) : all),
    [all, category],
  );
  const selected: MerakiCheck | undefined = visible.find((c) => c.id === checkId) ?? visible[0];

  if (checks.isError || (checks.data && all.length === 0)) return null;

  const insert = () => {
    setError(null);
    if (!selected) return;
    let rules: unknown[] = [];
    const trimmed = rulesText.trim();
    if (trimmed) {
      try {
        const parsed = JSON.parse(trimmed);
        if (!Array.isArray(parsed)) {
          setError('Rules must be a JSON array before a check can be added');
          return;
        }
        rules = parsed;
      } catch {
        setError('Fix the rules JSON before adding a check');
        return;
      }
    }
    rules.push(selected.rule);
    setRulesText(JSON.stringify(rules, null, 2));
  };

  return (
    <div
      style={{
        marginTop: '0.75rem',
        padding: '0.6rem 0.75rem',
        border: '1px dashed var(--border)',
        borderRadius: '0.5rem',
        fontSize: '0.85em',
      }}
    >
      <div style={{ fontWeight: 600, marginBottom: '0.4rem' }}>Add a Meraki check</div>
      <div className="toolbar" style={{ marginBottom: 0 }}>
        <select
          className="form-select form-select-sm"
          style={{ maxWidth: 220 }}
          aria-label="Meraki check category"
          value={category}
          onChange={(e) => {
            setCategory(e.target.value);
            setCheckId('');
          }}
        >
          <option value="">All categories</option>
          {categories.map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
        <select
          className="form-select form-select-sm"
          style={{ flex: 1, minWidth: 220 }}
          aria-label="Meraki check"
          value={selected?.id ?? ''}
          onChange={(e) => setCheckId(e.target.value)}
        >
          {visible.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
        <button type="button" className="btn btn-sm btn-secondary" onClick={insert} disabled={!selected}>
          Add check
        </button>
      </div>
      {selected && (
        <div style={{ marginTop: '0.4rem', color: 'var(--text-muted)' }}>
          {selected.description}
          {selected.ios_equivalent && (
            <>
              {' '}
              IOS equivalent: <code>{selected.ios_equivalent}</code>.
            </>
          )}{' '}
          Scope:{' '}
          {selected.scope === 'org'
            ? 'organization'
            : selected.scope === 'device'
              ? 'each switch'
              : selected.scope === 'ssid'
                ? 'each enabled SSID'
                : 'each network'}
          .
        </div>
      )}
      {error && <div className="error" style={{ marginTop: '0.4rem' }}>{error}</div>}
    </div>
  );
}

function parseRules(rulesText: string): { rules: unknown[]; error?: string } {
  const trimmed = rulesText.trim();
  if (!trimmed) return { rules: [] };
  try {
    const parsed = JSON.parse(trimmed);
    if (!Array.isArray(parsed)) {
      return { rules: [], error: 'Rules must be a JSON array' };
    }
    const fixError = validateRuleFixFields(parsed);
    if (fixError) return { rules: [], error: fixError };
    return { rules: parsed };
  } catch {
    return { rules: [], error: 'Invalid JSON for rules' };
  }
}
