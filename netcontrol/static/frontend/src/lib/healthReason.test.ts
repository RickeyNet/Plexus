// The reason line and link of every host health reason kind
// (netcontrol/host_health.py), the state badge and the windows in force.
import { describe, expect, it } from 'vitest';

import type { HealthReason } from '@/api/monitoring';

import {
  alertDetailLink,
  alertOriginKind,
  alertSubjectName,
  healthState,
  healthWindows,
  reasonLine,
  reasonLink,
  reasonMeasure,
} from './healthReason';

const NOW = Date.parse('2026-12-11T12:00:00Z');
const SOURCES = [
  { key: 'meraki', label: 'Meraki' },
  { key: 'cato', label: 'Cato' },
];

function reason(over: Partial<HealthReason>): HealthReason {
  return {
    kind: 'alert',
    severity: 'warning',
    since: null,
    message: '',
    subject: null,
    alert_id: null,
    alert_type: '',
    metric: '',
    value: null,
    threshold: null,
    rule_id: null,
    rule_name: '',
    acknowledged: false,
    ...over,
  };
}

const line = (r: HealthReason) => reasonLine(r, { sources: SOURCES, now: NOW });

describe('reasonLine and reasonLink', () => {
  it('host_down: the poller, since when, its alert', () => {
    const r = reason({ kind: 'host_down', severity: 'critical', since: '2026-12-11T09:00:00', message: 'Host is down', alert_id: 7, metric: 'host_down', value: 0 });
    expect(line(r)).toMatch(/^Host is down · since .+ \(3h ago\) · raised by the poller: its last polls failed$/);
    expect(reasonLink(r, 5)).toEqual({ to: '/monitoring/alerts/7', label: 'Alert #7' });
  });

  it('host_unreachable: behind which host', () => {
    const r = reason({ kind: 'host_unreachable', severity: 'info', message: 'Unreachable behind core-sw-01', behind: ['core-sw-01'] });
    expect(line(r)).toBe('Unreachable behind core-sw-01 · raised by the poller: every way to it is down');
    expect(reasonLink(r, 5)).toBeNull();
  });

  it('vendor: the UPS state, measured against its limit', () => {
    const r = reason({
      kind: 'vendor',
      message: 'UPS on battery',
      metric: 'ups_battery_capacity_pct',
      value: 42.456,
      threshold: 50,
      vendor: 'apc_ups',
      subject: { type: 'vendor', id: null, name: 'ups_battery_capacity_pct' },
    });
    expect(line(r)).toBe('UPS on battery · ups_battery_capacity_pct 42.46 against 50 · raised by the UPS state the last poll read');
    expect(reasonLink(r, 5)).toEqual({ to: '/devices/5', label: 'Device state' });
    expect(reasonLink({ ...r, alert_id: 3 }, 5)?.to).toBe(alertDetailLink(3));
  });

  it('interface_down: the interface detail on the Interfaces tab', () => {
    const r = reason({
      kind: 'interface_down',
      severity: 'critical',
      message: 'Critical interface Gi0/1 is down',
      subject: { type: 'interface', id: null, name: 'Gi0/1' },
      alert_id: 9,
    });
    expect(line(r)).toContain('raised by the critical interface check of the last poll');
    expect(reasonLink(r, 5)).toEqual({ to: '/devices/5/interfaces?if=Gi0%2F1', label: 'Interface Gi0/1' });
  });

  it('alert: the rule by name, else by number; measured against the threshold; acknowledged', () => {
    const r = reason({ message: 'CPU high', metric: 'cpu_percent', value: 93, threshold: 85, rule_id: 4, rule_name: 'Branch CPU high', alert_id: 12 });
    expect(line(r)).toBe('CPU high · cpu_percent 93 against 85 · raised by alert rule "Branch CPU high"');
    expect(line({ ...r, rule_name: '', acknowledged: true })).toBe(
      'CPU high · cpu_percent 93 against 85 · raised by alert rule #4 · acknowledged',
    );
    expect(reasonLink(r, 5)).toEqual({ to: '/monitoring/alerts/12', label: 'Alert #12' });
  });

  it('alert: a trap, a syslog rule, an integration feed, integration availability, any other type', () => {
    expect(line(reason({ message: 'Link down', alert_type: 'trap' }))).toContain('raised by a trap rule');
    expect(line(reason({ message: 'BGP down', alert_type: 'syslog' }))).toContain('raised by a syslog rule');
    expect(line(reason({ message: 'Site offline', metric: 'cato connectivity' }))).toContain('raised by the Cato alert feed');
    expect(line(reason({ message: 'AP down', metric: 'topology device' }))).toContain('raised by integration availability');
    expect(line(reason({ message: 'Pool full', alert_type: 'dhcp_pool' }))).toContain('raised by alert type dhcp_pool');
  });

  it('sla_missed: measured over the window against the target, to the SLA view', () => {
    const r = reason({
      kind: 'sla_missed',
      severity: 'critical',
      message: 'SLA target Core uptime breached',
      subject: { type: 'sla_target', id: 2, name: 'Core uptime' },
      metric: 'sla_uptime',
      value: 98.5,
      threshold: 99,
      status: 'breach',
      target_value: 99.9,
      warning_value: 99,
      window_days: 30,
    });
    expect(reasonMeasure(r)).toBe('uptime 98.5 over 30 days against target 99.9, warning 99');
    expect(line(r)).toContain('raised by the scheduled SLA evaluation');
    expect(reasonLink(r, 5)).toEqual({ to: '/monitoring/availability/sla?host=5', label: 'SLA target Core uptime' });
  });

  it('certificate: days left against the limit, on the Hardware tab', () => {
    const r = reason({
      kind: 'certificate',
      message: 'Certificate web expires on 2026-12-20',
      subject: { type: 'certificate', id: 3, name: 'web' },
      value: 9,
      threshold: 30,
      days_left: 9,
      tier: 'expiring',
    });
    expect(line(r)).toBe('Certificate web expires on 2026-12-20 · 9 days left, limit 30 days · raised by the certificate check');
    expect(reasonMeasure({ ...r, days_left: -2, threshold: 7 })).toBe('expired 2 days ago, limit 7 days');
    // No key from the server: the Hardware tab's list.
    expect(reasonLink(r, 5)).toEqual({ to: '/devices/5/hardware#certificates', label: 'Certificate web' });
    // Its key: that certificate's detail.
    const keyed = { ...r, subject: { type: 'certificate', id: 3, name: 'web', key: 'manual:3' } };
    expect(reasonLink(keyed, 5)).toEqual({ to: '/devices/5/hardware?cert=manual%3A3#certificates', label: 'Certificate web' });
  });

  it('probe: its latency against the limit, to its detail', () => {
    const r = reason({
      kind: 'probe',
      message: 'Probe Portal is slow',
      subject: { type: 'probe', id: 4, name: 'Portal' },
      metric: 'probe_latency',
      value: 310,
      threshold: 200,
      failing: ['latency'],
    });
    expect(line(r)).toBe('Probe Portal is slow · probe_latency 310 against 200 · raised by the probe');
    expect(reasonLink(r, 5)).toEqual({ to: '/monitoring/services/probes?probe=4', label: 'Probe Portal' });
  });

  it('service: its members on this device, to its detail', () => {
    const r = reason({
      kind: 'service',
      severity: 'critical',
      message: 'Service Payroll is down',
      subject: { type: 'service', id: 6, name: 'Payroll' },
      status: 'down',
      members: [
        { member_type: 'interface', if_name: 'Gi0/2', probe_id: null, state: 'down' },
        { member_type: 'probe', if_name: '', probe_id: 4, state: 'down' },
      ],
    });
    expect(line(r)).toBe('Service Payroll is down · members here: Gi0/2 down, probe #4 down · raised by the service status');
    expect(reasonLink(r, 5)).toEqual({ to: '/monitoring/services?service=6', label: 'Service Payroll' });
  });
});

describe('alertOriginKind', () => {
  it('a metric that only starts with a source key is not that source', () => {
    expect(alertOriginKind({ alert_type: 'threshold', metric: 'catomatic' }, SOURCES)).toEqual({ kind: 'other', alertType: 'threshold' });
    expect(alertOriginKind({ metric: 'meraki uplink' }, SOURCES)).toEqual({ kind: 'feed', label: 'Meraki' });
  });
});

describe('healthState and healthWindows', () => {
  it('names each state, an unknown one as it is', () => {
    expect(healthState('ok')).toEqual({ label: 'OK', tone: 'success' });
    expect(healthState('down').tone).toBe('danger');
    expect(healthState('unreachable').label).toBe('Unreachable');
    expect(healthState(undefined).label).toBe('Unknown');
  });

  it('says nothing when clean, else the suppression and the windows in force', () => {
    expect(healthWindows({ suppressed: false, suppressed_metrics: [], maintenance: [] })).toEqual([]);
    expect(healthWindows({ suppressed: true, suppressed_metrics: [], maintenance: ['Night patching'] })).toEqual([
      'Alerts suppressed for this device',
      'Maintenance window: Night patching',
    ]);
    expect(healthWindows({ suppressed: false, suppressed_metrics: ['cpu', 'memory'], maintenance: ['A', 'B'] })).toEqual([
      'Alerts suppressed for cpu, memory',
      'Maintenance windows: A, B',
    ]);
  });
});

describe('a failed running state check', () => {
  it('says what was found, and what raised it, and links to its alert', () => {
    const r = reason({
      message: 'Peers up: 1 BGP neighbor up, expected at least 2',
      alert_type: 'running_check',
      metric: 'running_check_4',
      value: 1,
      threshold: 2,
      alert_id: 9,
      subject: { type: 'running_check', id: 4, name: '' },
    });
    expect(line(r)).toBe('Peers up: 1 BGP neighbor up, expected at least 2 · raised by a running state check');
    expect(reasonLink(r, 5)).toEqual({ to: '/monitoring/alerts/9', label: 'Alert #9' });
  });
});

describe('alertSubjectName', () => {
  it('names the device of a host alert', () => {
    expect(alertSubjectName({ host_id: 4, hostname: 'core-sw1' })).toBe('core-sw1');
    expect(alertSubjectName({ host_id: 4, ip_address: '192.0.2.4' })).toBe('192.0.2.4');
    expect(alertSubjectName({ host_id: 4, subject_kind: 'probe', subject_name: 'portal' })).toBe('Device #4');
  });

  it('names the service or integration entity of an alert with no host', () => {
    expect(alertSubjectName({ host_id: null, subject_kind: 'service', subject_name: 'Payroll' })).toBe('Service Payroll');
    expect(alertSubjectName({ host_id: null, subject_kind: 'entity', subject_name: 'Uplink wan1 (Meraki)' })).toBe(
      'Integration Uplink wan1 (Meraki)',
    );
  });

  it('names the probe, path test or feed entry of an alert with no host', () => {
    expect(alertSubjectName({ host_id: null, subject_kind: 'probe', subject_name: 'portal' })).toBe('Probe portal');
    expect(alertSubjectName({ host_id: null, subject_kind: 'path_test', subject_name: 'to-dc' })).toBe('Path test to-dc');
    expect(alertSubjectName({ host_id: null, subject_kind: 'vendor_alert', subject_name: 'Site A' })).toBe(
      'Vendor alert Site A',
    );
    expect(alertSubjectName({ host_id: null })).toBe('-');
  });
});
