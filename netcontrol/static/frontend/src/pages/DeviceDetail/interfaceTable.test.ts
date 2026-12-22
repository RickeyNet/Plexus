import { describe, expect, it } from 'vitest';

import { sortRows } from '@/lib/useTableSort';

import { missingCritical } from './criticalInterfaces';
import {
  criticalTableNames,
  statusCounts,
  filterInterfaces,
  INTERFACE_COMPARATORS,
  INTERFACE_FIRST_DIR,
  INTERFACE_TIE_BREAK,
  type InterfaceRow,
} from './interfaceTable';

const row = (if_index: number, name: string, alias?: string | null, extra: Partial<InterfaceRow> = {}): InterfaceRow => ({
  if_index,
  name,
  alias,
  status: 'up',
  speed_mbps: 1000,
  in_rate_bps: null,
  out_rate_bps: null,
  utilization_pct: null,
  ...extra,
});

const ROWS = [
  row(1, 'Gi1/0/1', 'uplink to core'),
  row(2, 'Gi1/0/10'),
  row(3, 'Gi1/0/2', ''),
  row(4, 'Gi1/0/3', '  '),
  row(5, 'Gi1/0/4', 'Printer floor 2', { status: 'down' }),
];

describe('filterInterfaces', () => {
  it('keeps every row for a blank query', () => {
    expect(filterInterfaces(ROWS, '  ')).toHaveLength(5);
  });
  it('finds an interface by alias alone, any case', () => {
    expect(filterInterfaces(ROWS, 'UPLINK').map((r) => r.name)).toEqual(['Gi1/0/1']);
  });
  it('needs every word, across name and alias', () => {
    expect(filterInterfaces(ROWS, 'gi1/0/4 printer').map((r) => r.if_index)).toEqual([5]);
    expect(filterInterfaces(ROWS, 'gi1/0/1 printer')).toEqual([]);
  });
  it('matches by status and never matches a missing alias', () => {
    expect(filterInterfaces(ROWS, 'down').map((r) => r.if_index)).toEqual([5]);
    expect(filterInterfaces([row(9, 'Gi9', null), row(10, 'Gi10', undefined)], 'undefined null')).toEqual([]);
  });
});

describe('interface sort', () => {
  const sorted = (key: keyof typeof INTERFACE_COMPARATORS, dir: 'asc' | 'desc') =>
    sortRows(ROWS, INTERFACE_COMPARATORS, { key, dir }, INTERFACE_TIE_BREAK).map((r) => r.if_index);

  it('sorts names numerically', () => {
    expect(sorted('name', 'asc')).toEqual([1, 3, 4, 5, 2]);
  });
  it('sorts by alias with missing aliases together, ordered by name', () => {
    expect(sorted('alias', 'asc')).toEqual([3, 4, 2, 5, 1]);
    expect(sorted('alias', 'desc')).toEqual([1, 5, 3, 4, 2]);
  });
  it('puts rates without a value last when busiest first', () => {
    const rows = [row(1, 'a', null, { in_rate_bps: 5 }), row(2, 'b'), row(3, 'c', null, { in_rate_bps: 9 })];
    const out = sortRows(rows, INTERFACE_COMPARATORS, { key: 'in', dir: INTERFACE_FIRST_DIR.in }, INTERFACE_TIE_BREAK);
    expect(out.map((r) => r.if_index)).toEqual([3, 1, 2]);
  });
});

describe('critical interfaces a search hides', () => {
  const rows = [row(1, 'Gi1/0/1'), row(2, 'Gi1/0/2'), row(3, 'Vlan10'), row(4, 'Loopback0'), row(5, 'Port-channel1'), row(6, 'Tunnel0')];
  const critical = { interfaces: [{ if_name: 'Gi1/0/1', source: 'manual' }] } as unknown as Parameters<typeof missingCritical>[0];

  it('does not list a critical interface only the search hides as missing', () => {
    const shown = filterInterfaces(rows, 'gi1/0/2');
    expect(shown.map((r) => r.name)).toEqual(['Gi1/0/2']);
    expect(missingCritical(critical, criticalTableNames(rows))).toEqual([]);
  });
  it('still lists a critical interface that no table has', () => {
    expect(missingCritical(critical, criticalTableNames(rows.slice(1))).map((i) => i.if_name)).toEqual(['Gi1/0/1']);
  });
  it('names the physical, port-channel and tunnel rows only', () => {
    expect(criticalTableNames(rows)).toEqual(['Gi1/0/1', 'Gi1/0/2', 'Port-channel1', 'Tunnel0']);
  });
});

describe('statusCounts', () => {
  const all = [
    row(1, 'Gi1/0/1'),
    row(2, 'Gi1/0/2', null, { status: 'down' }),
    row(3, 'Te1/1/1', null, { status: 'down' }),
    row(4, 'Gi1/0/4', null, { status: 'admin_down' }),
  ];
  it('counts every interface, so a search that hides a down critical one keeps its badge', () => {
    const shown = filterInterfaces(all, 'Gi1/0/1');
    expect(shown).toHaveLength(1);
    expect(statusCounts(all, new Set(['Te1/1/1']))).toEqual({ up: 1, down: 2, adminDown: 1, criticalDown: 1 });
  });
  it('has no critical count without a critical control', () => {
    expect(statusCounts(all, null).criticalDown).toBe(0);
  });
});
