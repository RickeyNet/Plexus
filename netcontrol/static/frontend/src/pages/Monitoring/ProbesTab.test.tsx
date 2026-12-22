import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { Probe } from '@/api/serviceMonitoring';

import { ProbeFormModal } from './ProbeFormModal';
import { ProbeResultsModal } from './ProbeResultsModal';
import { ProbesTab } from './ProbesTab';

const state = vi.hoisted(() => ({
  auth: { role: 'admin', feature_access: [] as string[] } as Record<string, unknown>,
  probes: null as unknown,
  results: null as unknown,
  testResult: undefined as unknown,
  pollers: [] as { id: number; name: string; enabled: boolean }[],
}));

const query = (data: unknown) => ({
  isError: false,
  isPending: data == null,
  isFetching: false,
  data: data ?? undefined,
  error: null,
  refetch: () => {},
});
const mutation = (data?: unknown) => ({ isPending: false, mutate: vi.fn(), mutateAsync: async () => ({}), reset: () => {}, data, error: null });

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children, footer }: { isOpen: boolean; title?: string; children: ReactNode; footer?: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}{footer}</div> : null,
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/lib/echart', () => ({ TimeSeriesChart: () => <div>latency-chart</div> }));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/remotePollers', () => ({ usePollerChoices: () => ({ data: state.pollers }) }));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useHostOptions: () => query([]),
}));
vi.mock('@/api/serviceMonitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/serviceMonitoring')>()),
  useProbes: () => query(state.probes),
  useProbeResults: () => query(state.results),
  useCreateProbe: () => mutation(),
  useUpdateProbe: () => mutation(),
  useDeleteProbe: () => mutation(),
  useRunProbe: () => mutation(),
  useTestProbe: () => mutation(state.testResult),
}));

// Invented probes in the shape of GET /api/monitoring/probes.
function probe(over: Partial<Probe>): Probe {
  return {
    id: 1,
    name: 'Portal health page',
    probe_type: 'http',
    target: 'https://portal.example.com/health',
    port: null,
    host_id: null,
    hostname: null,
    enabled: true,
    interval_seconds: 60,
    timeout_seconds: 5,
    failures_to_alert: 2,
    severity: 'critical',
    latency_warn_ms: null,
    options: {},
    status: 'up',
    status_since: '2026-11-30T10:00:00Z',
    last_checked_at: '2026-11-30T10:05:00Z',
    last_latency_ms: 41.2,
    last_packet_loss_pct: null,
    last_detail: 'HTTP 200',
    consecutive_failures: 0,
    cert_expires_at: null,
    created_by: 'admin',
    created_at: '2026-11-30T09:00:00Z',
    updated_at: '2026-11-30T09:00:00Z',
    ...over,
  };
}

const list = () => [
  probe({ id: 1, name: 'A portal' }),
  probe({ id: 2, name: 'B database port', probe_type: 'tcp', target: '192.0.2.20', port: 5432, status: 'down', last_detail: 'connection refused', hostname: 'db-1', host_id: 5 }),
  probe({ id: 3, name: 'C ping', probe_type: 'icmp', target: '198.51.100.7', status: 'unknown', last_packet_loss_pct: 33.3, enabled: false }),
  // Expires in 5 days: inside the default 21-day warning window.
  probe({ id: 4, name: 'D expiring', cert_expires_at: new Date(Date.now() + 5 * 86_400_000).toISOString() }),
];

// Invented facts in the shape the probes API returns for an application probe.
const haFacts = {
  app: 'home_assistant' as const,
  version: '2026.11.3',
  update_available: true,
  components: [
    { key: 'core', label: 'Home Assistant Core', installed: '2026.11.3', latest: '2026.12.0', update_available: true, skipped: '' },
    { key: 'os', label: 'Home Assistant OS', installed: '16.3', latest: '16.3', update_available: false, skipped: '' },
  ],
  facts: [{ label: 'State', value: 'RUNNING' }, { label: 'Install type', value: 'Home Assistant OS' }],
  warnings: [],
  checked_at: '2026-11-30T10:05:00Z',
};
const haProbe = () =>
  probe({ id: 9, name: 'E home', probe_type: 'app', target: 'https://ha.example.com:8123', options: { app: 'home_assistant' }, has_credential: true, app: haFacts, last_detail: 'Home Assistant 2026.11.3' });

const inRouter = (node: ReactNode, url = '/monitoring/services/probes') =>
  renderToStaticMarkup(<MemoryRouter initialEntries={[url]}>{node}</MemoryRouter>);
const renderForm = (p: Probe | null) => renderToStaticMarkup(<ProbeFormModal probe={p} onClose={() => {}} />);

describe('ProbesTab', () => {
  beforeEach(() => {
    state.auth = { role: 'admin', feature_access: [] };
    state.probes = { probes: [] };
    state.testResult = undefined;
    state.pollers = [];
  });

  it('names the remote poller a probe runs from and offers no Run now for it', () => {
    state.probes = { probes: [probe({ id: 4, name: 'Clinic portal', poller_id: 3, poller_name: 'clinic-poller' })] };
    const html = inRouter(<ProbesTab />);
    expect(html).toContain('From clinic-poller');
    expect(html).not.toContain('Run now');
  });

  it('shows the empty state with the add button for an admin', () => {
    const html = inRouter(<ProbesTab />);
    expect(html).toContain('No probes defined');
    expect(html).toContain('+ Add probe');
    expect(html).not.toContain('managed by administrators');
  });

  it('lists probes down first, with the TCP port, loss, certificate and row actions', () => {
    state.probes = { probes: list() };
    const html = inRouter(<ProbesTab />);
    expect(html.indexOf('B database port')).toBeLessThan(html.indexOf('C ping'));
    expect(html.indexOf('C ping')).toBeLessThan(html.indexOf('A portal'));
    expect(html).toContain('192.0.2.20:5432');
    expect(html).toContain('connection refused');
    expect(html).toContain('(33.3% loss)');
    expect(html).toContain('(soon)');
    expect(html).toContain('db-1');
    expect(html).toContain('Run now');
    expect(html).toContain('Delete probe A portal');
  });

  it('says why a probe is down and links its inventory device', () => {
    state.probes = { probes: [probe({ id: 2, name: 'B database port', status: 'down', last_detail: 'connection refused', hostname: 'db-1', host_id: 5, consecutive_failures: 3 })] };
    const html = inRouter(<ProbesTab />);
    expect(html).toContain('href="/devices/5"');
    expect(html).toContain('>db-1</a>');
    expect(html).toMatch(/Down since [^<]*: connection refused · 3 failed checks in a row \(alerts at 2\)/);
    expect(html).not.toContain('Probe: ');
  });

  it('opens the detail the URL names, with why, the device and the alerts, and says when the probe is gone', () => {
    state.probes = { probes: list() };
    state.results = { probe_id: 2, hours: 24, results: [], summary: { checks: 0, up_checks: 0, uptime_pct: null, latency_avg_ms: null, latency_max_ms: null, packet_loss_avg_pct: null } };
    const html = inRouter(<ProbesTab />, '/monitoring/services/probes?probe=2');
    expect(html).toContain('Probe: B database port');
    expect(html).toMatch(/<dt[^>]*>Why<\/dt><dd[^>]*>Down[^<]*connection refused/);
    expect(html).toContain('href="/monitoring/alerts?subject_kind=probe&amp;subject_ref=2&amp;about=B+database+port&amp;ack=all"');
    expect(html).toContain('>Alerts of probe B database port</a>');
    const gone = inRouter(<ProbesTab />, '/monitoring/services/probes?probe=99');
    expect(gone).toContain('Probe not found');
    const bad = inRouter(<ProbesTab />, '/monitoring/services/probes?probe=abc');
    expect(bad).not.toContain('not found');
  });

  it('is read only for a non-admin, with the one-line note', () => {
    state.auth = { role: 'user', feature_access: ['monitoring', 'monitoring.write'] };
    state.probes = { probes: list() };
    const html = inRouter(<ProbesTab />);
    expect(html).toContain('managed by administrators');
    expect(html).not.toContain('+ Add probe');
    expect(html).not.toContain('Run now');
    expect(html).not.toContain('>Edit<');
  });

  it('shows an application probe by its application, version and pending update', () => {
    state.probes = { probes: [haProbe()] };
    const html = inRouter(<ProbesTab />);
    expect(html).toContain('>Home Assistant<');
    expect(html).toContain('Home Assistant 2026.11.3');
    expect(html).toContain('update available');
    expect(html).toContain('Home Assistant Core: 2026.11.3 → 2026.12.0');
  });
});

describe('ProbeFormModal', () => {
  it('offers Run from only once a remote poller exists', () => {
    state.pollers = [];
    expect(renderForm(null)).not.toContain('Run from');
    state.pollers = [{ id: 3, name: 'clinic-poller', enabled: true }];
    const html = renderForm(probe({ poller_id: 3 }));
    expect(html).toContain('Run from');
    expect(html).toContain('This Plexus server');
    expect(html).toMatch(/<option value="3" selected="">clinic-poller<\/option>/);
    state.pollers = [];
  });

  it('shows the HTTP fields with their defaults and help', () => {
    const html = renderForm(null);
    expect(html).toContain('Add probe');
    expect(html).toContain('value="200-399"');
    expect(html).toContain('Redirects are not followed');
    expect(html).toContain('Body contains (optional)');
    expect(html).toContain('Certificate warning (days)');
    expect(html).not.toContain('>Port<');
    expect(html).not.toContain('DNS server');
    expect(html).toContain('>Test<');
  });

  it('shows only the TCP fields for a TCP probe', () => {
    const html = renderForm(probe({ probe_type: 'tcp', target: '192.0.2.20', port: 443, options: { tls: true } }));
    expect(html).toContain('>Port<');
    expect(html).toContain('value="443"');
    expect(html).toContain('TLS: do a TLS handshake');
    expect(html).toContain('Certificate warning (days)');
    expect(html).not.toContain('Expected status');
  });

  it('shows only the DNS fields for a DNS probe', () => {
    const html = renderForm(probe({ probe_type: 'dns', target: 'www.example.com', options: { record_type: 'AAAA' } }));
    expect(html).toContain('DNS server (optional)');
    expect(html).toContain("own resolver, which can only look up A and AAAA");
    expect(html).toContain('<option value="AAAA" selected="">AAAA</option>');
    expect(html).toContain('Expected answer (optional)');
    expect(html).not.toContain('Certificate warning');
  });

  it('shows only the count for an ICMP probe', () => {
    const html = renderForm(probe({ probe_type: 'icmp', target: '192.0.2.1', options: {} }));
    expect(html).toContain('Echo requests per check');
    expect(html).toContain('value="3"');
    expect(html).not.toContain('Expected status');
    expect(html).not.toContain('DNS server');
  });

  it('shows the application fields and never a stored token', () => {
    const html = renderForm(haProbe());
    expect(html).toContain('Base URL');
    expect(html).toContain('<option value="home_assistant" selected="">Home Assistant</option>');
    expect(html).toContain('Long-lived access token (stored; leave blank to keep)');
    expect(html).toContain('type="password"');
    expect(html).toContain('value=""');
    expect(html).toContain('Verify the certificate');
    expect(html).not.toContain('Expected status');
    expect(html).not.toContain('Remove the stored');
    const jf = renderForm(probe({ probe_type: 'app', target: 'http://media.example.com:8096', options: { app: 'jellyfin' }, has_credential: true }));
    expect(jf).toContain('API key (stored; leave blank to keep)');
    expect(jf).toContain('Remove the stored api key');
  });

  it('shows the facts of an application test', () => {
    state.testResult = { status: 'up', latency_ms: 12, packet_loss_pct: null, detail: 'Home Assistant 2026.11.3', cert_expires_at: null, app: haFacts };
    const html = renderForm(null);
    expect(html).toContain('Test result: up');
    expect(html).toContain('2026.12.0');
    expect(html).toContain('Install type');
  });

  it('shows a test result inline without saving', () => {
    state.testResult = { status: 'down', latency_ms: null, packet_loss_pct: null, detail: 'HTTP 503', cert_expires_at: null };
    const html = renderForm(null);
    expect(html).toContain('Test result: down');
    expect(html).toContain('HTTP 503');
    expect(html).toContain('Nothing was saved.');
  });
});

describe('ProbeResultsModal', () => {
  it('shows the summary, the chart and the failed checks', () => {
    state.results = {
      probe_id: 3,
      hours: 24,
      results: [
        { checked_at: '2026-11-30T10:00:00Z', status: 'up', latency_ms: 12, packet_loss_pct: 0, detail: '3/3 replies' },
        { checked_at: '2026-11-30T10:01:00Z', status: 'down', latency_ms: null, packet_loss_pct: 100, detail: 'no replies' },
      ],
      summary: { checks: 2, up_checks: 1, uptime_pct: 50, latency_avg_ms: 12, latency_max_ms: 12, packet_loss_avg_pct: 50 },
    };
    const html = inRouter(<ProbeResultsModal probe={probe({ probe_type: 'icmp', target: '192.0.2.1' })} onClose={() => {}} />);
    expect(html).toContain('50.00%');
    expect(html).toContain('1 of 2 checks up');
    expect(html).toContain('Avg loss');
    expect(html).toContain('latency-chart');
    expect(html).toContain('no replies');
    expect(html).toContain('Last 30 days');
  });

  it('opens the trace of the way its check takes', () => {
    const html = inRouter(<ProbeResultsModal probe={probe({ trace_source: '192.0.2.50' })} onClose={() => {}} />);
    expect(html).toContain('href="/topology?trace_src=192.0.2.50&amp;trace_dst=portal.example.com&amp;trace_traffic=tcp%2F443"');
    const resolver = probe({ probe_type: 'dns', target: 'www.example.com' });
    expect(inRouter(<ProbeResultsModal probe={resolver} onClose={() => {}} />)).not.toContain('/topology');
  });

  it('shows what an application reported', () => {
    state.results = { probe_id: 9, hours: 24, results: [], summary: { checks: 0, up_checks: 0, uptime_pct: null, latency_avg_ms: null, latency_max_ms: null, packet_loss_avg_pct: null } };
    const html = inRouter(<ProbeResultsModal probe={haProbe()} onClose={() => {}} />);
    expect(html).toContain('Application versions');
    expect(html).toContain('Home Assistant OS');
    expect(html).toContain('up to date');
    expect(html).toContain('RUNNING');
    const unread = inRouter(<ProbeResultsModal probe={{ ...haProbe(), app: null }} onClose={() => {}} />);
    expect(unread).toContain('Nothing read from the application yet.');
  });
});
