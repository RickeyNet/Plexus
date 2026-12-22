// Settings > Monitoring: the poll fan-out and the per-device poll timeout
// are settings with their bounds. The API hooks are mocked.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const config = vi.hoisted(() => ({
  enabled: true,
  interval_seconds: 300,
  min_interval_seconds: 60,
  retention_days: 30,
  poll_concurrency: 48,
  per_host_timeout_seconds: 120,
  cpu_threshold: 90,
  memory_threshold: 90,
}));
vi.mock('@/api/settings', () => ({
  useMonitoringConfig: () => ({ data: config }),
  useUpdateMonitoringConfig: () => ({ mutate: vi.fn(), isPending: false }),
  useRunMonitoringPoll: () => ({ mutate: vi.fn(), isPending: false }),
}));

import { MonitoringTab } from './MonitoringTab';

function field(html: string, label: string): string {
  const at = html.indexOf(`>${label}</label>`);
  expect(at).toBeGreaterThan(-1);
  return html.slice(at, html.indexOf('/>', at));
}

describe('MonitoringTab polling settings', () => {
  it('shows the concurrency and the device poll timeout with their bounds', () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <MonitoringTab />
      </MemoryRouter>,
    );
    const concurrency = field(html, 'Devices polled at once');
    expect(concurrency).toContain('min="1"');
    expect(concurrency).toContain('max="256"');
    expect(concurrency).toContain('value="48"');
    const timeout = field(html, 'Device poll timeout (s)');
    expect(timeout).toContain('min="5"');
    expect(timeout).toContain('max="3600"');
    expect(timeout).toContain('value="120"');
  });
});
