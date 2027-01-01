import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { TabBar } from '@/components/TabBar';
import { usePathTab } from '@/lib/usePathTab';

import { CatalogTab } from './CatalogTab';
import { ClustersTab } from './ClustersTab';
import { MonitoredTab } from './MonitoredTab';
import { VirtualMachinesTab } from './VirtualMachinesTab';

type VirtualizationTab = 'vms' | 'hosts' | 'clusters' | 'datastores' | 'types' | 'groups';

const TABS: { key: VirtualizationTab; label: string }[] = [
  { key: 'vms', label: 'Virtual machines' },
  { key: 'hosts', label: 'Hosts' },
  { key: 'clusters', label: 'Clusters' },
  { key: 'datastores', label: 'Datastores' },
  { key: 'types', label: 'Cluster types' },
  { key: 'groups', label: 'Cluster groups' },
];
const TAB_KEYS = TABS.map((t) => t.key);

/** Virtualization: virtual machines, hosts, clusters with their hypervisors, datastores, cluster types and groups. */
export function Virtualization() {
  const [tab, selectTab] = usePathTab<VirtualizationTab>('/virtualization', TAB_KEYS, 'vms');
  return (
    <div>
      <PageHeader title="Virtualization" />
      <PageHelp
        guide="Virtualization"
        pageKey="virtualization"
        title="Clusters and virtual machines"
        text="Model the clusters that run your virtual machines, the hypervisor hosts in each, and every VM with its interfaces and addresses. For vSphere machines, look under Cluster for the last reported host. What a VMware vSphere source or a Hyper-V server reports shows its state, load and open alerts, with links to its history, its inventory device and the map; a record you type by hand works without them. AWS, Azure and GCP instances found by Cloud Visibility are added and kept current automatically; a VM you edit keeps your values."
      />
      <TabBar tabs={TABS} active={tab} onChange={selectTab} aria-label="Virtualization sections" />
      {tab === 'vms' && <VirtualMachinesTab />}
      {tab === 'hosts' && <MonitoredTab kind="hosts" />}
      {tab === 'clusters' && <ClustersTab />}
      {tab === 'datastores' && <MonitoredTab kind="datastores" />}
      {tab === 'types' && <CatalogTab kind="type" />}
      {tab === 'groups' && <CatalogTab kind="group" />}
    </div>
  );
}
