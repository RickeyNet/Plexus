import { describe, expect, it } from 'vitest';

import type { TopologyNode } from '@/api/topology';

import { linkCertaintyLabel, machineDetail, networkDetail, virtualMachineAddress } from './virtualHosts';

function host(id: string, machines: { name: string; state: string; addresses: string[] }[]): TopologyNode {
  return {
    id,
    label: id,
    in_inventory: false,
    virtualization: {
      key: id,
      provider: 'vsphere',
      provider_name: 'VMware vSphere',
      source: 'vcenter-east',
      host: id,
      adapters: null,
      networks: null,
      machines,
    },
  };
}

describe('virtual hosts on the map', () => {
  it('words how certain a link is, and nothing for a link that is not graded', () => {
    expect(linkCertaintyLabel({ certainty: 'certain' })).toBe('Certain');
    expect(linkCertaintyLabel({ certainty: 'uncertain' })).toBe('Not certain');
    expect(linkCertaintyLabel({})).toBeNull();
  });

  it('describes a machine and a network', () => {
    expect(machineDetail({ name: 'web-01', state: 'running', addresses: ['192.0.2.21', '2001:db8:10::21'] })).toBe(
      'running · 192.0.2.21 · 2001:db8:10::21',
    );
    expect(machineDetail({ name: 'lab-01', state: 'off', addresses: [] })).toBe('off');
    expect(networkDetail({ kind: 'virtual switch', uplinks: ['vmnic0', 'vmnic1'] })).toBe('virtual switch, uplinks vmnic0, vmnic1');
    expect(networkDetail({ kind: 'distributed switch', uplinks: [] })).toBe('distributed switch');
  });

  it('takes the name of one virtual machine for the address its guest reports', () => {
    const nodes = [
      host('esx-01', [
        { name: 'Web-01', state: 'running', addresses: ['2001:db8:10::21', '192.0.2.21'] },
        { name: 'off-01', state: 'off', addresses: [] },
      ]),
      host('esx-02', [{ name: 'db-01', state: 'running', addresses: ['192.0.2.22'] }]),
      { id: 4, label: 'access-sw1', in_inventory: true },
    ];
    expect(virtualMachineAddress(' web-01 ', nodes)).toBe('192.0.2.21');
    expect(virtualMachineAddress('db-01', nodes)).toBe('192.0.2.22');
    // No address, no such machine, or a name two machines carry: the text stays as typed.
    expect(virtualMachineAddress('off-01', nodes)).toBeNull();
    expect(virtualMachineAddress('mail-01', nodes)).toBeNull();
    expect(virtualMachineAddress('db-01', [...nodes, host('esx-03', [{ name: 'DB-01', state: 'running', addresses: ['192.0.2.99'] }])])).toBeNull();
  });
});
