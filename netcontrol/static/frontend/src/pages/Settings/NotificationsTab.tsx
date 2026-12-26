import { type CSSProperties, useId, useState } from 'react';

import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { useDialogs } from '@/components/DialogProvider-context';
import { Disclosure } from '@/components/Disclosure';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { TabBar } from '@/components/TabBar';
import { usePendingKeys } from '@/lib/usePendingKeys';
import {
  NotificationChannel,
  NotificationChannelStats,
  NotificationChannelType,
  useCreateNotificationChannel,
  useDeleteNotificationChannel,
  useNotificationChannels,
  useSetNotificationDefaults,
  useTestNotificationChannel,
  useUpdateNotificationChannel,
} from '@/api/settings';

import {
  DeliveryStatsCells,
  NoticeCallout,
  RetryFields,
  RowActionsCell,
  TargetEditorModal,
  TargetTestsProvider,
  TestResultBadge,
} from './DeliveryTargets';
import { EscalationPoliciesSection } from './EscalationPoliciesSection';
import { NotificationRoutesSection } from './NotificationRoutesSection';
import { CheckboxField, CheckboxRow, FormRow, NumberField, TextField } from './FormFields';
import { DownSummarySection } from './DownSummarySection';
import { PublicUrlSection } from './PublicUrlSection';
import { AutoSaveNote } from './SaveBar';
import type { FormStatus } from './StatusLine';
import { isDirty } from './unsaved-context';

const TYPES: NotificationChannelType[] = [
  'email',
  'pagerduty',
  'opsgenie',
  'servicenow',
  'jira',
  'webhook',
  'teams',
  'slack',
  'webex',
  'matrix',
  'session',
];
// The types whose channel keeps an inbound secret (acknowledge / resolve from there).
const INBOUND_TYPES = ['pagerduty', 'servicenow', 'jira'];
const INBOUND_PATH = '/api/notifications/inbound/';
const TYPE_LABELS: Record<string, string> = {
  email: 'Email (SMTP)',
  pagerduty: 'PagerDuty',
  opsgenie: 'Opsgenie',
  servicenow: 'ServiceNow incident',
  jira: 'Jira issue',
  webhook: 'Webhook (JSON)',
  teams: 'Microsoft Teams',
  slack: 'Slack (ChatOps bot)',
  webex: 'Webex (ChatOps bot)',
  matrix: 'Matrix (relay)',
  session: 'Session (relay)',
};
const SEVERITIES = ['info', 'warning', 'critical'];

const EMPTY_CHANNEL: NotificationChannel = {
  id: '',
  name: '',
  enabled: true,
  type: 'webhook',
  severity_floor: 'warning',
  queue_size: 1000,
  max_retries: 4,
  backoff_base: 1.0,
  backoff_cap: 60.0,
  smtp_host: '',
  smtp_port: 587,
  smtp_use_tls: true,
  smtp_use_ssl: false,
  smtp_username: '',
  smtp_password: '',
  mail_from: '',
  mail_to: '',
  routing_key: '',
  opsgenie_region: 'us',
  ticket_url: '',
  ticket_username: '',
  ticket_token: '',
  ticket_project: '',
  ticket_issue_type: '',
  ticket_resolve_as: '',
  inbound_secret: '',
  webhook_url: '',
  webhook_auth_header: '',
  webhook_auth_value: '',
  verify_tls: true,
  teams_webhook_url: '',
  chat_channel: '',
  title_template: '',
  body_template: '',
  rate_limit_count: 0,
  rate_limit_window_seconds: 300,
};

const GUIDE_LIST: CSSProperties = { margin: 0, paddingLeft: 'var(--space-5)', lineHeight: 1.6 };

function relaySetup(platform: 'Matrix' | 'Session', target: string) {
  return (
    <ol style={GUIDE_LIST}>
      <li>Deploy a trusted {platform} relay that can deliver end-to-end encrypted messages.</li>
      <li>Enter its HTTPS alert endpoint, bearer token, and {target}. Plexus sends alert details to the relay.</li>
      <li><strong>Save</strong>, then <strong>Test</strong> and confirm the message arrives in {platform}.</li>
    </ol>
  );
}

const SETUP_GUIDE: Record<NotificationChannelType, React.ReactNode> = {
  matrix: relaySetup('Matrix', 'private encrypted room ID'),
  session: relaySetup('Session', 'recipient account ID'),
  email: (
    <ol style={GUIDE_LIST}>
      <li>
        Click <strong>Add Channel</strong> and set <strong>Type</strong> to{' '}
        <em>Email (SMTP)</em>.
      </li>
      <li>
        Enter the <strong>SMTP host</strong> and <strong>port</strong>: <code>587</code> with{' '}
        <strong>STARTTLS</strong> checked, <code>465</code> with <strong>Implicit TLS (SMTPS)</strong>{' '}
        checked, or <code>25</code> for an unauthenticated internal relay.
      </li>
      <li>
        Set the <strong>From address</strong> and one or more comma-separated{' '}
        <strong>Recipients</strong>.
      </li>
      <li>
        Provide an <strong>SMTP username/password</strong> if your server requires authentication
        (leave both blank for an open relay). An existing password stays set while masked as
        ••••••••.
      </li>
      <li>
        <strong>Save</strong>, then click <strong>Test</strong> on the row to send a test message.
      </li>
    </ol>
  ),
  pagerduty: (
    <ol style={GUIDE_LIST}>
      <li>
        In PagerDuty, open the target <strong>Service → Integrations → Add integration</strong> and
        choose <strong>Events API v2</strong>.
      </li>
      <li>
        Copy that integration&apos;s <strong>Integration/Routing Key</strong> (32 characters).
      </li>
      <li>
        In Plexus, <strong>Add Channel</strong>, set <strong>Type</strong> to <em>PagerDuty</em>, and
        paste the key into <strong>Integration / routing key</strong>.
      </li>
      <li>
        Repeated occurrences of the same alert reuse its dedup key, so they collapse onto one
        incident instead of paging repeatedly.
      </li>
      <li>
        <strong>Save</strong>, then <strong>Test</strong> to trigger (and auto-resolve) a sample
        incident.
      </li>
    </ol>
  ),
  opsgenie: (
    <ol style={GUIDE_LIST}>
      <li>
        In Opsgenie, open the team&apos;s <strong>Integrations → Add integration</strong>, choose{' '}
        <strong>API</strong> and copy its API key.
      </li>
      <li>
        In Plexus, <strong>Add Channel</strong>, set <strong>Type</strong> to <em>Opsgenie</em>, paste the key
        and pick the region of your Opsgenie account.
      </li>
      <li>
        Each alert opens one Opsgenie alert named by its dedup key; an escalation adds a note and raises its
        priority, and the recovery closes it.
      </li>
    </ol>
  ),
  servicenow: (
    <ol style={GUIDE_LIST}>
      <li>
        Create a ServiceNow user for Plexus that may create and update incidents (role <code>itil</code>).
      </li>
      <li>
        In Plexus, <strong>Add Channel</strong>, set <strong>Type</strong> to <em>ServiceNow incident</em>, and
        enter the instance address, that user and its password, and optionally an assignment group.
      </li>
      <li>
        Each alert opens one incident; escalations and policy steps add a work note, and the recovery resolves it.
      </li>
      <li>
        To acknowledge and resolve from ServiceNow, set an <strong>Inbound secret</strong> and add a business rule
        that posts the incident&apos;s state to <code>{INBOUND_PATH}servicenow</code> (see the user guide).
      </li>
    </ol>
  ),
  jira: (
    <ol style={GUIDE_LIST}>
      <li>
        Create an API token for the Jira account Plexus uses, and note the project key (for example{' '}
        <code>NET</code>).
      </li>
      <li>
        In Plexus, <strong>Add Channel</strong>, set <strong>Type</strong> to <em>Jira issue</em>, and enter the
        site address, the account&apos;s email, the token and the project key.
      </li>
      <li>
        Each alert opens one issue; later notices add a comment, and the recovery moves it through the resolve
        transition (<em>Done</em> unless you name another).
      </li>
      <li>
        To acknowledge and resolve from Jira, set an <strong>Inbound secret</strong> and add a Jira webhook for
        updated issues to <code>{INBOUND_PATH}jira</code> with the same secret.
      </li>
    </ol>
  ),
  webhook: (
    <ol style={GUIDE_LIST}>
      <li>
        <strong>Add Channel</strong> and set <strong>Type</strong> to <em>Webhook (JSON)</em>.
      </li>
      <li>
        Enter the receiving <strong>Webhook URL</strong> (HTTPS recommended). Plexus{' '}
        <code>POST</code>s a JSON body describing the alert per delivery.
      </li>
      <li>
        Optionally set an <strong>Auth header name</strong> and <strong>value</strong> (for example{' '}
        <code>Authorization</code> / <code>Bearer …</code>) if your endpoint requires one.
      </li>
      <li>
        Leave <strong>Verify TLS certificate</strong> checked; uncheck it only for an internal
        endpoint with a self-signed certificate.
      </li>
      <li>
        <strong>Save</strong>, then <strong>Test</strong> to POST a sample payload.
      </li>
    </ol>
  ),
  teams: (
    <ol style={GUIDE_LIST}>
      <li>
        In Microsoft Teams, on the target channel choose <strong>••• → Connectors</strong> (or{' '}
        <strong>Workflows</strong>), then add an <strong>Incoming Webhook</strong>.
      </li>
      <li>
        Name it, click <strong>Create</strong>, and copy the generated webhook URL.
      </li>
      <li>
        In Plexus, <strong>Add Channel</strong>, set <strong>Type</strong> to{' '}
        <em>Microsoft Teams</em>, and paste it into <strong>Teams incoming webhook URL</strong>.
        Plexus posts a MessageCard.
      </li>
      <li>
        <strong>Save</strong>, then <strong>Test</strong> to post a sample card to the channel.
      </li>
    </ol>
  ),
  slack: (
    <ol style={GUIDE_LIST}>
      <li>
        Set up the Slack bot with a bot token under <strong>Settings → ChatOps</strong> and invite it to the
        channel.
      </li>
      <li>
        Copy the channel ID (channel details, at the bottom) and paste it into <strong>Channel ID</strong>.
      </li>
      <li>
        Alerts carry an <strong>Acknowledge</strong> button when <code>ack</code> is an allowed command of the
        bot; the person who presses it must be mapped to a Plexus user who may acknowledge alerts.
      </li>
    </ol>
  ),
  webex: (
    <ol style={GUIDE_LIST}>
      <li>
        Set up the Webex bot with its access token under <strong>Settings → ChatOps</strong> and add it to the
        space.
      </li>
      <li>
        Paste the space&apos;s room ID into <strong>Room ID</strong>.
      </li>
      <li>
        Alerts carry an <strong>Acknowledge</strong> card button when <code>ack</code> is an allowed command of
        the bot.
      </li>
    </ol>
  ),
};

function SetupInstructions() {
  const [tab, setTab] = useState<NotificationChannelType>('email');
  return (
    <Disclosure title="How to set up each channel type">
      <TabBar
        size="sm"
        tabs={TYPES.map((t) => ({ key: t, label: TYPE_LABELS[t] }))}
        active={tab}
        onChange={setTab}
        aria-label="Channel type"
      />
      {SETUP_GUIDE[tab]}
      <p className="form-help" style={{ marginTop: 'var(--space-3)', marginBottom: 0 }}>
        For every type: <strong>Severity floor</strong> drops alerts below the chosen level; check{' '}
        <strong>Default</strong> on a saved channel so it receives alerts not tied to a rule;
        assign channels to specific alerts under <strong>Monitoring → Rules</strong>; and send alerts by
        group, site, severity or source with <strong>Routing rules</strong> below.
      </p>
    </Disclosure>
  );
}

function channelTarget(c: NotificationChannel): string {
  switch (c.type) {
    case 'email':
      return `${c.mail_to} via ${c.smtp_host}:${c.smtp_port}`;
    case 'pagerduty':
      return 'PagerDuty Events API v2';
    case 'opsgenie':
      return `Opsgenie (${(c.opsgenie_region ?? 'us').toUpperCase()})`;
    case 'servicenow':
    case 'jira':
      return `${c.ticket_url ?? ''}${c.ticket_project ? ` (${c.ticket_project})` : ''}`;
    case 'webhook':
      return c.webhook_url;
    case 'teams':
      return c.teams_webhook_url;
    case 'slack':
      return `Slack channel ${c.chat_channel ?? ''}`;
    case 'webex':
      return `Webex room ${c.chat_channel ?? ''}`;
    case 'matrix':
    case 'session':
      return c.chat_channel ?? '';
    default:
      return '';
  }
}

interface EditorState {
  draft: NotificationChannel;
  saved: NotificationChannel;
}

export function NotificationsTab() {
  const { confirm } = useDialogs();
  const query = useNotificationChannels();
  const createMut = useCreateNotificationChannel();
  const updateMut = useUpdateNotificationChannel();
  const deleteMut = useDeleteNotificationChannel();
  const testMut = useTestNotificationChannel();
  const defaultsMut = useSetNotificationDefaults();
  const deleting = usePendingKeys<string>();
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [notice, setNotice] = useState<FormStatus | null>(null);

  if (query.isError && !query.data)
    return (
      <QueryError what="notification channels" query={query} />
    );
  if (!query.data) return <LoadingState />;

  const channels = query.data.channels ?? [];
  const defaults = query.data.default_channel_ids ?? [];
  const statsById = new Map<string, NotificationChannelStats>(
    (query.data.stats ?? []).map((s) => [s.id, s]),
  );

  const openEditor = (c: NotificationChannel) => {
    setSaveError(null);
    setEditor({ draft: { ...c }, saved: { ...c } });
  };

  const onSave = () => {
    if (!editor) return;
    const editing = editor.draft;
    setSaveError(null);
    const isEdit = Boolean(editing.id) && channels.some((c) => c.id === editing.id);
    if (isEdit) {
      updateMut.mutate(
        { id: editing.id, data: editing },
        {
          onSuccess: () => {
            setEditor(null);
            setNotice({ kind: 'success', message: `Channel ${editing.name || editing.id} saved.` });
          },
          onError: (err) => setSaveError(`Failed to save channel: ${(err as Error).message}`),
        },
      );
    } else {
      createMut.mutate(editing, {
        onSuccess: (saved) => {
          setEditor(null);
          setNotice({ kind: 'success', message: `Channel ${saved?.name || saved?.id || ''} created.` });
        },
        onError: (err) => setSaveError(`Failed to create channel: ${(err as Error).message}`),
      });
    }
  };

  const onDelete = async (c: NotificationChannel) => {
    if (
      !(await confirm({
        title: 'Delete notification channel',
        message: `Delete notification channel "${c.name || c.id}"? Alerts will stop being delivered to it.`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    await deleting.run(c.id, async () => {
      try {
        await deleteMut.mutateAsync(c.id);
        setNotice({ kind: 'success', message: `Channel ${c.name || c.id} deleted.` });
      } catch (err) {
        setNotice({ kind: 'error', message: `Failed to delete channel: ${(err as Error).message}` });
      }
    });
  };

  const toggleDefault = (c: NotificationChannel) => {
    const name = c.name || c.id;
    const adding = !defaults.includes(c.id);
    const next = adding ? [...defaults, c.id] : defaults.filter((d) => d !== c.id);
    defaultsMut.mutate(next, {
      onSuccess: () =>
        setNotice({
          kind: 'success',
          message: adding
            ? `Default channels updated: ${name} now receives alerts not tied to a rule.`
            : `Default channels updated: ${name} no longer receives alerts not tied to a rule.`,
        }),
      onError: (err) =>
        setNotice({ kind: 'error', message: `Failed to update default channels: ${(err as Error).message}` }),
    });
  };

  return (
    <div className="stack">
      <div className="toolbar">
        <span className="toolbar-spacer" />
        <button className="btn btn-sm btn-primary" onClick={() => openEditor({ ...EMPTY_CHANNEL })}>
          Add Channel
        </button>
      </div>

      <SetupInstructions />

      <NoticeCallout notice={notice} onDismiss={() => setNotice(null)} />

      {channels.length === 0 ? (
        <EmptyState compact message="No channels configured. Add one to start delivering alerts." />
      ) : (
        <>
          <AutoSaveNote>
            The Default checkbox applies immediately. Other changes are saved from each
            channel&apos;s Edit dialog.
          </AutoSaveNote>
          <TargetTestsProvider
            send={(id) => testMut.mutateAsync(id)}
            sentMessage={(name) => `Test notification sent to ${name}.`}
            onOutcome={setNotice}
          >
            {(tests) => (
              <DataTable compact aria-label="Notification channels">
                <thead>
                  <tr>
                    <th title="Applies immediately: default channels receive alerts not tied to a rule">
                      Default
                    </th>
                    <th>Name</th>
                    <th>Type</th>
                    <th>Target</th>
                    <th>Floor</th>
                    <th>State</th>
                    <th>Queue</th>
                    <th>Delivered</th>
                    <th>Dropped</th>
                    <th>Last error</th>
                    <th>Last test</th>
                    <th aria-label="Actions"></th>
                  </tr>
                </thead>
                <tbody>
                  {channels.map((c) => {
                    const name = c.name || c.id;
                    return (
                      <tr key={c.id}>
                        <td>
                          <input
                            type="checkbox"
                            checked={defaults.includes(c.id)}
                            disabled={defaultsMut.isPending}
                            onChange={() => toggleDefault(c)}
                            title="Use this channel for alerts not tied to a rule (applies immediately)"
                            aria-label={`Default channel: ${name}`}
                          />
                        </td>
                        <td>{name}</td>
                        <td>{TYPE_LABELS[c.type] ?? c.type}</td>
                        <td>
                          <span className="form-mono delivery-cell-truncate" title={channelTarget(c)}>
                            {channelTarget(c)}
                          </span>
                        </td>
                        <td>{c.severity_floor}</td>
                        <td>
                          <Badge tone={c.enabled ? 'success' : 'info'} size="sm">
                            {c.enabled ? 'Enabled' : 'Disabled'}
                          </Badge>
                          {statsById.get(c.id)?.rate_limited && (
                            <Badge tone="warning" size="sm" title="Notices past the rate limit wait for one digest">
                              Rate limited
                            </Badge>
                          )}
                        </td>
                        <DeliveryStatsCells stats={statsById.get(c.id)} />
                        <td>
                          <TestResultBadge result={tests.result(c.id)} />
                        </td>
                        <RowActionsCell
                          name={name}
                          testing={tests.isPending(c.id)}
                          deleting={deleting.isPending(c.id)}
                          onTest={() => void tests.test(c.id, name)}
                          onEdit={() => openEditor(c)}
                          onDelete={() => void onDelete(c)}
                        />
                      </tr>
                    );
                  })}
                </tbody>
              </DataTable>
            )}
          </TargetTestsProvider>
        </>
      )}

      <NotificationRoutesSection channels={channels} routes={query.data.routes ?? []} />

      <EscalationPoliciesSection channels={channels} />

      <DownSummarySection limit={query.data.down_summary_limit} />

      <PublicUrlSection />

      {editor && (
        <ChannelEditor
          channel={editor.draft}
          dirty={isDirty(editor.draft, editor.saved)}
          existing={channels}
          variables={query.data.template_variables ?? []}
          onChange={(draft) => setEditor({ ...editor, draft })}
          onClose={() => setEditor(null)}
          onSave={onSave}
          saving={createMut.isPending || updateMut.isPending}
          error={saveError}
        />
      )}
    </div>
  );
}

interface ChannelEditorProps {
  channel: NotificationChannel;
  dirty: boolean;
  existing: NotificationChannel[];
  /** The `{variable}`s a notice template may use. */
  variables: string[];
  onChange: (next: NotificationChannel) => void;
  onClose: () => void;
  onSave: () => void;
  saving: boolean;
  error: string | null;
}

function ChannelEditor({ channel, dirty, existing, variables, onChange, onClose, onSave, saving, error }: ChannelEditorProps) {
  const isEdit = Boolean(channel.id) && existing.some((c) => c.id === channel.id);
  const fid = useId();
  const set = <K extends keyof NotificationChannel>(key: K, value: NotificationChannel[K]) =>
    onChange({ ...channel, [key]: value });

  return (
    <TargetEditorModal
      title={isEdit ? 'Edit Channel' : 'New Channel'}
      formName="Notification channel"
      dirty={dirty}
      saving={saving}
      primaryLabel={isEdit ? 'Save Changes' : 'Create Channel'}
      error={error}
      onSave={onSave}
      onClose={onClose}
    >
      <FormRow>
        <TextField
          label="Name"
          flex="1 1 220px"
          value={channel.name}
          onChange={(v) => set('name', v)}
          placeholder="e.g. On-call PagerDuty"
        />
        <div className="form-group" style={{ flex: '0 1 200px' }}>
          <label className="form-label" htmlFor={`${fid}-type`}>Type</label>
          <select
            id={`${fid}-type`}
            className="form-select"
            value={channel.type}
            onChange={(e) => {
              const type = e.target.value as NotificationChannelType;
              onChange({ ...channel, type, verify_tls: type === 'matrix' || type === 'session' ? true : channel.verify_tls });
            }}
            disabled={isEdit}
          >
            {TYPES.map((t) => (
              <option key={t} value={t}>
                {TYPE_LABELS[t]}
              </option>
            ))}
          </select>
        </div>
        <div className="form-group" style={{ flex: '0 1 160px' }}>
          <label className="form-label" htmlFor={`${fid}-severity-floor`}>Severity floor</label>
          <select
            id={`${fid}-severity-floor`}
            className="form-select"
            value={channel.severity_floor}
            onChange={(e) => set('severity_floor', e.target.value)}
          >
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </div>
        <CheckboxField inRow label="Enabled" checked={channel.enabled} onChange={(v) => set('enabled', v)} />
      </FormRow>

      {channel.type === 'email' && (
        <>
          <FormRow>
            <TextField
              label="SMTP host"
              flex="1 1 240px"
              value={channel.smtp_host}
              onChange={(v) => set('smtp_host', v)}
              placeholder="smtp.example.com"
            />
            <NumberField
              label="SMTP port"
              flex="0 1 120px"
              min={1}
              max={65535}
              value={channel.smtp_port}
              onChange={(v) => set('smtp_port', v)}
            />
            <TextField
              label="From address"
              flex="1 1 240px"
              value={channel.mail_from}
              onChange={(v) => set('mail_from', v)}
              placeholder="plexus-alerts@example.com"
            />
          </FormRow>
          <TextField
            label="Recipients (comma separated)"
            value={channel.mail_to}
            onChange={(v) => set('mail_to', v)}
            placeholder="oncall@example.com, noc@example.com"
          />
          <FormRow>
            <TextField
              label="SMTP username (optional)"
              flex="1 1 240px"
              value={channel.smtp_username}
              onChange={(v) => set('smtp_username', v)}
              autoComplete="off"
            />
            <TextField
              label="SMTP password (optional)"
              type="password"
              flex="1 1 240px"
              value={channel.smtp_password}
              onChange={(v) => set('smtp_password', v)}
              placeholder="Leave masked (••••••••) to keep existing"
              autoComplete="new-password"
            />
          </FormRow>
          <CheckboxRow>
            <CheckboxField label="STARTTLS" checked={channel.smtp_use_tls} onChange={(v) => set('smtp_use_tls', v)} />
            <CheckboxField
              label="Implicit TLS (SMTPS)"
              checked={channel.smtp_use_ssl}
              onChange={(v) => set('smtp_use_ssl', v)}
            />
          </CheckboxRow>
        </>
      )}

      {channel.type === 'pagerduty' && (
        <TextField
          label="Integration / routing key"
          type="password"
          value={channel.routing_key}
          onChange={(v) => set('routing_key', v)}
          placeholder="Events API v2 integration key (32 chars)"
          autoComplete="off"
          help={
            <>
              From a PagerDuty service&apos;s Events API v2 integration. The alert dedup key is reused
              so repeated alerts collapse onto one incident. Leave masked (••••••••) to keep the
              stored key.
            </>
          }
        />
      )}

      {channel.type === 'opsgenie' && (
        <FormRow>
          <TextField
            label="API key"
            type="password"
            flex="1 1 280px"
            value={channel.routing_key}
            onChange={(v) => set('routing_key', v)}
            placeholder="Opsgenie API integration key"
            autoComplete="off"
            help="Leave masked (••••••••) to keep the stored key."
          />
          <div className="form-group" style={{ flex: '0 1 160px' }}>
            <label className="form-label" htmlFor={`${fid}-opsgenie-region`}>Region</label>
            <select
              id={`${fid}-opsgenie-region`}
              className="form-select"
              value={channel.opsgenie_region ?? 'us'}
              onChange={(e) => set('opsgenie_region', e.target.value)}
            >
              <option value="us">US</option>
              <option value="eu">EU</option>
            </select>
          </div>
        </FormRow>
      )}

      {(channel.type === 'servicenow' || channel.type === 'jira') && (
        <>
          <TextField
            label={channel.type === 'jira' ? 'Jira site address' : 'ServiceNow instance address'}
            value={channel.ticket_url ?? ''}
            onChange={(v) => set('ticket_url', v)}
            placeholder={channel.type === 'jira' ? 'https://example.atlassian.net' : 'https://example.service-now.com'}
          />
          <FormRow>
            <TextField
              label={channel.type === 'jira' ? 'Account email (optional)' : 'User name (optional)'}
              flex="1 1 220px"
              value={channel.ticket_username ?? ''}
              onChange={(v) => set('ticket_username', v)}
              autoComplete="off"
              help="Empty: the token is sent as a bearer token."
            />
            <TextField
              label={channel.type === 'jira' ? 'API token' : 'Password or token'}
              type="password"
              flex="1 1 220px"
              value={channel.ticket_token ?? ''}
              onChange={(v) => set('ticket_token', v)}
              placeholder="Leave masked (••••••••) to keep existing"
              autoComplete="new-password"
            />
          </FormRow>
          <FormRow>
            <TextField
              label={channel.type === 'jira' ? 'Project key' : 'Assignment group (optional)'}
              flex="1 1 200px"
              value={channel.ticket_project ?? ''}
              onChange={(v) => set('ticket_project', v)}
              placeholder={channel.type === 'jira' ? 'NET' : 'Network Operations'}
            />
            {channel.type === 'jira' && (
              <TextField
                label="Issue type"
                flex="1 1 160px"
                value={channel.ticket_issue_type ?? ''}
                onChange={(v) => set('ticket_issue_type', v)}
                placeholder="Task"
              />
            )}
            <TextField
              label={channel.type === 'jira' ? 'Resolve transition' : 'Close code'}
              flex="1 1 200px"
              value={channel.ticket_resolve_as ?? ''}
              onChange={(v) => set('ticket_resolve_as', v)}
              placeholder={channel.type === 'jira' ? 'Done' : 'Solved (Permanently)'}
            />
          </FormRow>
          <CheckboxRow>
            <CheckboxField
              label="Verify TLS certificate"
              checked={channel.verify_tls}
              onChange={(v) => set('verify_tls', v)}
            />
          </CheckboxRow>
        </>
      )}

      {INBOUND_TYPES.includes(channel.type) && (
        <TextField
          label="Inbound secret (optional)"
          type="password"
          value={channel.inbound_secret ?? ''}
          onChange={(v) => set('inbound_secret', v)}
          autoComplete="new-password"
          help={
            <>
              Set it to acknowledge and resolve alerts from{' '}
              {TYPE_LABELS[channel.type].replace(/ (incident|issue)$/, '')}: messages to{' '}
              <code>
                {INBOUND_PATH}
                {channel.type}
              </code>{' '}
              must be signed with it. Leave masked (••••••••) to keep it.
            </>
          }
        />
      )}

      {channel.type === 'webhook' && (
        <>
          <TextField
            label="Webhook URL"
            value={channel.webhook_url}
            onChange={(v) => set('webhook_url', v)}
            placeholder="https://example.com/hooks/plexus"
          />
          <FormRow>
            <TextField
              label="Auth header name (optional)"
              flex="1 1 220px"
              value={channel.webhook_auth_header}
              onChange={(v) => set('webhook_auth_header', v)}
              placeholder="Authorization"
            />
            <TextField
              label="Auth header value (optional)"
              type="password"
              flex="1 1 220px"
              value={channel.webhook_auth_value}
              onChange={(v) => set('webhook_auth_value', v)}
              placeholder="Bearer … (leave masked to keep)"
              autoComplete="off"
            />
          </FormRow>
          <CheckboxRow>
            <CheckboxField
              label="Verify TLS certificate"
              checked={channel.verify_tls}
              onChange={(v) => set('verify_tls', v)}
            />
          </CheckboxRow>
        </>
      )}

      {channel.type === 'teams' && (
        <TextField
          label="Teams incoming webhook URL"
          value={channel.teams_webhook_url}
          onChange={(v) => set('teams_webhook_url', v)}
          placeholder="https://outlook.office.com/webhook/…"
          help={
            <>
              Create an &quot;Incoming Webhook&quot; connector on the target Teams channel and paste
              its URL here. Posts a MessageCard.
            </>
          }
        />
      )}

      {(channel.type === 'slack' || channel.type === 'webex') && (
        <TextField
          label={channel.type === 'slack' ? 'Channel ID' : 'Room ID'}
          value={channel.chat_channel ?? ''}
          onChange={(v) => set('chat_channel', v)}
          placeholder={channel.type === 'slack' ? 'C0123ABCD' : 'Y2lzY29zcGFyazovL3VzL1JPT00v…'}
          help={
            <>
              Posted by the {channel.type === 'slack' ? 'Slack' : 'Webex'} ChatOps bot (Settings → ChatOps), with
              an Acknowledge button when the bot allows <code>ack</code>.
            </>
          }
        />
      )}

      {(channel.type === 'matrix' || channel.type === 'session') && (
        <>
          <TextField
            label="HTTPS relay alert URL"
            value={channel.relay_url ?? ''}
            onChange={(v) => set('relay_url', v)}
            placeholder="https://relay.example.org/plexus/alerts"
          />
          <TextField
            label="Relay bearer token"
            type="password"
            value={channel.relay_token ?? ''}
            onChange={(v) => set('relay_token', v)}
            autoComplete="new-password"
            help="Use 64 lowercase hex characters. Leave masked to keep it, or re-enter it if the URL or destination changes."
          />
          <TextField
            label={channel.type === 'matrix' ? 'Encrypted Matrix room ID' : 'Session recipient account ID'}
            value={channel.chat_channel ?? ''}
            onChange={(v) => set('chat_channel', v)}
            placeholder={channel.type === 'matrix' ? '!opaque:example.org' : '05…'}
            help="Use a trusted relay. It receives plaintext alert details and must encrypt them before sending."
          />
        </>
      )}

      <Disclosure title="Notice template and rate limit">
        <TextField
          label="Title template (optional)"
          value={channel.title_template ?? ''}
          onChange={(v) => set('title_template', v)}
          placeholder="[{severity}] {hostname}: {metric}"
        />
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-body-template`}>Text template (optional)</label>
          <textarea
            id={`${fid}-body-template`}
            className="form-textarea"
            rows={3}
            maxLength={4000}
            value={channel.body_template ?? ''}
            onChange={(e) => set('body_template', e.target.value)}
            placeholder="{state}: {message} (value {value}, threshold {threshold})"
            aria-describedby={`${fid}-template-help`}
          />
          <div className="form-help" id={`${fid}-template-help`}>
            Empty keeps the built-in wording. Variables:{' '}
            {variables.map((v, i) => (
              <span key={v}>
                {i > 0 && ', '}
                <code>{`{${v}}`}</code>
              </span>
            ))}
            .
          </div>
        </div>
        <FormRow>
          <NumberField
            label="Rate limit (notices, 0 = off)"
            flex="1 1 180px"
            min={0}
            max={10000}
            value={channel.rate_limit_count ?? 0}
            onChange={(v) => set('rate_limit_count', v)}
          />
          <NumberField
            label="Per (seconds)"
            flex="1 1 160px"
            min={10}
            max={86400}
            value={channel.rate_limit_window_seconds ?? 300}
            onChange={(v) => set('rate_limit_window_seconds', v)}
            help="Past the limit, the notices wait and go as one digest when the window lets one more through."
          />
        </FormRow>
      </Disclosure>

      <RetryFields
        value={channel}
        onChange={(k, v) => set(k, v)}
        noun="alert"
        queueHelp="Notices waiting for this channel, kept through a restart. When full, the lowest-severity oldest is dropped."
      />
    </TargetEditorModal>
  );
}
