// Path Mode and its URL (lib/tracePath.ts): the ends a URL names turned into
// picks on the map, and the open trace turned back into its URL.

import type { MerakiSubnet } from '@/api/meraki';
import type { TopologyNode } from '@/api/topology';
import type { TraceUrl } from '@/lib/tracePath';

import {
  addressPick,
  appPick,
  findNamedHosts,
  findSubnets,
  hostAddress,
  isAddress,
  subnetOptionLabel,
  subnetPick,
  type NodeId,
  type PathPick,
  type TrafficFilter,
} from './paths';

/** What the map knows when a trace is opened from its URL. */
export interface TraceMap {
  subnets: MerakiSubnet[];
  /** The map node of each subnet, by `subnetOptionLabel`. */
  owners: ReadonlyMap<string, NodeId>;
  nodes: TopologyNode[];
}

/** Path Mode as a trace's URL opens it. */
export interface OpenedTrace {
  picks: PathPick[];
  /** The key of a destination picked with no source yet: the next pick goes before it. */
  lastKey: string;
  /** The end several places have, to choose in "is at": its text and the places. */
  input: string;
  choices: MerakiSubnet[];
  /** The end to look up once `input` is chosen. */
  next: string;
  note: string;
}

type End = { pick: PathPick } | { choices: MerakiSubnet[] };

/**
 * An end by the collected subnet that holds it, else the DNS name of a
 * collected host, else the one map device with that address, else the bare
 * address; another name is an internet destination (null as a source).
 */
function findEnd(text: string, map: TraceMap, destination: boolean): End | null {
  const inSubnets = findSubnets(text, map.subnets);
  const found = inSubnets.length ? inSubnets : findNamedHosts(text, map.subnets);
  if (found.length > 1) return { choices: found };
  const owner = found.length ? map.owners.get(subnetOptionLabel(found[0])) : undefined;
  if (owner !== undefined) return { pick: subnetPick(found[0], owner, text) };
  if (isAddress(text)) {
    const devices = map.nodes.filter((n) => n.ip === text);
    return { pick: addressPick(text, devices.length === 1 ? devices[0] : undefined) };
  }
  return destination ? { pick: appPick(text) } : null;
}

/** Path Mode opened on the trace `url` names. */
export function openTrace(url: TraceUrl, map: TraceMap): OpenedTrace {
  const opened: OpenedTrace = { picks: [], lastKey: '', input: '', choices: [], next: '', note: '' };
  const src = url.src ? findEnd(url.src, map, false) : null;
  const dst = url.dst ? findEnd(url.dst, map, true) : null;
  const srcPick = src && 'pick' in src ? src.pick : null;
  const dstPick = dst && 'pick' in dst ? dst.pick : null;

  if (srcPick) opened.picks.push(srcPick);
  if (dstPick && dstPick.key !== srcPick?.key) opened.picks.push(dstPick);
  if (dstPick && !srcPick) opened.lastKey = dstPick.key;

  const open = src && 'choices' in src ? { text: url.src, choices: src.choices } : dst && 'choices' in dst ? { text: url.dst, choices: dst.choices } : null;
  if (open) {
    opened.input = open.text;
    opened.choices = open.choices;
    if (open.text === url.src && dst && 'choices' in dst) opened.next = url.dst;
    opened.note = `${open.text} is at ${open.choices.length} places: pick the one you mean in "is at".`;
  }
  if (url.src && !src) {
    opened.note = `No collected host has the name ${url.src}: add the address the traffic comes from.`;
  } else if (!url.src && !open) {
    opened.note = `Add the subnet or address the traffic to ${url.dst} comes from.`;
  } else if (!url.dst && !open) {
    opened.note = `Add the subnet, address or name the traffic from ${url.src} goes to.`;
  } else if (srcPick && srcPick.key === dstPick?.key) {
    opened.note = `Both ends of the trace are ${url.src}: add another destination.`;
  }
  return opened;
}

/** An end as the URL has it; null for a device or site pick, which names no address. */
function endText(pick: PathPick): string | null {
  return pick.app ?? pick.address ?? (pick.subnet ? hostAddress(pick.subnet) : null);
}

/**
 * The URL of the trace open in Path Mode, or null when it has none: more than
 * two picks, or one that is a device or site. `lastKey` as in `OpenedTrace`;
 * invalid traffic (null) is left out.
 */
export function traceUrlOf(picks: PathPick[], traffic: TrafficFilter | null, lastKey: string): TraceUrl | null {
  if (!picks.length || picks.length > 2) return null;
  const ends = picks.map(endText);
  if (ends.includes(null) || picks.every((p) => p.app) && picks.length === 2) return null;
  const text = traffic?.protocol ? `${traffic.protocol}${traffic.port === undefined ? '' : `/${traffic.port}`}` : '';
  const [first, second = ''] = ends as string[];
  // An internet application is the destination whichever end it was picked as.
  const backwards = picks[0].app !== undefined || (picks.length === 1 && picks[0].key === lastKey);
  return backwards ? { src: second, dst: first, traffic: text } : { src: first, dst: second, traffic: text };
}
