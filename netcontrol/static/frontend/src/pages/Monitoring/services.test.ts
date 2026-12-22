import { describe, expect, it } from 'vitest';

import type { Service, ServiceMember } from '@/api/serviceMonitoring';

import {
  emptyServiceForm,
  groupMembers,
  hasSlaTarget,
  isServiceFormValid,
  memberCounts,
  memberLabel,
  newMemberRow,
  serviceCauses,
  serviceCounts,
  serviceReasonLine,
  serviceFormBody,
  serviceFormFrom,
  validateServiceForm,
  type ServiceForm,
} from './services';

// Invented members and service in the shape of GET /api/monitoring/services.
function member(over: Partial<ServiceMember>): ServiceMember {
  return {
    id: 1,
    member_type: 'host',
    host_id: 12,
    hostname: 'edge-rtr-1',
    if_name: '',
    probe_id: null,
    probe_name: null,
    group_name: '',
    state: 'up',
    detail: '',
    ...over,
  };
}

function service(over: Partial<Service> = {}): Service {
  return {
    id: 3,
    name: 'Imaging backbone',
    description: 'Lab imaging',
    enabled: true,
    status: 'up',
    status_since: '2026-11-30T08:00:00Z',
    members: [
      member({ id: 10, group_name: 'core' }),
      member({ id: 11, member_type: 'interface', if_name: 'Te1/0/1' }),
      member({ id: 12, member_type: 'probe', host_id: null, hostname: null, probe_id: 4, probe_name: 'Portal health' }),
    ],
    sla: { uptime_target_pct: 99.9, uptime_warning_pct: 99.5, latency_target_ms: null, latency_warning_ms: null, window_days: 30 },
    sla_status: { uptime: { status: 'met', value: 99.97 }, latency: { status: 'no_data', value: null } },
    availability: { days: 30, uptime_pct: 99.97, latency_avg_ms: 14.2, packet_loss_avg_pct: null, down_seconds: 780, degraded_seconds: 0, unknown_seconds: 0 },
    created_by: 'admin',
    created_at: '2026-11-30T07:00:00Z',
    updated_at: '2026-11-30T07:00:00Z',
    ...over,
  };
}

function validForm(over: Partial<ServiceForm> = {}): ServiceForm {
  const row = newMemberRow('host');
  row.host_id = 12;
  return { ...emptyServiceForm(), name: 'Web front', members: [row], ...over };
}

describe('service counts and members', () => {
  it('counts services per status', () => {
    expect(serviceCounts([{ status: 'up' }, { status: 'down' }, { status: 'down' }, { status: 'degraded' }, { status: 'unknown' }]))
      .toEqual({ up: 1, degraded: 1, down: 2, unknown: 1 });
  });

  it('counts the members that are down', () => {
    expect(memberCounts([{ state: 'up' }, { state: 'down' }, { state: 'unknown' }])).toEqual({ total: 3, down: 1 });
  });

  it('groups members with the required ones first, then the groups by name', () => {
    const groups = groupMembers([
      { id: 1, group_name: 'wan' },
      { id: 2, group_name: '' },
      { id: 3, group_name: 'core' },
      { id: 4, group_name: 'wan' },
      { id: 5, group_name: '' },
    ]);
    expect(groups.map((g) => [g.label, g.members.map((m) => m.id)])).toEqual([
      ['Required', [2, 5]],
      ['core', [3]],
      ['wan', [1, 4]],
    ]);
  });

  it('labels each member type', () => {
    expect(memberLabel(member({}))).toBe('edge-rtr-1');
    expect(memberLabel(member({ member_type: 'interface', if_name: 'Gi0/1' }))).toBe('edge-rtr-1 Gi0/1');
    expect(memberLabel(member({ member_type: 'probe', probe_id: 9, probe_name: null }))).toBe('Probe #9');
    expect(memberLabel(member({ hostname: null }))).toBe('Host #12');
  });

  it('knows which SLA metrics have a target', () => {
    const s = service();
    expect(hasSlaTarget(s.sla, 'uptime')).toBe(true);
    expect(hasSlaTarget(s.sla, 'latency')).toBe(false);
  });
});

describe('service form', () => {
  it('round-trips a service through the form into the request body', () => {
    const body = serviceFormBody(serviceFormFrom(service()));
    expect(body).toEqual({
      name: 'Imaging backbone',
      description: 'Lab imaging',
      enabled: true,
      sla: { uptime_target_pct: 99.9, uptime_warning_pct: 99.5, latency_target_ms: null, latency_warning_ms: null, window_days: 30 },
      members: [
        { member_type: 'host', host_id: 12, if_name: '', probe_id: null, group_name: 'core' },
        { member_type: 'interface', host_id: 12, if_name: 'Te1/0/1', probe_id: null, group_name: '' },
        { member_type: 'probe', host_id: null, if_name: '', probe_id: 4, group_name: '' },
      ],
    });
  });

  it('sends only the fields of each member type', () => {
    const row = { ...newMemberRow('probe'), host_id: 12, if_name: 'Gi0/1', probe_id: 4, group_name: ' wan ' };
    expect(serviceFormBody(validForm({ members: [row] })).members[0])
      .toEqual({ member_type: 'probe', host_id: null, if_name: '', probe_id: 4, group_name: 'wan' });
  });

  it('accepts a valid form', () => {
    expect(isServiceFormValid(validateServiceForm(validForm()))).toBe(true);
    expect(isServiceFormValid(validateServiceForm(validForm({ members: [] })))).toBe(true);
  });

  it('checks the name and description limits', () => {
    expect(validateServiceForm(validForm({ name: ' ' })).name).toBe('Name is required');
    expect(validateServiceForm(validForm({ name: 'x'.repeat(121) })).name).toContain('120');
    expect(validateServiceForm(validForm({ description: 'x'.repeat(501) })).description).toContain('500');
  });

  it('needs each target with its warning, in the right order', () => {
    expect(validateServiceForm(validForm({ uptimeTarget: '99.9' })).uptime).toContain('both');
    expect(validateServiceForm(validForm({ uptimeTarget: '99', uptimeWarning: '99.5' })).uptime).toContain('at or below');
    expect(validateServiceForm(validForm({ uptimeTarget: '101', uptimeWarning: '99' })).uptime).toContain('0 to 100');
    expect(validateServiceForm(validForm({ uptimeTarget: '99.9', uptimeWarning: '99.5' })).uptime).toBeUndefined();
    expect(validateServiceForm(validForm({ latencyTarget: '50', latencyWarning: '40' })).latency).toContain('at or above');
    expect(validateServiceForm(validForm({ latencyTarget: '0', latencyWarning: '40' })).latency).toContain('above 0');
    expect(validateServiceForm(validForm({ latencyTarget: '50', latencyWarning: '80' })).latency).toBeUndefined();
    expect(validateServiceForm(validForm({ windowDays: '366' })).windowDays).toContain('1 to 365');
  });

  it('checks every member row and the member limit', () => {
    const host = newMemberRow('host');
    const iface = { ...newMemberRow('interface'), host_id: 12 };
    const probe = newMemberRow('probe');
    const longGroup = { ...newMemberRow('host'), host_id: 12, group_name: 'g'.repeat(61) };
    const errors = validateServiceForm(validForm({ members: [host, iface, probe, longGroup] }));
    expect(errors.rows).toEqual({
      [host.key]: 'Choose a host',
      [iface.key]: 'Choose or type an interface',
      [probe.key]: 'Choose a probe',
      [longGroup.key]: 'Redundancy group: at most 60 characters',
    });
    const many = Array.from({ length: 201 }, () => ({ ...newMemberRow('host'), host_id: 1 }));
    expect(validateServiceForm(validForm({ members: many })).members).toBe('At most 200 members');
  });
});

describe('serviceCauses and serviceReasonLine', () => {
  const now = Date.parse('2026-11-30T12:00:00Z');

  it('names each required member down and each redundancy group all down, whole groups first', () => {
    const s = service({
      status: 'down',
      status_since: '2026-11-30T10:00:00Z',
      members: [
        member({ id: 1, group_name: 'lan', state: 'down' }),
        member({ id: 2, group_name: 'lan', hostname: 'edge-rtr-2' }),
        member({ id: 3, group_name: 'wan', member_type: 'interface', if_name: 'Gi0/1', state: 'down', detail: 'oper down' }),
        member({ id: 4, member_type: 'probe', host_id: null, hostname: null, probe_id: 4, probe_name: 'Portal', state: 'down', detail: 'HTTP 503' }),
      ],
    });
    const causes = serviceCauses(s);
    expect(causes.map((c) => c.text)).toEqual([
      'Required member Portal down (HTTP 503)',
      'Redundancy group wan: its only member down (edge-rtr-1 Gi0/1)',
      'Redundancy group lan: 1 of 2 members down (edge-rtr-1)',
    ]);
    expect(causes[0].members.map((m) => m.id)).toEqual([4]);
    expect(serviceReasonLine(s, now)).toMatch(/^Down since 2h[^:]*: Required member Portal down \(HTTP 503\); Redundancy group wan/);
  });

  it('says nothing for a service that is up, and why one is unknown', () => {
    expect(serviceCauses(service({ status: 'up' }))).toEqual([]);
    expect(serviceReasonLine(service({ status: 'up' }), now)).toBe('');
    expect(serviceReasonLine(service({ status: 'unknown', status_since: null, members: [] }), now)).toBe('Unknown: The service has no members');
    const unknown = service({ status: 'unknown', status_since: null, members: [member({ state: 'unknown' })] });
    expect(serviceReasonLine(unknown, now)).toBe('Unknown: No state known for edge-rtr-1');
  });
});
