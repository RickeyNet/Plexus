import { type ReactNode, useMemo, useRef, useState } from 'react';
import { type UseQueryResult, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate, useSearchParams } from 'react-router';

import { useIsAdmin } from '@/api/auth';
import { groupLabel } from '@/api/inventory';
import { Badge } from '@/components/Badge';
import { CustomDataFilter } from '@/components/CustomDataFilter';
import { EmptyState } from '@/components/EmptyState';
import { ExportTemplatesMenu } from '@/components/ExportTemplatesMenu';
import { ImportDialog } from '@/components/ImportDialog';
import { LoadingState } from '@/components/LoadingState';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { ProgressBar } from '@/components/ProgressBar';
import { ShowMoreButton } from '@/components/ShowMoreButton';
import { SortableTh } from '@/components/SortableTh';
import { StatGrid, StatTile } from '@/components/StatTile';
import { QueryError } from '@/components/QueryError';
import { TabBar } from '@/components/TabBar';
import { TagChips } from '@/components/TagChips';
import { WidenToggle } from '@/components/WidenToggle';
import { type CustomDataFilterValue, EMPTY_CUSTOM_DATA_FILTER, isEmptyFilter } from '@/lib/customData';
import { formatCount } from '@/lib/formatCount';
import { compareIpText } from '@/lib/ipNetwork';
import { utilizationTone } from '@/lib/severity';
import { useShowMore } from '@/lib/useShowMore';
import { type Comparator, compareNumber, compareText, useTableSort } from '@/lib/useTableSort';
import { usePathTab } from '@/lib/usePathTab';
import { bringIntoView, splitGridStyle, useWideDetail } from '@/lib/wideDetail';

import {
  type DhcpServer,
  type IpamReach,
  type IpamSource,
  type IpamSubnet,
  ipamExportUrl,
  useDhcpCorrelation,
  useDhcpExhaustion,
  useDhcpServers,
  useIpamOverview,
  useIpamSources,
  useIpamSubnetDetail,
  useIpamSyncConfig,
  useReconcileDiffs,
  useReconcileRuns,
} from '@/api/ipam';
import { useInventoryGroups } from '@/api/compliance';

import { DefineSubnetModal } from './DefineSubnetModal';
import { DhcpCard } from './DhcpCard';
import { DhcpServerModal } from './DhcpServerModal';
import { AggregatesTab, NamespacesTab, RouteTargetsTab, VlanGroupsTab } from './IpamRecordsTabs';
import { IpamSourceModal } from './IpamSourceModal';
import { LiveConflicts } from './LiveConflicts';
import { PossiblyUnused } from './PossiblyUnused';
import { OverlapsCard } from './OverlapsCard';
import { ReachRulesTab } from './ReachRulesTab';
import { ReconcileCard } from './ReconcileCard';
import { SourcesCard } from './SourcesCard';
import { SubnetDrilldown } from './SubnetDrilldown';
import { VlansTab } from './VlansTab';
import { VrfsTab } from './VrfsTab';
import {
  filterSubnetsByCustomData,
  filterSubnetsByKind,
  filterSubnetsByReach,
  filterSubnetsBySource,
  formatSubnetPreview,
  REACH_FILTER_ORDER,
  REACH_LABELS,
  REACH_TITLES,
  reachHolderCount,
  reachSplit,
  reachSubnetCounts,
  SUBNET_KIND_LABELS,
  type SubnetKind,
  searchSubnets,
  drilldownFilterFor,
  soleReach,
  subnetCapacity,
  usedByCounts,
  vlanLink,
} from './helpers';

type ModalState =
  | { kind: 'none' }
  | { kind: 'define-subnet' }
  | { kind: 'import' }
  | { kind: 'source'; source: IpamSource | null }
  | { kind: 'dhcp'; server: DhcpServer | null };

/** The QueryError for a query that failed with nothing cached; null otherwise. */
function loadError(query: UseQueryResult<unknown>, what: string): ReactNode {
  if (!query.isError || query.data !== undefined) return null;
  return (
    <QueryError
      what={what}
      query={query}
    />
  );
}

type SubnetSortKey = 'subnet' | 'utilization' | 'groups';

const SUBNET_COMPARATORS: Record<SubnetSortKey, Comparator<IpamSubnet>> = {
  subnet: (a, b) => compareIpText(a.subnet, b.subnet),
  utilization: (a, b) => compareNumber(a.utilization_pct, b.utilization_pct),
  groups: (a, b) => compareText(a.group_names?.join(', '), b.group_names?.join(', ')),
};
const SUBNET_FIRST_DIR: Partial<Record<SubnetSortKey, 'asc' | 'desc'>> = { utilization: 'desc' };
const subnetTieBreak: Comparator<IpamSubnet> = (a, b) => compareIpText(a.subnet, b.subnet);

const TABS = [
  { key: 'subnets', label: 'Subnets' },
  { key: 'vrfs', label: 'VRFs' },
  { key: 'vlans', label: 'VLANs' },
  { key: 'vlan-groups', label: 'VLAN groups' },
  { key: 'route-targets', label: 'Route targets' },
  { key: 'aggregates', label: 'Aggregates' },
  { key: 'namespaces', label: 'Namespaces' },
  { key: 'reach-rules', label: 'Reach rules' },
] as const;
type IpamTab = (typeof TABS)[number]['key'];
const TAB_KEYS: readonly IpamTab[] = TABS.map((t) => t.key);

const RECORD_TABS: Record<Exclude<IpamTab, 'subnets'>, (vid: string | null) => ReactNode> = {
  vrfs: () => <VrfsTab />,
  // ?vid= (a subnet's VLAN badge) opens that VLAN; the key reopens it on a new link.
  vlans: (vid) => <VlansTab key={vid ?? ''} vid={vid} />,
  'vlan-groups': () => <VlanGroupsTab />,
  'route-targets': () => <RouteTargetsTab />,
  aggregates: () => <AggregatesTab />,
  namespaces: () => <NamespacesTab />,
  'reach-rules': () => <ReachRulesTab />,
};

/** The IPAM page: subnets (the address space), and the VRF, VLAN, VLAN group, route target, aggregate and namespace records. */
export function Ipam() {
  const [tab, selectTab] = usePathTab<IpamTab>('/ipam', TAB_KEYS, 'subnets');
  const [searchParams] = useSearchParams();
  const tabBar = <TabBar tabs={TABS} active={tab} onChange={selectTab} aria-label="IPAM sections" />;
  if (tab === 'subnets') return <SubnetsView tabBar={tabBar} />;
  return (
    <div>
      <PageHeader title="IP Address Management" />
      {tabBar}
      {RECORD_TABS[tab](searchParams.get('vid'))}
    </div>
  );
}

function SubnetsView({ tabBar }: { tabBar: ReactNode }) {
  const qc = useQueryClient();
  const isAdmin = useIsAdmin();
  const navigate = useNavigate();
  const [groupId, setGroupId] = useState<number | null>(null);
  const [includeCloud, setIncludeCloud] = useState(true);
  const [includeTopology, setIncludeTopology] = useState(true);
  // The /24 (or /64) guessed for inventory hosts that no subnet holds.
  const [includeInferred, setIncludeInferred] = useState(false);
  // The subnet row drilled into: its CIDR and VRF ('' the global table), as
  // the list has the same CIDR once per VRF.
  const [selectedSubnet, setSelectedSubnet] = useState<string>('');
  const [selectedVrf, setSelectedVrf] = useState('');
  const [dataFilter, setDataFilter] = useState<CustomDataFilterValue>(EMPTY_CUSTOM_DATA_FILTER);
  // ?q= opens the page already searched, e.g. from a device's IPAM context.
  const [searchParams] = useSearchParams();
  const [search, setSearch] = useState(() => searchParams.get('q') ?? '');
  // The holder ("AWS", "Meraki", "On-prem"...) the list is narrowed to, and
  // whether to subnets no other source holds.
  const [usedBy, setUsedBy] = useState('');
  const [usedByOnly, setUsedByOnly] = useState(false);
  // The kind a summary tile narrowed the list to ("Cloud CIDRs"...).
  const [kind, setKind] = useState<SubnetKind | ''>('');
  // The reach the list is narrowed to: the subnets a site or VPC holds
  // routed, local, under VPN NAT or with no known reach.
  const [reach, setReach] = useState<IpamReach | ''>('');
  const [modal, setModal] = useState<ModalState>({ kind: 'none' });
  const drilldownRef = useRef<HTMLDivElement>(null);
  // Widened, the side cards go full width under the subnet list.
  const [wide, toggleWide] = useWideDetail();

  const openDrilldown = (subnet: string, vrf: string) => {
    setSelectedSubnet(subnet);
    setSelectedVrf(vrf);
    // The panel heads the right column (or sits under the list when widened);
    // from far down a long subnet list it is off screen, so bring it back.
    bringIntoView(drilldownRef.current);
  };

  const groups = useInventoryGroups();
  const overview = useIpamOverview(groupId, includeCloud, includeTopology, includeInferred);
  const sources = useIpamSources();
  const syncConfig = useIpamSyncConfig();
  const reconcileRuns = useReconcileRuns();
  const reconcileDiffs = useReconcileDiffs();
  const dhcpServers = useDhcpServers();
  const dhcpExhaustion = useDhcpExhaustion();
  const dhcpCorrelation = useDhcpCorrelation();

  const subnetDetail = useIpamSubnetDetail(
    selectedSubnet || null,
    selectedVrf,
    groupId,
    includeCloud,
  );

  const summary = overview.data?.summary ?? {};
  const allSubnets = overview.data?.subnets;
  const holders = useMemo(() => usedByCounts(allSubnets ?? []), [allSubnets]);
  // The subnets of the source picked at the top, then those the list's filters keep.
  const sourceSubnets = useMemo(
    () => filterSubnetsBySource(allSubnets ?? [], usedBy, usedByOnly),
    [allSubnets, usedBy, usedByOnly],
  );
  const reachCounts = useMemo(() => reachSubnetCounts(sourceSubnets), [sourceSubnets]);
  // Offered once a site or VPC holds a subnet of the source; a pick stays listed.
  const reachChoices = REACH_FILTER_ORDER.filter((r) => reachCounts[r] > 0 || r === reach);
  const filteredSubnets = useMemo(
    () =>
      searchSubnets(
        filterSubnetsByReach(filterSubnetsByKind(filterSubnetsByCustomData(sourceSubnets, dataFilter), kind), reach),
        search,
      ),
    [sourceSubnets, dataFilter, kind, reach, search],
  );
  const {
    rows: subnets,
    sort: subnetSort,
    toggle: toggleSubnetSort,
  } = useTableSort<IpamSubnet, SubnetSortKey>(
    filteredSubnets,
    SUBNET_COMPARATORS,
    { key: 'subnet', dir: 'asc' },
    { firstDir: SUBNET_FIRST_DIR, tieBreak: subnetTieBreak },
  );
  const { visible: visibleSubnets, hiddenCount, showMore } = useShowMore(subnets);
  const hasDataFilter = !isEmptyFilter(dataFilter) || kind !== '' || reach !== '';
  const hasSearch = search.trim() !== '';
  const isFiltered = hasDataFilter || hasSearch;
  const clearFilters = () => {
    setDataFilter(EMPTY_CUSTOM_DATA_FILTER);
    setKind('');
    setReach('');
    setSearch('');
  };
  // The Source picker: every subnet, an inventory group's ("g:<id>") or
  // one holder's ("h:<name>"); the export takes the same.
  const sourceValue = groupId ? `g:${groupId}` : usedBy ? `h:${usedBy}` : '';
  const pickSource = (value: string) => {
    setGroupId(value.startsWith('g:') ? Number(value.slice(2)) : null);
    setUsedBy(value.startsWith('h:') ? value.slice(2) : '');
    if (!value.startsWith('h:')) setUsedByOnly(false);
  };
  const duplicates = overview.data?.duplicate_ips ?? [];
  const overlaps = overview.data?.overlaps ?? [];
  const rangeGroups = overview.data?.range_groups ?? [];
  const cloudRanges = overview.data?.cloud_ranges ?? [];
  // The subnet whose overlap or reach badge was clicked: the Overlapping
  // Ranges card lists only its range group and pairs until "Show all".
  const [overlapSubnet, setOverlapSubnet] = useState<string | null>(null);
  const overlapsRef = useRef<HTMLDivElement>(null);
  const showOverlapsOf = (subnet: string | null) => {
    setOverlapSubnet(subnet);
    overlapsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };
  const listRef = useRef<HTMLDivElement>(null);
  const duplicatesRef = useRef<HTMLDivElement>(null);
  // A summary tile: narrow the subnet list to one kind (none: every subnet) and show it.
  const showKind = (next: SubnetKind | '') => {
    setKind(next);
    listRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };
  const showCard = (el: HTMLElement | null) => el?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  const sourceList = sources.data?.sources ?? [];
  const config = syncConfig.data?.config ?? { enabled: true, interval_seconds: 1800 };
  const overviewError = loadError(overview, 'IPAM overview');

  const handleRefresh = () => {
    // Query keys must match the hyphenated keys registered in api/ipam.ts
    // (KEYS). The previous camelCase strings never matched, so Refresh silently
    // no-op'd the reconcile and DHCP panels.
    qc.invalidateQueries({ queryKey: ['ipam-overview'] });
    qc.invalidateQueries({ queryKey: ['ipam-subnet-detail'] });
    qc.invalidateQueries({ queryKey: ['ipam-live-conflicts'] });
    qc.invalidateQueries({ queryKey: ['ipam-sources'] });
    qc.invalidateQueries({ queryKey: ['ipam-reconcile-runs'] });
    qc.invalidateQueries({ queryKey: ['ipam-reconcile-diffs'] });
    qc.invalidateQueries({ queryKey: ['dhcp-servers'] });
    qc.invalidateQueries({ queryKey: ['dhcp-sync-config'] });
    qc.invalidateQueries({ queryKey: ['dhcp-exhaustion'] });
    qc.invalidateQueries({ queryKey: ['dhcp-correlation'] });
  };

  // Each summary tile goes somewhere: a list of one kind, a card or a page.
  type TileTarget = SubnetKind | 'all' | 'inventory-page' | 'duplicates' | 'overlaps';
  const openTile = (target: TileTarget) => {
    if (target === 'inventory-page') navigate('/inventory');
    else if (target === 'duplicates') showCard(duplicatesRef.current);
    else if (target === 'overlaps') showOverlapsOf(null);
    else showKind(target === 'all' ? '' : target);
  };
  const summaryCards: Array<{
    label: string;
    value: number | undefined;
    target: TileTarget;
    tone?: 'danger' | 'warning';
    title?: string;
  }> = [
    { label: 'Tracked Hosts', value: summary.inventory_host_count, target: 'inventory-page', title: 'Open the inventory' },
    { label: 'Total Subnets', value: summary.total_subnets, target: 'all', title: 'List every subnet' },
    { label: 'Cloud CIDRs', value: summary.cloud_subnets, target: 'cloud' },
    { label: 'Topology Subnets', value: summary.topology_subnets, target: 'topology' },
    { label: 'External Subnets', value: summary.external_subnets, target: 'external' },
    {
      label: 'Duplicate IPs',
      value: summary.duplicate_ip_count,
      target: 'duplicates',
      tone: 'danger',
      title: 'Show the duplicate IP conflicts',
    },
    { label: 'On-prem Subnets', value: summary.inventory_subnets, target: 'inventory' },
    { label: 'Local Subnets', value: summary.local_subnets, target: 'local' },
    {
      label: 'External Allocations',
      value: summary.external_allocation_count,
      target: 'external-allocations',
      title: 'List only the subnets an external IPAM source allocates addresses in',
    },
    {
      label: 'Inventory / Cloud Overlaps',
      value: summary.exact_source_overlap_count,
      target: 'inventory-cloud',
      tone: 'warning',
      title: 'List only the cloud CIDRs that on-prem hosts or device interfaces are in too',
    },
    {
      label: 'Overlapping Ranges',
      value: summary.overlap_count,
      target: 'overlaps',
      tone: (summary.vpn_overlap_count ?? 0) > 0 ? 'danger' : 'warning',
      title:
        'Show the overlap findings: VPN conflicts, shadowed ranges and overlaps. Ranges every site keeps local are not counted.',
    },
  ];

  return (
    <div>
      <PageHeader title="IP Address Management">
        <label className="ipam-source-filter" title="Show and export the subnets of one inventory group, or those one source holds: the on-prem inventory, a cloud, a topology vendor (Meraki, Cato...), Plexus or an external IPAM system">
          Source{' '}
          <select
            className="form-select"
            value={sourceValue}
            onChange={(e) => pickSource(e.target.value)}
          >
            <option value="">All sources</option>
            {usedBy && !holders.some((h) => h.name === usedBy) && <option value={`h:${usedBy}`}>{usedBy} (0)</option>}
            {holders.length > 0 && (
              <optgroup label="Sources">
                {holders.map((h) => (
                  <option key={h.name} value={`h:${h.name}`}>
                    {groupId ? h.name : `${h.name} (${formatCount(h.count)})`}
                  </option>
                ))}
              </optgroup>
            )}
            {(groups.data ?? []).length > 0 && (
              <optgroup label="Inventory groups">
                {(groups.data ?? []).map((g) => (
                  <option key={g.id} value={`g:${g.id}`}>
                    {groupLabel(g) || `Group ${g.id}`}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </label>
        <label
          style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}
          title="Only the subnets no other source holds"
        >
          <input
            type="checkbox"
            checked={usedByOnly}
            disabled={!usedBy}
            onChange={(e) => setUsedByOnly(e.target.checked)}
          />
          Only there
        </label>
        <label style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
          <input
            type="checkbox"
            checked={includeCloud}
            onChange={(e) => setIncludeCloud(e.target.checked)}
          />
          Include Cloud CIDRs
        </label>
        <label style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
          <input
            type="checkbox"
            checked={includeTopology}
            onChange={(e) => setIncludeTopology(e.target.checked)}
          />
          Include Topology Subnets
        </label>
        <label
          style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}
          title="Also list a guessed /24 (IPv6: /64) for inventory hosts whose address is in no subnet of a device interface, a cloud, a topology source or an IPAM prefix"
        >
          <input
            type="checkbox"
            checked={includeInferred}
            onChange={(e) => setIncludeInferred(e.target.checked)}
          />
          Include Inferred Subnets
        </label>
        <CustomDataFilter objectType="prefix" value={dataFilter} onChange={setDataFilter} />
        <a
          className="btn btn-secondary"
          href={ipamExportUrl(groupId, includeCloud, includeTopology, includeInferred, usedBy, usedByOnly)}
          download
          title="Download every subnet of the selected source as an Excel workbook, each with who uses it. The search box, the Reach choice, the tag and field filter and the summary tiles do not narrow it."
        >
          Export to Excel
        </a>
        <ExportTemplatesMenu objectType="prefix" label="Export prefixes" />
        <ExportTemplatesMenu objectType="ip_address" label="Export addresses" />
        <button
          type="button"
          className="btn btn-secondary"
          onClick={handleRefresh}
        >
          Refresh
        </button>
      </PageHeader>

      <PageHelp
        pageKey="ipam"
        guide="IPAM#where-subnets-come-from"
        title="Address Space, Utilization & Conflicts"
        text="Review subnet holders, duplicate IPs and ranges claimed by multiple sites. With unrestricted inventory access, you can include cloud networks and topology subnets from sources such as Meraki, Cato and Cisco FMC. Cisco Catalyst SD-WAN contributes connected service subnets, not routes to remote sites. The Used by column shows F5 BIG-IP for connected subnets of the appliance’s self IPs. Static routes do not count."
      />

      {tabBar}

      {!overviewError && (
        <div style={{ marginBottom: '1rem' }}>
          <StatGrid minTileWidth={180}>
            {summaryCards.map((card) => (
              <StatTile
                key={card.label}
                label={card.label}
                value={formatCount(card.value ?? 0)}
                tone={card.tone}
                title={card.title ?? `List only the ${card.label.toLowerCase()}`}
                onClick={() => openTile(card.target)}
              />
            ))}
          </StatGrid>
        </div>
      )}

      <div className="ipam-split" style={splitGridStyle(wide)}>
        <div className="card" ref={listRef} style={{ overflow: 'auto', scrollMarginTop: 'var(--space-4)' }}>
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: '1rem',
              marginBottom: '0.75rem',
              flexWrap: 'wrap',
            }}
          >
            <div>
              <h3 style={{ margin: 0 }}>Subnet Inventory</h3>
              {overview.data && (
                <div
                  className="text-muted"
                  style={{ fontSize: '0.88em', marginTop: '0.2rem' }}
                >
                  {isFiltered
                    ? `${formatCount(subnets.length)} of ${formatCount(sourceSubnets.length)} subnets match`
                    : `${formatCount(subnets.length)} subnet${subnets.length === 1 ? '' : 's'}`}
                  {groupId ? ' with hosts or device interfaces of this inventory group' : ''}
                  {usedBy ? ` held by ${usedBy}${usedByOnly ? ' alone' : ''}` : ''}
                  {!includeInferred && (summary.unplaced_host_count ?? 0) > 0
                    ? ` · ${formatCount(summary.unplaced_host_count ?? 0)} inventory host${
                        summary.unplaced_host_count === 1 ? ' is' : 's are'
                      } in no known subnet`
                    : ''}
                  {kind && (
                    <>
                      {' · '}
                      {SUBNET_KIND_LABELS[kind]}{' '}
                      <button type="button" className="btn-link" onClick={() => setKind('')}>
                        Show all
                      </button>
                    </>
                  )}
                </div>
              )}
            </div>
            <div style={{ display: 'flex', gap: 'var(--space-2)', alignItems: 'center', flexWrap: 'wrap' }}>
              {reachChoices.length > 0 && (
                <select
                  className="form-select form-select-sm"
                  aria-label="Reach"
                  title="List only the subnets a site or cloud network holds with this reach: routed across the network (advertised into the site-to-site VPN), local to the site, under VPN NAT, or not known. A range local at some sites and routed at another is in both lists."
                  value={reach}
                  onChange={(e) => setReach(e.target.value as IpamReach | '')}
                  style={{ width: 'auto' }}
                >
                  <option value="">Any reach</option>
                  {reachChoices.map((r) => (
                    <option key={r} value={r}>
                      {REACH_LABELS[r]} ({formatCount(reachCounts[r])})
                    </option>
                  ))}
                </select>
              )}
              <input
                type="search"
                className="form-input form-input-sm"
                aria-label="Search subnets"
                placeholder="IP, CIDR, range, VRF, VLAN, source, site, tag"
                title="An address finds the subnets that contain it; a CIDR, a first-last range (192.0.2.10-50) or leading octets (192.0.2) the subnets inside or around it, and the drilldown then lists only those addresses; other words match subnet, VRF, VLAN, group, source (aws, meraki, on-prem), previewed host and site names, and tags."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                style={{ width: 280, maxWidth: '100%' }}
              />
              {/* The same dialog: without the admin role it only shows the free blocks of a range. */}
              {!isAdmin && (
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setModal({ kind: 'define-subnet' })}
                  title="See the next free blocks of a range"
                >
                  Next Free Block
                </button>
              )}
              {isAdmin && (
                <>
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => setModal({ kind: 'define-subnet' })}
                  >
                    + Define Subnet
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    onClick={() => setModal({ kind: 'import' })}
                    title="Add or update prefixes, IP addresses, VLANs and VRFs from a CSV, YAML or JSON file"
                  >
                    Import
                  </button>
                </>
              )}
            </div>
          </div>
          {overviewError ? (
            overviewError
          ) : overview.isPending ? (
            <LoadingState text="Loading subnet inventory…" />
          ) : subnets.length === 0 && isFiltered ? (
            <EmptyState
              compact
              message={hasSearch ? `No subnets match “${search.trim()}”.` : 'No subnets match this filter.'}
              description={
                hasSearch
                  ? 'Hostnames are searched within each subnet’s preview only, and an address outside every known subnet has no match.'
                  : undefined
              }
              action={
                <button type="button" className="btn btn-sm btn-secondary" onClick={clearFilters}>
                  {hasSearch && hasDataFilter ? 'Clear search and filter' : hasSearch ? 'Clear search' : 'Clear filter'}
                </button>
              }
            />
          ) : subnets.length === 0 ? (
            <EmptyState
              compact
              message={
                groupId
                  ? 'No subnets hold hosts or device interfaces of this inventory group.'
                  : usedBy
                    ? `${usedBy} holds no subnets${usedByOnly ? ' alone' : ''}.`
                    : 'No subnets in this scope.'
              }
              description="Back up device configurations, collect a topology or cloud account, connect an IPAM source, or define a subnet. Include Inferred Subnets lists a guessed /24 for hosts in no known subnet."
            />
          ) : (
            <>
            <table className="data-table">
              <thead>
                <tr>
                  <SortableTh sortKey="subnet" sort={subnetSort} onSort={toggleSubnetSort}>
                    Subnet
                  </SortableTh>
                  <SortableTh
                    sortKey="utilization"
                    sort={subnetSort}
                    onSort={toggleSubnetSort}
                    title="Sort by utilization"
                  >
                    Capacity
                  </SortableTh>
                  <SortableTh sortKey="groups" sort={subnetSort} onSort={toggleSubnetSort}>
                    Groups
                  </SortableTh>
                  <th>Used by</th>
                  <th>Preview</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {visibleSubnets.map((item) => {
                  const groupNames = item.group_names ?? [];
                  const sourceTypes = item.used_by ?? item.source_types ?? [];
                  const externals = item.external_source_names_preview ?? [];
                  const vlans = item.vlan_ids ?? [];
                  const capacity = subnetCapacity(item);
                  const rowVrf = item.vrf_name ?? '';
                  const isSelected = selectedSubnet === item.subnet && selectedVrf === rowVrf;
                  // Held by several sites or VPCs: how each reaches it.
                  const reachOfHolders = reachHolderCount(item.reach_counts) > 1 ? reachSplit(item.reach_counts) : '';
                  // Held by one: its reach, when something says.
                  const ownReach = soleReach(item.reach_counts);
                  const knownReach = ownReach && ownReach !== 'unknown' ? ownReach : null;
                  return (
                    <tr
                      key={`${item.subnet}|${rowVrf}`}
                      className={isSelected ? 'row-selected' : undefined}
                      aria-current={isSelected ? 'true' : undefined}
                    >
                      <td>
                        <div style={{ fontWeight: 600 }}>{item.subnet}</div>
                        <div className="text-muted" style={{ fontSize: '0.85em' }}>
                          IPv{item.version ?? ''} /{item.prefix_length ?? ''} ·{' '}
                          {formatCount(item.total_addresses)} addresses
                        </div>
                        {item.tags && item.tags.length > 0 && (
                          <div style={{ marginTop: '0.25rem' }}>
                            <TagChips tags={item.tags} max={3} />
                          </div>
                        )}
                        {(item.vrf_name ||
                          vlans.length > 0 ||
                          (item.overlap_count ?? 0) > 0 ||
                          reachOfHolders ||
                          knownReach) && (
                          <div style={{ marginTop: '0.25rem' }}>
                            {(item.overlap_count ?? 0) > 0 && (
                              <button
                                type="button"
                                className="badge badge-warning"
                                style={{ fontSize: '0.7em', marginRight: '0.3rem' }}
                                title="This range overlaps a range another site or cloud network holds: show its findings"
                                onClick={() => showOverlapsOf(item.subnet)}
                              >
                                {item.overlap_count} overlap{item.overlap_count === 1 ? '' : 's'}
                              </button>
                            )}
                            {knownReach && (
                              <Badge
                                size="sm"
                                tone={knownReach === 'routed' ? 'info' : 'neutral'}
                                title={`The site or cloud network that holds this range: ${REACH_TITLES[knownReach]}`}
                                style={{ marginRight: '0.3rem' }}
                              >
                                {REACH_LABELS[knownReach]}
                              </Badge>
                            )}
                            {reachOfHolders && (
                              <button
                                type="button"
                                className="badge badge-secondary"
                                style={{ fontSize: '0.7em', marginRight: '0.3rem' }}
                                title="Several sites or cloud networks hold this range; whether each advertises it into the VPN: show them"
                                onClick={() => showOverlapsOf(item.subnet)}
                              >
                                {reachOfHolders}
                              </button>
                            )}
                            {item.vrf_name && (
                              <span
                                className="badge"
                                style={{
                                  background: 'rgba(from var(--violet) r g b / 0.15)',
                                  color: 'var(--violet)',
                                  fontSize: '0.7em',
                                  marginRight: '0.3rem',
                                }}
                              >
                                VRF: {item.vrf_name}
                              </span>
                            )}
                            {vlans.map((v) => (
                              <Link
                                key={String(v)}
                                to={vlanLink(v)}
                                className="badge"
                                title={`Open VLAN ${v} on the VLANs tab`}
                                style={{
                                  background: 'rgba(from var(--success) r g b / 0.15)',
                                  color: 'var(--success)',
                                  fontSize: '0.7em',
                                  marginRight: '0.3rem',
                                }}
                              >
                                VLAN {v}
                              </Link>
                            ))}
                          </div>
                        )}
                      </td>
                      <td>
                        <div>{capacity.inUse}</div>
                        <div className="text-muted" style={{ fontSize: '0.85em' }}>
                          {capacity.breakdown}
                        </div>
                        <div
                          className="text-muted"
                          style={{ fontSize: '0.85em', display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}
                        >
                          <ProgressBar
                            value={capacity.pct}
                            tone={utilizationTone(capacity.pct)}
                            size="sm"
                            style={{ width: 64, flex: 'none' }}
                          />
                          {capacity.pct}% used
                        </div>
                      </td>
                      <td>
                        {groupNames.length ? (
                          groupNames.join(', ')
                        ) : (
                          <span className="text-muted">No inventory groups</span>
                        )}
                      </td>
                      <td>
                        {sourceTypes.map((s) => (
                          <span
                            key={`st-${s}`}
                            className="badge badge-secondary"
                            style={{
                              marginRight: '0.35rem',
                              marginBottom: '0.35rem',
                            }}
                          >
                            {s}
                          </span>
                        ))}
                        {externals.map((s) => (
                          <span
                            key={`ext-${s}`}
                            className="badge badge-secondary"
                            style={{
                              marginRight: '0.35rem',
                              marginBottom: '0.35rem',
                            }}
                          >
                            {s}
                          </span>
                        ))}
                      </td>
                      <td className="text-muted" style={{ maxWidth: 420 }}>
                        {formatSubnetPreview(item)}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          aria-pressed={isSelected}
                          onClick={() => openDrilldown(item.subnet, rowVrf)}
                        >
                          {isSelected ? 'Selected' : 'Drilldown'}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <ShowMoreButton hiddenCount={hiddenCount} onClick={showMore} style={{ marginTop: 'var(--space-3)' }} />
            </>
          )}
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: '1rem', minWidth: 0 }}>
          <div
            className="card"
            ref={drilldownRef}
            style={{ scrollMarginTop: 'var(--space-4)' }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', marginBottom: '0.75rem' }}>
              <h3 style={{ margin: 0 }}>Subnet Drilldown</h3>
              <WidenToggle wide={wide} onToggle={toggleWide} />
            </div>
            {selectedSubnet ? (
              <SubnetDrilldown
                subnet={selectedSubnet}
                vrf={selectedVrf}
                detail={subnetDetail.data}
                isLoading={subnetDetail.isPending}
                loadError={loadError(subnetDetail, 'subnet detail')}
                onRefresh={() =>
                  qc.invalidateQueries({ queryKey: ['ipam-subnet-detail'] })
                }
                addressQuery={drilldownFilterFor(search, selectedSubnet)}
              />
            ) : (
              <p className="text-muted" style={{ margin: 0 }}>
                Select a subnet to inspect allocations, reserved ranges, and
                first-available capacity.
              </p>
            )}
          </div>

          <SourcesCard
            sources={sourceList}
            syncConfig={config}
            sourcesError={loadError(sources, 'IPAM sources')}
            syncConfigError={loadError(syncConfig, 'sync schedule')}
            onAddSource={() => setModal({ kind: 'source', source: null })}
            onEditSource={(s) => setModal({ kind: 'source', source: s })}
          />

          <ReconcileCard
            runs={reconcileRuns.data?.runs ?? []}
            diffs={reconcileDiffs.data?.diffs ?? []}
            sources={sourceList}
            runsError={loadError(reconcileRuns, 'reconciliation runs')}
            diffsError={loadError(reconcileDiffs, 'open drifts')}
          />

          <DhcpCard
            serversError={loadError(dhcpServers, 'DHCP servers')}
            exhaustionError={loadError(dhcpExhaustion, 'scope utilization alerts')}
            correlationError={loadError(dhcpCorrelation, 'lease correlation')}
            servers={dhcpServers.data?.servers ?? []}
            exhaustion={
              dhcpExhaustion.data ?? {
                exhausted: [],
                near_exhaustion: [],
                threshold_pct: 90,
              }
            }
            correlation={
              dhcpCorrelation.data ?? {
                totals: { known: 0, unknown: 0 },
                known: [],
                unknown: [],
              }
            }
            onAdd={() => setModal({ kind: 'dhcp', server: null })}
            onEdit={(s) => setModal({ kind: 'dhcp', server: s })}
          />

          {overview.data && (
            <div ref={overlapsRef} style={{ scrollMarginTop: 'var(--space-4)' }}>
              <OverlapsCard
                overlaps={overlaps}
                groups={rangeGroups}
                cloudRanges={cloudRanges}
                total={summary.overlap_count ?? 0}
                vpnTotal={summary.vpn_overlap_count ?? 0}
                shadowedTotal={summary.shadowed_overlap_count ?? 0}
                includeTopology={includeTopology}
                subnet={overlapSubnet}
                onShowAll={() => setOverlapSubnet(null)}
              />
            </div>
          )}

          {overview.data && (
            <div className="card" ref={duplicatesRef} style={{ scrollMarginTop: 'var(--space-4)' }}>
              <h3 style={{ margin: '0 0 0.75rem' }}>Duplicate IP Conflicts</h3>
              {duplicates.length === 0 ? (
                <p className="text-muted" style={{ margin: 0 }}>
                  No duplicate inventory IPs detected for the current scope.
                </p>
              ) : (
                duplicates.map((item) => (
                  <div
                    key={`${item.ip_address}-${item.vrf_name ?? ''}`}
                    style={{
                      padding: '0.8rem 0',
                      borderBottom: '1px solid var(--border)',
                    }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        gap: '0.75rem',
                        alignItems: 'flex-start',
                      }}
                    >
                      <div>
                        <div
                          style={{
                            fontWeight: 600,
                            color: 'var(--danger)',
                          }}
                        >
                          {item.ip_address || ''}
                          {item.vrf_name && (
                            <span
                              className="badge"
                              style={{
                                background: 'rgba(from var(--violet) r g b / 0.15)',
                                color: 'var(--violet)',
                                fontSize: '0.7em',
                                marginLeft: '0.4rem',
                              }}
                            >
                              VRF: {item.vrf_name}
                            </span>
                          )}
                        </div>
                        <div className="text-muted" style={{ fontSize: '0.9em' }}>
                          {item.host_count ?? 0} inventory entries
                          {item.vrf_name ? ' · same VRF' : ''}
                        </div>
                      </div>
                      <span className="badge badge-danger">Conflict</span>
                    </div>
                    <div
                      style={{
                        display: 'grid',
                        gap: '0.45rem',
                        marginTop: '0.65rem',
                      }}
                    >
                      {(item.hosts ?? []).map((host, i) => (
                        <div
                          key={i}
                          className="text-muted"
                          style={{ lineHeight: 1.45 }}
                        >
                          <strong style={{ color: 'var(--text)' }}>
                            {host.hostname || 'Unknown host'}
                          </strong>
                          <span> in {host.group_name || 'Unknown group'}</span>
                          {host.status && <span> · {host.status}</span>}
                        </div>
                      ))}
                    </div>
                  </div>
                ))
              )}
              <LiveConflicts />
            </div>
          )}

          <PossiblyUnused />

          <div className="card">
            <h3 style={{ margin: '0 0 0.75rem' }}>Scope Notes</h3>
            <div
              className="text-muted"
              style={{ display: 'grid', gap: '0.65rem', lineHeight: 1.55 }}
            >
              <div>
                On-prem subnets are the networks inventory devices have an
                interface address in (an SVI, a routed port), read from their
                backed-up configurations. An inventory host counts as an
                address in use in the subnet that holds it. A host in no
                known subnet is listed in a guessed /24 (IPv6: /64) only with
                Include Inferred Subnets.
              </div>
              <div>
                Cloud CIDRs are the networks (VPCs, VNets) of your cloud
                accounts and their subnets. A range that a route, a security
                group or a network ACL refers to is not a subnet.
              </div>
              <div>
                Topology subnets come from the latest collection of each
                Meraki organization (VLANs, single LANs, switch SVIs), Cato
                account and Appgate SDP (network ranges) and Cisco FMC,
                Panorama and OPNsense firewall (interface subnets and VPN
                address pools) on the Topology page. Cisco Catalyst SD-WAN
                adds service subnets connected to WAN edges. Static routes and the
                subnets behind a VPN peer are not listed. Overlapping Ranges
                lists the ranges two sites, or a site and a VPC, both hold,
                by whether each advertises its range into the VPN; a range
                every site keeps local is template reuse, not a finding.
              </div>
              <div>
                Available-address calculations subtract reserved ranges before
                utilization is computed, and the drilldown shows any
                allocations that collide with reserved space.
              </div>
              <div>
                Duplicate IP conflicts are detected across inventory groups so
                address reuse is visible even when each group stays internally
                unique.
              </div>
            </div>
          </div>
        </div>
      </div>

      {modal.kind === 'define-subnet' && (
        <DefineSubnetModal onClose={() => setModal({ kind: 'none' })} />
      )}
      {modal.kind === 'import' && (
        <ImportDialog types={['prefixes', 'addresses', 'vlans', 'vrfs']} onClose={() => setModal({ kind: 'none' })} />
      )}
      {modal.kind === 'source' && (
        <IpamSourceModal
          source={modal.source}
          onClose={() => setModal({ kind: 'none' })}
        />
      )}
      {modal.kind === 'dhcp' && (
        <DhcpServerModal
          server={modal.server}
          onClose={() => setModal({ kind: 'none' })}
        />
      )}
    </div>
  );
}
