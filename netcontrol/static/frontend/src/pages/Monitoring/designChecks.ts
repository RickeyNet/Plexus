// Monitoring > Configure > Rules, Kind Design checks: the kinds a check can
// have, the form of a check and its selections of devices, and how a result
// reads (docs/design-checks.md). Pure, so it is tested without rendering.
// The server checks every field again (`netcontrol/design_checks.py`).

import type {
  DesignCheck,
  DesignCheckBody,
  DesignCheckChange,
  DesignCheckKind,
  DesignCheckParams,
  DesignCheckResult,
  DesignCounts,
  DesignEnd,
  DesignQuestion,
  DesignResult,
  DesignSelection,
  DesignSuggestion,
  SuggestionsAccepted,
} from '@/api/designChecks';
import {
  criteriaCount,
  describeFilter,
  draftToFilter,
  type DynamicGroupFilter,
  EMPTY_DRAFT,
  type FilterDraft,
  filterToDraft,
  splitList,
} from '@/lib/dynamicGroupFilter';
import type { Tone } from '@/lib/severity';

// ── The kinds ────────────────────────────────────────────────────────────────

export interface DesignKind {
  value: DesignCheckKind;
  label: string;
  family: string;
  /** What passes, in one sentence. */
  asks: string;
  /** What the first selection holds, when it is not simply the devices compared. */
  first?: string;
  /** What the second selection holds, for a kind that has one. */
  second?: string;
}

const LINKS = 'Both ends of a link';
const ROUTING = 'Routing';
const REDUNDANCY = 'Redundancy';
const ALIKE = 'Devices alike';
const TRAFFIC = 'Traffic';

export const DESIGN_FAMILIES = [LINKS, ROUTING, REDUNDANCY, ALIKE, TRAFFIC] as const;

export const DESIGN_KINDS: readonly DesignKind[] = [
  { value: 'link_speed_duplex', label: 'Link speed and duplex', family: LINKS, asks: 'Both ends of each link report the same speed and the same duplex.' },
  { value: 'link_mtu', label: 'Link MTU', family: LINKS, asks: 'Both ends of each link report the same MTU.' },
  { value: 'link_vlans', label: 'Link VLANs', family: LINKS, asks: 'Both ends are trunks that allow the same VLANs, or access ports in the same VLAN.' },
  { value: 'link_native_vlan', label: 'Link native VLAN', family: LINKS, asks: 'Both ends of each trunk have the same native VLAN.' },
  { value: 'link_port_channel', label: 'Link port channel', family: LINKS, asks: 'Both ends are members of a port channel or neither is, both are bundled, and both channels have as many bundled members.' },
  { value: 'link_ospf', label: 'Link OSPF', family: LINKS, asks: 'Both ends run OSPF in the same area and each lists the other as a neighbor.' },
  { value: 'link_subnet', label: 'Link addresses', family: LINKS, asks: 'The addresses of both ends are in the same network, with the same prefix length and VRF.' },
  {
    value: 'routing_neighbors', label: 'Routing neighbors', family: ROUTING,
    asks: 'Every device checked holds an OSPF or BGP neighbor with the devices of the second selection.',
    first: 'Devices checked', second: 'Neighbors of',
  },
  { value: 'unique_router_id', label: 'Unique router ID', family: ROUTING, asks: 'No two devices use the same OSPF or BGP router ID.' },
  { value: 'bgp_session', label: 'BGP sessions', family: ROUTING, asks: 'For each BGP session between two devices: each lists the other, both are established, and each expects the AS the other has.' },
  { value: 'ospf_area', label: 'OSPF area', family: ROUTING, asks: 'The OSPF interfaces that two or more devices have in one network are in one area.' },
  {
    value: 'route_path', label: 'Route path', family: ROUTING,
    asks: 'Every device checked reaches a network only through devices of the preferred path.',
    first: 'Devices checked', second: 'Preferred path through',
  },
  { value: 'default_route', label: 'Default route', family: ROUTING, asks: 'Every device has an IPv4 default route.' },
  {
    value: 'gateway_active', label: 'Active gateway', family: REDUNDANCY,
    asks: 'For each virtual address, a device meant to be active is active and the devices meant to be standby are standby.',
    first: 'Meant to be active', second: 'Meant to be standby',
  },
  {
    value: 'root_in_set', label: 'Spanning tree root', family: REDUNDANCY,
    asks: 'For each VLAN, the spanning tree root the devices report is one of the intended roots.',
    first: 'Intended roots', second: 'Read from',
  },
  { value: 'pair_health', label: 'Pair health', family: REDUNDANCY, asks: 'Every device is one of a pair whose other unit is ready, and every interface the pair watches is up.' },
  { value: 'pair_alike', label: 'Pair alike', family: REDUNDANCY, asks: 'Both members of a pair are configured alike.' },
  {
    value: 'linked_to', label: 'Minimum links', family: REDUNDANCY,
    asks: 'Every device checked has links to at least a number of different devices of the second selection.',
    first: 'Devices checked', second: 'Linked to',
  },
  { value: 'gateway_group', label: 'Gateway group', family: REDUNDANCY, asks: 'For each virtual address that two or more devices hold, exactly one is active.' },
  { value: 'same_value', label: 'Same value', family: ALIKE, asks: 'Every device of the set has the same value of one reading.' },
  {
    value: 'traffic_allowed', label: 'Traffic must pass', family: TRAFFIC,
    asks: 'The traffic passes from every network of the first side to every network of the second side, and its replies come back.',
    first: 'From the networks of', second: 'To the networks of',
  },
  {
    value: 'traffic_denied', label: 'Traffic must never pass', family: TRAFFIC,
    asks: 'The traffic never passes from a network of the first side to a network of the second side.',
    first: 'From the networks of', second: 'To the networks of',
  },
];

/** Kinds that can be saved but that no run evaluates yet. */
export const NOT_EVALUATED_KINDS: readonly DesignCheckKind[] = ['link_subnet', 'gateway_group', 'same_value'];
export const NOT_EVALUATED_NOTE = 'Not evaluated yet: a check of this kind can be saved, but it gives no results and raises no alert.';

const LINK_KINDS: readonly DesignCheckKind[] = DESIGN_KINDS.filter((k) => k.family === LINKS).map((k) => k.value);
const TRAFFIC_KINDS: readonly DesignCheckKind[] = ['traffic_allowed', 'traffic_denied'];
const SPLIT_KINDS: readonly DesignCheckKind[] = ['same_value', 'root_in_set'];
const PROTOCOL_KINDS: readonly DesignCheckKind[] = ['routing_neighbors', 'unique_router_id'];

export function designKind(kind: string): DesignKind | undefined {
  return DESIGN_KINDS.find((k) => k.value === kind);
}

export function kindLabel(kind: string): string {
  return designKind(kind)?.label ?? kind;
}

export const isLinkKind = (kind: DesignCheckKind) => LINK_KINDS.includes(kind);
export const isTrafficKind = (kind: DesignCheckKind) => TRAFFIC_KINDS.includes(kind);
export const hasSplit = (kind: DesignCheckKind) => SPLIT_KINDS.includes(kind);
export const hasProtocol = (kind: DesignCheckKind) => PROTOCOL_KINDS.includes(kind);
export const hasSecondSelection = (kind: DesignCheckKind) => designKind(kind)?.second !== undefined;

export const SAME_VALUES = [
  { value: 'software_version', label: 'Software version' },
  { value: 'model', label: 'Model' },
  { value: 'vlans', label: 'Defined VLANs' },
  { value: 'stp_mode', label: 'Spanning tree mode' },
  { value: 'ospf_areas', label: 'OSPF areas' },
  { value: 'config', label: 'A value taken from the configuration' },
] as const;

export const SPLIT_BY = [
  { value: '', label: 'Nothing: one set' },
  { value: 'site', label: 'Site' },
  { value: 'platform', label: 'Platform' },
  { value: 'model', label: 'Model' },
  { value: 'role', label: 'Role' },
] as const;

export const ROUTING_PROTOCOLS = [
  { value: 'ospf', label: 'OSPF' },
  { value: 'bgp', label: 'BGP' },
] as const;

export const LEARNED = [
  { value: '', label: 'Any way' },
  { value: 'static', label: 'Static route' },
  { value: 'ospf', label: 'OSPF' },
  { value: 'bgp', label: 'BGP' },
] as const;

export const PAIR_COMPARE = [
  { value: 'gateways', label: 'Virtual addresses held' },
  { value: 'vlans', label: 'VLANs defined' },
  { value: 'version', label: 'Software version' },
  { value: 'model', label: 'Model' },
] as const;

export const TRAFFIC_PROTOCOLS = [
  { value: '', label: 'Any traffic' },
  { value: 'tcp', label: 'TCP' },
  { value: 'udp', label: 'UDP' },
  { value: 'icmp', label: 'ICMP' },
] as const;

export const DESIGN_SEVERITIES = [
  { value: 'info', label: 'Info' },
  { value: 'warning', label: 'Warning' },
  { value: 'critical', label: 'Critical' },
] as const;

// ── A selection of devices ───────────────────────────────────────────────────

/** `none` is only for the backup path of a route path check: no backup is asked for. */
export type SelectionMode = 'all' | 'group' | 'criteria' | 'none';

export interface SelectionDraft {
  mode: SelectionMode;
  /** The id of a saved dynamic group, as the select holds it. */
  groupId: string;
  criteria: FilterDraft;
}

export const EMPTY_SELECTION: SelectionDraft = { mode: 'criteria', groupId: '', criteria: EMPTY_DRAFT };
const NO_SELECTION: SelectionDraft = { ...EMPTY_SELECTION, mode: 'none' };

export function selectionToDraft(selection: DesignSelection | null | undefined): SelectionDraft {
  if (!selection) return NO_SELECTION;
  if ('all' in selection) return { ...EMPTY_SELECTION, mode: 'all' };
  if ('dynamic_group_id' in selection) return { ...EMPTY_SELECTION, mode: 'group', groupId: String(selection.dynamic_group_id) };
  return { ...EMPTY_SELECTION, criteria: filterToDraft(selection as DynamicGroupFilter) };
}

/** The selection a draft describes, or what is still missing in it. */
export function draftToSelection(draft: SelectionDraft): { selection: DesignSelection | null } | { problem: string } {
  if (draft.mode === 'none') return { selection: null };
  if (draft.mode === 'all') return { selection: { all: true } };
  if (draft.mode === 'group') {
    const id = Number(draft.groupId);
    return Number.isInteger(id) && id > 0 ? { selection: { dynamic_group_id: id } } : { problem: 'choose a dynamic group' };
  }
  const filter = draftToFilter(draft.criteria);
  return criteriaCount(filter) > 0
    ? { selection: filter }
    : { problem: 'add at least one criterion, or choose Every device' };
}

/** A selection in words, for the list. `groupNames`: the saved dynamic groups by id. */
export function describeSelection(selection: DesignSelection | null | undefined, groupNames: ReadonlyMap<number, string>): string {
  if (!selection) return '';
  if ('all' in selection) return 'Every device';
  if ('dynamic_group_id' in selection) {
    const id = selection.dynamic_group_id as number;
    return `Dynamic group ${groupNames.get(id) ?? `#${id}`}`;
  }
  return describeFilter(selection as DynamicGroupFilter);
}

// ── The form ─────────────────────────────────────────────────────────────────

export interface DesignCheckForm {
  name: string;
  description: string;
  enabled: boolean;
  kind: DesignCheckKind;
  severity: DesignCheckBody['severity'];
  interval_minutes: string;
  max_age_hours: string;
  alert_not_read: boolean;
  selection: SelectionDraft;
  second: SelectionDraft;
  /** The devices of the backup path (`route_path`); mode `none`: none asked for. */
  backup: SelectionDraft;
  one_end: boolean;
  require_defined: boolean;
  same_cost: boolean;
  at_least_two: boolean;
  value: string;
  pattern: string;
  split_by: string;
  /** VLAN numbers, comma or space separated; empty for every VLAN. */
  vlans: string;
  min_links: string;
  protocol: string;
  /** 0: every device of the second selection. */
  min_neighbors: string;
  network: string;
  learned: string;
  compare: string[];
  traffic_protocol: string;
  port: string;
  from_zone: string;
  to_zone: string;
  from_networks: string;
  to_networks: string;
}

export const EMPTY_DESIGN_CHECK_FORM: DesignCheckForm = {
  name: '',
  description: '',
  enabled: true,
  kind: 'link_speed_duplex',
  severity: 'warning',
  interval_minutes: '60',
  max_age_hours: '48',
  alert_not_read: false,
  selection: EMPTY_SELECTION,
  second: EMPTY_SELECTION,
  backup: NO_SELECTION,
  one_end: false,
  require_defined: false,
  same_cost: false,
  at_least_two: false,
  value: 'software_version',
  pattern: '',
  split_by: '',
  vlans: '',
  min_links: '2',
  protocol: 'ospf',
  min_neighbors: '0',
  network: '',
  learned: '',
  compare: ['gateways', 'vlans'],
  traffic_protocol: '',
  port: '',
  from_zone: '',
  to_zone: '',
  from_networks: '',
  to_networks: '',
};

export function formFromDesignCheck(check: DesignCheck): DesignCheckForm {
  const p = check.params ?? {};
  const traffic = isTrafficKind(check.kind);
  const text = (value: unknown, fallback: string) => (value === undefined || value === null ? fallback : String(value));
  const empty = EMPTY_DESIGN_CHECK_FORM;
  return {
    name: check.name,
    description: check.description,
    enabled: check.enabled,
    kind: check.kind,
    severity: check.severity,
    interval_minutes: String(check.interval_minutes),
    max_age_hours: String(check.max_age_hours),
    alert_not_read: check.alert_not_read,
    selection: selectionToDraft(check.selection),
    second: check.second_selection ? selectionToDraft(check.second_selection) : EMPTY_SELECTION,
    backup: selectionToDraft(p.backup_via),
    one_end: !!p.one_end,
    require_defined: !!p.require_defined,
    same_cost: !!p.same_cost,
    at_least_two: !!p.at_least_two,
    value: text(p.value, empty.value),
    pattern: text(p.pattern, ''),
    split_by: text(p.split_by, ''),
    vlans: (p.vlans ?? []).join(', '),
    min_links: text(p.min_links, empty.min_links),
    protocol: traffic ? empty.protocol : text(p.protocol, empty.protocol),
    min_neighbors: text(p.min_neighbors, empty.min_neighbors),
    network: text(p.network, ''),
    learned: text(p.learned, ''),
    compare: p.compare ?? empty.compare,
    traffic_protocol: traffic ? text(p.protocol, '') : '',
    port: text(p.port, ''),
    from_zone: text(p.from_zone, ''),
    to_zone: text(p.to_zone, ''),
    from_networks: (p.from_networks ?? []).join(', '),
    to_networks: (p.to_networks ?? []).join(', '),
  };
}

type Built<T> = { ok: true; value: T } | { ok: false; problem: string };

function wholeNumber(text: string, what: string): Built<number> {
  const n = Number(text.trim());
  return text.trim() !== '' && Number.isInteger(n) ? { ok: true, value: n } : { ok: false, problem: `${what}: type a whole number` };
}

/** The settings of the form's kind, as the API takes them. */
function paramsFromForm(form: DesignCheckForm): Built<DesignCheckParams> {
  const kind = form.kind;
  const params: DesignCheckParams = {};
  if (isLinkKind(kind)) params.one_end = form.one_end;
  if (kind === 'link_vlans') params.require_defined = form.require_defined;
  if (kind === 'link_ospf') params.same_cost = form.same_cost;
  if (kind === 'gateway_group') params.at_least_two = form.at_least_two;
  if (hasSplit(kind)) params.split_by = form.split_by;
  if (kind === 'same_value') {
    params.value = form.value;
    if (form.value === 'config') params.pattern = form.pattern.trim();
  }
  if (kind === 'root_in_set') {
    const vlans = splitList(form.vlans).map(Number);
    if (vlans.some((v) => !Number.isInteger(v))) return { ok: false, problem: 'VLANs: type VLAN numbers separated by commas' };
    params.vlans = vlans;
  }
  if (kind === 'linked_to') {
    const n = wholeNumber(form.min_links, 'Links needed');
    if (!n.ok) return n;
    params.min_links = n.value;
  }
  if (hasProtocol(kind)) params.protocol = form.protocol;
  if (kind === 'routing_neighbors') {
    const n = wholeNumber(form.min_neighbors, 'Neighbors needed');
    if (!n.ok) return n;
    params.min_neighbors = n.value;
  }
  if (kind === 'route_path') {
    params.network = form.network.trim();
    const backup = draftToSelection(form.backup);
    if ('problem' in backup) return { ok: false, problem: `Backup path through: ${backup.problem}` };
    params.backup_via = backup.selection;
  }
  if (kind === 'default_route') params.learned = form.learned;
  if (kind === 'pair_alike') params.compare = PAIR_COMPARE.map((c) => c.value).filter((c) => form.compare.includes(c));
  if (isTrafficKind(kind)) {
    params.protocol = form.traffic_protocol;
    const hasPort = form.traffic_protocol === 'tcp' || form.traffic_protocol === 'udp';
    if (hasPort && form.port.trim()) {
      const port = wholeNumber(form.port, 'Port');
      if (!port.ok) return port;
      params.port = port.value;
    } else {
      params.port = null;
    }
    params.from_zone = form.from_zone.trim();
    params.to_zone = form.to_zone.trim();
    params.from_networks = splitList(form.from_networks);
    params.to_networks = splitList(form.to_networks);
  }
  return { ok: true, value: params };
}

/** What the form compares and on which devices, or what is still missing (for the preview and the save). */
export function questionFromForm(form: DesignCheckForm): Built<DesignQuestion> {
  const kind = designKind(form.kind);
  const first = draftToSelection(form.selection);
  if ('problem' in first || first.selection === null) {
    return { ok: false, problem: `${kind?.first ?? 'Devices'}: ${'problem' in first ? first.problem : 'choose the devices'}` };
  }
  let second: DesignSelection | null = null;
  if (kind?.second !== undefined) {
    const chosen = draftToSelection(form.second);
    if ('problem' in chosen || chosen.selection === null) {
      return { ok: false, problem: `${kind.second}: ${'problem' in chosen ? chosen.problem : 'choose the devices'}` };
    }
    second = chosen.selection;
  }
  const params = paramsFromForm(form);
  if (!params.ok) return params;
  return { ok: true, value: { kind: form.kind, params: params.value, selection: first.selection, second_selection: second } };
}

/** The whole check of the form, as `POST /api/monitoring/design-checks` takes it. */
export function bodyFromDesignCheckForm(form: DesignCheckForm): Built<DesignCheckBody> {
  const question = questionFromForm(form);
  if (!question.ok) return question;
  const interval = wholeNumber(form.interval_minutes, 'Run every');
  if (!interval.ok) return interval;
  const age = wholeNumber(form.max_age_hours, 'Oldest reading accepted');
  if (!age.ok) return age;
  return {
    ok: true,
    value: {
      name: form.name.trim(),
      description: form.description.trim(),
      enabled: form.enabled,
      ...question.value,
      max_age_hours: age.value,
      severity: form.severity,
      interval_minutes: interval.value,
      alert_not_read: form.alert_not_read,
    },
  };
}

/**
 * The change an edit sends: only the fields the user changed, with the
 * revision of the check they were changed from. A field is compared with
 * what the unchanged form would send, not with the stored check, so a
 * selection this form cannot show in full is never sent back altered.
 */
export function changeFromDesignCheckForm(check: DesignCheck, form: DesignCheckForm): Built<DesignCheckChange> {
  const now = bodyFromDesignCheckForm(form);
  if (!now.ok) return now;
  const before = bodyFromDesignCheckForm(formFromDesignCheck(check));
  const change: Record<string, unknown> = { revision: check.revision };
  for (const [key, value] of Object.entries(now.value)) {
    const was = before.ok ? (before.value as unknown as Record<string, unknown>)[key] : undefined;
    if (!before.ok || JSON.stringify(was) !== JSON.stringify(value)) change[key] = value;
  }
  return { ok: true, value: change as DesignCheckChange };
}

/** A stable text of a question, for the preview's query key. */
export function questionKey(question: DesignQuestion): string {
  return JSON.stringify(question);
}

// ── The list ─────────────────────────────────────────────────────────────────

/** When a check runs, in words. */
export function designCheckRuns(check: Pick<DesignCheck, 'interval_minutes'>): string {
  return check.interval_minutes > 0 ? `Every ${check.interval_minutes} min` : 'Only by hand';
}

const plural = (n: number, one: string) => `${n} ${one}${n === 1 ? '' : 's'}`;

/** How many devices a check covers now, in words. */
export function coveredDevices(check: Pick<DesignCheck, 'kind' | 'device_count' | 'second_device_count' | 'selection_deleted'>): string {
  if (check.selection_deleted) return 'Selection deleted';
  const second = check.second_device_count;
  return second === null ? plural(check.device_count, 'device') : `${plural(check.device_count, 'device')}, ${second} in the second selection`;
}

/** The state of a check: what the list shows instead of counts when there are none. */
export function designCheckState(check: DesignCheck): { label: string; tone: Tone } | null {
  if (!check.enabled) return { label: 'Switched off', tone: 'neutral' };
  if (check.selection_deleted) return { label: 'Selection deleted', tone: 'warning' };
  if (check.evaluated === false) return { label: 'Not evaluated yet', tone: 'neutral' };
  if (!check.last_run_at) return { label: 'Not run yet', tone: 'neutral' };
  return null;
}

// ── Results ──────────────────────────────────────────────────────────────────

export const DESIGN_RESULTS: Record<DesignResult, { label: string; tone: Tone }> = {
  fail: { label: 'Fail', tone: 'danger' },
  not_read: { label: 'Not read', tone: 'warning' },
  excepted: { label: 'Excepted', tone: 'info' },
  pass: { label: 'Pass', tone: 'success' },
};

/** The order results and counts are shown in: what needs a look first. */
export const RESULT_ORDER: readonly DesignResult[] = ['fail', 'not_read', 'excepted', 'pass'];

export function shownCounts(counts: DesignCounts | undefined): [DesignResult, number][] {
  return RESULT_ORDER.map((r): [DesignResult, number] => [r, counts?.[r] ?? 0]).filter(([, n]) => n > 0);
}

const VALUE_LABELS: Record<string, string> = {
  speed_mbps: 'Speed (Mb/s)',
  duplex: 'Duplex',
  mtu: 'MTU',
  native_vlan: 'Native VLAN',
  local_as: 'Own AS',
  remote_as: 'AS expected',
  next_hops: 'Next hops',
};

function humanize(key: string): string {
  const text = key.replace(/_/g, ' ');
  return VALUE_LABELS[key] ?? text.charAt(0).toUpperCase() + text.slice(1);
}

function scalarText(value: unknown): string {
  if (value === null || value === undefined || value === '') return 'not read';
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (Array.isArray(value)) return value.length === 0 ? 'none' : value.map(scalarText).join(', ');
  if (typeof value === 'object') {
    return Object.entries(value as Record<string, unknown>).map(([k, v]) => `${humanize(k).toLowerCase()} ${scalarText(v)}`).join(', ');
  }
  return String(value);
}

/** What was read on one device of a result, one line per value; empty when nothing was read. */
export function endValueLines(value: unknown): string[] {
  if (value === null || value === undefined || value === '') return [];
  if (typeof value === 'object' && !Array.isArray(value)) {
    return Object.entries(value as Record<string, unknown>).map(([k, v]) => `${humanize(k)}: ${scalarText(v)}`);
  }
  return [scalarText(value)];
}

const endName = (end: DesignEnd) => end.device || `Device ${end.host_id}`;

/** What a result is about: its devices, with the port where it names one. */
export function subjectTitle(result: Pick<DesignCheckResult, 'ends' | 'subject_key' | 'path'>): string {
  if (result.ends.length > 0) {
    return result.ends.map((end) => (end.port ? `${endName(end)} ${end.port}` : endName(end))).join(result.ends.length === 2 ? ' ↔ ' : ', ');
  }
  return result.subject_key;
}

/** The names of devices by id, as the results of a check give them. */
export function deviceNames(results: readonly Pick<DesignCheckResult, 'ends' | 'path' | 'reply_path'>[]): Map<number, string> {
  const names = new Map<number, string>();
  for (const result of results) {
    for (const end of result.ends) if (end.host_id > 0 && end.device) names.set(end.host_id, end.device);
    for (const hop of [...result.path, ...result.reply_path]) if (hop.host_id > 0 && hop.device) names.set(hop.host_id, hop.device);
  }
  return names;
}

/** Whether a failure can be accepted by an exception: it names the difference. */
export function canExcept(result: Pick<DesignCheckResult, 'result' | 'difference_key'>): boolean {
  return result.result === 'fail' && result.difference_key !== '';
}

export const EXCEPTION_MAX_DAYS = 365;
const DAY_MS = 86_400_000;

/** A date `days` ahead of `now`, as an `<input type="date">` holds it. */
export function dateAhead(days: number, now: number = Date.now()): string {
  return new Date(now + days * DAY_MS).toISOString().slice(0, 10);
}

/** The end of the day typed, in UTC, as the API takes an exception's end. */
export function exceptionEnd(date: string): string {
  return `${date}T23:59:59Z`;
}

// ── Suggestions ──────────────────────────────────────────────────────────────

/** The devices a suggestion covers, in words. */
export function suggestionDevices(suggestion: Pick<DesignSuggestion, 'devices' | 'second_devices'>): string {
  return suggestion.second_devices ? `${suggestion.devices}, with ${suggestion.second_devices}` : suggestion.devices;
}

/** What accepting or rejecting answered, in sentences: what was done, then what was skipped and why. */
export function decisionSummary(
  done: readonly { key: string; name: string }[],
  skipped: SuggestionsAccepted['skipped'],
  suggestions: readonly Pick<DesignSuggestion, 'key' | 'name'>[],
  verb: 'Added' | 'Rejected',
): string[] {
  const lines: string[] = [];
  if (done.length > 0) {
    lines.push(`${verb} ${plural(done.length, verb === 'Added' ? 'check' : 'suggestion')}: ${done.map((d) => d.name).join(', ')}.`);
  }
  for (const skip of skipped) {
    const name = suggestions.find((s) => s.key === skip.key)?.name ?? 'A suggestion';
    lines.push(`${name} was skipped: ${skip.reason}`);
  }
  return lines;
}

/**
 * Accept the suggestions chosen, in the order they are listed, and say what
 * happened. Nothing is sent when none is chosen.
 */
export async function acceptChosen(
  chosen: ReadonlySet<string>,
  suggestions: readonly Pick<DesignSuggestion, 'key' | 'name'>[],
  accept: (keys: string[]) => Promise<SuggestionsAccepted>,
): Promise<string[]> {
  const keys = suggestions.filter((s) => chosen.has(s.key)).map((s) => s.key);
  if (keys.length === 0) return [];
  const answer = await accept(keys);
  return decisionSummary(answer.accepted, answer.skipped, suggestions, 'Added');
}
