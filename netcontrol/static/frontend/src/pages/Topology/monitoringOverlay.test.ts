import { describe, expect, it, vi } from 'vitest';

import type {
  TopologyEntityMonitoring,
  TopologyHostMonitoring,
  TopologyLinkMonitoring,
  TopologyNode,
} from '@/api/topology';

import type { TopoStatusColors } from './helpers';
import {
  alertBadge,
  alertBadgeLabel,
  drawNodeMarks,
  entityMark,
  hitMark,
  hostMark,
  indexEntities,
  indexLinks,
  linkMark,
  markPlaces,
  nodeMarkFromStatus,
  nodeMonitoringMark,
} from './monitoringOverlay';

// Invented monitoring state in the shape of GET /api/topology/overlay/status.
function host(over: Partial<TopologyHostMonitoring> = {}): TopologyHostMonitoring {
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

const COLORS: TopoStatusColors = {
  success: '#00aa00',
  warning: '#ffaa00',
  danger: '#ee0000',
  info: '#0088ff',
  violet: '#aa00aa',
  muted: '#888888',
};

const INVENTORY: TopologyNode = { id: 7, label: 'dist-01', in_inventory: true };
const MERAKI: TopologyNode = {
  id: 'meraki:1:d:Q2AA',
  label: 'branch-mx',
  in_inventory: false,
  source: 'meraki',
  meraki: { org_ref: 1, node_id: 'd:Q2AA', site_id: 'N_1', site_name: 'Branch', kind: 'appliance', status: 'offline' },
};
const ENTITY: TopologyEntityMonitoring = {
  provider: 'meraki',
  org_ref: 1,
  entity_id: 'd:Q2AA',
  name: 'branch-mx',
  state: 'down',
  alerts_open: 1,
  muted: false,
};

describe('host marks', () => {
  it('shows nothing for a host that is up with no alerts or mutes', () => {
    expect(hostMark(7, host())).toBeNull();
    expect(hostMark(7, undefined)).toBeNull();
  });

  it('marks a down root cause and links to its device page and its alerts', () => {
    const mark = hostMark(7, host({ reachability: 'down', down_since: '2026-01-02 11:57:00' }))!;
    expect(mark.reach).toBe('down');
    expect(mark.lines[0]).toBe('Down since 2026-01-02 11:57:00 (root cause)');
    expect(mark.alertsHref).toBe('/monitoring/alerts?host=7');
    // The device page's health header says why it is flagged.
    expect(mark.detailHref).toBe('/devices/7');
  });

  it('names the cause of a host unreachable behind it', () => {
    const mark = hostMark(9, host({ reachability: 'unreachable', unreachable_behind: ['dist-01'] }))!;
    expect(mark.reach).toBe('unreachable');
    expect(mark.lines).toContain('Unreachable behind dist-01 (down)');
  });

  it('counts the open alerts by worst severity before the acknowledged ones', () => {
    const counts = host({ alerts_open: 3, alerts_open_worst: 'critical', alerts_acked: 1, alerts_acked_worst: 'warning' });
    expect(alertBadge(counts)).toEqual({ count: 3, severity: 'critical', acknowledged: false });
    expect(hostMark(7, counts)!.lines).toEqual([
      '3 open alerts (worst: critical)',
      '1 acknowledged alert still active (worst: warning)',
    ]);
  });

  it('shows an acknowledged-only badge outlined, with its own severity', () => {
    expect(alertBadge(host({ alerts_acked: 2, alerts_acked_worst: 'warning' }))).toEqual({
      count: 2,
      severity: 'medium',
      acknowledged: true,
    });
  });

  it('labels the badge with a severity glyph, readable without colour', () => {
    expect(alertBadgeLabel({ count: 2, severity: 'critical', acknowledged: false })).toBe('2!!');
    expect(alertBadgeLabel({ count: 1, severity: 'medium', acknowledged: false })).toBe('1!');
    expect(alertBadgeLabel({ count: 4, severity: 'info', acknowledged: false })).toBe('4');
    expect(alertBadgeLabel({ count: 150, severity: 'info', acknowledged: false })).toBe('99+');
  });

  it('mutes a suppressed host, and only lists a change window or a partial suppression', () => {
    expect(hostMark(7, host({ suppressed: true }))!.muted).toBe(true);
    const window = hostMark(7, host({ maintenance: ['Site A upgrade'] }))!;
    expect(window.muted).toBe(false);
    expect(window.lines).toEqual(['Change window open: Site A upgrade']);
    expect(window.alertsHref).toBeNull();
    const partial = hostMark(7, host({ suppressed_metrics: ['cpu'] }))!;
    expect(partial.muted).toBe(false);
    expect(partial.lines).toEqual(['Alerts suppressed: cpu']);
  });
});

describe('integration devices', () => {
  it('matches a node to its device by its snapshot reference', () => {
    const entities = indexEntities([ENTITY]);
    const mark = nodeMonitoringMark(MERAKI, undefined, entities)!;
    expect(mark.reach).toBe('down');
    expect(mark.badge).toEqual({ count: 1, severity: 'critical', acknowledged: false });
    expect(mark.alertsHref).toContain('source=meraki%3A1');
    // The device's own view: state, why, history and alerts.
    expect(mark.detailHref).toBe(
      `/monitoring/availability/integrations?entity=${encodeURIComponent(`meraki:1:device:${ENTITY.entity_id}`)}`,
    );
    expect(nodeMonitoringMark({ ...MERAKI, meraki: { ...MERAKI.meraki!, node_id: 'd:OTHER' } }, undefined, entities)).toBeNull();
  });

  it('matches a device collapsed into another node', () => {
    const node: TopologyNode = { ...INVENTORY, also_refs: [{ org_ref: 1, node_id: 'd:Q2AA', provider: 'meraki' }] };
    expect(nodeMonitoringMark(node, undefined, indexEntities([ENTITY]))!.reach).toBe('down');
  });

  it('marks a degraded and muted device', () => {
    const mark = entityMark({ ...ENTITY, state: 'degraded', alerts_open: 0, muted: true })!;
    expect([mark.reach, mark.badge, mark.muted]).toEqual(['degraded', null, true]);
  });

  it('prefers an inventory host’s own state', () => {
    const own = nodeMonitoringMark(INVENTORY, host({ reachability: 'down' }), indexEntities([]))!;
    expect(own.alertsHref).toBe('/monitoring/alerts?host=7');
  });

  it('reads the mark of the details pane straight from the response', () => {
    const status = { latest_audit_run_id: null, hosts: [{ host_id: 7, drift_open: 0, audit_worst: null, audit_counts: {}, errors_open: 0, errors_worst: null, monitoring: host({ reachability: 'down' }) }] };
    expect(nodeMarkFromStatus(INVENTORY, status)!.reach).toBe('down');
    expect(nodeMarkFromStatus(INVENTORY, undefined)).toBeNull();
  });
});

describe('link marks', () => {
  const link: TopologyLinkMonitoring = {
    link_id: 31,
    down: true,
    down_interfaces: ['Gi0/2'],
    critical: true,
    critical_interfaces: ['Gi0/2'],
    alerts_open: 1,
    alerts_open_worst: 'critical',
    alerts_acked: 0,
    alerts_acked_worst: null,
  };

  it('says which end is down and critical', () => {
    const mark = linkMark(link)!;
    expect([mark.down, mark.critical]).toEqual([true, true]);
    expect(mark.lines).toEqual([
      'Link down: Gi0/2 reads down',
      'Critical interface: Gi0/2',
      '1 open alert (worst: critical)',
    ]);
    expect(linkMark(undefined)).toBeNull();
  });

  it('indexes the links by edge id', () => {
    expect(indexLinks({ latest_audit_run_id: null, hosts: [], links: [link] }).get(31)).toBe(link);
    expect(indexLinks(undefined).size).toBe(0);
  });
});

// A canvas context that records what is drawn.
function recordingContext() {
  const calls: { op: string; args: unknown[] }[] = [];
  const record =
    (op: string) =>
    (...args: unknown[]) => {
      calls.push({ op, args });
    };
  const ctx = {
    save: record('save'),
    restore: record('restore'),
    beginPath: record('beginPath'),
    arc: record('arc'),
    fill: record('fill'),
    stroke: record('stroke'),
    moveTo: record('moveTo'),
    lineTo: record('lineTo'),
    fillRect: record('fillRect'),
    roundRect: record('roundRect'),
    fillText: record('fillText'),
    measureText: vi.fn((text: string) => ({ width: text.length * 6 })),
    font: '',
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    textAlign: '',
    textBaseline: '',
  };
  return { ctx: ctx as unknown as CanvasRenderingContext2D, calls };
}

describe('canvas marks', () => {
  const at = { x: 100, y: 50 };

  it('draws the cross of a down host, the alert badge and the pause bars of a mute', () => {
    const { ctx, calls } = recordingContext();
    const mark = hostMark(7, host({ reachability: 'down', alerts_open: 2, alerts_open_worst: 'critical', suppressed: true }))!;
    const hits = drawNodeMarks(ctx, at, 20, mark, COLORS, '#101010');
    const ops = calls.map((c) => c.op);
    expect(ops.filter((op) => op === 'lineTo')).toHaveLength(2); // the cross
    expect(ops.filter((op) => op === 'fillRect')).toHaveLength(2); // the pause bars
    expect(calls.find((c) => c.op === 'fillText')?.args[0]).toBe('2!!');
    // The state mark opens the device page (why), the badge the host's alerts.
    expect(hits.map((h) => h.href)).toEqual(['/devices/7', '/monitoring/alerts?host=7']);
    const places = markPlaces(at, 20);
    expect(hitMark(hits, places.badge)?.href).toBe('/monitoring/alerts?host=7');
    expect(hitMark(hits, { x: at.x - 40, y: at.y - 40 })).toBeNull();
  });

  it('draws a question mark for a host unreachable behind another, which opens its device page', () => {
    const { ctx, calls } = recordingContext();
    const mark = { ...hostMark(9, host({ reachability: 'unreachable' }))!, alertsHref: null };
    expect(drawNodeMarks(ctx, at, 18, mark, COLORS, '#101010').map((h) => h.href)).toEqual(['/devices/9']);
    expect(calls.find((c) => c.op === 'fillText')?.args[0]).toBe('?');
  });
});
