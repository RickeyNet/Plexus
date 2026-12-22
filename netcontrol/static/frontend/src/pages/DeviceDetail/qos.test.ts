import { describe, expect, it } from 'vitest';

import type { HostQos, QosClass } from '@/api/qos';

import { classBadge, emptyReason, groupClasses, historySeries, pctText, qosDropReason } from './qos';

function cls(over: Partial<QosClass>): QosClass {
  return {
    if_index: 1,
    if_name: 'GigabitEthernet0/0/1',
    if_type: 'main interface',
    interface: 'GigabitEthernet0/0/1',
    direction: 'output',
    policy: 'WAN-SHAPE',
    class: 'class-default',
    parent: '',
    parent_policy: '',
    parent_class: '',
    path: 'WAN-SHAPE/class-default',
    priority: false,
    priority_queue: false,
    policed: false,
    offered_bps: 1000,
    post_bps: 1000,
    drop_bps: 0,
    drop_pps: 0,
    drop_pct: 0,
    nobuf_drop_pps: 0,
    queue_depth_bytes: null,
    queue_discard_pps: null,
    police_conformed_bps: null,
    police_exceeded_bps: null,
    police_violated_bps: null,
    streak: 0,
    alerting: false,
    watched: true,
    labels: '',
    ...over,
  };
}

describe('groupClasses', () => {
  it('nests a child policy under its parent class, per interface and direction', () => {
    const top = cls({ labels: 'a' });
    const voice = cls({
      labels: 'b',
      policy: 'WAN-CHILD',
      class: 'VOICE',
      parent: 'WAN-SHAPE/class-default',
      parent_policy: 'WAN-SHAPE',
      parent_class: 'class-default',
    });
    const input = cls({ labels: 'c', direction: 'input', policy: 'WAN-IN', class: 'SCAVENGER' });
    const groups = groupClasses([voice, top, input]);
    expect(groups.map((g) => [g.direction, g.policy])).toEqual([
      ['output', 'WAN-SHAPE'],
      ['input', 'WAN-IN'],
    ]);
    expect(groups[0].rows.map((r) => [r.cls.class, r.depth])).toEqual([
      ['class-default', 0],
      ['VOICE', 1],
    ]);
  });

  it('keeps a nested class whose parent was cut by the cap', () => {
    const orphan = cls({ labels: 'x', policy: 'CHILD', class: 'BULK', parent: 'P/gone', parent_policy: 'P' });
    const [group] = groupClasses([orphan]);
    expect(group.rows).toEqual([{ cls: orphan, depth: 1 }]);
    expect(group.policy).toBe('P');
  });
});

describe('badges and text', () => {
  it('names the alert state of a class', () => {
    expect(classBadge(cls({ alerting: true, priority: true })).label).toBe('Priority drops');
    expect(classBadge(cls({ alerting: true })).tone).toBe('badge-danger');
    expect(classBadge(cls({ drop_bps: null })).label).toBe('No rate yet');
    expect(classBadge(cls({ drop_bps: 10, watched: false })).label).toBe('Drops (not alerted)');
    expect(classBadge(cls({ drop_bps: 10 })).tone).toBe('badge-warning');
    expect(classBadge(cls({})).label).toBe('OK');
  });

  it('formats drop percentages', () => {
    expect(pctText(null)).toBe('-');
    expect(pctText(0)).toBe('0%');
    expect(pctText(0.05)).toBe('<0.1%');
    expect(pctText(1.25)).toBe('1.3%');
    expect(pctText(42.4)).toBe('42%');
  });

  it('says why no class shows', () => {
    const base: HostQos = {
      host_id: 1,
      applies: true,
      enabled: true,
      interval_seconds: 300,
      read_at: null,
      class_count: 0,
      truncated: 0,
      classes: [],
    };
    expect(emptyReason({ ...base, applies: false })).toMatch(/IOS XE/);
    expect(emptyReason({ ...base, enabled: false })).toMatch(/switched off/);
    expect(emptyReason(base)).toMatch(/every 5 minutes/);
    expect(emptyReason({ ...base, read_at: '2026-11-30 10:00:00', classes: [cls({})] })).toBe('');
  });

  it('builds the history series, empty ones left out', () => {
    const series = historySeries(
      {
        host_id: 1,
        range: '24h',
        source: 'raw',
        labels: '',
        series: { qos_class_drop_bps: [['2026-11-30 10:00:00', 800]], qos_class_offered_bps: [] },
      },
      ['qos_class_offered_bps', 'qos_class_drop_bps'],
    );
    expect(series).toEqual([{ name: 'Dropped', data: [{ time: '2026-11-30 10:00:00', value: 800 }] }]);
    expect(historySeries(undefined, ['qos_class_drop_bps'])).toEqual([]);
  });
});

describe('qosDropReason', () => {
  it('says what was dropped against what was offered and that an alert is open', () => {
    const line = qosDropReason(
      cls({ drop_bps: 2_000_000, drop_pct: 4, offered_bps: 50_000_000, streak: 3, alerting: true }),
      null,
    );
    expect(line).toMatch(/^Dropped .+, 4\.0% of .+ offered; dropping 3 reads in a row, drop alert open\.$/);
  });

  it('says when no alert was raised yet, and the read time', () => {
    const line = qosDropReason(cls({ drop_bps: 1000, drop_pct: 1, streak: 1 }), '2026-12-01 10:00:00');
    expect(line).toContain(', at the read of ');
    expect(line).toMatch(/; no alert yet\.$/);
  });

  it('says class-default drops do not alert', () => {
    expect(qosDropReason(cls({ drop_bps: 1000, watched: false }), null)).toMatch(/class-default, not alerted\.$/);
  });
});
