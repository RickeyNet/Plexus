// Tests of the Virtualization tabs' health, rendered without a DOM at
// desktop and at phone width: a healthy record, a degraded one with an open
// alert, and one typed by hand (no source reports it), as a virtual machine,
// a cluster, a host and a datastore, with the links to the history page,
// the inventory device and the map.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { Cluster, ClusterDetail, VirtualMachine, VirtualMachineDetail, VirtualizationHealth, VirtualizationHealthMap } from '@/api/virtualization';

import { ClustersTab } from './ClustersTab';
import { MonitoredTab } from './MonitoredTab';
import { VirtualMachinesTab, VmDetailPanel } from './VirtualMachinesTab';

const state = vi.hoisted(() => ({
  phone: false,
  role: 'admin',
  health: undefined as unknown,
  clusters: [] as unknown[],
  cluster: undefined as unknown,
  vms: [] as unknown[],
  vm: undefined as unknown,
}));

vi.mock('@/lib/useMediaQuery', () => ({ useMediaQuery: () => state.phone }));
vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: { role: state.role } }),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ alert: vi.fn(), confirm: vi.fn() }),
}));
vi.mock('@/components/ChangelogPanel', () => ({ ChangelogPanel: () => null }));
vi.mock('@/components/ObjectDataPanel', () => ({ ObjectDataPanel: () => null }));
vi.mock('./VirtualizationModals', () => ({
  AddClusterHostModal: () => null,
  ClusterModal: () => null,
  VmInterfaceModal: () => null,
  VmModal: () => null,
}));
vi.mock('@/api/virtualization', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/api/virtualization')>();
  const loaded = (data: unknown) => ({ data, error: null, isError: false, isPending: false, isFetching: false, refetch: vi.fn() });
  const idle = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false });
  return {
    ...real,
    useVirtualizationHealth: () => loaded(state.health),
    useClusters: () => loaded(state.clusters),
    useCluster: () => loaded(state.cluster),
    useVirtualMachines: () => loaded(state.vms),
    useVirtualMachine: () => loaded(state.vm),
    useDeleteCluster: idle,
    useRemoveClusterHost: idle,
    useDeleteVirtualMachine: idle,
    useDeleteVmInterface: idle,
    useSyncCloudVms: idle,
  };
});

const STAMPS = { created_by: 'admin', created_at: '2026-12-01 10:00:00', updated_by: 'admin', updated_at: '2026-12-01 10:00:00' };

function health(over: Partial<VirtualizationHealth>): VirtualizationHealth {
  return {
    entity: 'vsphere:7:device:host-10',
    provider: 'vsphere',
    source: 'vc-lab',
    kind: 'host',
    name: 'esx-01.example.com',
    state: 'up',
    raw_status: 'connected',
    state_since: '2026-12-01 10:00:00',
    last_seen: '2026-12-02 10:00:00',
    host_id: null,
    cluster: '',
    host: '',
    cluster_id: null,
    sampled_at: '2026-12-02 10:00:00',
    load: {},
    alerts: 0,
    alert_severity: '',
    ...over,
  };
}

function vm(over: Partial<VirtualMachine>): VirtualMachine {
  return {
    ...STAMPS,
    id: 1,
    name: 'web-01',
    cluster_id: 1,
    cluster_name: 'cl-east',
    current_host: null,
    cluster_type_id: 1,
    cluster_type_name: 'VMware vSphere',
    cluster_group_id: null,
    cluster_group_name: null,
    site_id: null,
    site_name: null,
    status: 'active',
    role_id: null,
    role_name: null,
    role_color: null,
    tenant_id: null,
    tenant_name: null,
    platform: '',
    vcpus: 2,
    memory_mb: 4096,
    disk_gb: 40,
    primary_ip4: '192.0.2.10',
    primary_ip6: '',
    cloud_resource_id: null,
    cloud_account_id: null,
    cloud_resource_uid: '',
    cloud_provider: null,
    cloud_resource_type: null,
    cloud_resource_name: null,
    cloud_account_name: null,
    origin: 'discovered',
    description: '',
    comments: '',
    interface_count: 0,
    ...over,
  };
}

function cluster(over: Partial<Cluster>): Cluster {
  return {
    ...STAMPS,
    id: 1,
    name: 'cl-east',
    cluster_type_id: 1,
    cluster_type_name: 'VMware vSphere',
    cluster_group_id: null,
    cluster_group_name: null,
    site_id: null,
    site_name: null,
    tenant_id: null,
    tenant_name: null,
    description: '',
    comments: '',
    origin: 'discovered',
    cloud_key: '',
    host_count: 1,
    vm_count: 2,
    ...over,
  };
}

const HEALTHY_VM = vm({ id: 1, name: 'web-01', current_host: 'esx-01.example.com' });
const DEGRADED_VM = vm({ id: 2, name: 'db-01' });
const TYPED_VM = vm({ id: 3, name: 'lab-typed', origin: 'manual', cluster_id: 3, cluster_name: 'cl-typed' });

const HEALTHY_CLUSTER = cluster({ id: 1, name: 'cl-east' });
const DEGRADED_CLUSTER = cluster({ id: 2, name: 'cl-west' });
const TYPED_CLUSTER = cluster({ id: 3, name: 'cl-typed', origin: 'manual', cluster_type_name: 'Proxmox' });

const HEALTHY_HOST = health({
  entity: 'vsphere:7:device:host-10',
  name: 'esx-01.example.com',
  host_id: 5,
  cluster: 'cl-east',
  cluster_id: 1,
  load: { cpu_pct: 42, memory_pct: 61, storage_pct: 55 },
});
const DEGRADED_HOST = health({
  entity: 'hyperv:1:device:host:9',
  provider: 'hyperv',
  source: 'Microsoft Hyper-V',
  name: 'hv-02.example.com',
  state: 'degraded',
  raw_status: 'virtual switch degraded',
  host_id: 9,
  load: { cpu_pct: 93, memory_pct: 70, running_machines: 12 },
  alerts: 2,
  alert_severity: 'critical',
});

const HEALTH: VirtualizationHealthMap = {
  virtual_machines: {
    '1': health({ entity: 'vsphere:7:device:vm:uid-1', kind: 'virtual_machine', name: 'web-01', host: 'esx-01.example.com', load: { cpu_mhz: 800, memory_mb: 2048 } }),
    '2': health({
      entity: 'vsphere:7:device:vm:uid-2',
      kind: 'virtual_machine',
      name: 'db-01',
      state: 'degraded',
      raw_status: 'yellow status',
      load: { cpu_mhz: null, memory_mb: null },
      alerts: 1,
      alert_severity: 'warning',
    }),
  },
  clusters: {
    '1': health({ entity: 'vsphere:7:service:domain-c1', kind: 'cluster', name: 'cl-east', load: { cpu_pct: 42, memory_pct: 61 } }),
    '2': health({
      entity: 'vsphere:7:service:domain-c2',
      kind: 'cluster',
      name: 'cl-west',
      state: 'degraded',
      raw_status: 'red status',
      load: { cpu_pct: 96, memory_pct: 80 },
      alerts: 3,
      alert_severity: 'critical',
    }),
  },
  hosts: [HEALTHY_HOST, DEGRADED_HOST],
  datastores: [
    health({
      entity: 'hyperv:1:service:datastore:blue',
      provider: 'hyperv',
      source: 'Microsoft Hyper-V',
      kind: 'datastore',
      name: 'hv-prod · Blue',
      raw_status: 'online',
      load: { storage_pct: 75, storage_bytes: 750e9, capacity_bytes: 1e12, free_bytes: 250e9 },
    }),
    health({ entity: 'vsphere:7:service:datastore-1', kind: 'datastore', name: 'ds-fast', raw_status: 'accessible', load: { storage_pct: 40 } }),
    health({
      entity: 'vsphere:7:service:datastore-2',
      kind: 'datastore',
      name: 'ds-full',
      state: 'degraded',
      raw_status: 'yellow status',
      load: { storage_pct: 91 },
      alerts: 1,
      alert_severity: 'warning',
    }),
  ],
};

const HISTORY = '/monitoring/availability/integrations?entity=';
const WIDTHS = [
  { width: 'desktop', phone: false },
  { width: 'phone', phone: true },
];

function render(node: ReactNode, url = '/virtualization'): string {
  return renderToStaticMarkup(<MemoryRouter initialEntries={[url]}>{node}</MemoryRouter>);
}

beforeEach(() => {
  state.phone = false;
  state.role = 'admin';
  state.health = HEALTH;
  state.clusters = [HEALTHY_CLUSTER, DEGRADED_CLUSTER, TYPED_CLUSTER];
  state.cluster = undefined;
  state.vms = [HEALTHY_VM, DEGRADED_VM, TYPED_VM];
  state.vm = undefined;
});

describe.each(WIDTHS)('Virtualization health at $width width', ({ phone }) => {
  beforeEach(() => {
    state.phone = phone;
  });

  it('shows a healthy, a degraded and a hand-typed virtual machine', () => {
    const html = render(<VirtualMachinesTab />);
    // Healthy: its state and what the last collection read.
    expect(html).toContain('web-01');
    expect(html).toContain('Host: esx-01.example.com');
    expect(html).toMatch(/>Up</);
    expect(html).toContain('CPU 800 MHz · Memory 2 GB');
    // Degraded: the state, a load that was not read (never a zero), its alert with a link to it.
    expect(html).toMatch(/>Degraded</);
    expect(html).toContain('Not read');
    expect(html).toContain('1 open alert');
    expect(html).toContain(`${HISTORY}vsphere%3A7%3Adevice%3Avm%3Auid-2`);
    // Typed by hand: listed as before, with no state.
    expect(html).toContain('lab-typed');
    expect(html).toContain('Not monitored');
    // Desktop has a column per value; a phone stacks them under the name.
    expect(html.includes('<th>State</th>')).toBe(!phone);
    expect(html.includes('<th>Primary IP</th>')).toBe(!phone);
    expect(html).toContain('<th>Cluster</th>');
  });

  it('shows a healthy, a degraded and a hand-typed cluster', () => {
    const html = render(<ClustersTab />);
    expect(html).toContain('cl-east');
    expect(html).toContain('CPU 42% · Memory 61%');
    expect(html).toMatch(/>Degraded</);
    expect(html).toContain('CPU 96% · Memory 80%');
    expect(html).toContain('3 open alerts');
    expect(html).toContain(`${HISTORY}vsphere%3A7%3Aservice%3Adomain-c2`);
    expect(html).toContain('cl-typed');
    expect(html).toContain('Not monitored');
    expect(html.includes('<th>Load</th>')).toBe(!phone);
    expect(html.includes('<th>Type</th>')).toBe(!phone);
  });

  it('lists the hosts, the ones that need attention first, with their links', () => {
    const html = render(<MonitoredTab kind="hosts" />);
    expect(html.indexOf('hv-02.example.com')).toBeLessThan(html.indexOf('esx-01.example.com'));
    expect(html).toContain('CPU 42% · Memory 61% · Storage 55%');
    expect(html).toContain('CPU 93% · Memory 70% · 12 running');
    expect(html).toContain('2 open alerts');
    // History, the inventory device and the map.
    expect(html).toContain(`${HISTORY}vsphere%3A7%3Adevice%3Ahost-10`);
    expect(html).toContain('href="/devices/5"');
    expect(html).toContain('/topology?host=5');
    // A table at desktop width, one block per host on a phone.
    expect(html.includes('<table')).toBe(!phone);
    expect(html.includes('<ul aria-label="Hosts"')).toBe(phone);
  });

  it('lists the datastores with the space used', () => {
    const html = render(<MonitoredTab kind="datastores" />);
    expect(html.indexOf('ds-full')).toBeLessThan(html.indexOf('ds-fast'));
    expect(html).toContain('Storage 91%');
    expect(html).toContain('Storage 40%');
    expect(html).toContain('hv-prod · Blue');
    expect(html).toContain('Microsoft Hyper-V');
    expect(html).toContain('750.0 GB used');
    expect(html).toContain('250.0 GB free of 1.0 TB');
    expect(html).toContain(`${HISTORY}hyperv%3A1%3Aservice%3Adatastore%3Ablue`);
    expect(html).toContain('1 open alert');
    expect(html).toContain(`${HISTORY}vsphere%3A7%3Aservice%3Adatastore-2`);
    expect(html).not.toContain('<th>Cluster</th>');
    expect(html.includes('<table')).toBe(!phone);
  });

  it("gives a healthy cluster's detail its health, and its hosts their state and links", () => {
    const detail: ClusterDetail = {
      ...HEALTHY_CLUSTER,
      hosts: [{ id: 5, hostname: 'esx-01.example.com', ip_address: '192.0.2.5', device_type: 'server', status: 'up', added_at: '', added_by: '' }],
      virtual_machines: [HEALTHY_VM, DEGRADED_VM],
    };
    state.cluster = detail;
    const html = render(<ClustersTab />, '/virtualization/clusters?cluster=1');
    expect(html).toContain('aria-label="Health"');
    expect(html).toContain('connected');
    expect(html).toContain(`${HISTORY}vsphere%3A7%3Aservice%3Adomain-c1`);
    expect(html).toContain('href="/devices/5"');
    expect(html).toContain('/topology?host=5');
    expect(html).toContain('CPU 42% · Memory 61% · Storage 55%');
  });

  it("gives a degraded virtual machine's detail its state, why and alerts", () => {
    const detail: VirtualMachineDetail = { ...DEGRADED_VM, interfaces: [] };
    state.vm = detail;
    const html = render(<VmDetailPanel id={2} />);
    expect(html).toContain('aria-label="Health"');
    expect(html).toMatch(/>Degraded</);
    expect(html).toContain('yellow status');
    expect(html).toContain('1 open alert');
    expect(html).toContain(`${HISTORY}vsphere%3A7%3Adevice%3Avm%3Auid-2`);
  });

  it('keeps a hand-typed record working, with no state and no links', () => {
    const typedVm: VirtualMachineDetail = { ...TYPED_VM, interfaces: [] };
    state.vm = typedVm;
    const vmHtml = render(<VmDetailPanel id={3} />);
    expect(vmHtml).toContain('lab-typed');
    expect(vmHtml).toContain('Not monitored');
    expect(vmHtml).toContain('typed by hand');
    expect(vmHtml).not.toContain(HISTORY);
    expect(vmHtml).toContain('Add interface');

    const typedCluster: ClusterDetail = {
      ...TYPED_CLUSTER,
      hosts: [{ id: 8, hostname: 'pve-01.example.com', ip_address: '192.0.2.8', device_type: 'server', status: 'up', added_at: '', added_by: '' }],
      virtual_machines: [TYPED_VM],
    };
    state.cluster = typedCluster;
    const html = render(<ClustersTab />, '/virtualization/clusters?cluster=3');
    expect(html).toContain('pve-01.example.com');
    // Its host is an inventory device: the device and the map still open, but there is no history.
    expect(html).toContain('href="/devices/8"');
    expect(html).toContain('/topology?host=8');
    expect(html).toContain('Add host');
    expect(html).toContain('Add virtual machine');
  });
});

describe('Virtualization health for a user without Monitoring', () => {
  it('shows the state and the alert count without a link to the history page', () => {
    state.role = 'viewer';
    const html = render(<MonitoredTab kind="hosts" />);
    expect(html).toMatch(/>Degraded</);
    expect(html).toContain('2 open alerts');
    expect(html).not.toContain(HISTORY);
  });
});
