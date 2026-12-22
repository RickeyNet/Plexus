import { describe, expect, it } from 'vitest';

import type { QosClass } from '@/api/qos';

import { errorsQosRows, resolveIfIndex } from './interfaceParts';

const cls = (over: Partial<QosClass>): QosClass =>
  ({ if_index: 1, if_name: 'Gi0/1', interface: 'GigabitEthernet0/1', direction: 'output', policy: 'WAN-OUT', class: 'voice', parent: '', alerting: false, ...over }) as QosClass;

describe('errorsQosRows', () => {
  it('lists interfaces with errors or a QoS policy, the most errors first', () => {
    const rows = errorsQosRows(
      [
        { if_index: 1, if_name: 'Gi0/1', metrics: { if_in_errors: { max_value: 3 } } },
        { if_index: 2, if_name: 'Gi0/2', metrics: { if_in_errors: { max_value: 0 } } },
        { if_index: 3, if_name: 'Gi0/3', metrics: { if_out_discards: { max_value: 500 } } },
      ],
      [cls({}), cls({ class: 'class-default', alerting: true }), cls({ policy: 'CHILD', parent: 'WAN-OUT/voice' }), cls({ if_index: 4, if_name: 'Gi0/4', direction: 'input', policy: 'LAN-IN' })],
    );
    expect(rows.map((r) => r.name)).toEqual(['Gi0/3', 'Gi0/1', 'Gi0/4']);
    expect(rows[1]).toMatchObject({ policies: ['WAN-OUT (output)'], alertingClasses: 1 });
    expect(rows[1].counts).toEqual({
      if_in_errors: 3,
      if_out_errors: null,
      if_in_discards: null,
      if_out_discards: null,
      if_in_crc_errors: null,
    });
    expect(rows[2]).toMatchObject({ policies: ['LAN-IN (input)'], alertingClasses: 0 });
  });
});

describe('resolveIfIndex', () => {
  it('finds the interface in the poll, the samples, the errors or the QoS classes', () => {
    const poll = { if_details: JSON.stringify([{ if_index: 10, name: 'Gi0/10' }]) };
    expect(resolveIfIndex('Gi0/10', { poll })).toBe(10);
    expect(resolveIfIndex('Gi0/11', { ifData: { latest: [{ if_index: 11, if_name: 'Gi0/11', sampled_at: '' }] } })).toBe(11);
    expect(resolveIfIndex('Gi0/12', { errors: [{ if_index: 12, if_name: 'Gi0/12' }] })).toBe(12);
    expect(resolveIfIndex('GigabitEthernet0/1', { qos: [cls({})] })).toBe(1);
    expect(resolveIfIndex('Gi0/99', { poll })).toBeNull();
  });
});
