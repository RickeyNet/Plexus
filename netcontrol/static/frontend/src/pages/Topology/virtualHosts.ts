// Virtualization hosts on the map: what a host's node says of the machines
// and networks on it, how certain a link to a switch port is, and the address
// a virtual machine's name stands for in Path Mode.

import type { TopologyEdge, TopologyNode, TopologyVirtualMachine } from '@/api/topology';

/** The words for how certain a link between a host and a switch port is; null for a link that is not graded. */
export function linkCertaintyLabel(edge: Pick<TopologyEdge, 'certainty'>): string | null {
  if (edge.certainty === 'certain') return 'Certain';
  if (edge.certainty === 'uncertain') return 'Not certain';
  return null;
}

/** One machine in a sentence part: its state, then the addresses its guest reports. */
export function machineDetail(machine: TopologyVirtualMachine): string {
  return [machine.state, ...machine.addresses].filter(Boolean).join(' · ');
}

/** A network of a host with the adapters it goes out on. */
export function networkDetail(network: { kind: string; uplinks: string[] }): string {
  return network.uplinks.length ? `${network.kind}, uplinks ${network.uplinks.join(', ')}` : network.kind;
}

/**
 * The address to trace for the name of a virtual machine typed in Path Mode:
 * the first IPv4 address its guest reports, else its first address. Null when
 * no machine on the map has the name (any case), when several have it, or when
 * the one that has it reports no address: the text is then taken as typed.
 */
export function virtualMachineAddress(text: string, nodes: Iterable<TopologyNode>): string | null {
  const wanted = text.trim().toLowerCase();
  if (!wanted) return null;
  const found: TopologyVirtualMachine[] = [];
  for (const node of nodes) {
    for (const machine of node.virtualization?.machines ?? []) {
      if (machine.name.toLowerCase() === wanted) found.push(machine);
    }
  }
  if (found.length !== 1) return null;
  const [machine] = found;
  return machine.addresses.find((a) => !a.includes(':')) ?? machine.addresses[0] ?? null;
}
