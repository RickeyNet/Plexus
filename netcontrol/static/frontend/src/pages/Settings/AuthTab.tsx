import { type ReactNode, useId, useState } from 'react';

import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  AccessGroup,
  AdminCapabilities,
  AuthConfig,
  CredentialSummary,
  LoginRules,
  SamlConfig,
  ServiceCredentialPayload,
  useAccessGroups,
  useAuthConfig,
  useCreateServiceCredential,
  useCredentialsList,
  useDeleteServiceCredential,
  useImportSamlMetadata,
  useLoginRules,
  useSamlSpInfo,
  useServiceCredentialsList,
  useUpdateAuthConfig,
  useTestOidcConnection,
  useUpdateLoginRules,
  useUpdateServiceCredential,
} from '@/api/settings';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { Disclosure } from '@/components/Disclosure';
import { EmptyState } from '@/components/EmptyState';
import { GuideLink } from '@/components/GuideLink';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { QueryError } from '@/components/QueryError';
import { useReferenceProviders } from '@/api/secretsProviders';
import { ExternalReferenceFields, ValueSourceToggle, type ValueSource } from '@/components/ExternalReferenceFields';
import {
  hasReference,
  referenceDraft,
  referenceLabel,
  referencePayload,
  sameReference,
  validateReference,
  type ReferenceDraft,
  type ReferenceErrors,
} from '@/lib/secretsProviders';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { CopyField } from './CopyField';
import { DeviceCredentialsSections } from './DeviceCredentialsSections';
import { CheckboxField, FormRow, NumberField, SettingList, TextField } from './FormFields';
import { SaveBar } from './SaveBar';
import { SectionCard } from './SectionCard';
import { FormStatus, StatusLine } from './StatusLine';
import { useReportUnsaved } from './unsaved-context';
import {
  OIDC_BUTTON_LABEL_MAX,
  OIDC_MAX_GROUP_MAPPINGS,
  SAML_MAX_CERTS,
  oidcProblem,
  oidcRedirectUri,
  parseGroupLines,
  removeMapping,
  samlProblem,
  splitPemBlocks,
  updateMapping,
} from './oidcSettings';
import { GroupCheckboxes } from './UserModals';
import { useSavedDraft } from './useSavedDraft';

// Help texts follow the login handler in routes/auth.py: only failed logins
// are counted, per client IP, over a sliding window.
const LOGIN_RULE_FIELDS: Array<{
  key: keyof LoginRules;
  label: string;
  min: number;
  max?: number;
  help: string;
}> = [
  {
    key: 'max_attempts',
    label: 'Max attempts',
    min: 1,
    help: 'Failed logins from one client IP within the rate window that lock it out.',
  },
  {
    key: 'lockout_time',
    label: 'Lockout time (s)',
    min: 1,
    help: 'How long a locked-out client IP is refused.',
  },
  {
    key: 'rate_limit_window',
    label: 'Rate window (s)',
    min: 1,
    help: 'Sliding window over which failed logins per client IP are counted.',
  },
  {
    key: 'rate_limit_max',
    label: 'Rate limit max',
    min: 1,
    help: 'Failed logins in the window after which new attempts from that IP are refused, without a lockout.',
  },
  {
    key: 'session_idle_timeout',
    label: 'Idle timeout (s, 0 = off)',
    min: 0,
    max: 86400,
    help: 'Signs a session out after this long without a request; at most 86400 (24 h).',
  },
  {
    key: 'external_idle_days',
    label: 'External account idle limit (days, 0 = off)',
    min: 0,
    max: 3650,
    help:
      'External accounts (LDAP, RADIUS, TACACS+, OIDC, SAML) without a sign-in or AI access token use for ' +
      'this many days are disabled. 0 turns it off. A lower limit applies 24 hours after the change; the ' +
      'security check names the accounts it disables then.',
  },
];

function LoginRulesForm() {
  const query = useLoginRules();
  const update = useUpdateLoginRules();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(query.data);
  const [status, setStatus] = useState<FormStatus | null>(null);

  if (!draft) {
    if (query.isError)
      return (
        <QueryError what="login rules" query={query} />
      );
    return <LoadingState />;
  }

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        setStatus(null);
        update.mutate(draft, {
          onSuccess: (saved) => {
            markSaved(saved);
            setStatus({ kind: 'success', message: 'Login rules updated' });
          },
          onError: (err) =>
            setStatus({
              kind: 'error',
              message: `Failed to save login rules: ${(err as Error).message}`,
            }),
        });
      }}
    >
      <SettingList>
        {LOGIN_RULE_FIELDS.map((f) => (
          <NumberField
            key={f.key}
            label={f.label}
            value={draft[f.key]}
            min={f.min}
            max={f.max}
            help={f.help}
            onChange={(v) => setDraft({ ...draft, [f.key]: v })}
          />
        ))}
      </SettingList>
      <SaveBar
        name="Login Rules"
        dirty={dirty}
        busy={update.isPending}
        label="Save Login Rules"
        status={status}
        onDiscard={discard}
      />
    </form>
  );
}

function AuthConfigForm({ groups, providers }: { groups: AccessGroup[]; providers: string[] }) {
  const query = useAuthConfig();
  const update = useUpdateAuthConfig();
  const credentials = useCredentialsList();
  const serviceCredentials = useServiceCredentialsList();
  const fid = useId();
  // Job and change log retention ride on the same payload but are edited by
  // the retention sections; each form re-seeds only while it is clean, so a
  // save in one never discards unsaved edits in the other.
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(query.data);
  const [status, setStatus] = useState<FormStatus | null>(null);
  const providerDescription = `Available on this server: ${providers.join(', ')}.`;

  if (!draft) {
    return (
      <SectionCard title="Sign-in provider" description={providerDescription}>
        {query.isError ? <QueryError what="auth config" query={query} /> : <LoadingState />}
      </SectionCard>
    );
  }

  return (
    <form
      className="stack"
      onSubmit={(e) => {
        e.preventDefault();
        setStatus(null);
        const problem =
          (draft.oidc ? oidcProblem(draft.oidc) : null) ?? (draft.saml ? samlProblem(draft.saml) : null);
        if (problem) {
          setStatus({ kind: 'error', message: problem });
          return;
        }
        // Submit the server's current retention, never the copy this draft
        // was seeded with, so a retention change saved meanwhile survives.
        const payload: AuthConfig = {
          ...draft,
          job_retention_days: query.data?.job_retention_days ?? draft.job_retention_days,
          change_log_retention_days: query.data?.change_log_retention_days ?? draft.change_log_retention_days,
        };
        update.mutate(payload, {
          onSuccess: (saved) => {
            markSaved(saved);
            setStatus({ kind: 'success', message: 'Authentication settings saved' });
          },
          onError: (err) =>
            setStatus({
              kind: 'error',
              message: `Failed to save authentication settings: ${(err as Error).message}`,
            }),
        });
      }}
    >
      <SectionCard title="Sign-in provider" description={providerDescription}>
        {credentials.isError && !credentials.data && (
          <QueryError what="credentials" query={credentials} />
        )}
        <SettingList>
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-provider`}>Auth Provider</label>
            <select
              id={`${fid}-provider`}
              className="form-select"
              value={draft.provider}
              onChange={(e) => setDraft({ ...draft, provider: e.target.value })}
            >
              <option value="local">Local</option>
              <option value="radius">RADIUS</option>
              <option value="tacacs">TACACS+</option>
              <option value="ldap">LDAP</option>
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-default-credential`}>Default Credential</label>
            <select
              id={`${fid}-default-credential`}
              className="form-select"
              value={draft.default_credential_id ?? ''}
              aria-describedby={`${fid}-default-credential-help`}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  default_credential_id: e.target.value ? Number(e.target.value) : null,
                })
              }
            >
              <option value="">- None -</option>
              {(credentials.data || []).map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                  {c.username ? ` (${c.username})` : ''}
                </option>
              ))}
            </select>
            <div className="form-help" id={`${fid}-default-credential-help`}>
              Per-user fallback for jobs launched without selecting a credential.
            </div>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-service-credential`}>Service Credential</label>
            <select
              id={`${fid}-service-credential`}
              className="form-select"
              value={draft.service_credential_id ?? ''}
              aria-describedby={`${fid}-service-credential-help`}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  service_credential_id: e.target.value ? Number(e.target.value) : null,
                })
              }
            >
              <option value="">- None -</option>
              {(serviceCredentials.data || []).map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                  {c.username ? ` (${c.username})` : ''}
                </option>
              ))}
            </select>
            <div className="form-help" id={`${fid}-service-credential-help`}>
              Used by Plexus internals (monitoring polls, scheduled discovery).
            </div>
          </div>
        </SettingList>

        {draft.provider === 'radius' && (
          <RadiusPanel draft={draft} setDraft={setDraft} groups={groups} />
        )}
        {draft.provider === 'tacacs' && (
          <TacacsPanel draft={draft} setDraft={setDraft} groups={groups} />
        )}
        {draft.provider === 'ldap' && (
          <LdapPanel draft={draft} setDraft={setDraft} groups={groups} />
        )}
      </SectionCard>

      {(draft.oidc || draft.saml) && (
        <SectionCard
          title="Single sign-on"
          description="Offered on the login page next to the password form, whichever sign-in provider is set."
        >
          <div className="stack stack-sm">
            {draft.oidc && <OidcPanel draft={draft} setDraft={setDraft} groups={groups} />}
            {draft.saml && <SamlPanel draft={draft} setDraft={setDraft} groups={groups} />}
          </div>
        </SectionCard>
      )}

      <SaveBar
        name="Authentication"
        dirty={dirty}
        busy={update.isPending}
        label="Save Authentication"
        status={status}
        onDiscard={discard}
      />
    </form>
  );
}

interface PanelProps {
  draft: AuthConfig;
  setDraft: (next: AuthConfig) => void;
  groups: AccessGroup[];
}

// Shared by the three providers (routes/auth.py _auth_identity): an
// unreachable server falls back to local accounts when "Fallback to local"
// is on; a rejected password does so only when "Fallback on reject" is on too.
const FALLBACK_LOCAL_HELP = 'Try local accounts when the server cannot be reached.';
const FALLBACK_REJECT_HELP = 'Also try local accounts when the server rejects the login.';

/** A titled group of fields inside a section: an <h4> and its fields, no box. */
function FieldGroup({ title, children }: { title: string; children: ReactNode }) {
  const id = useId();
  return (
    <div role="group" aria-labelledby={id} style={{ marginTop: 'var(--space-5)' }}>
      <h4 id={id} style={{ margin: '0 0 var(--space-3) 0' }}>{title}</h4>
      {children}
    </div>
  );
}

function RadiusPanel({ draft, setDraft, groups }: PanelProps) {
  const r = draft.radius;
  const setR = (patch: Partial<typeof r>) =>
    setDraft({ ...draft, radius: { ...r, ...patch } });

  return (
    <>
      <FieldGroup title="RADIUS">
        <p className="form-help" style={{ margin: '0 0 var(--space-3) 0' }}>
          Passwords are checked against a RADIUS server. A first sign-in creates the account; RADIUS never grants
          the admin role.{' '}
          <GuideLink guide="RADIUS-Login">RADIUS setup guide</GuideLink>
        </p>
        <SettingList>
          <CheckboxField
            label="Enabled"
            checked={r.enabled}
            onChange={(v) => setR({ enabled: v })}
          />
          <CheckboxField
            label="Fallback to local"
            checked={r.fallback_to_local}
            onChange={(v) => setR({ fallback_to_local: v })}
            help={FALLBACK_LOCAL_HELP}
          />
          <CheckboxField
            label="Fallback on reject"
            checked={r.fallback_on_reject}
            onChange={(v) => setR({ fallback_on_reject: v })}
            help={FALLBACK_REJECT_HELP}
          />
          <CheckboxField
            label="Require Message-Authenticator"
            checked={r.enforce_message_authenticator}
            onChange={(v) => setR({ enforce_message_authenticator: v })}
            help="Blast-RADIUS (CVE-2024-3596) mitigation; the server must echo it in replies. Turn it off only for a server that cannot."
          />
        </SettingList>
      </FieldGroup>
      <FieldGroup title="RADIUS server">
        <FormRow>
          <TextField label="Server" value={r.server} onChange={(v) => setR({ server: v })} />
          <NumberField label="Port" value={r.port} onChange={(v) => setR({ port: v })} />
        </FormRow>
        <FormRow>
          <TextField
            label="Shared Secret"
            type="password"
            value={r.secret}
            onChange={(v) => setR({ secret: v })}
          />
          <NumberField label="Timeout (s)" value={r.timeout} onChange={(v) => setR({ timeout: v })} />
        </FormRow>
      </FieldGroup>
      <FieldGroup title="New accounts">
        <DefaultGroupsField
          groups={groups}
          selected={r.default_group_ids}
          onChange={(ids) => setR({ default_group_ids: ids })}
        />
      </FieldGroup>
    </>
  );
}

function TacacsPanel({ draft, setDraft, groups }: PanelProps) {
  const t = draft.tacacs;
  const fid = useId();
  const setT = (patch: Partial<typeof t>) =>
    setDraft({ ...draft, tacacs: { ...t, ...patch } });

  return (
    <>
      <FieldGroup title="TACACS+">
        <p className="form-help" style={{ margin: '0 0 var(--space-3) 0' }}>
          Cisco ISE Device Admin style login: the whole exchange is obfuscated under the
          shared secret and an ISE shell profile can assert the Plexus role. Register the
          Plexus host as a Network Device in ISE with TACACS+ enabled.{' '}
          <GuideLink guide="TACACS-Login">TACACS+ setup guide</GuideLink>
        </p>
        <SettingList>
          <CheckboxField
            label="Enabled"
            checked={t.enabled}
            onChange={(v) => setT({ enabled: v })}
          />
          <CheckboxField
            label="Fallback to local"
            checked={t.fallback_to_local}
            onChange={(v) => setT({ fallback_to_local: v })}
            help={FALLBACK_LOCAL_HELP}
          />
          <CheckboxField
            label="Fallback on reject"
            checked={t.fallback_on_reject}
            onChange={(v) => setT({ fallback_on_reject: v })}
            help={FALLBACK_REJECT_HELP}
          />
          <CheckboxField
            label="Authorize (map ISE shell profile to role)"
            checked={t.authorize}
            onChange={(v) => setT({ authorize: v })}
            help="Off: authenticate only, without setting the role."
          />
        </SettingList>
      </FieldGroup>
      <FieldGroup title="TACACS+ server">
        <FormRow>
          <TextField label="Server" value={t.server} onChange={(v) => setT({ server: v })} />
          <NumberField label="Port" value={t.port} onChange={(v) => setT({ port: v })} />
          <NumberField label="Timeout (s)" value={t.timeout} onChange={(v) => setT({ timeout: v })} />
        </FormRow>
        <FormRow>
          <TextField
            label="Shared Secret"
            type="password"
            value={t.secret}
            onChange={(v) => setT({ secret: v })}
          />
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-authen-type`}>Authentication Type</label>
            <select
              id={`${fid}-authen-type`}
              className="form-select"
              value={t.authen_type}
              onChange={(e) => setT({ authen_type: e.target.value })}
            >
              <option value="ascii">ASCII (interactive login, IOS default)</option>
              <option value="pap">PAP</option>
            </select>
          </div>
        </FormRow>
      </FieldGroup>
      {t.authorize && (
        <FieldGroup title="Authorization">
          <FormRow>
            <TextField
              label="Authorization Service"
              value={t.service}
              onChange={(v) => setT({ service: v })}
            />
            <TextField
              label="Role Attribute"
              value={t.role_attribute}
              onChange={(v) => setT({ role_attribute: v })}
              help="Custom attribute on the ISE shell profile; its value (admin or user) sets the role."
            />
          </FormRow>
          <FormRow>
            <NumberField
              label="Admin priv-lvl (0 = off)"
              value={t.admin_priv_lvl}
              onChange={(v) => setT({ admin_priv_lvl: v })}
            />
            <div className="form-group">
              <label className="form-label" htmlFor={`${fid}-default-role`}>Default Role</label>
              <select
                id={`${fid}-default-role`}
                className="form-select"
                value={t.default_role ?? 'user'}
                onChange={(e) => setT({ default_role: e.target.value })}
              >
                <option value="user">user</option>
                <option value="admin">admin</option>
              </select>
            </div>
          </FormRow>
          <p className="form-help" style={{ marginTop: 0 }}>
            Role precedence: <code>{t.role_attribute || 'plexus-role'}=admin|user</code> from the
            shell profile&apos;s custom attributes, then <code>priv-lvl</code> &ge;{' '}
            {t.admin_priv_lvl || '(off)'}, then the default role. Re-synced on every login.
          </p>
        </FieldGroup>
      )}
      <FieldGroup title="New accounts">
        <DefaultGroupsField
          groups={groups}
          selected={t.default_group_ids}
          onChange={(ids) => setT({ default_group_ids: ids })}
        />
      </FieldGroup>
    </>
  );
}

export function LdapPanel({ draft, setDraft, groups }: PanelProps) {
  const l = draft.ldap;
  const fid = useId();
  const setL = (patch: Partial<typeof l>) =>
    setDraft({ ...draft, ldap: { ...l, ...patch } });

  return (
    <>
      <FieldGroup title="LDAP">
        <p className="form-help" style={{ margin: '0 0 var(--space-3) 0' }}>
          Passwords are checked by a bind to an LDAP directory or Active Directory; groups there map to roles.{' '}
          <GuideLink guide="Deployment-Guide#configure-ldap--active-directory-optional">LDAP setup guide</GuideLink>
        </p>
        <SettingList>
          <CheckboxField
            label="Enabled"
            checked={l.enabled}
            onChange={(v) => setL({ enabled: v })}
          />
          <CheckboxField
            label="Use SSL"
            checked={l.use_ssl}
            onChange={(v) => setL({ use_ssl: v })}
          />
          <CheckboxField
            label="Use STARTTLS"
            checked={l.use_starttls}
            onChange={(v) => setL({ use_starttls: v })}
            help="Ignored when Use SSL is on."
          />
          {!l.use_ssl && !l.use_starttls && (
            <CheckboxField
              label="Allow clear text"
              checked={l.allow_cleartext ?? false}
              onChange={(v) => setL({ allow_cleartext: v })}
              help="Without SSL or STARTTLS the bind password and every user's password cross the network unencrypted. LDAP cannot be enabled that way unless this is ticked."
            />
          )}
          <CheckboxField
            label="Fallback to local"
            checked={l.fallback_to_local}
            onChange={(v) => setL({ fallback_to_local: v })}
            help={FALLBACK_LOCAL_HELP}
          />
          <CheckboxField
            label="Fallback on reject"
            checked={l.fallback_on_reject}
            onChange={(v) => setL({ fallback_on_reject: v })}
            help={FALLBACK_REJECT_HELP}
          />
        </SettingList>
      </FieldGroup>
      <FieldGroup title="LDAP server">
        <FormRow>
          <TextField label="Server" value={l.server} onChange={(v) => setL({ server: v })} />
          <NumberField label="Port" value={l.port} onChange={(v) => setL({ port: v })} />
          <NumberField label="Timeout (s)" value={l.timeout} onChange={(v) => setL({ timeout: v })} />
        </FormRow>
        <FormRow>
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-tls-verify`}>TLS Certificate Verification</label>
            <select
              id={`${fid}-tls-verify`}
              className="form-select"
              value={l.tls_verify}
              onChange={(e) => setL({ tls_verify: e.target.value })}
            >
              <option value="demand">demand (verify, recommended)</option>
              <option value="hard">hard (verify, strict)</option>
              <option value="try">try</option>
              <option value="allow">allow (permissive)</option>
              <option value="never">never (no verification)</option>
            </select>
          </div>
          <TextField
            label="CA Certificate File (optional)"
            value={l.ca_cert_file}
            onChange={(v) => setL({ ca_cert_file: v })}
            help="Path on the Plexus host; blank uses the system trust store."
          />
        </FormRow>
      </FieldGroup>
      <FieldGroup title="Directory search">
        <FormRow>
          <TextField
            label="Bind DN"
            value={l.bind_dn}
            onChange={(v) => setL({ bind_dn: v })}
            help="Service account Plexus binds as to search for users."
          />
          <TextField
            label="Bind Password"
            type="password"
            value={l.bind_password}
            onChange={(v) => setL({ bind_password: v })}
          />
        </FormRow>
        <FormRow>
          <TextField
            label="Base DN"
            value={l.base_dn}
            onChange={(v) => setL({ base_dn: v })}
            help="Subtree searched for user entries."
          />
          <TextField
            label="User Search Filter"
            value={l.user_search_filter}
            onChange={(v) => setL({ user_search_filter: v })}
            help="{username} is replaced by the login name, e.g. (sAMAccountName={username}). Must match exactly one entry."
          />
        </FormRow>
        <TextField
          label="Username Attribute"
          value={l.username_attribute ?? ''}
          onChange={(v) => setL({ username_attribute: v })}
          help="Entry attribute that names the Plexus account, e.g. sAMAccountName or uid. Blank uses the name as typed; set it when the filter matches more than one attribute. Changing it gives people who typed another form of their name a new account."
        />
      </FieldGroup>
      <FieldGroup title="Roles and access groups">
        <TextField
          label="Admin Group DN"
          value={l.admin_group_dn}
          onChange={(v) => setL({ admin_group_dn: v })}
          help="Members of this group get the admin role; re-checked on every login and by the directory re-check."
        />
        <SettingList>
          <NumberField
            label="Directory re-check (min)"
            value={l.recheck_interval_minutes ?? 60}
            min={0}
            max={1440}
            onChange={(v) => setL({ recheck_interval_minutes: v })}
            help="How often signed-in LDAP accounts are checked against the directory with the service account (Bind DN). An account whose entry is gone or disabled there is disabled here. 0 turns it off; otherwise 5 to 1440."
          />
        </SettingList>
        <div style={{ marginTop: 'var(--space-4)' }}>
          <DefaultGroupsField
            groups={groups}
            selected={l.default_group_ids}
            onChange={(ids) => setL({ default_group_ids: ids })}
          />
        </div>
      </FieldGroup>
    </>
  );
}

function OnOffBadge({ on }: { on: boolean }) {
  return (
    <Badge tone={on ? 'success' : 'neutral'} size="sm">
      {on ? 'On' : 'Off'}
    </Badge>
  );
}

/** OpenID Connect single sign-on. Not a provider choice: it is offered on
 * the login page next to the password form, whichever provider is set. */
export function OidcPanel({ draft, setDraft, groups }: PanelProps) {
  const o = draft.oidc;
  const fid = useId();
  const test = useTestOidcConnection();
  const setO = (patch: Partial<typeof o>) => setDraft({ ...draft, oidc: { ...o, ...patch } });
  const origin = typeof window === 'undefined' ? '' : window.location.origin;
  const redirectUri = oidcRedirectUri(o.redirect_uri, origin);
  const result = test.data;

  return (
    <Disclosure
      title="OpenID Connect"
      badge={<OnOffBadge on={o.enabled} />}
      summary="Entra ID, Okta, Keycloak and others"
      defaultOpen={o.enabled}
    >
      <div role="group" aria-label="Single sign-on (OpenID Connect)">
        <p className="form-help" style={{ margin: '0 0 var(--space-4) 0' }}>
          Adds a sign-in button that sends the browser to your identity provider (Entra ID, Okta,
          Keycloak and others). The password form and the local break-glass admin keep working.
          Register Plexus at the provider as a web application with the redirect URI below.{' '}
          <GuideLink guide="Single-Sign-On-OIDC">OpenID Connect setup guide</GuideLink>
        </p>
        <SsoBasicFields value={o} onChange={setO} source="token">
          <CheckboxField
            label="Allow unverified email"
            checked={o.allow_unverified_email ?? false}
            onChange={(v) => setO({ allow_unverified_email: v })}
            help="Only when the username claim is email: accept a token without email_verified. Leave off unless the provider never sends it and people cannot edit their address."
          />
        </SsoBasicFields>
        <FieldGroup title="Register at the provider">
          <CopyField
            label="Redirect URI to register"
            value={result?.redirect_uri || redirectUri}
            help="Sign-in uses only the saved redirect URI. Behind a proxy that changes the host name, type the public one in the Redirect URI field below."
          />
          {o.enabled && !o.redirect_uri.trim() && (
            <SsoUnsavedNotice what="The redirect URI is" protocol="OIDC" shown="the value" />
          )}
        </FieldGroup>
        <FieldGroup title="Provider">
          <FormRow>
            <TextField
              label="Issuer"
              value={o.issuer}
              onChange={(v) => setO({ issuer: v })}
              wide
              placeholder="https://idp.example.com/realms/plexus"
              help="Must equal the issuer in the provider's discovery document exactly."
            />
            <TextField
              label="Client ID"
              value={o.client_id}
              onChange={(v) => setO({ client_id: v })}
              autoComplete="off"
            />
            <TextField
              label="Client Secret"
              type="password"
              value={o.client_secret}
              onChange={(v) => setO({ client_secret: v })}
              autoComplete="new-password"
              help="Stored encrypted. Leave empty for a public client."
            />
            <div className="form-group">
              <label className="form-label" htmlFor={`${fid}-auth-method`}>Token Endpoint Auth</label>
              <select
                id={`${fid}-auth-method`}
                className="form-select"
                value={o.token_auth_method}
                onChange={(e) => setO({ token_auth_method: e.target.value })}
              >
                <option value="client_secret_basic">client_secret_basic</option>
                <option value="client_secret_post">client_secret_post</option>
              </select>
            </div>
          </FormRow>
          <div className="toolbar">
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              disabled={test.isPending || !o.issuer.trim()}
              onClick={() => test.mutate({ issuer: o.issuer.trim(), ca_cert_file: o.ca_cert_file.trim() })}
            >
              {test.isPending ? 'Testing…' : 'Test connection'}
            </button>
            <span className="form-help" style={{ marginTop: 0 }}>
              Fetches the discovery document and signing keys of the issuer above.
            </span>
          </div>
          {test.isError && (
            <Callout tone="danger">Connection test failed: {(test.error as Error).message}</Callout>
          )}
          {result && (
            <Callout tone={result.ok ? 'success' : 'danger'}>
              {result.ok
                ? `Reached ${result.issuer}: ${result.key_count} signing key(s), algorithms ${result.algorithms.join(', ')}.`
                : `Could not use ${result.issuer || 'the issuer'}: ${result.error}`}
            </Callout>
          )}
        </FieldGroup>
        <FieldGroup title="Claims">
          <FormRow>
            <TextField
              label="Scopes"
              value={o.scopes}
              onChange={(v) => setO({ scopes: v })}
              help="openid is always sent."
            />
            <TextField
              label="Username Claim"
              value={o.username_claim}
              onChange={(v) => setO({ username_claim: v })}
            />
          </FormRow>
          <FormRow>
            <TextField
              label="Display Name Claim"
              value={o.display_name_claim}
              onChange={(v) => setO({ display_name_claim: v })}
            />
            <TextField
              label="Groups Claim"
              value={o.groups_claim}
              onChange={(v) => setO({ groups_claim: v })}
            />
          </FormRow>
        </FieldGroup>
        <SsoAccessFields value={o} onChange={setO} groups={groups} groupNoun="group claim value" />
        <FieldGroup title="Advanced">
          <FormRow>
            <TextField
              label="Redirect URI"
              value={o.redirect_uri}
              onChange={(v) => setO({ redirect_uri: v })}
              help="Blank stores the callback path on the address you are using now."
            />
            <TextField
              label="CA Certificate File (optional)"
              value={o.ca_cert_file}
              onChange={(v) => setO({ ca_cert_file: v })}
              help="Path on the Plexus host for a private CA; blank uses the system trust store."
            />
          </FormRow>
        </FieldGroup>
      </div>
    </Disclosure>
  );
}

/** Sign-in uses only stored values (never the request's host), so a
 * protocol stays off until a save stores them. */
function SsoUnsavedNotice({ what, protocol, shown }: { what: string; protocol: string; shown: string }) {
  return (
    <Callout tone="warning">
      {what} not saved yet, so {protocol} sign-in is off. Save these settings to store {shown} shown above.
    </Callout>
  );
}

/** The switches and login button every single sign-on protocol shares (OIDC and SAML). */
interface SsoBasicValue {
  enabled: boolean;
  primary: boolean;
  sync_groups: boolean;
  button_label: string;
}

function SsoBasicFields({
  value,
  onChange,
  source,
  children,
}: {
  value: SsoBasicValue;
  onChange: (patch: Partial<SsoBasicValue>) => void;
  /** What carries the groups: "token" (OIDC) or "assertion" (SAML). */
  source: string;
  /** Protocol-specific rows, after the shared switches. */
  children?: ReactNode;
}) {
  return (
    <SettingList>
      <CheckboxField label="Enabled" checked={value.enabled} onChange={(v) => onChange({ enabled: v })} />
      <CheckboxField
        label="Lead with SSO on the login page"
        checked={value.primary}
        onChange={(v) => onChange({ primary: v })}
        help="The password form folds behind “Use a local account”."
      />
      <CheckboxField
        label="Sync access groups on every login"
        checked={value.sync_groups}
        onChange={(v) => onChange({ sync_groups: v })}
        help={`Sets the account's groups to the defaults plus every mapped group in the ${source}.`}
      />
      {children}
      <TextField
        label="Button Label"
        value={value.button_label}
        onChange={(v) => onChange({ button_label: v })}
        help={`At most ${OIDC_BUTTON_LABEL_MAX} characters.`}
      />
    </SettingList>
  );
}

/** The role and access group settings every single sign-on protocol shares. */
interface SsoAccessValue {
  admin_groups: string[];
  default_role: string;
  default_group_ids: number[];
  group_mappings: { group: string; access_group_id: number }[];
}

function SsoAccessFields({
  value,
  onChange,
  groups,
  groupNoun,
}: {
  value: SsoAccessValue;
  onChange: (patch: Partial<SsoAccessValue>) => void;
  groups: AccessGroup[];
  groupNoun: string;
}) {
  const fid = useId();
  return (
    <FieldGroup title="Roles and access groups">
      <FormRow>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-admin-groups`}>Admin Groups</label>
          <textarea
            id={`${fid}-admin-groups`}
            className="form-input"
            rows={3}
            value={value.admin_groups.join('\n')}
            aria-describedby={`${fid}-admin-groups-help`}
            onChange={(e) => onChange({ admin_groups: parseGroupLines(e.target.value) })}
          />
          <div className="form-help" id={`${fid}-admin-groups-help`}>
            One {groupNoun} per line. Members get the admin role; re-checked on every login.
          </div>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-default-role`}>Default Role</label>
          <select
            id={`${fid}-default-role`}
            className="form-select"
            value={value.default_role}
            onChange={(e) => onChange({ default_role: e.target.value })}
          >
            <option value="user">user</option>
            <option value="admin">admin</option>
          </select>
        </div>
      </FormRow>
      <SsoMappingsField
        mappings={value.group_mappings}
        groups={groups}
        groupNoun={groupNoun}
        onChange={(group_mappings) => onChange({ group_mappings })}
      />
      <DefaultGroupsField
        groups={groups}
        selected={value.default_group_ids}
        onChange={(ids) => onChange({ default_group_ids: ids })}
      />
    </FieldGroup>
  );
}

/** SAML 2.0 single sign-on, next to OIDC: offered on the login page
 * whichever password provider is set. */
export function SamlPanel({ draft, setDraft, groups }: PanelProps) {
  const fid = useId();
  const sp = useSamlSpInfo();
  const importer = useImportSamlMetadata();
  const [metadataXml, setMetadataXml] = useState('');
  if (!draft.saml) return null;
  const o = draft.saml;
  const setO = (patch: Partial<SamlConfig>) => setDraft({ ...draft, saml: { ...o, ...patch } });
  const imported = importer.data;

  function runImport(body: { xml?: string; url?: string }) {
    importer.mutate(
      { ...body, ca_cert_file: o.ca_cert_file.trim() },
      {
        onSuccess: (res) => {
          if (res.ok) {
            setO({ idp_entity_id: res.idp_entity_id, idp_sso_url: res.idp_sso_url, idp_certs: res.idp_certs });
          }
        },
      },
    );
  }

  return (
    <Disclosure
      title="SAML 2.0"
      badge={<OnOffBadge on={o.enabled} />}
      summary="Entra ID, Okta, ADFS, Keycloak and others"
      defaultOpen={o.enabled}
    >
      <div role="group" aria-label="Single sign-on (SAML 2.0)">
        <p className="form-help" style={{ margin: '0 0 var(--space-4) 0' }}>
          Adds a sign-in button that sends the browser to a SAML 2.0 identity provider (Entra ID, Okta,
          ADFS, Keycloak and others). The IdP must sign the assertion. Register Plexus at the IdP with the
          entity ID and ACS URL below, or give it the metadata URL.{' '}
          <GuideLink guide="Single-Sign-On-SAML">SAML setup guide</GuideLink>
        </p>
        <SsoBasicFields value={o} onChange={setO} source="assertion" />
        {sp.data && (
          <FieldGroup title="Register at the provider">
            <CopyField label="SP entity ID" value={sp.data.sp_entity_id} />
            <CopyField label="ACS URL (HTTP-POST)" value={sp.data.acs_url} />
            <CopyField label="SP metadata URL" value={sp.data.metadata_url} />
            {sp.data.configured === false && o.enabled && (
              <SsoUnsavedNotice what="The SP entity ID and ACS URL are" protocol="SAML" shown="the values" />
            )}
          </FieldGroup>
        )}
        <FieldGroup title="Identity provider">
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-metadata-url`}>IdP Metadata URL</label>
            <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
              <input
                id={`${fid}-metadata-url`}
                className="form-input"
                value={o.idp_metadata_url}
                placeholder="https://idp.example.com/saml/metadata"
                onChange={(e) => setO({ idp_metadata_url: e.target.value })}
              />
              <button
                type="button"
                className="btn btn-secondary"
                style={{ flex: '0 0 auto' }}
                disabled={importer.isPending || !o.idp_metadata_url.trim()}
                onClick={() => runImport({ url: o.idp_metadata_url.trim() })}
              >
                Import from URL
              </button>
            </div>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-metadata-xml`}>Or paste IdP metadata XML</label>
            <textarea
              id={`${fid}-metadata-xml`}
              className="form-input"
              rows={3}
              value={metadataXml}
              onChange={(e) => setMetadataXml(e.target.value)}
            />
            <div style={{ marginTop: 'var(--space-2)' }}>
              <button
                type="button"
                className="btn btn-sm btn-secondary"
                disabled={importer.isPending || !metadataXml.trim()}
                onClick={() => runImport({ xml: metadataXml })}
              >
                {importer.isPending ? 'Reading…' : 'Import pasted metadata'}
              </button>
            </div>
          </div>
          {importer.isError && <Callout tone="danger">Metadata import failed: {(importer.error as Error).message}</Callout>}
          {imported && (
            <Callout tone={imported.ok ? 'success' : 'danger'}>
              {imported.ok
                ? `Read ${imported.idp_entity_id}: ${imported.idp_certs.length} signing certificate(s). Save to keep them.`
                : `Could not read the metadata: ${imported.error}`}
            </Callout>
          )}
          <FormRow>
            <TextField
              label="IdP Entity ID"
              value={o.idp_entity_id}
              onChange={(v) => setO({ idp_entity_id: v })}
              help="Must equal the Issuer of the IdP's assertions."
            />
            <TextField
              label="IdP SSO URL"
              value={o.idp_sso_url}
              onChange={(v) => setO({ idp_sso_url: v })}
              help="The HTTP-Redirect SingleSignOnService location."
            />
          </FormRow>
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-certs`}>IdP Signing Certificates</label>
            <textarea
              id={`${fid}-certs`}
              className="form-input"
              rows={4}
              style={{ fontFamily: 'var(--font-mono, monospace)' }}
              value={o.idp_certs.join('\n')}
              aria-describedby={`${fid}-certs-help`}
              onChange={(e) => setO({ idp_certs: splitPemBlocks(e.target.value) })}
            />
            <div className="form-help" id={`${fid}-certs-help`}>
              PEM, one block after another (up to {SAML_MAX_CERTS}, for a rollover).
              {sp.data?.certs.length
                ? ` Saved: ${sp.data.certs.map((c) => `${c.fingerprint.slice(0, 23)}… until ${c.not_after}`).join('; ')}.`
                : ''}
            </div>
          </div>
        </FieldGroup>
        <FieldGroup title="Attributes">
          <FormRow>
            <TextField
              label="Username Attribute"
              value={o.username_attribute}
              onChange={(v) => setO({ username_attribute: v })}
              help="Blank uses the email attribute, else the NameID."
            />
            <TextField
              label="Email Attribute"
              value={o.email_attribute}
              onChange={(v) => setO({ email_attribute: v })}
            />
          </FormRow>
          <FormRow>
            <TextField
              label="Display Name Attribute"
              value={o.display_name_attribute}
              onChange={(v) => setO({ display_name_attribute: v })}
            />
            <TextField
              label="Groups Attribute"
              value={o.groups_attribute}
              onChange={(v) => setO({ groups_attribute: v })}
            />
          </FormRow>
          <FormRow>
            <TextField
              label="Subject Attribute"
              value={o.subject_attribute ?? ''}
              onChange={(v) => setO({ subject_attribute: v })}
              help="Attribute that identifies the person for good; the account is bound to it. Blank uses the NameID. Set it when the IdP sends a transient NameID."
            />
            <div className="form-group">
              <label className="form-label" htmlFor={`${fid}-authn-context`}>Required Authentication Context</label>
              <textarea
                id={`${fid}-authn-context`}
                className="form-input"
                rows={2}
                value={(o.required_authn_context ?? []).join('\n')}
                aria-describedby={`${fid}-authn-context-help`}
                onChange={(e) => setO({ required_authn_context: parseGroupLines(e.target.value) })}
              />
              <div className="form-help" id={`${fid}-authn-context-help`}>
                One AuthnContextClassRef per line. The IdP is asked for one of them and a sign-in that used none
                is refused. Blank accepts whatever the IdP used.
              </div>
            </div>
          </FormRow>
        </FieldGroup>
        <SsoAccessFields value={o} onChange={setO} groups={groups} groupNoun="groups attribute value" />
        <FieldGroup title="Advanced">
          <FormRow>
            <TextField
              label="SP Entity ID"
              value={o.sp_entity_id}
              onChange={(v) => setO({ sp_entity_id: v })}
              help="Blank stores the metadata URL on the address you are using now."
            />
            <TextField
              label="ACS URL"
              value={o.acs_url}
              onChange={(v) => setO({ acs_url: v })}
              help="Blank stores the ACS path on the address you are using now."
            />
          </FormRow>
          <FormRow>
            <TextField
              label="CA Certificate File (optional)"
              value={o.ca_cert_file}
              onChange={(v) => setO({ ca_cert_file: v })}
              help="For fetching metadata from a private-CA host."
              wide
            />
          </FormRow>
        </FieldGroup>
      </div>
    </Disclosure>
  );
}

function SsoMappingsField({
  mappings,
  groups,
  groupNoun,
  onChange,
}: {
  mappings: { group: string; access_group_id: number }[];
  groups: AccessGroup[];
  groupNoun: string;
  onChange: (next: { group: string; access_group_id: number }[]) => void;
}) {
  const id = useId();
  const nounLabel = groupNoun.charAt(0).toUpperCase() + groupNoun.slice(1);
  return (
    <div className="form-group">
      <span className="form-label" id={id}>Group Mappings</span>
      {mappings.length === 0 && (
        <div className="form-help" style={{ marginTop: 0 }}>
          No mappings. With access group sync on, a mapping adds an access group for a {groupNoun}.
        </div>
      )}
      {mappings.map((m, i) => (
        <div key={i} className="form-row" role="group" aria-labelledby={id}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${id}-group-${i}`}>{nounLabel}</label>
            <input
              id={`${id}-group-${i}`}
              className="form-input"
              value={m.group}
              onChange={(e) => onChange(updateMapping(mappings, i, { group: e.target.value }))}
            />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${id}-ag-${i}`}>Access group</label>
            <select
              id={`${id}-ag-${i}`}
              className="form-select"
              value={m.access_group_id || ''}
              onChange={(e) => onChange(updateMapping(mappings, i, { access_group_id: Number(e.target.value) }))}
            >
              <option value="">- Choose -</option>
              {groups.map((g) => (
                <option key={g.id} value={g.id}>{g.name}</option>
              ))}
            </select>
          </div>
          <div className="form-group form-check-field">
            <span className="form-label" aria-hidden="true">&nbsp;</span>
            <div>
              <button
                type="button"
                className="btn btn-sm btn-secondary"
                aria-label={`Remove mapping ${m.group || i + 1}`}
                onClick={() => onChange(removeMapping(mappings, i))}
              >
                Remove
              </button>
            </div>
          </div>
        </div>
      ))}
      <div style={{ marginTop: 'var(--space-2)' }}>
        <button
          type="button"
          className="btn btn-sm btn-secondary"
          disabled={mappings.length >= OIDC_MAX_GROUP_MAPPINGS}
          onClick={() => onChange([...mappings, { group: '', access_group_id: 0 }])}
        >
          + Add Mapping
        </button>
      </div>
    </div>
  );
}

function DefaultGroupsField({
  groups,
  selected,
  onChange,
}: {
  groups: AccessGroup[];
  selected: number[];
  onChange: (ids: number[]) => void;
}) {
  const id = useId();
  return (
    <div className="form-group">
      <span className="form-label" id={id}>Default Access Groups</span>
      <GroupCheckboxes
        groups={groups}
        selected={selected}
        onChange={onChange}
        labelledBy={id}
      />
      <div className="form-help">
        Given to accounts created on their first login through this provider.
      </div>
    </div>
  );
}

const EMPTY_SERVICE_CREDENTIAL: ServiceCredentialPayload = {
  name: '',
  username: '',
  password: '',
  secret: '',
};

/** Create (cred = null) or edit one service credential. */
function ServiceCredentialModal({
  cred,
  onClose,
  onSaved,
}: {
  cred: CredentialSummary | null;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const isEdit = cred !== null;
  const create = useCreateServiceCredential();
  const updateMut = useUpdateServiceCredential();
  const providers = useReferenceProviders();
  const wasExternal = hasReference(cred);
  const [source, setSource] = useState<ValueSource>(wasExternal ? 'external' : 'stored');
  const [initialRef] = useState<ReferenceDraft>(() => referenceDraft(cred));
  const [reference, setReference] = useState<ReferenceDraft>(initialRef);
  const [refErrors, setRefErrors] = useState<ReferenceErrors>({});
  const external = source === 'external';
  const [initial] = useState<ServiceCredentialPayload>(() =>
    cred
      ? { name: cred.name, username: cred.username || '', password: '', secret: '' }
      : EMPTY_SERVICE_CREDENTIAL,
  );
  const [form, setForm] = useState<ServiceCredentialPayload>(initial);
  const [error, setError] = useState<string | null>(null);

  const touched =
    form.name !== initial.name ||
    form.username !== initial.username ||
    !!form.password ||
    !!form.secret ||
    source !== (wasExternal ? 'external' : 'stored') ||
    !sameReference(reference, initialRef);
  useReportUnsaved('Service Credential', touched);

  const missing: string[] = [];
  if (!form.name.trim()) missing.push('a name');
  if (!form.username.trim()) missing.push('a username');
  if (!external && (!isEdit || wasExternal) && !form.password) missing.push('a password');

  const submitting = create.isPending || updateMut.isPending;
  const name = form.name.trim();

  const onSubmit = () => {
    if (missing.length > 0) return;
    const nextRef = external ? validateReference(reference) : {};
    setRefErrors(nextRef);
    if (Object.keys(nextRef).length > 0) return;
    setError(null);
    if (!isEdit) {
      const body = external
        ? { name: form.name, username: form.username, password: '', external: referencePayload(reference, true) }
        : form;
      create.mutate(body, {
        onSuccess: () => onSaved(`Service credential “${name}” created`),
        onError: (err) => setError(`Failed to create service credential: ${(err as Error).message}`),
      });
      return;
    }
    // Update: send only fields the user changed; empty password/secret means leave alone.
    const data: Partial<ServiceCredentialPayload> = {
      name: form.name,
      username: form.username,
    };
    if (external) {
      if (!wasExternal || !sameReference(reference, initialRef)) data.external = referencePayload(reference, true);
    } else {
      if (form.password) data.password = form.password;
      if (form.secret) data.secret = form.secret;
    }
    updateMut.mutate(
      { id: cred.id, data },
      {
        onSuccess: () => onSaved(`Service credential “${name}” updated`),
        onError: (err) => setError(`Failed to update service credential: ${(err as Error).message}`),
      },
    );
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={isEdit ? `Edit Service Credential: ${cred.name}` : 'New Service Credential'}
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel={isEdit ? 'Save Changes' : 'Create'}
          primaryBusy={submitting}
          primaryBusyLabel="Saving…"
          primaryDisabled={missing.length > 0}
          onPrimary={onSubmit}
        />
      }
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit();
        }}
      >
        <FormRow>
          <TextField
            label="Name"
            value={form.name}
            onChange={(v) => setForm({ ...form, name: v })}
            flex="1 1 200px"
          />
          <TextField
            label="Username"
            value={form.username}
            onChange={(v) => setForm({ ...form, username: v })}
            flex="1 1 200px"
            autoComplete="off"
          />
        </FormRow>
        {(wasExternal || (providers.data?.length ?? 0) > 0) && (
          <ValueSourceToggle value={source} onChange={setSource} />
        )}
        {external ? (
          <ExternalReferenceFields
            idPrefix={`service-cred-${cred?.id ?? 'new'}`}
            value={reference}
            onChange={(next) => {
              setReference(next);
              setRefErrors({});
            }}
            providers={providers.data ?? []}
            errors={refErrors}
            withSecretKey
            keyLabel="Password key"
          />
        ) : (
          <FormRow>
            <TextField
              label={isEdit && !wasExternal ? 'Password (blank = unchanged)' : 'Password'}
              type="password"
              value={form.password}
              onChange={(v) => setForm({ ...form, password: v })}
              flex="1 1 200px"
              autoComplete="new-password"
            />
            <TextField
              label={isEdit && !wasExternal ? 'Enable Secret (blank = unchanged)' : 'Enable Secret (optional)'}
              type="password"
              value={form.secret ?? ''}
              onChange={(v) => setForm({ ...form, secret: v })}
              flex="1 1 200px"
              autoComplete="new-password"
            />
          </FormRow>
        )}
        {/* Lets Enter submit; the visible button is in the modal footer. */}
        <button type="submit" hidden />
      </form>
      {missing.length > 0 && (
        <p className="form-help" role="status">
          Still needed: {missing.join(', ')}.
        </p>
      )}
      {error && <Callout tone="danger">{error}</Callout>}
    </Modal>
  );
}

function ServiceCredentialsSection() {
  const { confirm } = useDialogs();
  const list = useServiceCredentialsList();
  const remove = useDeleteServiceCredential();
  const deleting = usePendingKeys<number>();

  // undefined = editor closed, null = new credential, else the row being edited.
  const [editing, setEditing] = useState<CredentialSummary | null | undefined>(undefined);
  const [status, setStatus] = useState<FormStatus | null>(null);

  const openEditor = (cred: CredentialSummary | null) => {
    setStatus(null);
    setEditing(cred);
  };

  const onDelete = async (cred: CredentialSummary) => {
    if (!(await confirm({
      title: 'Delete service credential',
      message: `Delete service credential “${cred.name}”?`,
      confirmLabel: 'Delete',
    }))) return;
    await deleting.run(cred.id, async () => {
      try {
        await remove.mutateAsync(cred.id);
        setStatus({ kind: 'success', message: `Service credential “${cred.name}” deleted` });
      } catch (err) {
        setStatus({
          kind: 'error',
          message: `Failed to delete service credential: ${(err as Error).message}`,
        });
      }
    });
  };

  const addButton = (
    <button type="button" className="btn btn-sm btn-primary" onClick={() => openEditor(null)}>
      + Add Service Credential
    </button>
  );

  return (
    <SectionCard
      title="Service credentials"
      description="Service credentials are used by Plexus itself for monitoring polls and scheduled discovery. They are administered separately from per-user credentials and can only be created or modified by admins."
      actions={list.data ? addButton : undefined}
    >
      {list.isError && !list.data && <QueryError what="service credentials" query={list} />}
      {!list.data && !list.isError && <LoadingState />}
      {list.data && (list.data.length === 0 ? (
        <EmptyState compact message="No service credentials yet." />
      ) : (
        <DataTable compact aria-label="Service credentials">
          <thead>
            <tr>
              <th>Name</th>
              <th>Username</th>
              <th style={{ textAlign: 'right' }}>Actions</th>
            </tr>
          </thead>
          <tbody>
            {list.data.map((c) => (
              <tr key={c.id}>
                <td>
                  {c.name}
                  {hasReference(c) && (
                    <div className="form-help" style={{ margin: 0 }}>
                      External: {referenceLabel(c)}
                    </div>
                  )}
                </td>
                <td>{c.username || '-'}</td>
                <td>
                  <div className="table-actions">
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-label={`Edit service credential ${c.name}`}
                      onClick={() => openEditor(c)}
                    >
                      Edit
                    </button>
                    <DeleteButton
                      size="sm"
                      aria-label={`Delete service credential ${c.name}`}
                      onClick={() => void onDelete(c)}
                      busy={deleting.isPending(c.id)}
                    />
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      ))}
      <StatusLine status={status} />

      {editing !== undefined && (
        <ServiceCredentialModal
          key={editing?.id ?? 'new'}
          cred={editing}
          onClose={() => setEditing(undefined)}
          onSaved={(message) => {
            setEditing(undefined);
            setStatus({ kind: 'success', message });
          }}
        />
      )}
    </SectionCard>
  );
}

export function AuthTab({ capabilities }: { capabilities: AdminCapabilities }) {
  const groups = useAccessGroups();

  return (
    <div className="stack">
      <SectionCard title="Login rules">
        <LoginRulesForm />
      </SectionCard>
      {groups.isError && !groups.data && (
        <QueryError what="access groups" query={groups} />
      )}
      <AuthConfigForm groups={groups.data || []} providers={capabilities.auth_providers} />
      <ServiceCredentialsSection />
      <DeviceCredentialsSections />
    </div>
  );
}
