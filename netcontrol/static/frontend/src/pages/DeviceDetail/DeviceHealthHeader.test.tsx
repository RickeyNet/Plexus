// The device page's health header: the state, each open reason as a line
// and a link, the windows in force, "Nothing open" when clean, and a device
// the user may not read. Rendered without a DOM; the health hook is mocked.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { HostHealth } from '@/api/monitoring';

import { DeviceHealthHeader } from './DeviceHealthHeader';

let answer: { data?: HostHealth; isLoading: boolean; isError: boolean; error: unknown };
vi.mock('@/api/deviceDetail', () => ({ useHostHealth: () => answer }));

const CLEAN: HostHealth = {
  host_id: 5,
  state: 'ok',
  reachability: 'up',
  reasons: [],
  alerts_open: 0,
  alerts_open_worst: null,
  alerts_acked: 0,
  alerts_acked_worst: null,
  suppressed: false,
  suppressed_metrics: [],
  maintenance: [],
};

const render = () =>
  renderToStaticMarkup(
    <MemoryRouter>
      <DeviceHealthHeader hostId={5} />
    </MemoryRouter>,
  );

describe('DeviceHealthHeader', () => {
  beforeEach(() => {
    answer = { data: CLEAN, isLoading: false, isError: false, error: null };
  });

  it('says Nothing open for a clean device', () => {
    const html = render();
    expect(html).toContain('>OK<');
    expect(html).toContain('Nothing open');
    expect(html).not.toContain('<li');
  });

  it('lists each reason with its link, the open alerts and the windows in force', () => {
    answer.data = {
      ...CLEAN,
      state: 'critical',
      alerts_open: 1,
      alerts_acked: 1,
      maintenance: ['Night patching'],
      suppressed_metrics: ['cpu_percent'],
      reasons: [
        {
          kind: 'interface_down',
          severity: 'critical',
          since: null,
          message: 'Critical interface Gi0/1 is down',
          subject: { type: 'interface', id: null, name: 'Gi0/1' },
          alert_id: 9,
          alert_type: 'status',
          metric: 'interface_critical_down',
          value: null,
          threshold: null,
          rule_id: null,
          rule_name: '',
          acknowledged: false,
        },
        {
          kind: 'alert',
          severity: 'warning',
          since: null,
          message: 'CPU high',
          subject: null,
          alert_id: 12,
          alert_type: 'threshold',
          metric: 'cpu_percent',
          value: 93,
          threshold: 85,
          rule_id: 4,
          rule_name: 'Branch CPU high',
          acknowledged: true,
        },
      ],
    };
    const html = render().replaceAll(' data-discover="true"', '');
    expect(html).toContain('>Critical<');
    expect(html).not.toContain('Nothing open');
    expect(html).toContain('href="/devices/5/interfaces?if=Gi0%2F1">Interface Gi0/1</a>');
    expect(html).toContain('href="/monitoring/alerts/12">Alert #12</a>');
    expect(html).toContain('cpu_percent 93 against 85 · raised by alert rule &quot;Branch CPU high&quot; · acknowledged');
    expect(html).toContain('style="font-size:0.82rem" href="/monitoring/alerts?host=5">2 open alerts (1 acknowledged)</a>');
    expect(html).toContain('Alerts suppressed for cpu_percent');
    expect(html).toContain('Maintenance window: Night patching');
  });

  it('opens what to check under a reason that carries it', () => {
    answer.data = {
      ...CLEAN,
      state: 'down',
      reasons: [
        {
          kind: 'host_down',
          severity: 'critical',
          since: null,
          message: 'Device is down',
          subject: null,
          alert_id: 3,
          alert_type: 'status',
          metric: 'host_down',
          value: null,
          threshold: null,
          rule_id: null,
          rule_name: '',
          acknowledged: false,
          guidance: {
            key: 'metric:host_down',
            title: 'The device is down',
            description: 'The device stopped answering its polls.',
            causes: ['The device lost power.'],
            checks: ['Ping it from another place.'],
            tab: 'overview',
          },
        },
      ],
    };
    const html = render().replaceAll(' data-discover="true"', '');
    expect(html).toContain('<details');
    expect(html).toContain('What to check: The device is down</summary>');
    expect(html).toContain('<li>The device lost power.</li>');
    expect(html).toContain('<li>Ping it from another place.</li>');
    expect(html).toContain('href="/devices/5">Open the Overview tab</a>');
  });

  it('a device the user may not read: says so, lists nothing', () => {
    answer = { data: undefined, isLoading: false, isError: true, error: new ApiError(404, null, 'Host not found') };
    const html = render();
    expect(html).toContain('Health not available');
    expect(html).not.toContain('Nothing open');
  });

  it('another failure asks for a reload', () => {
    answer = { data: undefined, isLoading: false, isError: true, error: new Error('network') };
    expect(render()).toContain('could not be read');
  });
});
