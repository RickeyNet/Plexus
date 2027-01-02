// The alert detail page (/monitoring/alerts/:alertId), rendered without a DOM
// at a URL; the API hooks are mocked with invented data.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes, matchRoutes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import { formatBackendDateTime } from '@/lib/datetime';
import type { AlertHostContext, MonitoringAlertDetail } from '@/api/monitoring';

import { AlertDetail } from './AlertDetail';
import { alertDetailLink, alertState, parseAlertId } from './helpers';

const state = vi.hoisted(() => ({
  asked: [] as (number | null)[],
  result: null as null | Record<string, unknown>,
  metrics: [] as { metric: string; hostId: number | null; range: string; enabled: boolean }[],
  samples: [] as { sampled_at: string; value: number }[],
  baseline: [] as { hostId: number | null; metric: string | null; enabled: boolean }[],
  band: undefined as undefined | Record<string, unknown>,
}));

// The signed-in user: an administrator unless a test makes them read-only.
const auth = vi.hoisted(() => ({ current: { role: 'admin' } as Record<string, unknown> }));
const READ_ONLY = { role: 'viewer', feature_access: ['monitoring'] };
vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: auth.current }),
}));

vi.mock('@/api/deviceDetail', () => ({
  useHostHealth: () => ({ data: undefined, isLoading: false }),
  useMetricQuery: (metric: string, hostId: number | null, range: string, enabled = true) => {
    state.metrics.push({ metric, hostId, range, enabled });
    return { data: enabled ? { data: state.samples } : undefined, isError: false, isPending: !enabled };
  },
}));
// The chart draws on a canvas in an effect; the mock prints what it was given.
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: ({ series, threshold, annotations, band }: {
    series: { data: unknown[] }[];
    threshold?: { value: number };
    annotations?: { title?: string }[];
    band?: { lower: number; upper: number }[];
  }) =>
    `chart points=${series[0].data.length} threshold=${threshold?.value ?? '-'} marks=${(annotations ?? []).map((a) => a.title).join(',')}${band?.length ? ` band=${band.map((b) => `${b.lower}-${b.upper}`).join(',')}` : ''}`,
}));
vi.mock('@/api/baselines', () => ({
  useBaselineChart: (hostId: number | null, metric: string | null, enabled = true) => {
    state.baseline.push({ hostId, metric, enabled });
    return { data: enabled ? state.band : undefined, isError: false, isPending: !enabled };
  },
}));

// Path Mode's card: the path tests, probes and saved paths it reads.
const paths = vi.hoisted(() => ({ tests: [] as unknown[], probes: [] as unknown[], saved: [] as unknown[], asked: [] as (number | null)[] }));
vi.mock('@/api/serviceMonitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/serviceMonitoring')>()),
  usePathTests: () => ({ data: { path_tests: paths.tests }, isError: false }),
  useProbes: () => ({ data: { probes: paths.probes }, isError: false }),
}));
vi.mock('@/api/savedPaths', () => ({
  useSavedPaths: (hostId: number | null) => {
    paths.asked.push(hostId);
    return { data: { saved_paths: paths.saved, available: true }, isError: false };
  },
}));
const commands = vi.hoisted(() => ({ current: {} as Record<string, unknown>, asked: [] as number[] }));
vi.mock('@/api/commandRuns', () => ({
  useAlertCommands: (id: number) => {
    commands.asked.push(id);
    return { data: commands.current, isError: false };
  },
  useRunAlertCommands: () => ({ mutate: vi.fn(), isPending: false, error: null }),
  useCommandRunOutput: () => ({ data: undefined, isError: false }),
}));
vi.mock('@/api/diagnosis', () => ({
  useRunbooks: () => ({ data: [], isError: false }),
  useDiagnosisRuns: () => ({ data: [], isError: false }),
  useAlertDiagnosisRuns: () => ({ data: [] }),
}));
const fixes = vi.hoisted(() => ({ pending: [] as unknown[] }));
vi.mock('@/api/fixProposals', () => ({
  useFixInbox: () => ({ data: fixes.pending }),
  useFixDecision: () => ({ isPending: false }),
}));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => ({ data: undefined, isLoading: false }),
}));
vi.mock('@/api/jobs', () => ({ useJobCredentials: () => ({ data: [{ id: 5, name: 'Lab login' }], isError: false }) }));

vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ alert: vi.fn(), confirm: vi.fn() }) }));
vi.mock('@/pages/Deployments/DeploymentCorrelationModal', () => ({ DeploymentCorrelationModal: () => null }));
vi.mock('@/api/deployments', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/deployments')>()),
  useAlertCorrelation: () => ({
    data: {
      alert: {},
      related_deployments: [{ id: 3, name: 'Push NTP servers', status: 'completed', started_at: '2026-01-02 03:00:00' }],
      related_drift_events: [],
    },
    isError: false,
    isPending: false,
  }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useMonitoringAlert: (id: number | null) => {
    state.asked.push(id);
    return state.result;
  },
  useProblemTopology: () => problem.current,
  useAcknowledgeAlert: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useResolveAlert: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSetAlertOwner: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useAddAlertNote: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useAlertStopTargets: (id: number | null) => {
    stop.asked.push(id);
    return { data: id == null ? undefined : { host_ids: [], entities: stop.entities } };
  },
}));
const problem = vi.hoisted(() => ({ current: { data: undefined, isError: false } as Record<string, unknown> }));
vi.mock('./ProblemMapCanvas', () => ({ default: () => null }));
const stop = vi.hoisted(() => ({ asked: [] as (number | null)[], entities: [] as unknown[] }));

// Invented host: in the inventory, linked to a Cato site it was imported from.
const HOST: AlertHostContext = {
  host_id: 7,
  hostname: 'edge-rtr-02.example.com',
  ip_address: '198.51.100.2',
  device_type: 'cisco_ios',
  group_id: 3,
  group_name: 'Branch routers',
  monitoring_mode: null,
  effective_monitoring_mode: 'full',
  monitoring_mode_source: 'group',
  monitored_by: 'poll',
  poller: null,
  source_linked: true,
  source: {
    provider: 'cato',
    org_ref: 9,
    org_name: 'Example account',
    device_id: 'site:41',
    name: 'Branch 41',
    state: 'up',
    raw_status: 'connected',
    state_since: '2026-01-01 08:00:00',
    last_collected_at: '2026-01-02 03:00:00',
    missing: false,
  },
};

const DETAIL: MonitoringAlertDetail = {
  alert: {
    id: 42,
    host_id: 7,
    hostname: 'edge-rtr-02.example.com',
    alert_type: 'threshold',
    metric: 'cpu',
    severity: 'critical',
    original_severity: 'warning',
    message: "Rule 'Branch CPU high': cpu = 92.0 >= 85.0",
    value: 92,
    threshold: 85,
    dedup_key: '7:cpu:rule:4',
    acknowledged: false,
    created_at: '2026-01-02 03:04:05',
    last_seen_at: '2026-01-02 03:09:05',
    occurrence_count: 2,
    escalated: true,
    escalated_at: '2026-01-02 03:34:05',
    escalation_count: 1,
    rule_id: 4,
    cleared_at: null,
    still_active: 0,
  },
  host: HOST,
  rule: { id: 4, name: 'Branch CPU high', metric: 'cpu', operator: '>=', value: 85, severity: 'warning' },
};

function ok(data: MonitoringAlertDetail) {
  return { data, isError: false, isPending: false, isFetching: false, error: null, refetch: vi.fn() };
}

function failed(error: Error) {
  return { data: undefined, isError: true, isPending: false, isFetching: false, error, refetch: vi.fn() };
}

function render(url = alertDetailLink(42)) {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/monitoring/alerts/:alertId" element={<AlertDetail />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.asked = [];
  state.result = ok(DETAIL);
  fixes.pending = [];
  state.metrics = [];
  state.samples = [];
  state.baseline = [];
  state.band = undefined;
  auth.current = { role: 'admin' };
  commands.current = { commands: [], reason: 'No show command helps with this alert on this device type', runs: [] };
  commands.asked = [];
  stop.asked = [];
  stop.entities = [];
  paths.tests = [];
  paths.probes = [];
  paths.saved = [];
  paths.asked = [];
  problem.current = { data: undefined, isError: false };
});

describe('AlertDetail', () => {
  it('shows a continuing fault and the disabled rule without offering another fix', () => {
    state.result = ok({
      ...DETAIL,
      fix_outcome: {
        id: 9, revision: 2, alert_id: 42, job_id: 23, rule_id: 8, state: 'still_failing',
        decided_by: 'lab-reviewer', decided_at: '2027-01-01 00:01:00',
        interrupted: false, stop_requested: 0, rule_disabled: 1, ended_at: '2027-01-01 00:05:00',
        check_poll_id: 31, check_attempts: 3,
      },
    });
    const html = render();
    expect(html).toContain('The fix did not work');
    expect(html).toContain('Approved by lab-reviewer');
    expect(html).toContain('Fix rule #8 was switched off');
    expect(html).toContain('Poll #31');
    expect(html).not.toContain('Proposed fix');
  });

  it('shows the proposed job and exact inputs without offering to run it', () => {
    state.result = ok({
      ...DETAIL,
      fix_proposal: {
        id: 9, revision: 2, gate: {}, host_id: 7, hostname: 'lab-edge', if_name: 'GigabitEthernet1/0/7',
        alert_id: 42, run_id: null, metric: 'interface_critical_down', finding_code: null,
        observed_at: '2027-01-01 00:00:00', expires_at: '2027-01-01 00:15:00',
        rule_name: 'Restore port', requester: 'lab-operator', saved_job_id: 3,
        job_name: 'Restore lab profile', job_version: 2, inputs: { device_id: 7, interface_index: 17, profile: 'lab' },
        verification: { check: 'port_profile', success: 'matches_and_up' }, require_change_window: true,
      },
    });
    const html = render();
    expect(html).toContain('Proposed fix #9: Restore lab profile (version 2)');
    expect(html).toContain('lab-edge (#7)');
    expect(html).toContain('interface_index=17; profile=lab');
    expect(html).toContain('Nothing has been queued.');
    expect(html).not.toContain('Approve fix');
  });

  const STOP = '>Stop monitoring</button>';
  const collected = () => ok({ ...DETAIL, host: null, alert: { ...DETAIL.alert, host_id: null } });

  it('offers to stop monitoring the device of an alert', () => {
    expect(render()).toContain(STOP);
    // The device is named by the alert itself: nothing more is asked.
    expect(stop.asked.at(-1)).toBeNull();
  });

  it('offers it for an alert with no device only when it is about a collected item', () => {
    state.result = collected();
    expect(render()).not.toContain(STOP);
    expect(stop.asked.at(-1)).toBe(42);
    stop.entities = [{ provider: 'meraki', org_ref: 1, entity_type: 'device', name: 'ap-lobby' }];
    expect(render()).toContain(STOP);
  });

  it('offers no stop monitoring to a read-only user, for either kind', () => {
    auth.current = READ_ONLY;
    stop.entities = [{ provider: 'meraki', org_ref: 1, entity_type: 'device', name: 'ap-lobby' }];
    expect(render()).not.toContain(STOP);
    state.result = collected();
    expect(render()).not.toContain(STOP);
  });

  const withCause = (cause: unknown) =>
    ok({ ...DETAIL, alert: { ...DETAIL.alert, outage_cause: JSON.stringify(cause) } });

  it('shows a known outage cause with its confidence and evidence', () => {
    state.result = withCause({ cause: 'isp_link_down', confidence: 'high', evidence: ['WAN 1 is down.', 'WAN 2 works.'] });
    const html = render();
    expect(html).toContain('aria-label="Likely cause"');
    expect(html).toContain('ISP link down');
    expect(html).toContain('high confidence');
    expect(html).toContain('<li>WAN 1 is down.</li><li>WAN 2 works.</li>');
    expect(html).not.toContain('Before the re-check');
  });

  it('says for an unknown cause what evidence was missing', () => {
    state.result = withCause({ cause: 'unknown', confidence: 'low', evidence: ['There is no WAN reading for this site.'] });
    const html = render();
    expect(html).toContain('<strong>Unknown</strong>');
    expect(html).toContain('did not have the evidence to name a cause');
    expect(html).toContain('What Plexus saw and what was missing');
    expect(html).toContain('<li>There is no WAN reading for this site.</li>');
    expect(html).not.toContain('low confidence');
  });

  it('shows what was thought before a re-check changed the cause', () => {
    const changed = { cause: 'power', confidence: 'medium', evidence: ['ups-1 was running on battery during the outage.'] };
    state.result = withCause({
      ...changed,
      thought_at_the_time: { cause: 'isp_link_down', confidence: 'low', evidence: ['WAN 1 read as down.'] },
    });
    const [now, before] = render().split('Before the re-check');
    expect(now).toContain('Power problem');
    expect(now).toContain('medium confidence');
    expect(before).toContain('ISP link down');
    expect(before).toContain('low confidence');
    expect(before).toContain('<li>WAN 1 read as down.</li>');

    state.result = withCause({ ...changed, thought_at_the_time: null });
    expect(render()).toContain('No cause was given at the time of the outage.');
  });

  it('shows nothing about a cause for an alert without a usable one', () => {
    expect(render()).not.toContain('Likely cause');
    for (const outage_cause of [null, '', 'not json', 'null', '{"cause":"power"}']) {
      state.result = ok({ ...DETAIL, alert: { ...DETAIL.alert, outage_cause } });
      expect(render()).not.toContain('Likely cause');
    }
  });

  it('shows the alert facts, what raised it and the actions', () => {
    const html = render();
    expect(state.asked.at(-1)).toBe(42);
    expect(html).toContain('edge-rtr-02.example.com · cpu');
    expect(html).toContain('Open');
    expect(html).toContain('Escalated');
    expect(html).toContain("Rule &#x27;Branch CPU high&#x27;: cpu = 92.0 &gt;= 85.0");
    // What raised it, from the rule.
    expect(html).toContain('The alert rule &quot;Branch CPU high&quot;: a poll of this device found cpu &gt;= 85.');
    for (const label of ['Alert type', 'Value', 'Threshold', 'Original severity', 'Occurrences', 'Escalated at', 'Dedup key']) {
      expect(html).toContain(`>${label}</dt>`);
    }
    expect(html).toContain('<code>7:cpu:rule:4</code>');
    // The rule opens in its editor under Configure > Rules.
    expect(html).toContain('href="/monitoring/configure?rule=4"');
    expect(html).toContain('>Branch CPU high (#4)</a>');
    expect(html).toContain('>Open the rule Branch CPU high</a>');
    expect(html).toContain('>Suppress</button>');
    expect(html).not.toContain('Route history');
    expect(html).toContain('>Acknowledge</button>');
    expect(html).toContain('href="/monitoring/alerts?host=7"');
    expect(html).toContain('href="/devices/7"');
    // The related deployments of the correlation, in the shared lists.
    expect(html).toContain('Push NTP servers');
    expect(html).toContain('Possibly Related Deployments');
  });

  it('says what to check: what it means, likely causes, next steps and the device tab that shows it', () => {
    state.result = ok({
      ...DETAIL,
      guidance: {
        key: 'metric:cpu',
        title: 'CPU is high',
        description: 'The device CPU use passed the built-in CPU threshold.',
        causes: ['A busy process.'],
        checks: ['Open CPU on the Overview.', 'Check the Timeline.'],
        tab: 'timeline',
      },
    });
    const html = render().replaceAll(' data-discover="true"', '');
    expect(html).toContain('aria-label="What to check"');
    expect(html).toContain('What to check: CPU is high');
    expect(html).toContain('The device CPU use passed the built-in CPU threshold.');
    expect(html).toContain('<li>A busy process.</li>');
    expect(html).toContain('<li>Open CPU on the Overview.</li><li>Check the Timeline.</li>');
    expect(html).toContain('href="/devices/7/timeline">Open the Timeline tab</a>');
  });

  it('shows no what-to-check without guidance, and no tab link for an alert with no device', () => {
    expect(render()).not.toContain('What to check');
    state.result = ok({
      ...DETAIL,
      alert: { ...DETAIL.alert, host_id: null, subject_kind: 'probe', subject_ref: '3', subject_name: 'web check' },
      host: null,
      guidance: { key: 'type:synthetic_probe', title: 'A probe is failing', description: 'd', causes: ['c'], checks: ['k'], tab: 'overview' },
    });
    const html = render();
    expect(html).toContain('What to check: A probe is failing');
    expect(html).not.toContain('Open the Overview tab');
  });

  it('labels what Azure reported of a failed backup apart from the rule text and Plexus suggestions', () => {
    state.result = ok({
      ...DETAIL,
      guidance: { key: 'type:vendor_alert', title: 'A vendor feed raised an alert', description: 'd', causes: ['The condition.'], checks: ['Check the vendor console.'], tab: 'overview' },
      backup_failure: {
        source: 'azure',
        kind: 'backup_failure',
        fields: [
          { label: 'Vault', value: 'example-vault', source: 'Azure' },
          { label: 'Backup item', value: 'app-vm-01', source: 'Azure Backup job', is_time: false },
          { label: 'Job ID', value: '2026-11-20 nightly', source: 'Azure Backup job', is_time: false },
          { label: 'Job started', value: '2026-11-20 08:00:00', source: 'Azure Backup job', is_time: true },
        ],
        error: { code: '400042', title: 'VM agent', message: 'The VM agent is not responding', source: 'Azure Backup job' },
        recommendations: ['Restart the VM agent service.'],
        rule_description: 'Fires when a scheduled backup fails',
        has_reason: true,
        jobs_hint: '',
      },
    });
    const html = render();
    expect(html).toContain('aria-label="What Azure reported"');
    expect(html).toContain('app-vm-01');
    // The label does not claim UTC: the value is shown in the viewer's time zone, as the rest of the page.
    expect(html).toContain('Job started');
    expect(html).not.toContain('(UTC)');
    expect(html).toContain(formatBackendDateTime('2026-11-20 08:00:00'));
    // A name that looks like a date is shown as sent; only a field the server marks as a time is reformatted.
    expect(html).toContain('2026-11-20 nightly');
    expect(html).toContain('Error reported by Azure');
    expect(html).toContain('400042: VM agent: The VM agent is not responding');
    expect(html).toContain('Recommendations from Azure');
    expect(html).toContain('<li>Restart the VM agent service.</li>');
    expect(html).toContain('not why this job failed): Fires when a scheduled backup fails');
    expect(html).not.toContain('No specific reason');
    // The general suggestions are Plexus's, and not a finding.
    expect(html).toContain('not from Azure and not a confirmed cause of this failure');
    expect(html.indexOf('What Azure reported')).toBeLessThan(html.indexOf('What to check: A vendor feed'));
  });

  it('says no specific reason was reported and points to the vault Backup Jobs view', () => {
    state.result = ok({
      ...DETAIL,
      backup_failure: {
        source: 'azure',
        kind: 'backup_failure',
        fields: [{ label: 'Vault', value: 'example-vault', source: 'Azure' }],
        error: null,
        recommendations: [],
        rule_description: 'Fires when a scheduled backup fails',
        has_reason: false,
        jobs_hint: "Open the vault's Backup Jobs view in the Azure portal and open the failed job.",
      },
    });
    const html = render();
    expect(html).toContain('No specific reason was reported.');
    expect(html).toContain('Backup Jobs view');
    expect(html).not.toContain('Error reported by Azure');
    expect(html).not.toContain('Recommendations from Azure');
  });

  it('shows no Azure section, and no suggestion note, for an ordinary alert', () => {
    const html = render();
    expect(html).not.toContain('What Azure reported');
    expect(html).not.toContain('not a confirmed cause');
  });

  it('offers the show commands of the alert and lists the runs kept with it', () => {
    const run = { id: 9, commands: ['show logging'], created_at: '2026-01-02 03:04:07', finished_at: '2026-01-02 03:04:20', run_host_id: 11, error: '' };
    commands.current = {
      commands: ['show processes cpu sorted', 'show logging'],
      reason: '',
      runs: [
        { ...run, created_by: 'operator', status: 'success' },
        { ...run, id: 8, created_by: '', status: 'skipped', error: 'No service credential is set' },
      ],
    };
    const html = render();
    expect(commands.asked.at(-1)).toBe(42);
    expect(html).toContain('<code>show processes cpu sorted</code>');
    expect(html).toContain('Run Show Commands');
    expect(html).toContain('>Lab login</option>');
    expect(html).toContain('<td>operator</td>');
    expect(html).toContain('<td>Plexus, when raised</td>');
    expect(html).toContain('No service credential is set');
    // A run that never reached the device has no output to open.
    expect(html.match(/>View Output</g)).toHaveLength(1);

    // While one is going, another cannot be started.
    commands.current = { ...commands.current, runs: [{ ...run, created_by: 'operator', status: 'running', finished_at: null }] };
    expect(render()).toContain('Running…');
  });

  it('shows the show commands by the jobs feature, the button by its write right', () => {
    commands.current = { commands: ['show logging'], reason: '', runs: [] };
    auth.current = { role: 'viewer', feature_access: ['monitoring', 'jobs'] };
    expect(render()).toContain('Not run for this alert yet.');
    expect(render()).not.toContain('Run Show Commands');
    commands.asked = [];
    auth.current = READ_ONLY;
    expect(render()).not.toContain('aria-label="Show commands"');
    expect(commands.asked).toEqual([]);
  });

  it('only offers decisions for this exact alert proposal in the signed-in reviewer’s inbox', () => {
    const proposal = {
      id: 12, revision: 3, gate: {}, host_id: 7, hostname: 'lab-edge', if_name: null, alert_id: 42,
      run_id: null, metric: 'if_in_rate_bps', finding_code: null, observed_at: '2026-01-02 03:04:00',
      expires_at: '2026-01-02 03:19:00', rule_name: 'Lab traffic', requester: 'operator',
      saved_job_id: 9, job_name: 'Enable export', job_version: 4, inputs: { device_id: 7 },
      verification: { check: 'netflow_export', success: 'exporting' }, require_change_window: false,
      dry_run: ['ip flow-export destination 192.0.2.2 2055'],
    };
    state.result = ok({ ...DETAIL, fix_proposal: proposal });
    auth.current = { feature_access: ['monitoring', 'jobs', 'jobs.approve'] };
    fixes.pending = [{ ...proposal, revision: 2 }];
    expect(render()).not.toContain('Approve fix');
    fixes.pending = [proposal];
    const review = render();
    expect(review).toContain('Approve fix');
    expect(review).toContain('Deny fix');
    expect(review).toContain(proposal.dry_run[0]);
    auth.current = { feature_access: ['monitoring', 'jobs'] };
    expect(render()).toContain('Enable export');
    expect(render()).not.toContain('Deny fix');
    expect(render()).not.toContain('Approve fix');
    auth.current = READ_ONLY;
    expect(render()).not.toContain('Enable export');
  });

  it('offers diagnosis of the device by the jobs feature', () => {
    auth.current = { role: 'viewer', feature_access: ['monitoring', 'jobs'] };
    expect(render()).toContain('aria-label="Diagnosis"');
    auth.current = READ_ONLY;
    expect(render()).not.toContain('aria-label="Diagnosis"');
  });

  it('charts the measured value against the threshold, with raised, acknowledged and cleared marked', () => {
    state.samples = [
      { sampled_at: '2026-01-02 03:00:00', value: 40 },
      { sampled_at: '2026-01-02 03:05:00', value: 92 },
    ];
    let html = render();
    // cpu is sampled as cpu_percent on the alert's device.
    expect(state.metrics.at(-1)).toMatchObject({ metric: 'cpu_percent', hostId: 7, enabled: true });
    expect(html).toContain('Value over time');
    expect(html).toContain('Read 92 against the threshold 85 when it was raised.');
    expect(html).toContain('chart points=2 threshold=85 marks=Raised');
    state.samples = [];
    html = render();
    expect(html).toMatch(/No stored cpu_percent samples of this device in the last \w+\./);
  });

  it('shades the normal range of a baseline deviation alert on its metric chart', () => {
    state.samples = [
      { sampled_at: '2026-01-05 09:00:00', value: 40 },
      { sampled_at: '2026-01-05 09:30:00', value: 92 },
    ];
    const hour = { avg: 40, stddev: 5, lower: 30, upper: 50, sample_count: 200, any_day: true };
    state.band = { sensitivity: 2, min_samples: 10, rule: null, hours: [], bands: Array(168).fill(hour) };
    state.result = ok({ ...DETAIL, alert: { ...DETAIL.alert, alert_type: 'baseline_deviation', metric: 'baseline_cpu_percent', threshold: null } });
    const html = render();
    expect(state.metrics.at(-1)).toMatchObject({ metric: 'cpu_percent', hostId: 7, enabled: true });
    expect(state.baseline.at(-1)).toEqual({ hostId: 7, metric: 'cpu_percent', enabled: true });
    expect(html).toContain('band=30-50');
    expect(html).toContain('Shaded: the normal range learned for each hour, 2 standard deviations either side');

    // Any other alert asks for no band.
    state.result = ok(DETAIL);
    expect(render()).not.toContain('band=');
    expect(state.baseline.at(-1)).toMatchObject({ metric: null, enabled: false });
  });

  it('lists its own timeline: raised, notified on which channel, escalated, acknowledged, cleared', () => {
    state.result = ok({
      ...DETAIL,
      alert: { ...DETAIL.alert, acknowledged: true, acknowledged_by: 'operator', acknowledged_at: '2026-01-02 03:40:00' },
      notifications: [
        { channel_id: 'c1', channel_name: 'NOC email', channel_type: 'email', event: 'raised', ok: 1, attempts: 1, error: '', sent_at: '2026-01-02 03:04:06' },
        { channel_id: 'c2', channel_name: 'On-call', channel_type: 'pagerduty', event: 'raised', ok: 0, attempts: 4, error: 'HTTP 503', sent_at: '2026-01-02 03:05:00' },
      ],
    });
    const html = render();
    // The timeline section only (the handling section above it names the acknowledgement too).
    const timeline = html.slice(html.indexOf('aria-label="Timeline"'));
    const order = ['Raised (critical)', 'Notified on NOC email (email)', 'Notice not delivered on On-call (pagerduty) after 4 attempts: HTTP 503', 'Last seen (2 occurrences)', 'Escalated to critical', 'Acknowledged by operator'];
    let at = -1;
    for (const text of order) {
      const next = timeline.indexOf(text);
      expect(next, text).toBeGreaterThan(at);
      at = next;
    }
  });

  it('opens the route history of a route churn alert from the page', () => {
    state.result = ok({ ...DETAIL, alert: { ...DETAIL.alert, metric: 'route_churn' } });
    expect(render()).toContain('>Route history</button>');
  });

  it('links an alert with no device to its subject, without Suppress or a chart', () => {
    state.result = ok({
      ...DETAIL,
      host: null,
      alert: { ...DETAIL.alert, host_id: null, hostname: null, subject_kind: 'probe', subject_ref: '5', subject_name: 'Intranet portal', metric: 'probe_down' },
    });
    const html = render();
    expect(html).toContain('href="/monitoring/services/probes?probe=5"');
    expect(html).toContain('Open Probe Intranet portal');
    expect(html).not.toContain('>Suppress</button>');
    expect(html).toContain('Nothing is measured over time for an alert with no device.');
    expect(state.metrics.at(-1)?.enabled).toBe(false);
  });

  it('says what the host is and the topology source it came from', () => {
    const html = render();
    expect(html).toContain('198.51.100.2');
    expect(html).toContain('Branch routers');
    expect(html).toContain('Full (ping, SNMP, SSH) (from the group)');
    expect(html).toContain('>Poll</dd>');
    expect(html).toContain('>Cato</dd>');
    expect(html).toContain('Example account');
    expect(html).toContain('Branch 41');
    expect(html).toContain('Up (source)');
    expect(html).toContain('>Last collection</dt>');
  });

  it('says when a host has no source link or is gone, and names an unreadable rule by number', () => {
    state.result = ok({ ...DETAIL, host: { ...HOST, source_linked: false, source: null }, rule: null });
    let html = render();
    expect(html).toContain('Not linked to a topology source device');
    expect(html).toContain('#4 (not available to you)');
    state.result = ok({ ...DETAIL, host: null });
    html = render();
    expect(html).toContain('no longer in the inventory');
  });

  it('shows an acknowledged alert still active, and a cleared one, without Acknowledge', () => {
    state.result = ok({
      ...DETAIL,
      alert: { ...DETAIL.alert, acknowledged: true, acknowledged_by: 'operator', still_active: 1 },
    });
    let html = render();
    expect(html).toContain('Acknowledged');
    expect(html).toContain('Still active');
    expect(html).toContain('>operator</dd>');
    expect(html).not.toContain('>Acknowledge</button>');
    state.result = ok({
      ...DETAIL,
      alert: { ...DETAIL.alert, acknowledged: true, cleared_at: '2026-01-02 04:00:00' },
    });
    html = render();
    expect(html).toContain('Cleared');
    expect(html).not.toContain('Still active');
  });

  it('shows its handling: state, owner, acknowledgement expiry and notes', () => {
    auth.current = { role: 'admin', username: 'night-shift' };
    state.result = ok({
      ...DETAIL,
      alert: {
        ...DETAIL.alert,
        acknowledged: true,
        acknowledged_by: 'operator',
        state: 'acknowledged',
        owner: 'operator',
        ack_expires_at: '2026-01-02 06:00:00',
      },
      notes: [
        { id: 1, alert_id: 42, author: 'operator', body: 'Carrier ticket opened.', created_at: '2026-01-02 03:30:00' },
      ],
    });
    let html = render();
    expect(html).toContain('aria-label="Handling"');
    expect(html).toContain('Owner: operator.');
    expect(html).toContain('then it opens again unless it is resolved');
    expect(html).toContain('Carrier ticket opened.');
    expect(html).toContain('Take ownership');
    expect(html).toContain('Acknowledge again');
    expect(html).toContain('>Resolve</button>');
    expect(html).toContain('Acknowledged until');

    // Resolved by an operator: no Acknowledge or Resolve, and the timeline says who.
    state.result = ok({
      ...DETAIL,
      alert: {
        ...DETAIL.alert,
        acknowledged: true,
        acknowledged_by: 'operator',
        acknowledged_at: '2026-01-02 03:40:00',
        state: 'resolved',
        resolved_by: 'operator',
        resolved_at: '2026-01-02 03:50:00',
        cleared_at: '2026-01-02 03:50:00',
      },
    });
    html = render();
    expect(html).not.toContain('>Resolve</button>');
    expect(html).not.toContain('Acknowledge again');
    expect(html).toContain('Resolved by operator');
    expect(html).not.toContain('its source saw the condition gone');
    expect(html).toContain('No notes on this alert.');
  });

  it('shows not found for an id that is not a number or that the server does not know', () => {
    let html = render('/monitoring/alerts/abc');
    expect(state.asked.at(-1)).toBeNull();
    expect(html).toContain('Alert not found');
    expect(html).toContain('href="/monitoring/alerts"');
    state.result = failed(new ApiError(404, { detail: 'Alert not found' }, 'Alert not found'));
    html = render();
    expect(html).toContain('Alert not found');
    expect(html).toContain('Back to Alerts');
  });

  it('links the alert\'s device to the map, except for a user who may not open it or an alert with no device', () => {
    expect(render()).toContain('href="/topology?host=7"');
    auth.current = READ_ONLY;
    expect(render()).not.toContain('/topology?host=');
    auth.current = { role: 'admin' };
    state.result = ok({
      ...DETAIL,
      host: null,
      alert: { ...DETAIL.alert, host_id: null, hostname: null, subject_kind: 'probe', subject_ref: '5', subject_name: 'Intranet portal', metric: 'probe_down' },
    });
    expect(render()).not.toContain('/topology?host=');
  });

  it('shows no Acknowledge or Suppress to a read-only user', () => {
    auth.current = READ_ONLY;
    const html = render();
    expect(html).toContain('edge-rtr-02.example.com · cpu');
    expect(html).not.toContain('>Acknowledge</button>');
    expect(html).not.toContain('>Suppress</button>');
    expect(html).toContain('href="/devices/7"');
  });

  it('shows any other failure as a failed load with Retry', () => {
    state.result = failed(new ApiError(500, {}, 'Internal error'));
    const html = render();
    expect(html).toContain('Failed to load the alert');
    expect(html).not.toContain('Alert not found');
  });
});

describe('Path Mode from an alert', () => {
  const html = () => render().replaceAll(' data-discover="true"', '');
  const onSubject = (subject_kind: string, subject_ref: string) =>
    ok({ ...DETAIL, host: null, alert: { ...DETAIL.alert, host_id: null, hostname: null, subject_kind, subject_ref } });

  it('opens with the device of the alert as the source and a destination to type', () => {
    const page = html();
    expect(page).toContain('aria-label="Path Mode"');
    expect(page).toContain('Destination from edge-rtr-02.example.com');
    expect(page).toContain('href="/topology?trace_src=198.51.100.2">Trace from this device</a>');
    expect(page).not.toContain('Saved paths through this device');
  });

  it('opens with both ends of the path test of a path test alert', () => {
    paths.tests = [{ id: 5, trace_source: '192.0.2.10', target: '203.0.113.9', protocol: 'udp', port: 33434, hops: [] }];
    state.result = onSubject('path_test', '5');
    expect(html()).toContain('href="/topology?trace_src=192.0.2.10&amp;trace_dst=203.0.113.9&amp;trace_traffic=udp%2F33434"');
    state.result = onSubject('path_test', '6');
    expect(html()).toContain('The path test of this alert no longer exists.');
  });

  it('opens with both ends of the probe of a probe alert', () => {
    paths.probes = [{ id: 3, probe_type: 'tcp', target: '203.0.113.9', port: 443, options: {}, trace_source: '192.0.2.10' }];
    state.result = onSubject('probe', '3');
    expect(html()).toContain('href="/topology?trace_src=192.0.2.10&amp;trace_dst=203.0.113.9&amp;trace_traffic=tcp%2F443"');
  });

  it('lists the saved paths crossing the device with their last result', () => {
    paths.saved = [{
      id: 8, name: 'Branch to app', source: '192.0.2.5', destination: '203.0.113.5', destination_app: '',
      protocol: 'tcp', port: 443, source_user: '', status: 'changed', verdict: 'blocked',
      summary: 'Blocked by an access list.', last_run_at: '2026-01-02T03:00:00Z', last_error: '',
    }];
    const page = html();
    expect(paths.asked.at(-1)).toBe(7);
    expect(page).toContain('Saved paths through this device');
    expect(page).toContain('href="/topology?saved_path=8">Branch to app</a>');
    expect(page).toContain('Changed');
    expect(page).toContain('Blocked by an access list.');
  });

  it('is not shown to a user who may not open the map', () => {
    auth.current = READ_ONLY;
    expect(render()).not.toContain('aria-label="Path Mode"');
    expect(paths.asked).toEqual([]);
  });
});

describe('the problem map of an alert', () => {
  const node = (id: number, label: string, fields: Record<string, unknown> = {}) => ({
    id, host_id: id, label, ip: '', device_category: '', in_inventory: true, distance: 1,
    affected: false, subject: false, state: 'up', alerts_open: 0, alerts_acked: 0, ...fields,
  });
  const map = (nodes: unknown[], links: unknown[]) => ({
    data: { nodes, links, total: nodes.length, limit: 150, truncated: false, omitted: 0 },
    isError: false,
  });

  it('shows a lone alert with its neighbors and a link to the map on the device', () => {
    problem.current = map(
      [node(7, 'edge-rtr-02', { distance: 0, subject: true, affected: true }), node(8, 'dist-sw-1')],
      [{ from: 7, to: 8, protocol: 'cdp', source_interface: '', target_interface: '', status: '', down: false, critical: false }],
    );
    const html = render();
    expect(html).toContain('Problem map');
    expect(html).toContain('No device on this map is reported down.');
    expect(html).toContain('href="/topology?host=7&amp;neighbors=1"');
  });

  it('says in one line when no links are known', () => {
    problem.current = map([node(7, 'edge-rtr-02', { distance: 0, subject: true, affected: true })], []);
    const html = render();
    expect(html).toContain('No links to the affected device are known.');
    expect(html).toContain('href="/topology?host=7"');
  });

  it('shows no map to a user who may not open the topology', () => {
    auth.current = READ_ONLY;
    expect(render()).not.toContain('Problem map');
  });
});

describe('alert detail helpers and route', () => {
  it('reads only a positive whole number as the alert id', () => {
    expect(parseAlertId('42')).toBe(42);
    expect(parseAlertId('0')).toBeNull();
    expect(parseAlertId('4x')).toBeNull();
    expect(parseAlertId(undefined)).toBeNull();
    expect(parseAlertId('99999999999999999999')).toBeNull();
  });

  it('tells open, acknowledged and resolved alerts apart', () => {
    expect(alertState({ acknowledged: false, cleared_at: null })).toMatchObject({ label: 'Open', stillActive: false });
    expect(alertState({ acknowledged: true, cleared_at: null, still_active: 1 })).toMatchObject({
      label: 'Acknowledged',
      stillActive: true,
    });
    // An older server's row (no state): resolved once its source saw the condition gone.
    expect(alertState({ acknowledged: true, cleared_at: '2026-01-02 04:00:00' }).label).toBe('Resolved');
    expect(alertState({ acknowledged: true, cleared_at: null, state: 'resolved' }).label).toBe('Resolved');
    expect(alertState({ acknowledged: true, cleared_at: null, state: 'acknowledged' }).label).toBe('Acknowledged');
    expect(alertState({ acknowledged: false, cleared_at: null, state: 'open' }).label).toBe('Open');
  });

  it('outranks the Monitoring tabs route only below /monitoring/alerts', () => {
    // The two routes as App.tsx declares them.
    const routes = [{ path: '/monitoring/:tab?/:sub?' }, { path: '/monitoring/alerts/:alertId' }];
    expect(matchRoutes(routes, '/monitoring/alerts/42')?.at(-1)?.route.path).toBe('/monitoring/alerts/:alertId');
    expect(matchRoutes(routes, '/monitoring/alerts')?.at(-1)?.route.path).toBe('/monitoring/:tab?/:sub?');
    expect(matchRoutes(routes, '/monitoring/configure/suppressions')?.at(-1)?.route.path).toBe(
      '/monitoring/:tab?/:sub?',
    );
  });
});
