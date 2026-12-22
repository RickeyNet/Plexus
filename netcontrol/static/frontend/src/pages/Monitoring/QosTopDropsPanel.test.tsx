// The top dropping QoS classes, rendered without a DOM: each row links its
// device, says why it is listed (drops against offered, at which read, alert
// or not) and opens its interface's detail on the device page.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { QosTopClass } from '@/api/qos';

import { QosTopDropsPanel } from './QosTopDropsPanel';

const CLASS: QosTopClass = {
  host_id: 3,
  hostname: 'edge-rt-1',
  read_at: '2026-12-01 10:00:00',
  if_index: 2,
  if_name: 'GigabitEthernet0/0/1',
  if_type: 'main interface',
  interface: 'GigabitEthernet0/0/1',
  direction: 'output',
  policy: 'WAN-SHAPE',
  class: 'VOICE',
  parent: '',
  parent_policy: '',
  parent_class: '',
  path: 'WAN-SHAPE/VOICE',
  priority: true,
  priority_queue: true,
  policed: false,
  offered_bps: 50_000_000,
  post_bps: 48_000_000,
  drop_bps: 2_000_000,
  drop_pps: 10,
  drop_pct: 4,
  nobuf_drop_pps: 0,
  queue_depth_bytes: null,
  queue_discard_pps: null,
  police_conformed_bps: null,
  police_exceeded_bps: null,
  police_violated_bps: null,
  streak: 3,
  alerting: true,
  watched: true,
  labels: '{}',
};

vi.mock('@/api/qos', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/qos')>()),
  useQosTopDrops: () => ({ data: { classes: [CLASS] }, isPending: false, isError: false }),
}));

// A user who may open Traffic Analysis (an admin): Top talkers shows.
vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: { role: 'admin', feature_access: [], feature_visibility_hidden: [] } }),
}));

const html = renderToStaticMarkup(
  <MemoryRouter>
    <QosTopDropsPanel />
  </MemoryRouter>,
);

describe('QosTopDropsPanel', () => {
  it('links the device to its page', () => {
    expect(html).toMatch(/<a href="\/devices\/3"[^>]*>edge-rt-1<\/a>/);
  });

  it('says why the class is listed', () => {
    expect(html).toMatch(/Dropped .+, 4\.0% of .+ offered, at the read of .+; dropping 3 reads in a row, priority drop alert open\./);
  });

  it('opens the interface detail with the class history on the device page', () => {
    expect(html).toContain('href="/devices/3/interfaces?if=GigabitEthernet0%2F0%2F1"');
    expect(html).toContain('class="row-clickable"');
  });

  it('links who is using the interface (its top talkers on the device Flow tab)', () => {
    expect(html).toContain(
      '<a aria-label="Top talkers on GigabitEthernet0/0/1" href="/devices/3/flow?if=GigabitEthernet0%2F0%2F1" data-discover="true">Top talkers</a>',
    );
  });
});
