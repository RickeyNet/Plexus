import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { TopologyHostMonitoring } from '@/api/topology';

import { MonitoringLegend } from './MonitoringLegend';
import { MonitoringSummary } from './MonitoringSummary';
import { hostMark } from './monitoringOverlay';

function host(over: Partial<TopologyHostMonitoring>): TopologyHostMonitoring {
  return {
    reachability: 'up',
    down_since: null,
    unreachable_behind: [],
    alerts_open: 0,
    alerts_open_worst: null,
    alerts_acked: 0,
    alerts_acked_worst: null,
    suppressed: false,
    suppressed_metrics: [],
    maintenance: [],
    ...over,
  };
}

function render(over: Partial<TopologyHostMonitoring>): string {
  return renderToStaticMarkup(
    <MemoryRouter>
      <MonitoringSummary mark={hostMark(7, host(over))!} />
    </MemoryRouter>,
  );
}

describe('MonitoringSummary', () => {
  it('shows a down host with its open alerts and a link to them', () => {
    const html = render({ reachability: 'down', down_since: '2026-01-02 11:57:00', alerts_open: 2, alerts_open_worst: 'critical' });
    expect(html).toContain('>Down<');
    expect(html).toContain('2!! open');
    expect(html).toContain('Down since 2026-01-02 11:57:00 (root cause)');
    expect(html).toContain('href="/monitoring/alerts?host=7"');
    // The device page first: its health header says why it is flagged.
    expect(html).toContain('<a href="/devices/7" data-discover="true">Open the device page: why it is flagged</a>');
  });

  it('names the host an unreachable one is behind', () => {
    const html = render({ reachability: 'unreachable', unreachable_behind: ['dist-01'] });
    expect(html).toContain('Unreachable');
    expect(html).toContain('Unreachable behind dist-01 (down)');
  });

  it('shows acknowledged alerts and a mute without a down state', () => {
    const html = render({ alerts_acked: 1, alerts_acked_worst: 'warning', suppressed: true, maintenance: ['Site A upgrade'] });
    expect(html).toContain('1! acknowledged');
    expect(html).toContain('Muted');
    expect(html).toContain('Change window open: Site A upgrade');
    expect(html).not.toContain('>Down<');
  });
});

describe('MonitoringLegend', () => {
  it('has an entry for every mark the overlay draws', () => {
    const html = renderToStaticMarkup(<MonitoringLegend />);
    for (const label of ['Down', 'Unreachable behind', 'Degraded', 'Suppressed / muted', 'Critical', 'Warning', 'Info', 'Acknowledged']) {
      expect(html).toContain(label);
    }
  });
});
