// The device page Timeline rendered without a DOM: the four sources merged
// by time, an alert linking to its alert page with Correlate, the Kind filter
// read from ?kind=, and the paged change log under Changes.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { TimelineTab } from './TimelineTab';

const ok = (data: unknown) => ({ data, isLoading: false, isError: false, error: null });

vi.mock('@/api/deviceDetail', () => ({
  useMonitoringAlerts: () =>
    ok({ alerts: [{ id: 41, created_at: '2026-12-10 10:00:00', severity: 'critical', metric: 'cpu_percent', message: 'CPU 97% > 90%' }] }),
  useSyslogEvents: () => ok({ events: [{ timestamp: '2026-12-10 12:00:00', severity: 'error', message: 'Gi0/2 changed state to down' }] }),
  useHostTransitions: () =>
    ok({ transitions: [{ id: 7, host_id: 5, entity_type: 'interface', entity_id: '2', old_state: 'up', new_state: 'down', transition_at: '2026-12-10 12:00:30' }] }),
}));
vi.mock('@/api/objectChanges', () => ({
  useObjectChanges: () =>
    ok({ changes: [{ id: 3, object_type: 'host', object_id: '5', object_label: 'core-sw-01', action: 'update', user: 'admin', changed_at: '2026-12-10 11:00:00', changes: { ip_address: {} } }], total: 1 }),
}));
vi.mock('@/components/ChangelogPanel', () => ({ ChangelogPanel: () => 'paged-change-log' }));
vi.mock('./AlertCorrelationModal', () => ({ AlertCorrelationModal: () => null }));

const POLL = { if_details: [{ if_index: 2, name: 'Gi0/2' }] };

const render = (url: string) =>
  renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <TimelineTab hostId={5} latestPoll={POLL} />
    </MemoryRouter>,
  );

describe('TimelineTab', () => {
  it('lists alerts, syslog, changes and up / down in one list, newest first', () => {
    const html = render('/devices/5/timeline');
    const order = ['Interface Gi0/2 down', 'Gi0/2 changed state to down', 'Update core-sw-01', 'CPU 97% &gt; 90%'].map((t) => html.indexOf(t));
    expect(order.every((i) => i >= 0)).toBe(true);
    expect(order).toEqual([...order].sort((a, b) => a - b));
  });

  it('opens an alert on its alert page, with Correlate beside it', () => {
    const html = render('/devices/5/timeline');
    expect(html).toContain('href="/monitoring/alerts/41" data-discover="true">CPU 97% &gt; 90%</a>');
    expect(html).toContain('Correlate');
    expect(html).toContain('href="/devices/5/interfaces?if=Gi0%2F2" data-discover="true">Interface Gi0/2 down (was up)</a>');
  });

  it('keeps the kind ?kind= names', () => {
    const html = render('/devices/5/timeline?kind=syslog');
    expect(html).toContain('Gi0/2 changed state to down');
    expect(html).not.toContain('CPU 97%');
    expect(html).toMatch(/aria-checked="true"[^>]*>Syslog</);
  });

  it('shows the paged change log, field by field, under Changes', () => {
    expect(render('/devices/5/timeline?kind=change')).toContain('paged-change-log');
  });
});
