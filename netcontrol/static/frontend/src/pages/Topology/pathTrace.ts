import type {
  PathDestinationApp,
  PathDirection,
  PathHop,
  PathInterface,
  PathItem,
PathItemRule,
  PathItemStage,
  PathPorts,
  PathTraceQuery,
  PathVerdict,
  ReachabilityStatus,
} from '@/api/meraki';
import { formatBpsValue } from '@/lib/chartFormat';
import { formatBackendDateTime } from '@/lib/datetime';
import { asUserText } from '@/lib/sourceUser';

import { pickNodes, type PathPick, type PickLeg, type TrafficFilter } from './paths';

// Path trace: what the server finds when it walks a Path Mode leg between two
// subnets or addresses (or from one to an internet application or domain) hop
// by hop, through each device's routes, policies, ACLs, security groups and
// NAT, for the request and for the replies (`GET /api/topology/path`). These
// helpers turn picks into the query and the result into text, marks and map
// highlights; PathTrace.tsx draws them.

type NodeId = number | string;

/**
 * The trace of a leg from `from` to `to`, or null unless the source is a
 * subnet or address (one in no collected subnet included) and the destination
 * a subnet, an address or an internet application: a device or site pick has
 * no address to trace. An internet
 * application is always the destination, whichever end it was picked as.
 * `sourceUser` names the user the flow is from (`source_user`); blank for none.
 */
export function pathTraceQuery(
  from: PathPick,
  to: PathPick,
  traffic: TrafficFilter,
  sourceUser = '',
): PathTraceQuery | null {
  const [source, destination] = from.app ? [to, from] : [from, to];
  const sourceAddress = source.address ?? source.subnet?.cidr;
  if (sourceAddress === undefined) return null;
  const user = sourceUser.trim();
  const ends = { source: sourceAddress, source_node: source.node, ...(user ? { source_user: user } : {}) };
  const flow = { protocol: traffic.protocol, port: traffic.port };
  if (destination.app) return { ...ends, destination_app: destination.app, ...flow };
  const destinationAddress = destination.address ?? destination.subnet?.cidr;
  if (destinationAddress === undefined) return null;
  return {
    ...ends,
    destination: destinationAddress,
    destination_node: destination.node,
    ...flow,
  };
}

/**
 * The same traffic as a new connection from the destination to the source;
 * null for a trace to an internet application, which is only ever a destination.
 * The user, who the original flow is from, is not the destination's: the
 * reverse is traced with no user.
 */
export function reverseTraceQuery(query: PathTraceQuery): PathTraceQuery | null {
  if (query.destination_app !== undefined || query.destination === undefined) return null;
  return {
    source: query.destination,
    destination: query.source,
    source_node: query.destination_node,
    destination_node: query.source_node,
    protocol: query.protocol,
    port: query.port,
    ...(query.as_of ? { as_of: query.as_of } : {}),
  };
}

export interface TraceHighlight {
  nodeIds: Set<NodeId>;
  edgeIds: Set<NodeId>;
}

/** The devices and links a traced direction passes, for the map. */
export function traceHighlight(direction: PathDirection | null | undefined): TraceHighlight {
  const nodeIds = new Set<NodeId>();
  const edgeIds = new Set<NodeId>();
  for (const hop of direction?.hops ?? []) {
    if (hop.node !== null && hop.node !== undefined) nodeIds.add(hop.node);
    if (hop.edge !== null && hop.edge !== undefined) edgeIds.add(hop.edge);
  }
  return { nodeIds, edgeIds };
}

/** Key of a leg among the legs of a path. */
export function legKey(leg: Pick<PickLeg, 'from' | 'to'>): string {
  return `${leg.from.key}|${leg.to.key}`;
}

/**
 * What the map highlights for a path: every pick, then per leg the hops of
 * its trace when it has some, else the path drawn over the links.
 */
export function mergeHighlights(
  picks: PathPick[],
  legs: PickLeg[],
  traces: Readonly<Record<string, TraceHighlight | null | undefined>>,
): TraceHighlight {
  const nodeIds = new Set<NodeId>(pickNodes(picks));
  const edgeIds = new Set<NodeId>();
  for (const leg of legs) {
    const trace = traces[legKey(leg)];
    if (trace && trace.nodeIds.size) {
      for (const id of trace.nodeIds) nodeIds.add(id);
      for (const id of trace.edgeIds) edgeIds.add(id);
      continue;
    }
    for (const id of leg.path ?? []) nodeIds.add(id);
    for (const id of leg.edgeIds) edgeIds.add(id);
  }
  return { nodeIds, edgeIds };
}

const STAGES: Record<PathItemStage, string> = {
  policy: 'Policy',
  acl: 'ACL',
  security_group: 'Security group',
  nat: 'NAT',
  route: 'Route',
  link: 'Link',
  note: 'Note',
};

/** Name of the kind of step an item is. */
export function stageLabel(stage: PathItemStage | string): string {
  return STAGES[stage as PathItemStage] ?? stage;
}

const SUCCESS = 'var(--success)';
const DANGER = 'var(--danger)';
const WARNING = 'var(--warning)';
const MUTED = 'var(--text-muted)';

const MARKS: Record<ReachabilityStatus, { mark: string; color: string }> = {
  ok: { mark: '✓', color: SUCCESS },
  blocked: { mark: '✕', color: DANGER },
  partial: { mark: '◐', color: WARNING },
  unknown: { mark: '?', color: WARNING },
  info: { mark: 'i', color: MUTED },
};

/** The mark and colour of an item or hop status. */
export function statusMark(status: ReachabilityStatus | string): { mark: string; color: string } {
  return MARKS[status as ReachabilityStatus] ?? MARKS.unknown;
}

const VERDICTS: Record<PathVerdict, { label: string; color: string }> = {
  allowed: { label: 'Allowed', color: SUCCESS },
  blocked: { label: 'Blocked', color: DANGER },
  unreachable: { label: 'No path', color: DANGER },
  partial: { label: 'Allowed in part', color: WARNING },
  unknown: { label: 'Check incomplete', color: WARNING },
};

/** The words and colour of a verdict. */
export function verdictLabel(verdict: PathVerdict | string): { label: string; color: string } {
  return VERDICTS[verdict as PathVerdict] ?? VERDICTS.unknown;
}

/** The name of a hop: its label, else Internet for the Internet pseudo hop, else its node id. */
function hopName(hop: PathHop): string {
  return hop.label || (hop.node === null ? 'Internet' : String(hop.node));
}

/** A hop as a numbered line: `3. Hub 01 MX · Hub 01 · in AutoVPN from Branch 01 → out VLAN 20`. */
export function hopTitle(hop: PathHop, index: number): string {
  const parts = [hopName(hop)];
  if (hop.site && hop.site !== hop.label) parts.push(hop.site);
  const ports = [hop.in ? `in ${hop.in}` : '', hop.out ? `out ${hop.out}` : ''].filter(Boolean).join(' → ');
  if (ports) parts.push(ports);
  return `${index + 1}. ${parts.join(' · ')}`;
}

/**
 * The hops of a traced direction on one line, each not ok with its mark:
 * `Branch 01 MX → Hub 01 MX → Hub 02 MX ✕ (3 hops)`. The count is the
 * number of devices listed (the numbered hops below it), not the links between
 * them. Null when there are no hops.
 */
export function traceRoute(direction: PathDirection | null | undefined): string | null {
  const hops = direction?.hops ?? [];
  if (!hops.length) return null;
  const names = hops.map((hop) => (hop.status === 'ok' ? hopName(hop) : `${hopName(hop)} ${statusMark(hop.status).mark}`));
  return `${names.join(' → ')} (${hops.length} hop${hops.length !== 1 ? 's' : ''})`;
}

/**
 * The hops of a traced direction as a plain way: `Branch 01 MX → Hub 01 MX`,
 * with no marks and no count, for a sentence that compares two directions.
 * Empty when there are no hops.
 */
export function traceWay(direction: PathDirection | null | undefined): string {
  return (direction?.hops ?? []).map(hopName).join(' → ');
}

/**
 * Where an item looked: the rule set, table or gateway. The rule that matched
 * is not repeated here, since an item's text names it (`Rule 2 (...): denies it`).
 */
export function itemWhere(item: PathItem): string {
  return item.where;
}

const RULE_APPLIES: Record<PathItemRule['applies'], string> = {
  all: 'all of this traffic',
  part: 'part of this traffic',
  other_traffic: 'other traffic only',
};

/** One of an item's other matching rules: the rule, what it does and to how much of the traced traffic. */
export function itemRuleText(rule: PathItemRule): string {
  return `${rule.rule} · ${rule.action} · ${RULE_APPLIES[rule.applies]}${rule.note ? `. ${rule.note}` : ''}`;
}

/** Errors or drops of both directions together, per second; null when neither was measured. */
function perSecond(inbound: number | null, outbound: number | null): number | null {
  return inbound === null && outbound === null ? null : (inbound ?? 0) + (outbound ?? 0);
}

export interface InterfaceLine {
  text: string;
  warn: boolean;
}

/**
 * The interfaces a flow crosses at a hop: a line for each measured one, then
 * the others together: `not measured: in Vlan10, out Gi1/0/2`.
 */
export function interfaceLines(states: PathInterface[] | undefined): InterfaceLine[] {
  const all = states ?? [];
  const lines = all.filter((s) => s.measured).map(interfaceLine);
  const rest = all.filter((s) => !s.measured).map((s) => `${s.direction} ${s.name}`);
  return rest.length ? [...lines, { text: `not measured: ${rest.join(', ')}`, warn: false }] : lines;
}

/**
 * The state of a measured interface: `out Vlan11: 10% used (in 100 Mbps, out
 * 2 Mbps) · errors 5/s · drops none · read 1 Jan 2026, 00:00`. `warn` when
 * it drops or errors, or is at least 80% used.
 */
function interfaceLine(state: PathInterface): InterfaceLine {
  const name = `${state.direction} ${state.name}`;
  const errors = perSecond(state.in_errors_per_sec, state.out_errors_per_sec);
  const drops = perSecond(state.in_drops_per_sec, state.out_drops_per_sec);
  const rate = (word: string, value: number | null) =>
    value === null ? `${word} not measured` : `${word} ${value === 0 ? 'none' : value < 0.01 ? 'under 0.01/s' : `${+value.toFixed(2)}/s`}`;
  const parts = [
    state.utilization_pct === null
      ? 'utilization not measured'
      : `${state.utilization_pct}% used (in ${formatBpsValue(state.in_bps ?? 0)}, out ${formatBpsValue(state.out_bps ?? 0)})`,
    rate('errors', errors),
    rate('drops', drops),
  ];
  if (state.polled_at) parts.push(`read ${formatBackendDateTime(state.polled_at)}`);
  return { text: `${name}: ${parts.join(' · ')}`, warn: !!errors || !!drops || (state.utilization_pct ?? 0) >= 80 };
}

const PORT_STATUSES: [keyof Omit<PathPorts, 'text'>, string][] = [
  ['allowed', 'allowed'],
  ['partial', 'in part'],
  ['unknown', 'not decided'],
];

/** `tcp 80, 443 · udp 53 · icmp`: the protocols of one status, icmp without ports. */
function protocolsText(ports: Partial<Record<string, string>>): string {
  return Object.entries(ports)
    .filter(([, value]) => value)
    .map(([protocol, value]) => (protocol === 'icmp' ? 'icmp' : `${protocol} ${value}`))
    .join(' · ');
}

/**
 * The ports a rule set, a direction or the whole trace lets through, on one
 * line: `allowed tcp 80, 443 · udp 53 · icmp; in part tcp 8000-8080; not
 * decided udp 1-1023`. The server's own sentence when it sent one, else the
 * same built from the lists. Null without a set.
 */
export function portsText(ports: PathPorts | null | undefined): string | null {
  if (!ports) return null;
  if (ports.text) return ports.text;
  const parts = PORT_STATUSES.map(([key, word]) => [word, protocolsText(ports[key] ?? {})]).filter(
    ([word, text]) => text || word === 'allowed',
  );
  return parts.map(([word, text]) => `${word} ${text || 'none'}`).join('; ');
}

/** What a trace runs to: the destination address, or the internet application. */
export function traceDestination(query: PathTraceQuery): string {
  return query.destination_app ?? query.destination ?? '';
}

/** `192.0.2.5 → 198.51.100.5`, `192.0.2.5 → YouTube`, or `192.0.2.5 → 198.51.100.5 as user alice@example.com` */
export function traceEnds(query: PathTraceQuery): string {
  return `${query.source} → ${traceDestination(query)}${asUserText(query.source_user)}`;
}

/**
 * The internet application a trace ran to, on one line:
 * `YouTube · youtube.com at 203.0.113.10 · categories: Video streaming`, or
 * `... · address not known` when no address was found for it.
 */
export function destinationAppText(app: PathDestinationApp): string {
  const parts = [app.name];
  const at = app.address ? `at ${app.address}` : 'address not known';
  parts.push(app.domain && app.domain !== app.name ? `${app.domain} ${at}` : at);
  if (app.categories.length) parts.push(`categories: ${app.categories.join(', ')}`);
  return parts.join(' · ');
}

/**
 * Why a leg with a subnet, an address or an internet application at one end
 * is not traced: the other end was picked as a device or site, or both ends
 * are internet applications. Null when the leg is traced or has neither.
 */
export function uncheckedTraceNote(from: PathPick, to: PathPick): string | null {
  if (from.app && to.app) {
    return 'Two applications or domains are not traced to each other: each is traced from a subnet or IP address.';
  }
  // Both subnets: traced. Both devices: there is no address to trace.
  const devices = [from, to].filter((p) => !p.subnet && !p.address && !p.app);
  if (devices.length !== 1) return null;
  const app = [from, to].find((p) => p.app)?.app;
  return app
    ? `${app} is traced from a subnet or IP address: add ${devices[0].label} with the subnet box instead (one of its subnets, or an IP address).`
    : 'Routes, policies and NAT are checked only between two subnets or IP addresses: ' +
        `add ${devices[0].label} with the subnet box instead (one of its subnets, or an IP address).`;
}
