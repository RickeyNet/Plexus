// Services (Monitoring -> Services -> Services): counts, member grouping,
// the add / edit form's state, validation and request body, and why a
// service is down or degraded (`serviceCauses`, `serviceReasonLine`).

import type {
  MemberType,
  Service,
  ServiceInput,
  ServiceMember,
  ServiceSla,
  ServiceStatus,
} from '@/api/serviceMonitoring';
import { formatRelativeTime } from '@/lib/datetime';

import { intInRange, numberText } from './serviceMonitoring';

// Limits of POST/PUT /api/monitoring/services.
export const SERVICE_NAME_MAX = 120;
export const SERVICE_DESCRIPTION_MAX = 500;
export const SERVICE_MEMBERS_MAX = 200;
export const MEMBER_GROUP_MAX = 60;
export const DEFAULT_WINDOW_DAYS = 30;

export const MEMBER_TYPE_LABELS: Record<MemberType, string> = {
  host: 'Host',
  interface: 'Interface',
  probe: 'Probe',
};

/** The label of the members with no redundancy group. */
export const REQUIRED_GROUP_LABEL = 'Required';

export type ServiceCounts = Record<ServiceStatus, number>;

/** Services per status, for the summary strip. */
export function serviceCounts(services: readonly Pick<Service, 'status'>[]): ServiceCounts {
  const counts: ServiceCounts = { up: 0, degraded: 0, down: 0, unknown: 0 };
  for (const s of services) if (s.status in counts) counts[s.status] += 1;
  return counts;
}

/** How many members a service has, and how many of them are down. */
export function memberCounts(members: readonly Pick<ServiceMember, 'state'>[]): { total: number; down: number } {
  return { total: members.length, down: members.filter((m) => m.state === 'down').length };
}

/** What a member is: the host, the host and interface, or the probe. */
export function memberLabel(m: Pick<ServiceMember, 'member_type' | 'host_id' | 'hostname' | 'if_name' | 'probe_id' | 'probe_name'>): string {
  const host = m.hostname || (m.host_id != null ? `Host #${m.host_id}` : '-');
  if (m.member_type === 'probe') return m.probe_name || (m.probe_id != null ? `Probe #${m.probe_id}` : '-');
  if (m.member_type === 'interface') return `${host} ${m.if_name}`;
  return host;
}

export interface MemberGroup<M> {
  /** "" for the required members. */
  name: string;
  label: string;
  members: M[];
}

/**
 * Members grouped by redundancy group: the required members (empty group
 * name) first, then each group by name. Empty groups are left out.
 */
export function groupMembers<M extends { group_name: string }>(members: readonly M[]): MemberGroup<M>[] {
  const byName = new Map<string, M[]>();
  for (const m of members) {
    const name = m.group_name.trim();
    const list = byName.get(name);
    if (list) list.push(m);
    else byName.set(name, [m]);
  }
  return [...byName.entries()]
    .sort(([a], [b]) => (a === '' ? -1 : b === '' ? 1 : a.localeCompare(b)))
    .map(([name, list]) => ({ name, label: name || REQUIRED_GROUP_LABEL, members: list }));
}

/** Whether the service has a target for `metric` (both values null = none). */
export function hasSlaTarget(sla: ServiceSla, metric: 'uptime' | 'latency'): boolean {
  return metric === 'uptime' ? sla.uptime_target_pct != null : sla.latency_target_ms != null;
}

// ── Form ──────────────────────────────────────────────────────────────────

export interface MemberRow {
  /** React key; not sent. */
  key: string;
  member_type: MemberType;
  host_id: number | null;
  if_name: string;
  probe_id: number | null;
  group_name: string;
}

export interface ServiceForm {
  name: string;
  description: string;
  enabled: boolean;
  uptimeTarget: string;
  uptimeWarning: string;
  latencyTarget: string;
  latencyWarning: string;
  windowDays: string;
  members: MemberRow[];
}

let rowCounter = 0;

/** A new member row of `type`. */
export function newMemberRow(type: MemberType = 'host'): MemberRow {
  rowCounter += 1;
  return { key: `new-${rowCounter}`, member_type: type, host_id: null, if_name: '', probe_id: null, group_name: '' };
}

export function emptyServiceForm(): ServiceForm {
  return {
    name: '',
    description: '',
    enabled: true,
    uptimeTarget: '',
    uptimeWarning: '',
    latencyTarget: '',
    latencyWarning: '',
    windowDays: String(DEFAULT_WINDOW_DAYS),
    members: [],
  };
}

/** The form of an existing service. */
export function serviceFormFrom(s: Service): ServiceForm {
  return {
    name: s.name,
    description: s.description ?? '',
    enabled: s.enabled,
    uptimeTarget: numberText(s.sla.uptime_target_pct),
    uptimeWarning: numberText(s.sla.uptime_warning_pct),
    latencyTarget: numberText(s.sla.latency_target_ms),
    latencyWarning: numberText(s.sla.latency_warning_ms),
    windowDays: String(s.sla.window_days ?? DEFAULT_WINDOW_DAYS),
    members: s.members.map((m) => ({
      key: `m-${m.id}`,
      member_type: m.member_type,
      host_id: m.host_id,
      if_name: m.if_name ?? '',
      probe_id: m.probe_id,
      group_name: m.group_name ?? '',
    })),
  };
}

export interface ServiceFormErrors {
  name?: string;
  description?: string;
  uptime?: string;
  latency?: string;
  windowDays?: string;
  members?: string;
  /** Per member row, by its key. */
  rows: Record<string, string>;
}

/** True when the form has no error to show. */
export function isServiceFormValid(errors: ServiceFormErrors): boolean {
  return !errors.name && !errors.description && !errors.uptime && !errors.latency && !errors.windowDays
    && !errors.members && Object.keys(errors.rows).length === 0;
}

function num(text: string): number | null {
  const t = text.trim();
  if (!t) return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : Number.NaN;
}

function rowError(r: MemberRow): string {
  if (r.member_type === 'probe') {
    if (r.probe_id == null) return 'Choose a probe';
  } else {
    if (r.host_id == null) return 'Choose a host';
    if (r.member_type === 'interface' && !r.if_name.trim()) return 'Choose or type an interface';
  }
  if (r.group_name.trim().length > MEMBER_GROUP_MAX) return `Redundancy group: at most ${MEMBER_GROUP_MAX} characters`;
  return '';
}

/** The limits of the services API, checked before sending. */
export function validateServiceForm(form: ServiceForm): ServiceFormErrors {
  const errors: ServiceFormErrors = { rows: {} };
  const name = form.name.trim();
  if (!name) errors.name = 'Name is required';
  else if (name.length > SERVICE_NAME_MAX) errors.name = `Name: at most ${SERVICE_NAME_MAX} characters`;
  if (form.description.trim().length > SERVICE_DESCRIPTION_MAX) {
    errors.description = `Description: at most ${SERVICE_DESCRIPTION_MAX} characters`;
  }

  const ut = num(form.uptimeTarget);
  const uw = num(form.uptimeWarning);
  if ((ut == null) !== (uw == null)) errors.uptime = 'Set both the uptime target and its warning, or neither';
  else if (ut != null && uw != null) {
    if (Number.isNaN(ut) || Number.isNaN(uw) || ut < 0 || ut > 100 || uw < 0 || uw > 100) {
      errors.uptime = 'Uptime target and warning are percentages from 0 to 100';
    } else if (uw > ut) errors.uptime = 'The uptime warning must be at or below the target';
  }

  const lt = num(form.latencyTarget);
  const lw = num(form.latencyWarning);
  if ((lt == null) !== (lw == null)) errors.latency = 'Set both the latency target and its warning, or neither';
  else if (lt != null && lw != null) {
    if (Number.isNaN(lt) || Number.isNaN(lw) || lt <= 0) errors.latency = 'The latency target must be a number above 0';
    else if (lw < lt) errors.latency = 'The latency warning must be at or above the target';
  }

  const window = intInRange(form.windowDays, 1, 365, 'Window');
  if (window.error) errors.windowDays = window.error;

  if (form.members.length > SERVICE_MEMBERS_MAX) errors.members = `At most ${SERVICE_MEMBERS_MAX} members`;
  for (const r of form.members) {
    const err = rowError(r);
    if (err) errors.rows[r.key] = err;
  }
  return errors;
}

/** The request body of a valid form (validate first). */
export function serviceFormBody(form: ServiceForm): ServiceInput {
  const n = (text: string) => num(text);
  return {
    name: form.name.trim(),
    description: form.description.trim(),
    enabled: form.enabled,
    sla: {
      uptime_target_pct: n(form.uptimeTarget),
      uptime_warning_pct: n(form.uptimeWarning),
      latency_target_ms: n(form.latencyTarget),
      latency_warning_ms: n(form.latencyWarning),
      window_days: Number(form.windowDays.trim()),
    },
    members: form.members.map((r) => ({
      member_type: r.member_type,
      host_id: r.member_type === 'probe' ? null : r.host_id,
      if_name: r.member_type === 'interface' ? r.if_name.trim() : '',
      probe_id: r.member_type === 'probe' ? r.probe_id : null,
      group_name: r.group_name.trim(),
    })),
  };
}

// ── Why a service is down or degraded ─────────────────────────────────────

/** One cause of a service's status: a required member, or a redundancy group with its members. */
export interface ServiceCause<M> {
  /** "" for a required member. */
  group: string;
  members: M[];
  /** The plain line: what is down and what that does to the service. */
  text: string;
}

type CauseMember = Pick<
  ServiceMember,
  'member_type' | 'host_id' | 'hostname' | 'if_name' | 'probe_id' | 'probe_name' | 'group_name' | 'state' | 'detail'
>;

function memberDown<M extends CauseMember>(m: M): string {
  return `${memberLabel(m)} down${m.detail ? ` (${m.detail})` : ''}`;
}

/**
 * What brought a service down or degraded it, from the member states the
 * server evaluated (`netcontrol/routes/services.py`): each required member
 * that is down, each redundancy group with every member down (down) or
 * some down (degraded). An unknown service lists the members of no known
 * state. Empty for a service that is up.
 */
export function serviceCauses<M extends CauseMember>(service: { status: ServiceStatus; members: readonly M[] }): ServiceCause<M>[] {
  const causes: ServiceCause<M>[] = [];
  if (service.status === 'up') return causes;
  if (service.status === 'unknown') {
    const unknown = service.members.filter((m) => m.state === 'unknown');
    if (service.members.length === 0) return [{ group: '', members: [], text: 'The service has no members' }];
    if (unknown.length > 0) {
      causes.push({
        group: '',
        members: unknown,
        text: `No state known for ${unknown.map((m) => memberLabel(m)).join(', ')}`,
      });
    }
    return causes;
  }
  for (const g of groupMembers(service.members)) {
    const down = g.members.filter((m) => m.state === 'down');
    if (down.length === 0) continue;
    if (!g.name) {
      for (const m of down) causes.push({ group: '', members: [m], text: `Required member ${memberDown(m)}` });
    } else if (down.length === g.members.length) {
      causes.push({
        group: g.name,
        members: down,
        text: `Redundancy group ${g.name}: ${g.members.length === 1 ? 'its only member' : `all ${g.members.length} members`} down (${down.map((m) => memberLabel(m)).join(', ')})`,
      });
    } else {
      causes.push({
        group: g.name,
        members: down,
        text: `Redundancy group ${g.name}: ${down.length} of ${g.members.length} members down (${down.map((m) => memberLabel(m)).join(', ')})`,
      });
    }
  }
  // Down is decided by a required member or a whole group: list those first.
  return causes.sort((a, b) => Number(isPartial(a, service.members)) - Number(isPartial(b, service.members)));
}

function isPartial<M extends CauseMember>(c: ServiceCause<M>, members: readonly M[]): boolean {
  if (!c.group) return false;
  return members.filter((m) => m.group_name.trim() === c.group).length > c.members.length;
}

/**
 * The reason line of a service row: its status, since when, and the
 * causes (`serviceCauses`); '' for a service that is up.
 */
export function serviceReasonLine(
  service: { status: ServiceStatus; status_since: string | null; members: readonly CauseMember[] },
  now: number = Date.now(),
): string {
  const causes = serviceCauses(service);
  if (service.status === 'up') return '';
  const label = service.status === 'down' ? 'Down' : service.status === 'degraded' ? 'Degraded' : 'Unknown';
  const since = service.status_since ? ` since ${formatRelativeTime(service.status_since, now)}` : '';
  return `${label}${since}${causes.length ? `: ${causes.map((c) => c.text).join('; ')}` : ''}`;
}
