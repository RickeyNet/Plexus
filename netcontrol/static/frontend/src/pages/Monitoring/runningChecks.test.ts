// The form of a running state check, and the words its table writes.
import { describe, expect, it } from 'vitest';

import type { RunningCheck } from '@/api/runningChecks';

import {
  EMPTY_RUNNING_CHECK_FORM,
  bodyFromRunningCheckForm,
  checkExpects,
  checkReads,
  checkRuns,
  formFromRunningCheck,
} from './runningChecks';

const CHECK: RunningCheck = {
  id: 4,
  name: 'Peers up',
  description: '',
  enabled: true,
  host_id: null,
  group_id: 7,
  read: 'neighbors',
  params: { protocol: 'bgp' },
  operator: '>=',
  expected: 2,
  severity: 'critical',
  interval_seconds: 900,
  on_alerts: ['host_unreachable', 'Core CPU high'],
  alert_metric: 'running_check_4',
  running: false,
  last_run_at: null,
};

describe('the form of a check', () => {
  it('sends back what it was filled from', () => {
    const { name, description, enabled, host_id, group_id, read, params, operator, expected, severity, interval_seconds, on_alerts } = CHECK;
    expect(bodyFromRunningCheckForm(formFromRunningCheck(CHECK))).toEqual({
      name, description, enabled, host_id, group_id, read, params, operator, expected, severity, interval_seconds, on_alerts,
    });
  });

  it('sends only the settings of the reading, a device over a group, and no schedule as 0', () => {
    const body = bodyFromRunningCheckForm({
      ...EMPTY_RUNNING_CHECK_FORM,
      read: 'command',
      command: ' show ip ospf neighbor ',
      pattern: 'FULL',
      prefix: 'default',
      host_id: '3',
      group_id: '7',
      interval_minutes: '0',
      on_alerts: ' host_down ,, ',
    });
    expect(body).toMatchObject({ host_id: 3, group_id: null, interval_seconds: 0, on_alerts: ['host_down'] });
    expect(body.params).toEqual({ command: 'show ip ospf neighbor', pattern: 'FULL', regex: false });
  });

  it('compares a route and a virtual address with there or not there', () => {
    const route = { ...EMPTY_RUNNING_CHECK_FORM, read: 'route' as const, prefix: 'default', operator: '>=', expected: '4' };
    expect(bodyFromRunningCheckForm(route)).toMatchObject({ operator: '==', expected: 1 });
    expect(bodyFromRunningCheckForm({ ...route, expected: '0' })).toMatchObject({ operator: '==', expected: 0 });
    const gateway = { ...EMPTY_RUNNING_CHECK_FORM, read: 'gateway' as const, expected: '4' };
    expect(bodyFromRunningCheckForm(gateway)).toMatchObject({ operator: '>=', expected: 4 });
    expect(bodyFromRunningCheckForm({ ...gateway, virtual_ip: '192.0.2.1' })).toMatchObject({ operator: '==', expected: 1 });
  });
});

describe('the words of the table', () => {
  it.each([
    [{ read: 'neighbors', params: { protocol: 'isis' } }, 'IS-IS neighbors up'],
    [{ read: 'neighbors', params: { protocol: '' } }, 'Routing neighbors up'],
    [{ read: 'gateway', params: { virtual_ip: '192.0.2.1' } }, 'Active gateway for 192.0.2.1'],
    [{ read: 'route', params: { prefix: '0.0.0.0/0', next_hop: '192.0.2.1', vrf: 'BLUE' } }, 'Route 0.0.0.0/0 via 192.0.2.1 in VRF BLUE'],
    [{ read: 'command', params: { command: 'show version', pattern: 'x', regex: true } }, 'Lines of "show version" that match "x"'],
    [{ read: 'metric', params: { metric: 'cpu_percent' } }, 'CPU %'],
  ] as [Pick<RunningCheck, 'read' | 'params'>, string][])('%o', (check, text) => {
    expect(checkReads(check)).toBe(text);
  });

  it('says what is expected and when it runs', () => {
    expect(checkExpects(CHECK)).toBe('At least 2');
    expect(checkExpects({ read: 'route', params: { prefix: 'x' }, operator: '==', expected: 0 })).toBe('No');
    expect(checkRuns(CHECK)).toEqual(['Every 15 min', 'On alert: host_unreachable, Core CPU high']);
    expect(checkRuns({ interval_seconds: 7200, on_alerts: [] })).toEqual(['Every 2 h']);
    expect(checkRuns({ interval_seconds: 0, on_alerts: ['cpu'] })).toEqual(['On alert: cpu']);
  });
});
