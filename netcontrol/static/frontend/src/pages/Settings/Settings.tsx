import { lazy, Suspense } from 'react';

import { useAdminCapabilities } from '@/api/settings';
import { useAuthStatus } from '@/api/auth';
import { ApiError } from '@/api/client';
import { Callout } from '@/components/Callout';
import { useDialogs } from '@/components/DialogProvider-context';
import { LoadingState } from '@/components/LoadingState';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { PageLoader } from '@/components/PageLoader';
import { QueryError } from '@/components/QueryError';
import { TabBar } from '@/components/TabBar';
import { canUseFeature } from '@/lib/tabGating';
import { usePathTab } from '@/lib/usePathTab';

import { SectionCard } from './SectionCard';
import { UnsavedContext, useUnsavedRegistry } from './unsaved-context';

// Each tab is its own chunk, fetched when the tab is first opened. A chunk
// that fails to load (stale deploy) reaches the route ErrorBoundary in App.
const AccessGroupsTab = lazy(() => import('./AccessGroupsTab').then((m) => ({ default: m.AccessGroupsTab })));
const AiAccessTab = lazy(() => import('./AiAccessTab').then((m) => ({ default: m.AiAccessTab })));
const AnsibleEnvironmentsTab = lazy(() =>
  import('./AnsibleEnvironmentsTab').then((m) => ({ default: m.AnsibleEnvironmentsTab })),
);
const AppearanceTab = lazy(() => import('./AppearanceTab').then((m) => ({ default: m.AppearanceTab })));
const ChatOpsTab = lazy(() => import('./ChatOpsTab').then((m) => ({ default: m.ChatOpsTab })));
const AuthTab = lazy(() => import('./AuthTab').then((m) => ({ default: m.AuthTab })));
const CustomDataTab = lazy(() => import('./CustomDataTab').then((m) => ({ default: m.CustomDataTab })));
const DeviceCredentialsSections = lazy(() =>
  import('./DeviceCredentialsSections').then((m) => ({ default: m.DeviceCredentialsSections })),
);
const DeviceModelTab = lazy(() => import('./DeviceModelTab').then((m) => ({ default: m.DeviceModelTab })));
const DiscoveryTab = lazy(() => import('./DiscoveryTab').then((m) => ({ default: m.DiscoveryTab })));
const EventReceiversTab = lazy(() => import('./EventReceiversTab').then((m) => ({ default: m.EventReceiversTab })));
const ExportTemplatesTab = lazy(() => import('./ExportTemplatesTab').then((m) => ({ default: m.ExportTemplatesTab })));
const FeaturesTab = lazy(() => import('./FeaturesTab').then((m) => ({ default: m.FeaturesTab })));
const GitSourcesTab = lazy(() => import('./GitSourcesTab').then((m) => ({ default: m.GitSourcesTab })));
const HostMonitorSection = lazy(() => import('./HostMonitorSection').then((m) => ({ default: m.HostMonitorSection })));
const SystemHealthSection = lazy(() => import('./SystemHealthSection').then((m) => ({ default: m.SystemHealthSection })));
const LabImagesTab = lazy(() => import('./LabImagesTab').then((m) => ({ default: m.LabImagesTab })));
const ListenerSourcesTab = lazy(() =>
  import('./ListenerSourcesTab').then((m) => ({ default: m.ListenerSourcesTab })),
);
const JobRetentionSection = lazy(() =>
  import('./JobRetentionSection').then((m) => ({ default: m.JobRetentionSection })),
);
const ChangeLogRetentionSection = lazy(() =>
  import('./JobRetentionSection').then((m) => ({ default: m.ChangeLogRetentionSection })),
);
const LoggingTab = lazy(() => import('./LoggingTab').then((m) => ({ default: m.LoggingTab })));
const MonitoringTab = lazy(() => import('./MonitoringTab').then((m) => ({ default: m.MonitoringTab })));
const ServerAgentsSection = lazy(() => import('./ServerAgentsSection').then((m) => ({ default: m.ServerAgentsSection })));
const RemotePollersSection = lazy(() =>
  import('./RemotePollersSection').then((m) => ({ default: m.RemotePollersSection })),
);
const CertificateSettingsSection = lazy(() =>
  import('./CertificateSettingsSection').then((m) => ({ default: m.CertificateSettingsSection })),
);
const NetFlowTab = lazy(() => import('./NetFlowTab').then((m) => ({ default: m.NetFlowTab })));
const OutageSourcesTab = lazy(() => import('./OutageSourcesTab').then((m) => ({ default: m.OutageSourcesTab })));
const NotificationsTab = lazy(() => import('./NotificationsTab').then((m) => ({ default: m.NotificationsTab })));
const PluginsTab = lazy(() => import('./PluginsTab').then((m) => ({ default: m.PluginsTab })));
const SecurityCheckTab = lazy(() => import('./SecurityCheckTab').then((m) => ({ default: m.SecurityCheckTab })));
const SecretsProvidersTab = lazy(() =>
  import('./SecretsProvidersTab').then((m) => ({ default: m.SecretsProvidersTab })),
);
const SiemTab = lazy(() => import('./SiemTab').then((m) => ({ default: m.SiemTab })));
const SystemTab = lazy(() => import('./SystemTab').then((m) => ({ default: m.SystemTab })));
const UsersTab = lazy(() => import('./UsersTab').then((m) => ({ default: m.UsersTab })));
const ValidationRulesTab = lazy(() => import('./ValidationRulesTab').then((m) => ({ default: m.ValidationRulesTab })));
const WebhooksTab = lazy(() => import('./WebhooksTab').then((m) => ({ default: m.WebhooksTab })));

type Tab =
  | 'appearance'
  | 'users'
  | 'access-groups'
  | 'auth'
  | 'security-check'
  | 'logging'
  | 'siem'
  | 'discovery'
  | 'monitoring'
  | 'netflow'
  | 'event-receivers'
  | 'listener-sources'
  | 'outage-sources'
  | 'lab-images'
  | 'notifications'
  | 'webhooks'
  | 'features'
  | 'custom-data'
  | 'device-model'
  | 'git-sources'
  | 'ansible-environments'
  | 'secrets-providers'
  | 'validation-rules'
  | 'export-templates'
  | 'ai-access'
  | 'chatops'
  | 'plugins'
  | 'system';

// One intro per tab: describe only what the tab renders. `guide` is the Help
// guide (or the heading of one) that covers the tab.
const TAB_HELP: Record<Tab, { title: string; guide: string; text: string }> = {
  appearance: {
    title: 'Theme & Background',
    guide: 'Administration#appearance',
    text: 'Choose the color theme and how strongly the space-depth background shows. Both are saved to this browser only.',
  },
  users: {
    title: 'User Accounts',
    guide: 'Administration#users-roles-and-access-groups',
    text: "Create, edit and delete local user accounts, set each account's role and access groups, and reset passwords.",
  },
  'access-groups': {
    title: 'Access Groups',
    guide: 'Administration#access-groups',
    text: 'Each group grants view or modify access to a set of features. Users get that access through the groups they belong to.',
  },
  auth: {
    title: 'Authentication',
    guide: 'Administration#authentication',
    text: 'Set login lockout, rate limit and idle timeout rules, and choose the sign-in provider (Local, RADIUS, TACACS+ or LDAP) with its settings and default access groups. Service credentials are the logins Plexus itself uses for polling and discovery; device credentials are the logins tasks connect with, and secret variables the values instructions reference.',
  },
  'security-check': {
    title: 'Security Check',
    guide: 'Administration#security-check',
    text: 'The security-related settings Plexus is running with, and a warning for each one that weakens it: HTTPS and cookies, CORS, API tokens, sign-in providers, open secret variables and AI access tokens that never expire. Nothing here can be changed: fix what each warning names, then check again.',
  },
  logging: {
    title: 'Syslog Forwarding',
    guide: 'Administration#logging',
    text: 'Forward Plexus application logs to a syslog server over UDP or TCP, and send a test message to check delivery.',
  },
  siem: {
    title: 'SIEM Audit-Event Forwarding',
    guide: 'Audit-Log#forwarding-to-a-siem',
    text: 'Forward audit events to one or more SIEM sinks. Each sink has its own protocol (UDP, TCP, TLS or HTTPS), payload format (CEF or ECS JSON) and severity floor.',
  },
  discovery: {
    title: 'Discovery & STP',
    guide: 'Administration#discovery',
    text: 'Schedule topology discovery and STP polling, and define STP root policies that name the expected root bridge per group and VLAN.',
  },
  monitoring: {
    title: 'Monitoring Settings',
    guide: 'Administration#monitoring',
    text: 'Enroll Linux and Windows servers under Server agents. Turn polling and route and VPN collection on or off, and set the poll interval, retention, CPU and memory alert thresholds, and alert cooldown and escalation. Poll Now runs one poll immediately.',
  },
  netflow: {
    title: 'NetFlow / sFlow Collector',
    guide: 'Flow-Collector',
    text: 'Turn the UDP collector for NetFlow v5/v9, IPFIX and sFlow v5 on or off, set its listen ports, and choose how long raw flows and hourly summaries are kept.',
  },
  'event-receivers': {
    title: 'Syslog & SNMP Trap Receivers',
    guide: 'Administration#syslog--traps',
    text: 'Turn the UDP receivers for device syslog messages and SNMP traps on or off and set their ports; enabled receivers start with Plexus. Choose what received syslog messages trigger: alerts, a config backup, an immediate re-poll. Received events appear in Monitoring > Events.',
  },
  'listener-sources': {
    title: 'Listener Sources',
    guide: 'Administration#listener-sources',
    text: 'Choose which source addresses the syslog and SNMP trap receivers and the flow collector accept datagrams from: inventory hosts plus extra networks, or any source. Set a per-source rate limit for each listener and see how many datagrams each one dropped.',
  },
  'outage-sources': {
    title: 'Outside Outage Sources',
    guide: 'Meraki-Alerts#outside-outage-sources',
    text: 'Outside services Plexus can ask whether an ISP or a country has a known outage when a link or site is down. Each one is off until you enter your own API key and turn it on; none is needed.',
  },
  'lab-images': {
    title: 'Lab Image Allowlist',
    guide: 'Lab-Mode#lab-image-allowlist',
    text: 'The container images users who are not admins may deploy as live Lab devices and topologies. An entry is one image, a repository with any tag, or a whole registry.',
  },
  notifications: {
    title: 'Alert Notification Channels',
    guide: 'Alert-Notification-Channels',
    text: 'Send monitoring alerts to email, PagerDuty, a JSON webhook, Microsoft Teams, or the Slack and Webex ChatOps bots. Alert rules pick their own channels; alerts without a rule go to the channels marked Default.',
  },
  webhooks: {
    title: 'Event Webhooks',
    guide: 'Event-Webhooks',
    text: 'Send a signed HTTP request to a URL whenever a host, group, IPAM prefix or address, VLAN, VRF, credential, config backup or job is created, updated or deleted. Each webhook picks its objects, actions and optional groups; Deliveries shows every attempt and can send one again.',
  },
  features: {
    title: 'Feature Visibility',
    guide: 'Administration#features',
    text: 'Choose which features appear in the navigation for every user, admins included. Hiding a feature removes it from the menu; it does not disable it.',
  },
  'custom-data': {
    title: 'Custom Fields & Tags',
    guide: 'Custom-Fields-and-Tags',
    text: 'Define extra fields and tags for hosts, groups and IPAM prefixes. Values are set on the object itself.',
  },
  'device-model': {
    title: 'Device Model',
    guide: 'Device-Model',
    text: 'Curate the manufacturers, device types, roles and lifecycle statuses that hosts link to. Discovery adds manufacturers and device types it finds; a value set by hand on a host is never overwritten. Sites are managed on the Geolocation page.',
  },
  'validation-rules': {
    title: 'Data Validation Rules',
    guide: 'Data-Validation-Rules',
    text: 'Require values to follow your conventions: a pattern, a length, a number range or a value at all. Rules are checked on the server whenever a host, group, IPAM prefix or address, VLAN, VRF or custom field value is saved in Plexus; discovery and syncs are not checked. Check existing data lists the stored objects that break a rule.',
  },
  'export-templates': {
    title: 'Export Templates',
    guide: 'Export-Templates',
    text: 'Write Jinja2 templates that turn a list of hosts, IPAM prefixes or IP addresses, VLANs, circuits or sites into a file: a CSV for another tool, a configuration snippet, anything text. Each template appears in the Export menu of its list and renders only the objects the user may see, with the list\'s filters.',
  },
  'ansible-environments': {
    title: 'Ansible Environments',
    guide: 'Ansible-Environments',
    text: 'Pin the Ansible version, collections and Python packages together. Check compares the pins with an image on this server without running a playbook.',
  },
  'git-sources': {
    title: 'Git Sources',
    guide: 'Git-Data-Sources',
    text: 'Keep templates, Ansible playbooks and config contexts in Git repositories. Each sync imports the branch head by folder (templates/, playbooks/, config_contexts/); imported records are read-only in Plexus, show their file and commit, and are removed when their file leaves the repository.',
  },
  'secrets-providers': {
    title: 'Secrets Providers',
    guide: 'Secrets-Providers',
    text: 'Connect HashiCorp Vault, AWS Secrets Manager or Azure Key Vault. Credentials and secret variables can then hold a reference (provider, path, key) instead of a stored value; Plexus reads the value when it is used and never shows it. Test checks one reference.',
  },
  chatops: {
    title: 'ChatOps',
    guide: 'ChatOps',
    text: 'Run Plexus commands from Slack, Webex and Microsoft Teams, or use a trusted Matrix or Session relay for read-only commands. Set up each bot, map chat users to Plexus accounts, and review every command received.',
  },
  'ai-access': {
    title: 'AI Access',
    guide: 'AI-Access-MCP',
    text: 'Let AI clients such as Claude read Plexus data through a read-only MCP endpoint: turn the endpoint on, set its limits, and create or revoke the tokens clients sign in with. Each token is limited to the data categories you choose and to what its owner can see, and every call is written to the audit log.',
  },
  plugins: {
    title: 'Plugins',
    guide: 'Plugin-Development#enabling-a-plugin',
    text: 'Plugins installed on the server, with their version, status and any load or startup error. Only plugins named in the PLEXUS_PLUGINS setting load; each is gated by its own feature key, granted in Access Groups.',
  },
  system: {
    title: 'System & Updates',
    guide: 'Administration#system',
    text: 'See the running version, choose the update channel, check for updates, and install or roll back an update through the host updater. Job history sets how long finished jobs are kept.',
  },
};

type TabItem = { key: Tab; label: string };

// Monitoring holds four unrelated blocks, one per view: /settings/monitoring/<view>.
type MonitoringView = 'polling' | 'certificates' | 'remote-pollers' | 'server-agents';
const MONITORING_VIEWS: { key: MonitoringView; label: string }[] = [
  { key: 'polling', label: 'Polling and alerts' },
  { key: 'certificates', label: 'Certificates' },
  { key: 'remote-pollers', label: 'Remote pollers' },
  { key: 'server-agents', label: 'Server agents' },
];
const MONITORING_VIEW_KEYS = MONITORING_VIEWS.map((v) => v.key);

// The admin sections, grouped for the side navigation.
const ADMIN_GROUPS: { title: string; tabs: TabItem[] }[] = [
  {
    title: 'General',
    tabs: [
      { key: 'appearance', label: 'Appearance' },
      { key: 'features', label: 'Features' },
      { key: 'plugins', label: 'Plugins' },
      { key: 'system', label: 'System' },
    ],
  },
  {
    title: 'Access',
    tabs: [
      { key: 'users', label: 'Users' },
      { key: 'access-groups', label: 'Access Groups' },
      { key: 'auth', label: 'Authentication' },
      { key: 'security-check', label: 'Security Check' },
      { key: 'secrets-providers', label: 'Secrets Providers' },
      { key: 'ai-access', label: 'AI Access' },
      { key: 'lab-images', label: 'Lab Images' },
    ],
  },
  {
    title: 'Monitoring',
    tabs: [
      { key: 'discovery', label: 'Discovery' },
      { key: 'monitoring', label: 'Monitoring' },
      { key: 'netflow', label: 'NetFlow' },
      { key: 'event-receivers', label: 'Syslog & Traps' },
      { key: 'listener-sources', label: 'Listener Sources' },
      { key: 'outage-sources', label: 'Outage Sources' },
    ],
  },
  {
    title: 'Alerts & logs',
    tabs: [
      { key: 'notifications', label: 'Notifications' },
      { key: 'webhooks', label: 'Webhooks' },
      { key: 'chatops', label: 'ChatOps' },
      { key: 'logging', label: 'Logging' },
      { key: 'siem', label: 'SIEM' },
    ],
  },
  {
    title: 'Data model',
    tabs: [
      { key: 'custom-data', label: 'Custom Fields & Tags' },
      { key: 'device-model', label: 'Device Model' },
      { key: 'validation-rules', label: 'Validation Rules' },
      { key: 'export-templates', label: 'Export Templates' },
      { key: 'git-sources', label: 'Git Sources' },
      { key: 'ansible-environments', label: 'Ansible Environments' },
    ],
  },
];
const TAB_KEYS = ADMIN_GROUPS.flatMap((g) => g.tabs.map((t) => t.key));

// Non-admins see Appearance, and Authentication when they hold the
// `credentials` feature: there it shows only their device credentials and
// secret variables.
const NON_ADMIN_TABS: (TabItem & { feature?: string })[] = [
  { key: 'appearance', label: 'Appearance' },
  { key: 'auth', label: 'Authentication', feature: 'credentials' },
];

const NON_ADMIN_HELP = {
  title: 'Device Credentials & Secret Variables',
  guide: 'Running-Jobs#managing-credentials-and-secrets',
  text: 'Device logins (username, password, enable secret) that tasks connect with, plus the secret variables instructions reference. Pick a credential when you launch a task.',
};

export function Settings() {
  const auth = useAuthStatus();
  const isAdmin = auth.data?.role === 'admin';
  const capabilities = useAdminCapabilities();
  const nonAdminTabs = NON_ADMIN_TABS.filter((t) => !t.feature || canUseFeature(t.feature, auth.data));
  const [tab, navigateToTab] = usePathTab(
    '/settings',
    TAB_KEYS,
    'appearance',
    !auth.data ? undefined : isAdmin ? TAB_KEYS : nonAdminTabs.map((t) => t.key),
    ['monitoring'],
  );
  const unsaved = useUnsavedRegistry();
  const { confirm } = useDialogs();

  // Switching tabs unmounts the open form, so ask before dropping its edits.
  async function confirmLeave(): Promise<boolean> {
    const forms = unsaved.labels();
    if (forms.length === 0) return true;
    return confirm({
      title: 'Discard unsaved changes',
      message: `${forms.join(', ')} ${forms.length === 1 ? 'has' : 'have'} unsaved changes. Leave this tab and discard them?`,
      confirmLabel: 'Discard changes',
      cancelLabel: 'Keep editing',
    });
  }

  async function selectTab(next: Tab) {
    if (next === tab) return;
    if (!(await confirmLeave())) return;
    navigateToTab(next);
  }

  if (auth.isLoading) {
    return (
      <div>
        <PageHeader title="Settings" />
        <LoadingState />
      </div>
    );
  }

  if (!isAdmin) {
    return (
      <div>
        <PageHeader title="Settings" />

        <TabBar tabs={nonAdminTabs} active={tab} onChange={(next) => void selectTab(next)} aria-label="Settings sections" />

        <div className="card settings-panel">
          <Suspense fallback={<PageLoader />}>
            {tab === 'auth' ? (
              <div className="stack">
                <PageHelp
                  variant="heading"
                  pageKey="settings.credentials"
                  title={NON_ADMIN_HELP.title}
                  text={NON_ADMIN_HELP.text}
                  guide={NON_ADMIN_HELP.guide}
                />
                <DeviceCredentialsSections />
              </div>
            ) : (
              <AppearanceTab />
            )}
          </Suspense>
        </div>
      </div>
    );
  }

  if (capabilities.isError && !capabilities.data) {
    const status =
      capabilities.error instanceof ApiError ? capabilities.error.status : null;
    return (
      <div>
        <PageHeader title="Settings" />
        {status === 401 || status === 403 ? (
          <Callout tone="danger">Admin access is required to view settings.</Callout>
        ) : (
          <QueryError what="settings" query={capabilities} />
        )}
      </div>
    );
  }

  if (!capabilities.data) {
    return (
      <div>
        <PageHeader title="Settings" />
        <LoadingState />
      </div>
    );
  }

  const caps = capabilities.data;

  return (
    <div>
      <PageHeader title="Settings" />

      <div className="side-nav-layout">
        <SettingsNav active={tab} onSelect={(next) => void selectTab(next)} />

        <UnsavedContext.Provider value={unsaved}>
          <div className="card settings-panel side-nav-main">
            <PageHelp
              variant="heading"
              pageKey={`settings.${tab}`}
              title={TAB_HELP[tab].title}
              text={TAB_HELP[tab].text}
              guide={TAB_HELP[tab].guide}
            />
            <Suspense fallback={<PageLoader />}>
              {tab === 'appearance' && <AppearanceTab />}
              {tab === 'users' && <UsersTab />}
              {tab === 'access-groups' && <AccessGroupsTab capabilities={caps} />}
              {tab === 'auth' && <AuthTab capabilities={caps} />}
              {tab === 'security-check' && <SecurityCheckTab />}
              {tab === 'logging' && <LoggingTab />}
              {tab === 'siem' && <SiemTab />}
              {tab === 'discovery' && <DiscoveryTab />}
              {tab === 'monitoring' && <MonitoringSettings confirmLeave={confirmLeave} />}
              {tab === 'netflow' && <NetFlowTab />}
              {tab === 'event-receivers' && <EventReceiversTab />}
              {tab === 'listener-sources' && <ListenerSourcesTab />}
              {tab === 'outage-sources' && <OutageSourcesTab />}
              {tab === 'lab-images' && <LabImagesTab />}
              {tab === 'notifications' && <NotificationsTab />}
              {tab === 'webhooks' && <WebhooksTab />}
              {tab === 'features' && <FeaturesTab capabilities={caps} />}
              {tab === 'custom-data' && <CustomDataTab />}
              {tab === 'device-model' && <DeviceModelTab />}
              {tab === 'validation-rules' && <ValidationRulesTab />}
              {tab === 'export-templates' && <ExportTemplatesTab />}
              {tab === 'git-sources' && <GitSourcesTab />}
              {tab === 'ansible-environments' && <AnsibleEnvironmentsTab />}
              {tab === 'secrets-providers' && <SecretsProvidersTab />}
              {tab === 'ai-access' && <AiAccessTab />}
              {tab === 'chatops' && <ChatOpsTab />}
              {tab === 'plugins' && <PluginsTab />}
              {tab === 'system' && (
                <div className="stack">
                  <SystemTab />
                  {/* Outside SystemTab so an updater error does not hide these. */}
                  <SystemHealthSection />
                  <HostMonitorSection />
                  <SectionCard title="Data retention">
                    <div className="stack">
                      <JobRetentionSection />
                      <ChangeLogRetentionSection />
                    </div>
                  </SectionCard>
                </div>
              )}
            </Suspense>
          </div>
        </UnsavedContext.Provider>
      </div>
    </div>
  );
}

function MonitoringSettings({ confirmLeave }: { confirmLeave: () => Promise<boolean> }) {
  const [view, navigateToView] = usePathTab('/settings/monitoring', MONITORING_VIEW_KEYS, 'polling');

  async function selectView(next: MonitoringView) {
    if (next === view) return;
    if (!(await confirmLeave())) return;
    navigateToView(next);
  }

  return (
    <div className="stack">
      <TabBar
        size="sm"
        tabs={MONITORING_VIEWS}
        active={view}
        onChange={(next) => void selectView(next)}
        aria-label="Monitoring settings"
      />
      {view === 'polling' && <MonitoringTab />}
      {view === 'certificates' && <CertificateSettingsSection />}
      {view === 'remote-pollers' && <RemotePollersSection />}
      {view === 'server-agents' && <ServerAgentsSection />}
    </div>
  );
}

/**
 * Grouped section list beside the settings form. On narrow windows the list
 * gives way to one select with the same groups.
 */
function SettingsNav({ active, onSelect }: { active: Tab; onSelect: (next: Tab) => void }) {
  return (
    <nav className="side-nav card" aria-label="Settings sections">
      <select
        className="form-select side-nav-select"
        aria-label="Settings section"
        value={active}
        onChange={(e) => onSelect(e.target.value as Tab)}
      >
        {ADMIN_GROUPS.map((group) => (
          <optgroup key={group.title} label={group.title}>
            {group.tabs.map((t) => (
              <option key={t.key} value={t.key}>
                {t.label}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
      <div className="side-nav-list">
        {ADMIN_GROUPS.map((group) => (
          <div key={group.title} className="side-nav-section">
            <div className="side-nav-heading">{group.title}</div>
            {group.tabs.map((t) => (
              <button
                key={t.key}
                type="button"
                className={`side-nav-link${t.key === active ? ' active' : ''}`}
                aria-current={t.key === active ? 'page' : undefined}
                onClick={() => onSelect(t.key)}
              >
                {t.label}
              </button>
            ))}
          </div>
        ))}
      </div>
    </nav>
  );
}
