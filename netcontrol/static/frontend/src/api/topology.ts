/**
 * Topology API hooks - graph data, positions, discovery, STP, changes, util.
 *
 * Mirrors the legacy api.js topology helpers on top of apiRequest.
 */
import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';

import { onPageVisibilityChange, pageHidden } from '@/lib/pageVisibility';
import { apiRequest, getCsrfToken } from './client';
import { readStreamChunks, sseEventData } from './stream';

// ── Types ──────────────────────────────────────────────────────────────────

export interface TopologyEdgeUtilization {
  utilization_pct: number;
  in_bps?: number;
  out_bps?: number;
  width?: number;
  color?: { color: string; highlight: string; hover: string; opacity: number };
}

export interface TopologyNode {
  id: number | string;
  label: string;
  ip?: string | null;
  device_type?: string | null;
  device_category?: string | null;
  model?: string | null;
  platform?: string | null;
  status?: string | null;
  group_name?: string | null;
  in_inventory: boolean;
  /**
   * A neighbor whose CDP / LLDP capabilities make it an end device (a phone,
   * a station such as a server or a camera): left off the map unless asked for.
   */
  end_device?: boolean;
  ipam_subnet?: string | null;
  ipam_utilization_pct?: number | null;
  /** 'meraki' for devices that exist only in a Meraki organization. */
  source?: 'meraki' | string;
  /**
   * An inventory host that is also a device of an integration: the role the
   * integration gives it (a Meraki switch is a 'switch'), for a host with no
   * role of its own.
   */
  source_category?: string | null;
  /** Present when the node is (or matches) a node of a Meraki snapshot. */
  meraki?: TopologyMerakiRef | null;
  /** Other integrations that know this node (an AWS instance that is a Cato vSocket). */
  also_providers?: string[];
  /**
   * Further snapshot nodes collapsed into this one (an FTD that is also an
   * AWS instance): their subnets belong to this node too.
   */
  also_refs?: { org_ref: number; node_id: string; provider?: string }[];
  /**
   * The AWS EC2 instance this node is (or collapsed with). Present even when
   * `meraki.provider` is another integration (then `also_providers` has 'aws').
   */
  instance?: TopologyInstanceRef | null;
  /** Present on a virtualization host (vSphere, Hyper-V): the machines and networks on it. */
  virtualization?: TopologyVirtualization | null;
  /** Layout hint: Meraki sites arrive pre-arranged instead of using physics. */
  x?: number;
  y?: number;
}

/** A virtual machine on a host: its state and the addresses its guest reports. */
export interface TopologyVirtualMachine {
  name: string;
  /** running, off, suspended, paused, saved, other or unknown. */
  state: string;
  addresses: string[];
}

/** What a virtualization host's node holds. A list is null when the source could not read it. */
export interface TopologyVirtualization {
  key: string;
  /** 'vsphere' or 'hyperv'. */
  provider: string;
  provider_name: string;
  /** The vSphere source, or the name of the Hyper-V product. */
  source: string;
  host: string;
  /** The host's physical adapters (vSphere only). */
  adapters: { name: string; mac: string }[] | null;
  /** Its virtual switches, each with the adapters it goes out on. */
  networks: { name: string; kind: string; uplinks: string[] }[] | null;
  machines: TopologyVirtualMachine[] | null;
}

export interface TopologyMerakiRef {
  org_ref: number;
  node_id: string;
  site_id: string;
  site_name: string;
  kind: string;
  status: string;
  serial?: string;
  /** Integration the snapshot came from: 'meraki' (default), 'cato', 'fmc' (Cisco FMC), 'panorama' (Palo Alto Panorama), 'appgate' (Appgate SDP), 'opnsense' (OPNsense), 'aws', 'azure' or 'gcp'. */
  provider?: string;
  /** EC2 instance ID, present when the ref is an AWS instance. */
  instance_id?: string;
  /** Subnet the AWS instance sits in, present when the ref is an AWS instance. */
  subnet?: string;
  /**
   * Box shared with another source's site: the two firewalls of an OPNsense
   * CARP pair (each its own source) and the nodes of their sites, e.g.
   * 'opnsense-ha:3:4'. Drawn instead of the site's own box.
   */
  box?: string;
  /** Title of the shared box, e.g. 'Edge A / Edge B (CARP)'. */
  box_name?: string;
  /** The firewall's CARP peer (another source), when the pair is known. */
  ha_peer?: string;
}

/** An AWS instance a topology node maps to (see `TopologyNode.instance`). */
export interface TopologyInstanceRef {
  /** Integration the instance came from (currently always 'aws'). */
  provider: string;
  /** EC2 instance ID, e.g. 'i-0123456789abcdef0'. */
  id: string;
  subnet: string;
  vpc: string;
  /** Snapshot reference for the instance's details (as in `TopologyMerakiRef`). */
  org_ref: number;
  node_id: string;
}

export interface TopologyEdge {
  id: number | string;
  from: number | string;
  to: number | string;
  from_host_id?: number | null;
  to_host_id?: number | null;
  source_interface?: string | null;
  target_interface?: string | null;
  protocol?: string | null;
  utilization?: TopologyEdgeUtilization | null;
  source?: 'meraki' | string;
  /** Integration a 'meraki'-source link came from: 'meraki', 'cato', 'fmc', 'panorama', 'appgate', 'opnsense', 'aws', 'azure', 'gcp'. */
  provider?: string;
  /** Meraki link state: VPN reachability or WAN uplink status. */
  status?: string | null;
  /**
   * How certain a link between a virtualization host and a switch port is:
   * 'certain' when a CDP or LLDP neighbor table names the host on the port,
   * 'uncertain' when only the switch's MAC address table places it there.
   * Absent on any other link.
   */
  certainty?: 'certain' | 'uncertain';
  /** The evidence behind `certainty`, in a sentence. */
  certainty_reason?: string;
  /** The host's adapter on the link, when the evidence names one. */
  host_adapter?: string;
}

export interface TopologyData {
  nodes: TopologyNode[];
  edges: TopologyEdge[];
  unacknowledged_changes?: number;
}

export type TopologyPositions = Record<string, { x: number; y: number }>;

export interface TopologyChange {
  id?: number;
  source_host_id?: number | null;
  source_hostname?: string | null;
  source_interface?: string | null;
  target_device_name?: string | null;
  target_ip?: string | null;
  target_interface?: string | null;
  protocol?: string | null;
  change_type: 'added' | 'removed' | string;
  detected_at: string;
  acknowledged?: boolean;
}

export interface StpState {
  host_id: number;
  hostname?: string | null;
  interface_name?: string | null;
  vlan_id?: number | string | null;
  port_state?: string | null;
  port_role?: string | null;
}

export interface StpEvent {
  host_id: number;
  hostname?: string | null;
  interface_name?: string | null;
  vlan_id?: number | string | null;
  event_type?: string | null;
  severity?: string | null;
  details?: string | null;
  old_value?: string | null;
  new_value?: string | null;
  created_at?: string | null;
}

export interface StpStateResp {
  states: StpState[];
  count?: number;
  unacknowledged_events?: number;
}

export interface StpScanResult {
  ports_collected: number;
  hosts_scanned: number;
  hosts_updated: number;
  errors: number;
  vlans_scanned?: number[];
  all_vlans?: boolean;
  unacknowledged_events?: number;
}

export interface DiscoveryStreamEvent {
  type: string;
  total_hosts?: number;
  total_groups?: number;
  group?: string;
  host_count?: number;
  hostname?: string;
  ip?: string;
  scanned?: number;
  neighbors?: number;
  ok?: boolean;
  links?: number;
  links_discovered?: number;
  hosts_scanned?: number;
  errors?: number;
  message?: string;
}

export interface InventoryGroupLite {
  id: number;
  name: string;
  description?: string | null;
}

// ── Queries ────────────────────────────────────────────────────────────────

/**
 * Query key of the map of one inventory group, or of every group (null, also
 * for an empty id). A numeric string and its number are one key.
 */
export function topologyMapKey(groupId?: number | string | null) {
  const id = groupId == null || groupId === '' ? null : Number(groupId);
  return ['topology', id] as const;
}

export const topologyOverlayStatusKey = ['topology', 'overlay', 'status'] as const;

/**
 * Refetch every cached map (the one shown at once, the others when next
 * shown), but not the status overlay: for changes that reach any group's map,
 * such as a host added (it resolves links to it in every group), a source
 * collected or host facts stored.
 */
export function invalidateTopologyMaps(qc: QueryClient) {
  return qc.invalidateQueries({ queryKey: ['topology'], predicate: (q) => q.queryKey.length === 2 });
}

/**
 * Refetch the maps a change to one group's links shows in: that group's
 * map and the all-groups map, exactly. Every map when `groupId` is null.
 */
export function invalidateTopologyGroupMaps(qc: QueryClient, groupId: number | string | null | undefined) {
  const key = topologyMapKey(groupId);
  if (key[1] === null) return invalidateTopologyMaps(qc);
  return Promise.all([
    qc.invalidateQueries({ queryKey: key, exact: true }),
    qc.invalidateQueries({ queryKey: topologyMapKey(null), exact: true }),
  ]);
}

export function useTopology(groupId?: number | string | null, enabled = true) {
  const params = groupId ? `?group_id=${groupId}` : '';
  return useQuery<TopologyData>({
    queryKey: topologyMapKey(groupId),
    queryFn: ({ signal }) => apiRequest(`/topology${params}`, { signal }),
    enabled,
  });
}

export function useTopologyPositions() {
  return useQuery<TopologyPositions>({
    queryKey: ['topology-positions'],
    queryFn: ({ signal }) => apiRequest('/topology/positions', { signal }),
  });
}

// ── Mutations ──────────────────────────────────────────────────────────────

export function useSaveTopologyPositions() {
  // Intentionally does NOT invalidate ['topology-positions'] on success. The
  // Topology component applies each drag/pin to its local savedPositionsRef
  // immediately, so this mutation is pure persistence. Invalidating would
  // refetch an identical positions object, and because the topology rebuild
  // effect depends on `positions`, that refetch would destroy and recreate the
  // entire vis-network graph (re-running physics stabilization) on every node
  // drag. The fresh server copy is picked up on the next mount instead.
  return useMutation({
    mutationFn: (positions: Record<string, { x: number; y: number } | null>) =>
      apiRequest('/topology/positions', {
        method: 'PUT',
        body: { positions },
      }),
  });
}

export function useDeleteTopologyPositions() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      apiRequest('/topology/positions', { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['topology-positions'] }),
  });
}

// ── Saved map views ────────────────────────────────────────────────────────

/** What a saved map view keeps: the group, layout and overlays (the node layout stays shared). */
export interface TopologyViewState {
  group?: string;
  layout?: string;
  overlay?: string[];
}

export interface TopologySavedView {
  id: number;
  name: string;
  state: TopologyViewState;
  created_at: string;
}

const TOPOLOGY_VIEWS_KEY = ['topology-views'];

/** The signed-in user's own saved map views, by name. */
export function useTopologyViews() {
  return useQuery<TopologySavedView[]>({
    queryKey: TOPOLOGY_VIEWS_KEY,
    queryFn: ({ signal }) => apiRequest('/topology/views', { signal }),
  });
}

/** Save the view under a name (one of the same name is replaced). */
export function useSaveTopologyView() {
  const qc = useQueryClient();
  return useMutation<{ id: number; name: string }, Error, { name: string; state: TopologyViewState }>({
    mutationFn: (body) => apiRequest('/topology/views', { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: TOPOLOGY_VIEWS_KEY }),
  });
}

export function useDeleteTopologyView() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean }, Error, number>({
    mutationFn: (id) => apiRequest(`/topology/views/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: TOPOLOGY_VIEWS_KEY }),
  });
}

export function useUpdateHostCategory() {
  return useMutation({
    mutationFn: ({ hostId, category }: { hostId: number; category: string }) =>
      apiRequest(`/hosts/${hostId}/category`, {
        method: 'PATCH',
        body: { device_category: category },
      }),
  });
}

export function useAcknowledgeTopologyChanges() {
  return useMutation<{ acknowledged: number }>({
    mutationFn: () =>
      apiRequest('/topology/changes/acknowledge', { method: 'POST' }),
  });
}

export function useAcknowledgeStpEvents() {
  return useMutation<{ acknowledged: number }>({
    mutationFn: () =>
      apiRequest('/topology/stp/events/acknowledge', { method: 'POST' }),
  });
}

export function useDiscoverTopologyStp() {
  return useMutation<
    StpScanResult,
    Error,
    { groupId?: number | string | null; vlanId?: number; allVlans?: boolean; maxVlans?: number }
  >({
    mutationFn: ({ groupId, vlanId = 1, allVlans = false, maxVlans = 128 }) => {
      const params = new URLSearchParams();
      if (groupId) params.set('group_id', String(groupId));
      if (vlanId) params.set('vlan_id', String(vlanId));
      if (allVlans) params.set('all_vlans', 'true');
      if (maxVlans) params.set('max_vlans', String(maxVlans));
      const suffix = params.toString() ? `?${params}` : '';
      return apiRequest(`/topology/stp/discover${suffix}`, { method: 'POST' });
    },
  });
}

export function fetchTopologyStpState(
  groupId?: number | string | null,
  hostId?: number | null,
  vlanId = 1,
  limit = 20000,
): Promise<StpStateResp> {
  const params = new URLSearchParams();
  if (groupId) params.set('group_id', String(groupId));
  if (hostId) params.set('host_id', String(hostId));
  if (vlanId) params.set('vlan_id', String(vlanId));
  params.set('limit', String(limit));
  return apiRequest<StpStateResp>(`/topology/stp?${params}`);
}

export function fetchTopologyChanges(
  unacknowledged = true,
  limit = 200,
): Promise<{ changes: TopologyChange[] }> {
  return apiRequest(
    `/topology/changes?unacknowledged=${unacknowledged}&limit=${limit}`,
  );
}

export function fetchTopologyStpEvents(
  unacknowledged = true,
  limit = 200,
): Promise<{ events: StpEvent[]; unacknowledged_count?: number }> {
  return apiRequest(
    `/topology/stp/events?unacknowledged=${unacknowledged}&limit=${limit}`,
  );
}

// ── SSE Streaming (discovery + utilization) ───────────────────────────────

/**
 * Stream discovery events. Returns an AbortController so caller can cancel.
 * The callback is invoked with each parsed event payload.
 */
export async function discoverTopologyStream(
  groupId: number | string | null | undefined,
  onEvent: (event: DiscoveryStreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const url = groupId
    ? `/api/topology/discover/${groupId}/stream`
    : '/api/topology/discover/stream';
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  const csrf = getCsrfToken();
  if (csrf) headers['X-CSRF-Token'] = csrf;

  const res = await fetch(url, {
    method: 'POST',
    headers,
    credentials: 'include',
    signal,
  });
  if (!res.ok || !res.body) {
    throw new Error(`Discovery stream failed: ${res.status} ${res.statusText}`);
  }
  await readStreamChunks(res.body, '\n\n', (block) => {
    const payload = sseEventData(block);
    if (!payload) return;
    try {
      onEvent(JSON.parse(payload) as DiscoveryStreamEvent);
    } catch {
      /* skip parse errors */
    }
  });
}

export interface UtilizationStreamEdge {
  source_host_id: number | string;
  target_host_id: number | string;
  source_interface: string;
  utilization: TopologyEdgeUtilization;
}

/**
 * Open an EventSource for live utilization. Returns a teardown function.
 * The stream is closed while the page is hidden and opened again when it is
 * shown; the server sends its first update as soon as a stream opens, so the
 * map is current again at once. With `groupId` the server reads the stats
 * of that group's hosts only and sends the links whose source host is in it,
 * the links the group's map shows.
 */
export function openUtilizationStream(
  intervalSec: number,
  onEdges: (edges: UtilizationStreamEdge[]) => void,
  groupId: number | null = null,
): () => void {
  const params = new URLSearchParams({ interval: String(intervalSec) });
  if (groupId != null) params.set('group_id', String(groupId));
  let es: EventSource | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;

  function close() {
    if (reconnectTimer) clearTimeout(reconnectTimer);
    reconnectTimer = null;
    es?.close();
    es = null;
  }

  function open() {
    reconnectTimer = null;
    if (stopped || es || pageHidden()) return;
    try {
      const source = new EventSource(`/api/topology/utilization/stream?${params}`);
      es = source;
      source.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data);
          if (data.edges) onEdges(data.edges as UtilizationStreamEdge[]);
        } catch {
          /* skip */
        }
      };
      source.onerror = () => {
        source.close();
        if (es !== source) return;
        es = null;
        if (!stopped && !pageHidden()) {
          reconnectTimer = setTimeout(open, 10000);
        }
      };
    } catch {
      /* SSE unsupported */
    }
  }
  const unsubscribe = onPageVisibilityChange((hidden) => {
    if (hidden) close();
    else open();
  });
  open();
  return () => {
    stopped = true;
    unsubscribe();
    close();
  };
}

// ── Topology Status Overlay (Phase D) ──────────────────────────────────────

export type AuditSeverity = 'critical' | 'high' | 'medium' | 'low' | 'info';
export type ErrorSeverity = 'critical' | 'high' | 'warning' | 'info';

/** A monitoring alert severity (`monitoring_alerts.severity`). */
export type MonitoringSeverity = 'critical' | 'warning' | 'info' | string;

/** Open monitoring alerts: unacknowledged, and acknowledged but not cleared. */
export interface TopologyAlertCounts {
  alerts_open: number;
  alerts_open_worst: MonitoringSeverity | null;
  alerts_acked: number;
  alerts_acked_worst: MonitoringSeverity | null;
}

/** A host's monitoring state on the status overlay. */
export interface TopologyHostMonitoring extends TopologyAlertCounts {
  /** `down`: a root cause; `unreachable`: down behind `unreachable_behind`; `up`: not reported down. */
  reachability: 'up' | 'down' | 'unreachable';
  down_since: string | null;
  /** The root causes it is behind (only those the caller may see). */
  unreachable_behind: string[];
  /** An alert suppression covers every metric of the host. */
  suppressed: boolean;
  /** The metrics a suppression covers when not every one. */
  suppressed_metrics: string[];
  /** The maintenance windows in effect for the host's group. */
  maintenance: string[];
}

export interface TopologyHostStatus {
  host_id: number;
  drift_open: number;
  audit_worst: AuditSeverity | null;
  audit_counts: Partial<Record<AuditSeverity, number>>;
  errors_open: number;
  errors_worst: ErrorSeverity | null;
  monitoring?: TopologyHostMonitoring;
}

/** A discovered link (by its edge id) with an end down, critical or alerting. */
export interface TopologyLinkMonitoring extends TopologyAlertCounts {
  link_id: number;
  down: boolean;
  down_interfaces: string[];
  critical: boolean;
  critical_interfaces: string[];
}

/** An API-collected device (Meraki, Cato, cloud…) down or degraded. */
export interface TopologyEntityMonitoring {
  provider: string;
  org_ref: number;
  entity_id: string;
  name: string;
  state: 'down' | 'degraded' | string;
  alerts_open: number;
  muted: boolean;
}

export interface TopologyOverlayStatus {
  latest_audit_run_id: number | null;
  hosts: TopologyHostStatus[];
  links?: TopologyLinkMonitoring[];
  entities?: TopologyEntityMonitoring[];
}

export function useTopologyOverlayStatus(enabled = true) {
  return useQuery<TopologyOverlayStatus>({
    queryKey: topologyOverlayStatusKey,
    queryFn: ({ signal }) => apiRequest('/topology/overlay/status', { signal }),
    enabled,
    refetchInterval: enabled ? 60_000 : false,
  });
}
