import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { isCancelledError, useQueryClient } from '@tanstack/react-query';
import { useLocation, useNavigate, useSearchParams } from 'react-router';
import type { DataSet, Network } from 'vis-network/standalone';
import type { Edge as VisEdge, Node as VisNode, Options as VisOptions } from 'vis-network';

import {
  fetchTopologyChanges,
  fetchTopologyStpEvents,
  fetchTopologyStpState,
  invalidateTopologyGroupMaps,
  openUtilizationStream,
  topologyMapKey,
  topologyOverlayStatusKey,
  useDeleteTopologyPositions,
  useDiscoverTopologyStp,
  useSaveTopologyPositions,
  useTopology,
  useTopologyOverlayStatus,
  useTopologyPositions,
  useTopologyViews,
  type AuditSeverity,
  type ErrorSeverity,
  type StpState,
  type TopologyData,
  type TopologyEdge,
  type TopologyEntityMonitoring,
  type TopologyHostStatus,
  type TopologyLinkMonitoring,
  type TopologyNode,
  type UtilizationStreamEdge,
} from '@/api/topology';
import { useLinkedId } from '@/lib/useLinkedId';
import { groupLabel, useInventoryGroups } from '@/api/inventory';
import { pathUserSuggestionsQuery, topologyExportUrl, useMerakiSubnets, useTopologyDeepSearch, useTopologySources, type MerakiSubnet, type PathTraceQuery, type PathUserSuggestion, type TopologyExportPath } from '@/api/meraki';
import { useAuthStatus } from '@/api/auth';
import { useRecordToolHistory } from '@/api/toolHistory';
import { useDialogs } from '@/components/DialogProvider-context';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Menu, MenuCheckboxItem, MenuItem, MenuSeparator } from '@/components/Menu';
import { useFailureImpact } from '@/api/failure';
import { PageHelp } from '@/components/PageHelp';
import { QueryError } from '@/components/QueryError';
import { downloadText } from '@/lib/csv';
import { localInputToIso, toLocalInputValue } from '@/lib/datetime';
import { parseBoundedInt } from '@/lib/numberInput';
import { sourceUserError } from '@/lib/sourceUser';
import { canWriteFeature } from '@/lib/tabGating';
import { mixColors, themeColor, withAlpha } from '@/lib/themeColors';
import { parseDetailId, PATH_TEST_PARAM } from '@/lib/serviceMonitoringPaths';
import { PATH_RUN_PARAM, readRunUrl, readTraceUrl, SAVED_PATH_PARAM, traceLinkUser, writeTraceUrl } from '@/lib/tracePath';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useDetailParam, useLinkedParam, useSetParams } from '@/lib/useLinkedParam';
import { useMediaQuery } from '@/lib/useMediaQuery';
import { AddToInventoryModal } from './AddToInventoryModal';
import { BulkAddToInventoryModal } from './BulkAddToInventoryModal';
import { buildInventoryAddRows } from './inventoryAdd';
import { ChangesModal } from './ChangesModal';
import { DiscoveryProgressModal } from './DiscoveryProgressModal';
import { ExportMenu } from './ExportMenu';
import { HostInput } from './HostInput';
import { searchTerms } from './merakiHelpers';
import { exportJSON, exportPNG, exportSVG } from './exporters';
import { FailureCard } from './FailureCard';
import { FAIL_PARAM, NARROW_QUERY, failureMarks, failureParam, hasMarks, impactCsv, impactFileName, readFailure, samePicks, shareLink, togglePick, toRequest, type FailureMarks, type FailurePick } from './failureSim';
import {
  abbreviateInterface,
  carriedPositions,
  edgeProtocolColor,
  edgeProtocolDashes,
  edgeStatusLinkColor,
  filterBySource,
  formerNodeIds,
  getTopoThemeColors,
  integrationProblem,
  mapProviders,
  providerLabel,
  isManagedNode,
  MAP_MIN_HEIGHT,
  mapFillHeight,
  mapPanelsCollide,
  merakiNodeIndex,
  merakiNodeKey,
  nodeColor,
  nodeIconUrl,
  nodeKindIconUrl,
  nodeKindLabel,
  nodeProvider,
  nodeSearchText,
  nodeShapeOf,
  nodeSize,
  nodeTitle,
  stpPortKey,
  stpStyle,
  utilColor,
  utilShadow,
  withBorder,
  withoutEndDevices,
  type EdgeColor,
  type SourceFilter,
  type TopoThemeColors,
} from './helpers';
import { crowdedGroups, fitTitles, labelWidth, siteBoxName, straighten, tidyLabel, tidyTree, type XY } from './layout';
import {
  drawNodeMarks,
  hitMark,
  indexEntities,
  indexLinks,
  linkMark,
  nodeMarkFromStatus,
  nodeMonitoringMark,
  type MarkHit,
} from './monitoringOverlay';
import { MonitoringLegend } from './MonitoringLegend';
import { TopologyNetwork, seedPosition } from './networkSync';
import { distanceToRoute, routeSourceLinks, traceRoute } from './routes';
import { EdgeDetails } from './EdgeDetails';
import { MAX_PATH_ENDPOINTS, MAX_APP_LENGTH, USER_LOOKUP_LIMIT, appCandidate, appPick, connectPicks, currentPicks, findNamedHosts, findSubnets, findUsers, hostAddress, isAddressBeingTyped, isAddressText, knownUser, offlineUsers, offlineUsersNote, ownedSubnetPick, pickEnd, pickNodes, suggestHosts, parseTraffic, pathModeHint, pathSites, severalPlacesNote, severalUsersNote, sourceNames, subnetChoiceLabel, subnetKey, subnetOptionLabel, subnetsLabelled, userNotOnMapNote, userPick, type PathPick } from './paths';
import { OffMapLegNote, PathTrace } from './PathTracePanel';
import { RunOnMapCard } from './RunOnMapCard';
import { SavedPathFormModal } from './SavedPathFormModal';
import { SavedPathsModal } from './SavedPathsModal';
import { openTrace, traceUrlOf } from './traceUrl';
import { HISTORY_SETTLE_MS, droppedNote, historyWorthy, pathHistoryKey, pathHistoryLabel, restorePicks, type PathHistoryData } from './history';
import { HistoryMenu } from './HistoryMenu';
import { legKey, mergeHighlights, pathTraceQuery, reverseTraceQuery, uncheckedTraceNote, type TraceHighlight } from './pathTrace';
import { NodeDetails } from './NodeDetails';
import { SourcesModal } from './SourcesModal';
import { UserNameOptions } from './UserNameOptions';
import { virtualMachineAddress } from './virtualHosts';
import { StpEventsModal } from './StpEventsModal';
import {
  TopologySearchPanel,
  type HighlightTarget,
} from './TopologySearchPanel';
import { HOST_PARAM, NEIGHBORS_PARAM, groupIsKnown, matchingView, focusPlan, readFocus, readNeighbors, readGroup, readLayout, readOverlays, readViewState, viewParams, viewState } from './mapUrl';
import { SavedViews } from './SavedViews';
import {
  LAYOUT_OPTIONS,
  badgeText,
  enabledOverlayCount,
  layoutLabel,
  type LayoutMode,
} from './toolbarModel';
import {
  FAR_DOT_SIZE, TIDY_LINES, sameDetail, statusColor, tidyDetail, tidyLine, worstStatus, type TidyDetail,
} from './tidyDetail';


interface NodeMeta {
  raw: TopologyNode;
  circularX?: number;
  circularY?: number;
}

interface EdgeMeta {
  raw: TopologyEdge;
  roundness: number;
  /** Another link joins the same two nodes. */
  parallel: boolean;
}

// What vis-network passes the click, drag and context-menu handlers.
interface MapPointerParams {
  nodes: (number | string)[];
  edges: (number | string)[];
  pointer: { canvas: XY };
  event: Event;
}

// The map's event handlers, bound once per vis-network instance and read
// through a ref, so they always see the current render's data and state.
interface MapHandlers {
  click(params: MapPointerParams): void;
  dragging(params: MapPointerParams): void;
  dragEnd(params: MapPointerParams): void;
  context(params: MapPointerParams): void;
  draw(ctx: CanvasRenderingContext2D): void;
  /** Over the nodes: the status overlay's monitoring marks. */
  drawOver(ctx: CanvasRenderingContext2D): void;
}

interface SearchResult {
  node: TopologyNode;
  /** Where a deep (Meraki detail) match was found, e.g. "VLANs: 20 · Voice". */
  snippet?: string;
}

const MAX_SEARCH_RESULTS = 40;
// How long an open trace must stay put before its URL is written.
const TRACE_URL_SETTLE_MS = 300;
// History state of a URL Path Mode wrote itself: the trace it names is already open.
const OWN_TRACE_STATE = { ownTrace: true };
// Site frame padding: roomy for free-form layouts, snug for the tidy tree,
// whose rows leave just enough space between sites for a frame and its title.
const SITE_FRAME = { padX: 75, padY: 75, padBottom: 75, font: 26 };
// padBottom leaves room for the two lines under a box's lowest devices.
const TIDY_SITE_FRAME = { padX: 60, padY: 34, padBottom: 60, font: 16 };
// The tidy layout's region of each source (inventory, Meraki, Cato, ...),
// drawn when there is more than one. It fits in the layout's SOURCE_GAP.
const SOURCE_FRAME = { padX: 110, padY: 80, font: 30 };
// Past this size the per-frame canvas work matters more than polish: glows
// are dropped, hover tracking is off and links hide while the view moves.
const LARGE_MAP_NODES = 600;
const LARGE_MAP_EDGES = 1200;
// With more VPN tunnels than this, only the selected device's are drawn
// unless the operator asks for all of them.
const AUTO_HIDE_TUNNELS = 300;
const TUNNEL_PROTOCOLS = new Set(['vpn', 'vpn-ipsec']);

// The links from the Cato Cloud to its PoPs: the Cato backbone, a handful of
// links that are always drawn however many tunnels the map hides.
function catoBackbone(d: TopologyData | undefined): Set<number | string> {
  const ids = new Set<number | string>();
  if (!d) return ids;
  const ref = new Map(d.nodes.map((n) => [n.id, n.meraki?.provider === 'cato' ? n.meraki.node_id : '']));
  for (const e of d.edges) {
    const ends = [ref.get(e.from) ?? '', ref.get(e.to) ?? ''];
    if (ends.includes('cato:cloud') && ends.some((id) => id.startsWith('pop:'))) ids.add(e.id);
  }
  return ids;
}

// `title` is the text written over the box (the tidy layout shortens a name
// that would run into the next box); the full name otherwise.
type SiteBoxes = Map<string, { name: string; title?: string; status?: string; x0: number; y0: number; x1: number; y1: number }>;

// A legend line in the colour the tidy layout draws that link in.
function tidySwatch(kind: keyof typeof TIDY_LINES) {
  const { color } = TIDY_LINES[kind];
  return { background: color, color };
}

export function Topology() {
  const qc = useQueryClient();
  const { confirm } = useDialogs();
  // The map's group, layout, overlays and focused device are in the URL
  // (`mapUrl.ts`), so a reload or a shared link opens the same view.
  const [searchParams, setSearchParams] = useSearchParams();
  const [urlGroup, setGroupFilter] = useState<string>(() => readGroup(searchParams));
  const [layout, setLayout] = useState<LayoutMode>(() => readLayout(searchParams));
  const [labelsVisible, setLabelsVisible] = useState(false);
  // The phones, servers and cameras CDP / LLDP found on access ports stay off
  // the map until asked for: hundreds of leaves make a large map crawl.
  const [showEndDevices, setShowEndDevices] = useState(false);
  const [utilOverlay, setUtilOverlay] = useState(() => readOverlays(searchParams).util);
  const [stpOverlay, setStpOverlay] = useState(() => readOverlays(searchParams).stp);
  // The VLAN field's raw text, so it can be cleared and retyped; the number is derived.
  const [stpVlanText, setStpVlanText] = useState('1');
  const stpVlan = parseBoundedInt(stpVlanText, 1, 4094, 1);
  const [stpAllVlans, setStpAllVlans] = useState(false);
  const [pathMode, setPathMode] = useState(false);
  const [pathPicks, setPathPicks] = useState<PathPick[]>([]);
  // Traffic the trace of a path is asked about: 'tcp/443', empty for any.
  const [pathTraffic, setPathTraffic] = useState('');
  // The user the traced flows are from (a name or an email), empty for none,
  // and the one a link or the history opened a trace as.
  const [pathUser, setPathUser] = useState('');
  const [openedUser, setOpenedUser] = useState<string | null>(null);
  // The past date the legs are traced as of, as the input has it (local time); '' for today.
  const [pathAsOf, setPathAsOf] = useState('');
  const [savedPathsOpen, setSavedPathsOpen] = useState(false);
  const auth = useAuthStatus().data;
  const canSavePaths = canWriteFeature('topology', auth) && !auth?.object_scope?.restricted;
  // The traced leg being saved.
  const [savingPath, setSavingPath] = useState<PathTraceQuery | null>(null);
  // Map highlight of each traced leg (by legKey): the request hops shown.
  const [traceHighlights, setTraceHighlights] = useState<Record<string, TraceHighlight | null>>({});
  const [pathSubnetInput, setPathSubnetInput] = useState('');
  // The subnets that hold a typed address when several sites have it: an
  // "is at" picker, since the suggestion list only matches the typed text.
  const [pathSubnetChoices, setPathSubnetChoices] = useState<MerakiSubnet[]>([]);
  const [pathSiteInput, setPathSiteInput] = useState('');
  const [pathNote, setPathNote] = useState('');
  // The destination of a trace opened with no source: the next pick goes before it.
  const [pathLastKey, setPathLastKey] = useState('');
  // The destination of a linked trace, looked up once its source is chosen in "is at".
  const [pathNextEnd, setPathNextEnd] = useState('');
  // Counts the entries of the subnet box, so a lookup that answers after a newer one is dropped.
  const pathEntryRef = useRef(0);
  // The picks of the last trace opened from a URL: the view moves to them.
  const [linkedPicks, setLinkedPicks] = useState<PathPick[] | null>(null);
  // Map highlight of the path test run the URL names.
  const [runHighlight, setRunHighlight] = useState<TraceHighlight | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [spacing, setSpacing] = useState(220);
  const [repulsion, setRepulsion] = useState(8000);
  const [edgeLen, setEdgeLen] = useState(280);
  const [search, setSearch] = useState('');
  const [searchResultsVisible, setSearchResultsVisible] = useState(false);
  const [searchHighlightIdx, setSearchHighlightIdx] = useState(-1);
  const [detailsNode, setDetailsNode] = useState<TopologyNode | null>(null);
  const [detailsEdge, setDetailsEdge] = useState<TopologyEdge | null>(null);
  const [addInvTarget, setAddInvTarget] = useState<TopologyNode | null>(null);
  const [bulkAddOpen, setBulkAddOpen] = useState(false);
  const [discoveryOpen, setDiscoveryOpen] = useState(false);
  const [changesOpen, setChangesOpen] = useState(false);
  // `?changes=<id>` (a problem map's change list) opens Changes on that one.
  const [linkedChange, clearLinkedChange] = useLinkedId('changes');
  const [stpEventsOpen, setStpEventsOpen] = useState(false);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [changeBadge, setChangeBadge] = useState(0);
  const [stpBadge, setStpBadge] = useState(0);
  const [searchPanelOpen, setSearchPanelOpen] = useState(false);
  const [statusOverlay, setStatusOverlay] = useState(() => readOverlays(searchParams).status);
  // `?provider=<provider>` (the Dashboard's integration cards) opens the map
  // filtered to that integration; the parameter is dropped once read.
  const [linkedProvider, clearLinkedProvider] = useLinkedParam('provider');
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>(() =>
    linkedProvider ? `provider:${linkedProvider}` : 'all',
  );
  useEffect(() => clearLinkedProvider(), [clearLinkedProvider]);
  // `?host=<id>` (the Inventory host panel's Show on map) opens the map
  // zoomed in on that inventory device with its details open, once drawn.
  // The parameter stays while that device's details are open (a reload focuses
  // it again); one that is not a device id is dropped.
  const pendingFocusRef = useRef<number | null>(readFocus(searchParams));
  // `&neighbors=1` also lights the devices linked to it and dims the rest.
  const pendingNeighborsRef = useRef<boolean>(readNeighbors(searchParams));
  const setMapParams = useSetParams();
  useEffect(() => {
    // Only for a ?host= that is not a device id. The write is built from the
    // parameters first rendered, so it also drops ?provider= (read above and
    // dropped by its own write) rather than putting it back.
    if (searchParams.has(HOST_PARAM) && pendingFocusRef.current == null) {
      setMapParams({ [HOST_PARAM]: null, [NEIGHBORS_PARAM]: null, provider: null });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, on open
  }, []);
  // `?sources` (the Dashboard's source health chips) opens the Sources dialog.
  const [sourcesOpen, setSourcesOpen] = useState(() => searchParams.has('sources'));
  const closeSources = useCallback(() => {
    setSourcesOpen(false);
    setSearchParams(
      (current) => {
        if (!current.has('sources')) return current;
        const next = new URLSearchParams(current);
        next.delete('sources');
        return next;
      },
      { replace: true },
    );
  }, [setSearchParams]);
  // `?trace_src=&trace_dst=` (lib/tracePath.ts) opens Path Mode on that trace
  // once the map and its subnets are in. Path Mode writes the same parameters
  // for the trace it has open, so only a URL it did not write is opened. A
  // link that says whose trace it is is opened each time it is followed: the
  // trace may be open already, as somebody else.
  const location = useLocation();
  const linkUser = traceLinkUser(location.state);
  const urlTrace = useMemo(() => readTraceUrl(searchParams), [searchParams]);
  const urlTraceKey = urlTrace ? JSON.stringify(urlTrace) : '';
  const [seenTrace, setSeenTrace] = useState({ url: urlTraceKey, location });
  const [pendingTrace, setPendingTrace] = useState(urlTrace ? { ...urlTrace, user: linkUser ?? '' } : null);
  if (urlTraceKey !== seenTrace.url || location !== seenTrace.location) {
    setSeenTrace({ url: urlTraceKey, location });
    const own = (location.state as Partial<typeof OWN_TRACE_STATE> | null)?.ownTrace === true;
    if (urlTrace && !own && (urlTraceKey !== seenTrace.url || linkUser !== null)) {
      setPendingTrace({ ...urlTrace, user: linkUser ?? '' });
    }
  }
  // `?path_test=&path_run=` draws the hops of a path test run on the map.
  const setUrlParams = useSetParams();
  const urlRun = useMemo(() => readRunUrl(searchParams), [searchParams]);
  const closeRun = useCallback(() => {
    if (urlRun) setUrlParams({ [PATH_TEST_PARAM]: null, [PATH_RUN_PARAM]: null });
  }, [urlRun, setUrlParams]);
  // `?fail=` names the failure set whose simulated result is on screen, so
  // the address is the link to that result and a reload asks for it again.
  // The picks being made may differ from it until Simulate failure is chosen:
  // the earlier result stays, marked as such.
  const appliedFail = useMemo(() => readFailure(searchParams), [searchParams]);
  const appliedFailKey = failureParam(appliedFail) ?? '';
  const [failMode, setFailMode] = useState(appliedFail.length > 0);
  const [failPicks, setFailPicks] = useState<FailurePick[]>(appliedFail);
  const [failNote, setFailNote] = useState('');
  // The saved path of the result drawn alone on the map; null draws them all.
  const [failSelected, setFailSelected] = useState<number | null>(null);
  const [seenFail, setSeenFail] = useState(appliedFailKey);
  if (appliedFailKey !== seenFail) {
    setSeenFail(appliedFailKey);
    setFailSelected(null);
    // A link to another result was followed: its picks replace those being made.
    if (appliedFail.length) {
      setFailMode(true);
      setFailPicks(appliedFail);
      setFailNote('');
    }
  }
  const failQuery = useFailureImpact(failMode ? toRequest(appliedFail) : null);
  // The query keeps the last result while the next runs; with nothing applied there is none to show.
  const failData = appliedFail.length ? failQuery.data : undefined;
  const narrowScreen = useMediaQuery(NARROW_QUERY);
  // While the picks differ from the result's, only the picks are drawn: the paths are those of the earlier picks.
  const failMarks = useMemo(
    () => failureMarks(samePicks(failPicks, appliedFail) ? failData : null, failPicks, failSelected),
    [failData, failPicks, appliedFail, failSelected],
  );
  // `?saved_path=` opens one saved path over the map.
  const savedPathDetail = useDetailParam(SAVED_PATH_PARAM, parseDetailId);
  // Search text behind the current highlight / open details pane, so the
  // Meraki tabs can mark the rows that matched.
  const [appliedSearch, setAppliedSearch] = useState('');
  const [highlightCount, setHighlightCount] = useState(0);
  // The banner's own wording for a highlight that is not a search (a map link with neighbors).
  const [highlightNote, setHighlightNote] = useState('');
  // null = automatic: all VPN tunnels on a small map, on demand on a large one.
  const [tunnelPref, setTunnelPref] = useState<boolean | null>(null);

  const containerRef = useRef<HTMLDivElement | null>(null);
  // The vis-network instance lives as long as the view (group and layout);
  // a data refresh is diffed into its DataSets.
  const mapRef = useRef<TopologyNetwork | null>(null);
  const networkRef = useRef<Network | null>(null);
  const nodesDSRef = useRef<DataSet<VisNode> | null>(null);
  const edgesDSRef = useRef<DataSet<VisEdge> | null>(null);
  const themeRef = useRef<TopoThemeColors | null>(null);
  const savedPositionsRef = useRef<Record<string, { x: number; y: number }>>({});
  const stpStateRef = useRef<Map<string, StpState>>(new Map());
  const originalColorsRef = useRef<{ nodes: [number | string, unknown][]; edges: [number | string, unknown][] } | null>(null);
  const savePosTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const nodeMetaRef = useRef<Map<number | string, NodeMeta>>(new Map());
  const edgeMetaRef = useRef<Map<number | string, EdgeMeta>>(new Map());
  const flashTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The pending auto-fit; one at a time, dropped with the network it was for.
  const fitTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Tidy-tree positions of the rendered graph; null in every other layout.
  const tidyPosRef = useRef<Map<number | string, XY> | null>(null);
  // What the tidy layout shows at the zoom now, and the update waiting for the
  // zoom to stop. `dimmed` is set while a search or path highlight is on.
  const detailRef = useRef<TidyDetail & { dimmed: boolean }>({ ...tidyDetail(1), dimmed: false });
  const detailTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The piece of its site each node of the tidy layout is framed in.
  const tidyPiecesRef = useRef<Map<number | string, string>>(new Map());
  const tidySourcesRef = useRef<Map<number | string, string>>(new Map());
  // Site frames that would enclose other sites' devices (tidy layout: pieces of sites).
  const crowdedSitesRef = useRef<Set<string>>(new Set());
  // Site frames of the tidy layout, kept until a node moves.
  const siteBoxesRef = useRef<SiteBoxes | null>(null);
  // Source regions of the tidy layout, worked out with the site frames.
  const sourceBoxesRef = useRef<SiteBoxes>(new Map());
  // Links of the tidy layout drawn here instead of by vis, which keeps them
  // hidden: those between two sources (routed over the sources instead of
  // across them) and those on a comb (a hub's links to its spokes).
  const routedEdgesRef = useRef<Set<number | string>>(new Set());
  // Of those, the links between two sources.
  const sourceLinksRef = useRef<Set<number | string>>(new Set());
  // The combs as the layout drew them, before any node was dragged.
  const tidyRoutesRef = useRef<Map<number | string, XY[]>>(new Map());
  // The polyline of every routed link, from live positions.
  const routesRef = useRef<Map<number | string, XY[]>>(new Map());
  // Routed links a highlighted path runs over, drawn even if a hidden tunnel.
  const pathRoutesRef = useRef<Set<number | string>>(new Set());
  // The routed link whose details are open, drawn selected.
  const selectedRouteRef = useRef<number | string | null>(null);
  const largeMapRef = useRef(false);
  const tunnelsByNodeRef = useRef<Map<number | string, TopologyEdge[]>>(new Map());
  // The node whose details are open; its VPN tunnels are always drawn.
  const revealedNodeRef = useRef<number | string | null>(null);
  const searchBlurTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Live utilization keyed by edge id, kept off the react-query cache so we
  // don't mutate cached data structures.
  const utilByEdgeRef = useRef<Map<number | string, UtilizationStreamEdge['utilization']>>(new Map());

  useEffect(() => {
    return () => {
      if (flashTimerRef.current) clearTimeout(flashTimerRef.current);
      if (searchBlurTimerRef.current) clearTimeout(searchBlurTimerRef.current);
    };
  }, []);

  const groupsQuery = useInventoryGroups();
  // A group the link names that this account cannot see (or that is gone) is
  // the all-groups map; the map waits for the group list to tell.
  const groupKnown = groupIsKnown(urlGroup, groupsQuery.isError ? null : groupsQuery.data?.map((g) => g.id));
  const groupFilter = groupKnown ? urlGroup : '';
  const groupPending = !!urlGroup && groupsQuery.isPending;
  const groupId = groupFilter ? parseInt(groupFilter, 10) : null;
  const topologyQuery = useTopology(groupId, !groupPending);
  const positionsQuery = useTopologyPositions();
  useEffect(() => {
    const changes = viewParams(groupFilter, layout, { util: utilOverlay, stp: stpOverlay, status: statusOverlay });
    const changed = Object.entries(changes).some(([k, v]) => (searchParams.get(k) ?? null) !== v);
    if (changed) setMapParams(changes);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- written when the view changes, not when the URL does
  }, [groupFilter, layout, utilOverlay, stpOverlay, statusOverlay]);
  useEffect(() => {
    if (!groupKnown) flash('That group is not available, showing all groups');
  }, [groupKnown]);
  // The focused device: the open details of an inventory device, kept in `?host=`.
  const focusedHost = typeof detailsNode?.id === 'number' ? detailsNode.id : null;
  useEffect(() => {
    if (pendingFocusRef.current != null) return;
    if (searchParams.get(HOST_PARAM) !== (focusedHost == null ? null : String(focusedHost))) {
      setMapParams({
        [HOST_PARAM]: focusedHost == null ? null : String(focusedHost),
        ...(focusedHost == null || focusedHost !== readFocus(searchParams) ? { [NEIGHBORS_PARAM]: null } : {}),
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- follows the details only
  }, [focusedHost]);
  // The user's saved views: applying one sets the group, layout and overlays
  // (the URL follows); a group this account cannot see falls back to all groups.
  const savedViews = useTopologyViews();
  const overlaysNow = { util: utilOverlay, stp: stpOverlay, status: statusOverlay };
  const [pickedViewId, setPickedViewId] = useState<number | null>(null);
  const currentView = matchingView(savedViews.data ?? [], groupFilter, layout, overlaysNow, pickedViewId);
  const applySavedView = (view: { id?: number; state: Parameters<typeof readViewState>[0] }) => {
    setPickedViewId(view.id ?? null);
    const next = readViewState(view.state);
    const visible = groupsQuery.isError ? null : groupsQuery.data?.map((g) => g.id);
    setGroupFilter(groupIsKnown(next.group, visible) ? next.group : '');
    setLayout(next.layout);
    setUtilOverlay(next.overlays.util);
    setStpOverlay(next.overlays.stp);
    setStatusOverlay(next.overlays.status);
  };
  const savePositions = useSaveTopologyPositions();
  const deletePositions = useDeleteTopologyPositions();
  const stpScan = useDiscoverTopologyStp();
  const overlayStatusQuery = useTopologyOverlayStatus(statusOverlay);

  const rawData = topologyQuery.data;
  const hasMeraki = !!rawData?.nodes.some((n) => n.meraki);
  // The deep search also finds the networks of inventory hosts (VLANs, routed ports).
  const hasDeepSearch = hasMeraki || !!rawData?.nodes.some((n) => n.in_inventory);
  const providersOnMap = useMemo(() => mapProviders(rawData), [rawData]);
  // A provider that is no longer on the map (its source was deleted) shows everything again.
  const activeFilter: SourceFilter =
    sourceFilter.startsWith('provider:') && !providersOnMap.includes(sourceFilter.slice('provider:'.length))
      ? 'all'
      : sourceFilter;
  const endDeviceCount = useMemo(() => rawData?.nodes.filter((n) => n.end_device).length ?? 0, [rawData]);
  const data = useMemo(
    () => withoutEndDevices(filterBySource(rawData, activeFilter), showEndDevices),
    [rawData, activeFilter, showEndDevices],
  );
  const backbone = useMemo(() => catoBackbone(data), [data]);
  const backboneRef = useRef(backbone);
  backboneRef.current = backbone;
  const tunnelCount = useMemo(
    () => data?.edges.filter((e) => TUNNEL_PROTOCOLS.has(e.protocol ?? '') && !backbone.has(e.id)).length ?? 0,
    [data, backbone],
  );
  const showAllTunnels = tunnelPref ?? tunnelCount <= AUTO_HIDE_TUNNELS;
  const showAllTunnelsRef = useRef(showAllTunnels);
  const overlayCount = enabledOverlayCount({ util: utilOverlay, stp: stpOverlay, status: statusOverlay });
  const eventsBadge = badgeText(stpBadge + changeBadge);
  const addableCount = useMemo(() => buildInventoryAddRows(data?.nodes ?? []).length, [data]);
  const addableBadge = badgeText(addableCount);
  showAllTunnelsRef.current = showAllTunnels;
  const positions = positionsQuery.data;
  // Debounce the deep (server-side) search so typing doesn't fire a request
  // per keystroke; the local name/IP match stays instant.
  const debouncedSearch = useDebouncedValue(search);
  // A pasted URL or UNC path searches for its host, here and in the local match.
  const deepSearch = useTopologyDeepSearch(hasDeepSearch ? searchTerms(debouncedSearch).join(' ') : '');
  const statusByHostRef = useRef<Map<number, TopologyHostStatus>>(new Map());
  // Status overlay monitoring state of the links (by edge id) and the
  // integration devices, and the marks drawn last frame that lead to alerts.
  const linkStatusRef = useRef<Map<number | string, TopologyLinkMonitoring>>(new Map());
  const entityStatusRef = useRef<Map<string, TopologyEntityMonitoring>>(new Map());
  const markHitsRef = useRef<MarkHit[]>([]);
  // The map background, read once per theme: it rings each mark and is the glyph colour.
  const markInkRef = useRef<{ theme: TopoThemeColors | null; ink: string }>({ theme: null, ink: '' });
  const navigate = useNavigate();

  // Hook up theme colors once on mount.
  useEffect(() => {
    themeRef.current = getTopoThemeColors();
  }, []);

  // Sync saved positions from server.
  useEffect(() => {
    if (positions) savedPositionsRef.current = { ...positions };
  }, [positions]);

  // Sync change badge from topology fetch.
  const [prevUnackChanges, setPrevUnackChanges] = useState(data?.unacknowledged_changes);
  if (data?.unacknowledged_changes !== prevUnackChanges) {
    setPrevUnackChanges(data?.unacknowledged_changes);
    if (data?.unacknowledged_changes != null) setChangeBadge(data.unacknowledged_changes);
  }

  // Initial STP event badge fetch.
  useEffect(() => {
    fetchTopologyStpEvents(true, 1)
      .then((r) => setStpBadge(r.unacknowledged_count ?? 0))
      .catch(() => {});
  }, []);

  // The view: a new group or layout builds a new vis-network instance; any
  // other change (a refresh, a filter) is diffed into the one drawn.
  const viewKey = `${groupId ?? 'all'}|${layout}`;
  // A filter change keeps the instance but fits the view to what is left.
  const filterKey = `${activeFilter}|${showEndDevices}`;
  const fittedFilterRef = useRef(filterKey);

  // Draw the map once the data and the saved positions are in, and on every
  // change to either, to the layout or to the group.
  useEffect(() => {
    if (!data || !positions || !containerRef.current) return;
    if (!data.nodes.length) {
      destroyNetwork();
      return;
    }
    // A device added to the inventory comes back under its host id: it keeps
    // the position it was pinned at under the id it had before.
    Object.assign(savedPositionsRef.current, carriedPositions(data.nodes, savedPositionsRef.current));
    // The live copy, not the query's: it has the nodes moved since the page opened.
    const created = renderGraph(data, savedPositionsRef.current, layout, viewKey);
    const refit = !created && fittedFilterRef.current !== filterKey;
    fittedFilterRef.current = filterKey;
    if (refit) scheduleFit();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, positions, layout, viewKey]);

  // Cleanup on unmount.
  useEffect(() => {
    return () => {
      if (savePosTimerRef.current) clearTimeout(savePosTimerRef.current);
      destroyNetwork();
    };
  }, []);

  // Util overlay stream. It reads the latest data through a ref, since the
  // stream outlives the render that opened it; the stream itself closes
  // while the tab is hidden.
  const applyUtilizationRef = useRef<(edges: UtilizationStreamEdge[]) => void>(() => {});
  applyUtilizationRef.current = applyUtilizationUpdate;
  useEffect(() => {
    if (!utilOverlay) return;
    return openUtilizationStream(30, (edges) => applyUtilizationRef.current(edges), groupId);
  }, [utilOverlay, groupId]);

  useEffect(() => {
    refreshEdgeStyles();
    refreshNodeStyles();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [utilOverlay]);

  // STP overlay loading.
  useEffect(() => {
    if (!stpOverlay) {
      stpStateRef.current = new Map();
      refreshEdgeStyles();
      return;
    }
    let cancelled = false;
    fetchTopologyStpState(groupFilter || null, null, stpAllVlans ? 1 : stpVlan, 20000)
      .then((r) => {
        if (cancelled) return;
        const map = new Map<string, StpState>();
        for (const row of r.states ?? []) {
          map.set(stpPortKey(row.host_id, row.interface_name ?? ''), row);
        }
        stpStateRef.current = map;
        setStpBadge(r.unacknowledged_events ?? 0);
        refreshEdgeStyles();
        if ((r.count ?? 0) === 0) {
          flash('No STP data yet. Click "Scan STP" to poll devices.');
        }
      })
      .catch((e: Error) => {
        if (cancelled) return;
        setStpOverlay(false);
        stpStateRef.current = new Map();
        flash(`Failed to load STP overlay: ${e.message}`);
      });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stpOverlay, stpVlan, stpAllVlans, groupFilter]);

  useEffect(() => {
    syncTunnelVisibility();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showAllTunnels]);

  // Opening a device's details draws its VPN tunnels; closing hides them again.
  useEffect(() => {
    const prev = revealedNodeRef.current;
    const next = detailsNode?.id ?? null;
    if (prev === next) return;
    revealedNodeRef.current = next;
    syncTunnelVisibility([prev, next].filter((id) => id != null));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailsNode]);

  // The routed link whose details are open is drawn selected.
  useEffect(() => {
    const id = detailsEdge && routedEdgesRef.current.has(detailsEdge.id) ? detailsEdge.id : null;
    if (selectedRouteRef.current === id) return;
    selectedRouteRef.current = id;
    networkRef.current?.redraw();
  }, [detailsEdge]);

  // Refresh edge labels in-place when toggled.
  useEffect(() => {
    refreshEdgeStyles();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [labelsVisible]);

  // Status overlay: rebuild the per-host map and restyle when toggle flips
  // or fresh data arrives. The map keys on host_id (number), but topology
  // node ids include external neighbors with string ids -- those have no
  // status data and are skipped during apply.
  useEffect(() => {
    if (!statusOverlay) {
      statusByHostRef.current = new Map();
      linkStatusRef.current = new Map();
      entityStatusRef.current = new Map();
      markHitsRef.current = [];
      refreshNodeStyles();
      refreshEdgeStyles();
      return;
    }
    const next = new Map<number, TopologyHostStatus>();
    for (const h of overlayStatusQuery.data?.hosts ?? []) next.set(h.host_id, h);
    statusByHostRef.current = next;
    linkStatusRef.current = indexLinks(overlayStatusQuery.data);
    entityStatusRef.current = indexEntities(overlayStatusQuery.data?.entities);
    refreshNodeStyles();
    refreshEdgeStyles();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [statusOverlay, overlayStatusQuery.data]);

  // Apply settings tweaks live. Not keyed on `layout`: a layout change builds
  // a new instance that already takes these settings, and re-applying them
  // here would restart its stabilization.
  useEffect(() => {
    const network = networkRef.current;
    if (!network) return;
    if (layout.startsWith('hierarchical-')) {
      network.setOptions({
        layout: {
          hierarchical: { nodeSpacing: spacing, levelSeparation: Math.round(edgeLen * 0.78) },
        },
      });
    } else if (layout === 'physics') {
      network.setOptions({
        physics: {
          enabled: true,
          barnesHut: {
            gravitationalConstant: -repulsion,
            springLength: edgeLen,
            avoidOverlap: 0.3,
          },
        },
      });
      network.stabilize(200);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [spacing, repulsion, edgeLen]);

  function destroyNetwork() {
    // A fit queued for this instance has nothing left to fit.
    if (fitTimerRef.current) clearTimeout(fitTimerRef.current);
    fitTimerRef.current = null;
    mapRef.current?.destroy();
    networkRef.current = null;
    nodesDSRef.current = null;
    edgesDSRef.current = null;
    // Highlight colours saved from the instance destroyed mean nothing to the next.
    originalColorsRef.current = null;
  }

  function flash(msg: string) {
    setActionMsg(msg);
    if (flashTimerRef.current) clearTimeout(flashTimerRef.current);
    flashTimerRef.current = setTimeout(() => {
      flashTimerRef.current = null;
      setActionMsg(null);
    }, 4000);
  }

  function buildNodeMeta(d: typeof data): Map<number | string, NodeMeta> {
    const m = new Map<number | string, NodeMeta>();
    if (!d) return m;
    for (const n of d.nodes) m.set(n.id, { raw: n });
    return m;
  }

  function assignParallelEdgeRoundness(edges: TopologyEdge[]): Map<number | string, EdgeMeta> {
    const meta = new Map<number | string, EdgeMeta>();
    const pairMap: Record<string, TopologyEdge[]> = {};
    for (const e of edges) {
      const a = String(e.from) < String(e.to) ? e.from : e.to;
      const b = a === e.from ? e.to : e.from;
      const key = `${a}||${b}`;
      if (!pairMap[key]) pairMap[key] = [];
      pairMap[key].push(e);
    }
    for (const group of Object.values(pairMap)) {
      if (group.length <= 1) {
        meta.set(group[0].id, { raw: group[0], roundness: 0.4, parallel: false });
      } else {
        const step = 0.5 / group.length;
        group.forEach((e, i) => {
          meta.set(e.id, { raw: e, roundness: 0.15 + step * i, parallel: true });
        });
      }
    }
    return meta;
  }

  // The soft glow behind nodes and links. Canvas shadows are by far the
  // most expensive thing drawn, so a large map goes without.
  function glow(color: string, size: number) {
    return largeMapRef.current || !size ? { enabled: false } : { enabled: true, color, size, x: 0, y: 0 };
  }

  // The tunnels the VPN Tunnels button hides and shows: all but the Cato backbone.
  function optionalTunnel(e: TopologyEdge): boolean {
    return TUNNEL_PROTOCOLS.has(e.protocol ?? '') && !backboneRef.current.has(e.id);
  }

  // Whether vis draws the link: not a routed one, nor a tunnel that is hidden.
  function visHidden(e: TopologyEdge): boolean {
    return routedEdgesRef.current.has(e.id) || tunnelHidden(e) || farHidden(e);
  }

  // Zoomed far out only the tunnels are drawn, unless a highlight is on.
  function farHidden(e: TopologyEdge): boolean {
    const detail = detailRef.current;
    return !!tidyPosRef.current && detail.far && !detail.dimmed && !TUNNEL_PROTOCOLS.has(e.protocol ?? '');
  }

  function nodeDetail(n: TopologyNode) {
    const far = !!tidyPosRef.current && detailRef.current.far;
    const named = !tidyPosRef.current || detailRef.current.names;
    const icon = nodeIconUrl(n);
    return {
      label: named ? (tidyPosRef.current ? tidyLabel(n.label) : n.label) : '',
      shape: far ? 'dot' : icon ? 'circularImage' : nodeShapeOf(n),
      size: far ? FAR_DOT_SIZE : nodeSize(n),
    };
  }

  // A link's label and line at the zoom now: port names show close up, what an
  // overlay says of the link (load, STP state, down) at any zoom.
  function edgeDetail(overlay: ReturnType<typeof edgeOverlayProps>) {
    const tidy = !!tidyPosRef.current;
    const { line, ports } = detailRef.current;
    const shown = labelsVisible && (!tidy || ports || overlay.noted);
    return {
      label: shown ? overlay.label : '',
      width: tidy ? overlay.width * line : overlay.width,
      dashes: tidy && overlay.dashes ? overlay.dashes.map((d) => d * line) : overlay.dashes,
    };
  }

  // Redraw the tidy map's nodes and links for the zoom, once it stops moving.
  function watchDetail(scale: number) {
    if (!tidyPosRef.current) return;
    const next = { ...tidyDetail(scale), dimmed: !!originalColorsRef.current };
    if (detailTimerRef.current) clearTimeout(detailTimerRef.current);
    detailTimerRef.current = null;
    const now = detailRef.current;
    if (sameDetail(now, next) && now.dimmed === next.dimmed) return;
    detailTimerRef.current = setTimeout(() => {
      detailTimerRef.current = null;
      applyDetail(next);
    }, 60);
  }

  function applyDetail(next: TidyDetail & { dimmed: boolean }) {
    const network = networkRef.current;
    const nodesDS = nodesDSRef.current;
    const edgesDS = edgesDSRef.current;
    if (!network || !nodesDS || !edgesDS || !tidyPosRef.current) return;
    detailRef.current = next;
    const at = network.getPositions();
    // With their place as it is now: an update must not move a dragged node.
    nodesDS.update([...nodeMetaRef.current.values()].flatMap(({ raw }) => {
      const pos = at[raw.id as never];
      return pos ? [{ id: raw.id, ...nodeDetail(raw), x: pos.x, y: pos.y }] : [];
    }) as never);
    edgesDS.update([...edgeMetaRef.current.values()].map(({ raw }) => {
      const { label, width, dashes } = edgeDetail(edgeOverlayProps(raw));
      // A highlight has widened the links it picked out: left as they are.
      return { id: raw.id, hidden: visHidden(raw), ...(next.dimmed ? {} : { label, width, dashes }) };
    }) as never);
    network.redraw();
  }

  function tunnelHidden(e: TopologyEdge): boolean {
    if (showAllTunnelsRef.current || !optionalTunnel(e)) return false;
    const revealed = revealedNodeRef.current;
    return revealed == null || (e.from !== revealed && e.to !== revealed);
  }

  // Re-apply which VPN tunnels are drawn: all of them, or just those of the
  // given nodes when only a selection changed.
  function syncTunnelVisibility(nodeIds?: (number | string)[]) {
    const edgesDS = edgesDSRef.current;
    if (!edgesDS) return;
    const lists = nodeIds
      ? nodeIds.map((id) => tunnelsByNodeRef.current.get(id) ?? [])
      : [...tunnelsByNodeRef.current.values()];
    const updates = new Map<number | string, { id: number | string; hidden: boolean }>();
    for (const list of lists) {
      for (const e of list) updates.set(e.id, { id: e.id, hidden: visHidden(e) });
    }
    if (updates.size) edgesDS.update([...updates.values()] as never);
    // The routed links are drawn by drawMerakiSites, whatever vis redraws.
    networkRef.current?.redraw();
  }

  function buildVisNode(n: TopologyNode, savedPos: Record<string, { x: number; y: number }>, circularXY?: { x: number; y: number }): VisNode {
    const tc = themeRef.current ?? getTopoThemeColors();
    const overlay = nodeOverlayProps(n, tc);
    const iconUrl = nodeIconUrl(n);
    const detail = nodeDetail(n);
    const tidyXY = tidyPosRef.current?.get(n.id);
    const node: VisNode = {
      id: n.id as never,
      label: detail.label,
      title: nodeTooltip(n),
      shape: detail.shape,
      image: iconUrl,
      color: overlay.color,
      opacity: overlay.opacity ?? 1,
      size: detail.size,
      borderWidth: overlay.borderWidth,
      borderWidthSelected: 4,
      shapeProperties: { borderDashes: isManagedNode(n) ? false : [5, 5] },
      shadow: glow(overlay.shadowColor, overlay.shadowSize),
      font: {
        color: tc.nodeFont,
        size: 12,
        face: 'Inter, sans-serif',
        strokeWidth: 3,
        strokeColor: tc.nodeFontStroke,
      },
    };
    const key = String(n.id);
    if (savedPos[key]) {
      (node as Record<string, unknown>).x = savedPos[key].x;
      (node as Record<string, unknown>).y = savedPos[key].y;
      (node as Record<string, unknown>).fixed = { x: true, y: true };
      (node as Record<string, unknown>).physics = false;
    } else if (tidyXY) {
      (node as Record<string, unknown>).x = tidyXY.x;
      (node as Record<string, unknown>).y = tidyXY.y;
      (node as Record<string, unknown>).physics = false;
    } else if (n.x != null && n.y != null) {
      // Meraki sites arrive pre-arranged; keeping them out of the physics
      // simulation is what lets a large organization open instantly. They
      // stay draggable, and a drag pins them like any other node.
      (node as Record<string, unknown>).x = n.x;
      (node as Record<string, unknown>).y = n.y;
      (node as Record<string, unknown>).physics = false;
    } else if (circularXY) {
      (node as Record<string, unknown>).x = circularXY.x;
      (node as Record<string, unknown>).y = circularXY.y;
    }
    return node;
  }

  // The node's monitoring state while the status overlay is on.
  function monitoringMark(n: TopologyNode) {
    if (!statusOverlay) return null;
    const host = typeof n.id === 'number' ? statusByHostRef.current.get(n.id)?.monitoring : undefined;
    return nodeMonitoringMark(n, host, entityStatusRef.current);
  }

  function nodeOverlayProps(
    n: TopologyNode,
    tc: TopoThemeColors,
  ): { color: ReturnType<typeof nodeColor>; borderWidth: number; shadowColor: string; shadowSize: number; opacity?: number } {
    const baseColor = nodeColor(n, tc);
    const baseBorder = integrationProblem(n) ? 4 : isManagedNode(n) ? 2.5 : 1.5;
    const pctRaw = n.ipam_utilization_pct;
    const hasIpamUtil = utilOverlay && pctRaw != null && !Number.isNaN(Number(pctRaw));

    // Util overlay wins over status overlay because util is a live metric
    // and the borders/shadows already encode the same dimension.
    if (hasIpamUtil) {
      const pct = Math.max(0, Math.min(100, Number(pctRaw)));
      const utilHex = utilColor(pct, tc.status).color;
      return {
        color: withBorder(baseColor, utilHex),
        borderWidth: n.in_inventory ? 5 : 3,
        shadowColor: utilShadow(pct, tc.status),
        shadowSize: n.in_inventory ? 22 : 12,
      };
    }

    // Monitoring state next: a down (root cause) or degraded device gets a
    // thick ring, one unreachable behind a down host is dimmed. The marks
    // drawn beside the node (drawMonitoringMarks) carry the shapes.
    const mark = monitoringMark(n);
    if (mark && (mark.reach === 'down' || mark.reach === 'degraded')) {
      const ring = mark.reach === 'down' ? tc.status.danger : tc.status.warning;
      return {
        color: withBorder(baseColor, ring),
        borderWidth: n.in_inventory ? 5 : 3,
        shadowColor: withAlpha(ring, 0.5),
        shadowSize: n.in_inventory ? 22 : 12,
      };
    }
    if (mark?.reach === 'unreachable') {
      return {
        color: withBorder(baseColor, tc.status.muted),
        borderWidth: baseBorder,
        shadowColor: withAlpha(tc.status.muted, 0.2),
        shadowSize: 4,
        opacity: 0.4,
      };
    }

    if (statusOverlay && typeof n.id === 'number') {
      const status = statusByHostRef.current.get(n.id);
      const badge = statusBadge(status, tc.status);
      if (badge) {
        return {
          color: withBorder(baseColor, badge.color),
          borderWidth: n.in_inventory ? 5 : 3,
          shadowColor: badge.shadow,
          shadowSize: n.in_inventory ? 22 : 12,
        };
      }
    }

    return {
      color: baseColor,
      borderWidth: baseBorder,
      shadowColor: baseColor.border,
      // The tidy layout is drawn flat; only an overlay makes a device glow.
      shadowSize: tidyPosRef.current ? 0 : isManagedNode(n) ? 18 : 8,
    };
  }

  // Pick a single worst-severity color for a host. critical/high/audit-critical
  // dominate; medium and warning give a softer amber; low/info still light up
  // so operators can see the device "has something" without it screaming.
  function statusBadge(s: TopologyHostStatus | undefined, colors: TopoThemeColors['status']) {
    if (!s) return null;
    const audit: AuditSeverity | null = s.audit_worst;
    const err: ErrorSeverity | null = s.errors_worst;
    const hasDrift = s.drift_open > 0;
    if (audit === 'critical' || err === 'critical') {
      return { color: colors.danger, shadow: withAlpha(colors.danger, 0.5), tier: 'critical' as const };
    }
    if (audit === 'high' || err === 'high') {
      const high = mixColors(colors.danger, colors.warning, 0.5);
      return { color: high, shadow: withAlpha(high, 0.45), tier: 'high' as const };
    }
    if (audit === 'medium' || err === 'warning' || hasDrift) {
      return { color: colors.warning, shadow: withAlpha(colors.warning, 0.4), tier: 'medium' as const };
    }
    if (audit === 'low' || audit === 'info' || err === 'info') {
      return { color: colors.info, shadow: withAlpha(colors.info, 0.35), tier: 'low' as const };
    }
    return null;
  }

  // Worst-of-endpoints status color for an edge -- so a link to/from a
  // device with active errors lights up too.
  function edgeStatusColor(e: TopologyEdge, colors: TopoThemeColors['status']): string | null {
    if (!statusOverlay) return null;
    const fromId = typeof e.from === 'number' ? e.from : null;
    const toId = typeof e.to === 'number' ? e.to : null;
    const fromBadge = fromId != null ? statusBadge(statusByHostRef.current.get(fromId), colors) : null;
    const toBadge = toId != null ? statusBadge(statusByHostRef.current.get(toId), colors) : null;
    const rank = { critical: 0, high: 1, medium: 2, low: 3 } as const;
    const candidates = [fromBadge, toBadge].filter(Boolean) as NonNullable<typeof fromBadge>[];
    if (!candidates.length) return null;
    candidates.sort((a, b) => rank[a.tier] - rank[b.tier]);
    return candidates[0].color;
  }

  function edgeOverlayProps(edge: TopologyEdge) {
    const tc = themeRef.current ?? getTopoThemeColors();
    const util = utilByEdgeRef.current.get(edge.id) ?? edge.utilization;
    const hasUtil = utilOverlay && util && util.utilization_pct != null;
    const utilPct = hasUtil && util ? util.utilization_pct : 0;
    const utilWidth = hasUtil && util ? (util.width ?? (2 + (utilPct / 100) * 6)) : 2;
    const utilColorOverride = hasUtil && util ? (util.color ?? utilColor(utilPct, tc.status)) : null;
    const stp = stpOverlay && edge.from_host_id && edge.source_interface
      ? stpStateRef.current.get(stpPortKey(edge.from_host_id, edge.source_interface))
      : null;
    const stpStl = stp ? stpStyle(stp.port_state, tc.status) : null;
    const srcIface = abbreviateInterface(edge.source_interface);
    const tgtIface = abbreviateInterface(edge.target_interface);
    let label = [srcIface, tgtIface].filter(Boolean).join(' → ') || '';
    if (hasUtil) label = `${label ? label + ' ' : ''}(${utilPct}%)`;
    if (stpStl && stp) {
      const role = stp.port_role ? `/${stp.port_role}` : '';
      label = `${label ? label + ' ' : ''}[STP:${stp.port_state}${role}]`;
    }
    const flat = tidyPosRef.current ? tidyLine(edge.protocol) : null;
    const protocolColor = flat
      ? { color: flat.color, highlight: flat.color, hover: flat.color, opacity: TUNNEL_PROTOCOLS.has(edge.protocol ?? '') ? 0.55 : 0.9 }
      : edgeProtocolColor(edge.protocol, tc);
    const baseProtocolShadow = withAlpha(protocolColor.color, edge.protocol === 'inferred-fdb' ? 0.25 : 0.3);
    const protoDash: false | number[] = stpStl ? stpStl.dashes
      : flat ? flat.dashes
      : edgeProtocolDashes(edge.protocol);
    // An integration VPN tunnel / WAN uplink reported down (danger) or degraded (warning).
    const linkStatusColor = edgeStatusLinkColor(edge, tc.status);
    const plainWidth = flat && !hasUtil ? flat.width : utilWidth;
    const baseWidth = edge.protocol === 'stack' ? Math.max(plainWidth, 4) : plainWidth;
    // Status overlay paints the edge with the worst-endpoint badge color
    // *only* when neither STP nor live-util is overriding (those are more
    // semantically loaded and the operator is already getting a heatmap
    // signal on the endpoints).
    const statusHex = !stpStl && !hasUtil ? edgeStatusColor(edge, tc.status) : null;
    const statusShadow = statusHex ? withAlpha(statusHex, 0.4) : null;

    const props = {
      label,
      // The label says more than the two port names: an overlay's note.
      noted: !!(hasUtil || stpStl),
      title: label,
      color: stpStl
        ? stpStl.color
        : (utilColorOverride || (statusHex ? { color: statusHex, highlight: statusHex, hover: statusHex, opacity: 0.9 } : (linkStatusColor ?? protocolColor))),
      width: stpStl ? Math.max(utilWidth, stpStl.width) : (statusHex ? Math.max(utilWidth, 3) : baseWidth),
      dashes: protoDash,
      shadowColor: stpStl
        ? stpStl.shadow
        : (hasUtil ? utilShadow(utilPct, tc.status) : (statusShadow ?? baseProtocolShadow)),
      glow: tidyPosRef.current && !stpStl && !hasUtil && !statusHex ? 0 : 6,
    };
    // Monitoring state of the link (status overlay): a down end draws it
    // dotted in the danger colour, a critical interface draws it wider; the
    // label and tooltip say which. STP keeps its own styling.
    const link = statusOverlay && !stpStl ? linkMark(linkStatusRef.current.get(edge.id)) : null;
    if (!link) return props;
    const tags = [link.down ? 'DOWN' : '', link.critical ? 'CRITICAL' : ''].filter(Boolean).join(' ');
    const down = tc.status.danger;
    return {
      ...props,
      label: tags ? `${props.label ? props.label + ' ' : ''}[${tags}]` : props.label,
      title: [props.label, ...link.lines].filter(Boolean).join('\n'),
      color: link.down ? { color: down, highlight: down, hover: down, opacity: 1 } : props.color,
      width: Math.max(props.width, link.down ? 4 : 0) + (link.critical ? 2 : 0),
      dashes: link.down ? [2, 6] : props.dashes,
      shadowColor: link.down ? withAlpha(down, 0.5) : props.shadowColor,
      noted: props.noted || !!tags,
      glow: link.down ? 6 : props.glow,
    };
  }

  function buildVisEdge(e: TopologyEdge, roundness: number): VisEdge {
    const tc = themeRef.current ?? getTopoThemeColors();
    const overlay = edgeOverlayProps(e);
    const shown = edgeDetail(overlay);
    return {
      id: e.id as never,
      from: e.from as never,
      to: e.to as never,
      label: shown.label,
      color: overlay.color,
      dashes: shown.dashes,
      width: shown.width,
      hoverWidth: 0.5,
      selectionWidth: 1,
      hidden: visHidden(e),
      shadow: glow(overlay.shadowColor, overlay.glow),
      font: { size: 9, color: tc.edgeFont, strokeWidth: 2, strokeColor: tc.edgeFontStroke, align: 'middle' },
      smooth: edgeSmooth(e, roundness),
      title: overlay.title || undefined,
    } as VisEdge;
  }

  // Tidy tree: links run straight and tunnels in an arc. A link between two nodes of the same row bows out instead, so
  // it does not run straight through the nodes side by side between them.
  // Other links are straight, unless two of them join the same two nodes.
  function edgeSmooth(e: TopologyEdge, roundness: number) {
    const tidy = tidyPosRef.current;
    if (!tidy) return { enabled: true, type: 'continuous', roundness };
    const a = tidy.get(e.from);
    const b = tidy.get(e.to);
    if (a && b && a.y === b.y) return { enabled: true, type: 'curvedCW', roundness: 0.1 + roundness / 2 };
    if (edgeMetaRef.current.get(e.id)?.parallel) return { enabled: true, type: 'curvedCW', roundness: roundness / 2 };
    if (TUNNEL_PROTOCOLS.has(e.protocol ?? '')) return { enabled: true, type: 'curvedCW', roundness: 0.18 };
    return { enabled: false, type: 'continuous', roundness: 0 };
  }

  function siteFrame() {
    return tidyPosRef.current ? TIDY_SITE_FRAME : SITE_FRAME;
  }

  // The frame a site member is drawn in: its site, or in the tidy layout the
  // piece of its site the tree placed it in.
  function frameKey(id: number | string, site: string): string {
    return (tidyPosRef.current && tidyPiecesRef.current.get(id)) || site;
  }

  // The site frame a node is drawn in, or '' for none: its own site's, or in
  // the tidy layout the site the layout drew an inventory device in (one
  // whose linked neighbours are all in that site).
  function nodeFrameKey(node: TopologyNode): string {
    const ref = node.meraki;
    // The two firewalls of a CARP pair (two sources) share one frame.
    if (ref?.box) return frameKey(node.id, `box|${ref.box}`);
    if (ref?.site_id) return frameKey(node.id, merakiNodeKey(ref.org_ref, ref.site_id));
    const piece = tidyPosRef.current ? tidyPiecesRef.current.get(node.id) : undefined;
    return piece?.startsWith('m:') ? piece : '';
  }

  // Which Meraki site frames to leave out because they would swallow other
  // sites' devices. Only the tidy layout has positions stable enough to tell.
  function refreshCrowdedSites() {
    const network = networkRef.current;
    siteBoxesRef.current = null;
    if (!network || !tidyPosRef.current) {
      crowdedSitesRef.current = new Set();
      return;
    }
    const live = network.getPositions();
    const placed: { group: string; x: number; y: number }[] = [];
    for (const meta of nodeMetaRef.current.values()) {
      const pos = live[meta.raw.id as never];
      if (!pos) continue;
      placed.push({ group: nodeFrameKey(meta.raw), x: pos.x, y: pos.y });
    }
    const frame = siteFrame();
    crowdedSitesRef.current = crowdedGroups(placed, frame.padX, frame.padY);
  }

  // Draw `d`: a new vis-network instance when the view key (group and layout)
  // changed, otherwise the changes only, into the instance drawn, which keeps
  // its viewport, selection, dragged nodes and settled layout. Returns
  // whether a new instance was built.
  function renderGraph(
    d: typeof data,
    savedPos: Record<string, { x: number; y: number }>,
    mode: LayoutMode,
    viewKey: string,
  ): boolean {
    const container = containerRef.current;
    if (!d || !container) return false;
    const map = (mapRef.current ??= new TopologyNetwork());
    const reuse = map.keeps(container, viewKey);
    themeRef.current = getTopoThemeColors();
    const isTidy = mode === 'tidy';
    const wasLarge = largeMapRef.current;
    const large = d.nodes.length > LARGE_MAP_NODES || d.edges.length > LARGE_MAP_EDGES;
    largeMapRef.current = large;
    const previousTidy = tidyPosRef.current;
    const tidy = isTidy ? tidyTree(d.nodes, d.edges) : null;
    tidyPosRef.current = tidy?.positions ?? null;
    tidyPiecesRef.current = tidy?.pieces ?? new Map();
    tidySourcesRef.current = tidy?.sources ?? new Map();
    const sourceLinks = new Set<number | string>();
    if (tidy) {
      // The sources as laid out: an inventory device drawn in a site is in its source.
      const sourceOf = tidy.sources;
      if (new Set(sourceOf.values()).size > 1) {
        for (const e of d.edges) if (sourceOf.get(e.from) !== sourceOf.get(e.to)) sourceLinks.add(e.id);
      }
    }
    sourceLinksRef.current = sourceLinks;
    tidyRoutesRef.current = tidy?.routes ?? new Map();
    routedEdgesRef.current = new Set([...sourceLinks, ...tidyRoutesRef.current.keys()]);
    routesRef.current = new Map();

    const tunnels = new Map<number | string, TopologyEdge[]>();
    for (const e of d.edges) {
      if (!optionalTunnel(e)) continue;
      for (const end of [e.from, e.to]) {
        const list = tunnels.get(end);
        if (list) list.push(e);
        else tunnels.set(end, [e]);
      }
    }
    tunnelsByNodeRef.current = tunnels;

    nodeMetaRef.current = buildNodeMeta(d);
    edgeMetaRef.current = assignParallelEdgeRoundness(d.edges);
    // A map redrawn in place keeps its zoom; a new one is fitted, then watched.
    if (!reuse) detailRef.current = { ...tidyDetail(1), dimmed: false };

    const isHier = mode.startsWith('hierarchical-');
    const isCircular = mode === 'circular';
    const allPinned =
      d.nodes.length > 0 && d.nodes.every((n) => savedPos[String(n.id)] || (n.x != null && n.y != null));
    const usePhysics = mode === 'physics' && !allPinned;

    // Where nodes go that have no saved, tidy or pre-arranged place: round a
    // circle in a new circular layout; next to their neighbours when added
    // to a map already drawn, so the rest of the map stays where it is.
    const placeXY = reuse
      ? isTidy ? new Map<number | string, XY>() : seededPlaces(d, savedPos)
      : isCircular ? circlePlaces(d, savedPos) : new Map<number | string, XY>();

    const visNodes = d.nodes.map((n) => buildVisNode(n, savedPos, placeXY.get(n.id)));
    const visEdges = d.edges.map((e) => buildVisEdge(e, edgeMetaRef.current.get(e.id)?.roundness ?? 0.4));

    const created = map.show(container, viewKey, visNodes, visEdges, () => {
      let layoutConfig: Record<string, unknown> = {};
      if (isHier) {
        const direction = mode.split('-')[1];
        layoutConfig = {
          hierarchical: { direction, sortMethod: 'hubsize', nodeSpacing: spacing, levelSeparation: 180 },
        };
      }
      const options: VisOptions = {
        nodes: { brokenImage: '/static/img/topo/unknown.svg' },
        physics: {
          enabled: isCircular || isTidy ? false : usePhysics,
          barnesHut: {
            gravitationalConstant: -repulsion,
            centralGravity: 0.15,
            springLength: edgeLen,
            springConstant: 0.025,
            damping: 0.12,
            avoidOverlap: 0.5,
          },
          stabilization: { iterations: 300, updateInterval: 20 },
        },
        interaction: {
          // Links stay drawn while panning and zooming, even on a large map:
          // without the glow they are cheap, and a map that blinks its links
          // out on every scroll is harder to follow than one a little slower.
          hover: !large,
          tooltipDelay: 150,
          navigationButtons: false,
          keyboard: { enabled: true },
          zoomSpeed: 0.6,
        },
        layout: { improvedLayout: !large, ...layoutConfig },
        edges: { smooth: { enabled: true, type: 'continuous', roundness: 0.4 } },
      };
      return options;
    });
    // A fit queued for the instance just replaced must not fire on this one.
    if (created) cancelFit();
    const parts = map.current!;
    const network = parts.network;
    networkRef.current = network;
    nodesDSRef.current = parts.nodes;
    edgesDSRef.current = parts.edges;

    if (!created) {
      if (large !== wasLarge) network.setOptions({ interaction: { hover: !large } });
      if (tidy) {
        // The tidy tree is worked out from the whole graph: a node or link
        // added or removed moves the nodes the tree places (not those pinned).
        const moves: VisNode[] = [];
        for (const [id, at] of tidy.positions) {
          const before = previousTidy?.get(id);
          if (savedPos[String(id)] || (before && before.x === at.x && before.y === at.y)) continue;
          moves.push({ id: id as never, x: at.x, y: at.y });
        }
        if (moves.length) parts.nodes.update(moves);
      }
      refreshCrowdedSites();
      // A highlight dims colours the refresh may just have replaced: it is
      // dropped (a path is drawn again by its own effect).
      if (originalColorsRef.current) {
        restoreOriginalColors();
        // The lit devices are gone, so the banner and the address must not claim them.
        setHighlightCount(0);
        setHighlightNote('');
        if (searchParams.has(NEIGHBORS_PARAM)) setMapParams({ [NEIGHBORS_PARAM]: null });
      }
      network.redraw();
      return false;
    }

    // Bound once per instance; the handlers are read through the ref.
    network.on('click', (params: MapPointerParams) => mapHandlersRef.current.click(params));
    network.on('dragging', (params: MapPointerParams) => mapHandlersRef.current.dragging(params));
    network.on('dragEnd', (params: MapPointerParams) => mapHandlersRef.current.dragEnd(params));
    network.on('oncontext', (params: MapPointerParams) => mapHandlersRef.current.context(params));
    network.on('beforeDrawing', (ctx: CanvasRenderingContext2D) => mapHandlersRef.current.draw(ctx));
    network.on('afterDrawing', (ctx: CanvasRenderingContext2D) => mapHandlersRef.current.drawOver(ctx));
    refreshCrowdedSites();

    // The first fit of a large map is not animated: vis-network counts an
    // animation in frames, so slow frames make it take seconds.
    const fitMs = (ms: number) => (large ? 0 : ms);
    if (isHier) {
      network.once('stabilizationIterationsDone', () => {
        const computedPos = network.getPositions();
        const nodeUpdates: VisNode[] = [];
        for (const [nid, pos] of Object.entries(computedPos)) {
          if (!savedPositionsRef.current[String(nid)]) {
            const idVal = /^\d+$/.test(nid) ? Number(nid) : nid;
            nodeUpdates.push({ id: idVal as never, x: pos.x, y: pos.y } as VisNode);
          }
        }
        if (nodeUpdates.length) parts.nodes.update(nodeUpdates);
        network.setOptions({ layout: { hierarchical: { enabled: false } }, physics: { enabled: false } });
        fitView(fitMs(500));
      });
    } else if (usePhysics) {
      network.once('stabilizationIterationsDone', () => fitView(fitMs(500)));
    } else if (allPinned || isCircular || isTidy) {
      scheduleFit(fitMs(300));
    } else if (pendingFocusRef.current != null) {
      scheduleFit(fitMs(300));
    }
    return true;
  }

  // Circular layout: every node without a saved place, round one circle.
  function circlePlaces(d: TopologyData, savedPos: Record<string, XY>): Map<number | string, XY> {
    const places = new Map<number | string, XY>();
    const radius = Math.max(200, d.nodes.length * 35);
    d.nodes.forEach((n, i) => {
      if (savedPos[String(n.id)]) return;
      const angle = (2 * Math.PI * i) / d.nodes.length - Math.PI / 2;
      places.set(n.id, { x: Math.round(radius * Math.cos(angle)), y: Math.round(radius * Math.sin(angle)) });
    });
    return places;
  }

  // A map already drawn: each node not on it yet (and with no saved place)
  // starts next to its neighbours as they are drawn now, or as just seeded.
  function seededPlaces(d: TopologyData, savedPos: Record<string, XY>): Map<number | string, XY> {
    const places = new Map<number | string, XY>();
    const map = mapRef.current;
    const network = map?.current?.network;
    if (!map || !network) return places;
    const fresh = d.nodes.filter((n) => !map.hasNode(n.id) && !savedPos[String(n.id)]);
    if (!fresh.length) return places;
    const live = network.getPositions();
    const neighbours = new Map<number | string, (number | string)[]>();
    for (const e of d.edges) {
      for (const [a, b] of [[e.from, e.to], [e.to, e.from]]) {
        const list = neighbours.get(a);
        if (list) list.push(b);
        else neighbours.set(a, [b]);
      }
    }
    fresh.forEach((n, ordinal) => {
      const around = (neighbours.get(n.id) ?? []).flatMap((id) => {
        const at = places.get(id) ?? live[id as never];
        return at ? [{ x: at.x, y: at.y }] : [];
      });
      const at = seedPosition(around, ordinal);
      if (at) places.set(n.id, at);
    });
    return places;
  }

  // ── Map event handlers (bound once per instance, see renderGraph) ──────

  // The status overlay's marks beside the nodes, drawn over them each
  // frame; the ones that lead to alerts are kept for the click handler.
  function overlayMarked(n: TopologyNode): boolean {
    if (utilOverlay && n.ipam_utilization_pct != null) return true;
    const reach = monitoringMark(n)?.reach;
    if (reach === 'down' || reach === 'degraded' || reach === 'unreachable') return true;
    if (!statusOverlay || typeof n.id !== 'number') return false;
    const colors = (themeRef.current ?? getTopoThemeColors()).status;
    return !!statusBadge(statusByHostRef.current.get(n.id), colors);
  }

  function drawTidyDetail(ctx: CanvasRenderingContext2D) {
    const network = networkRef.current;
    const nodesDS = nodesDSRef.current;
    if (!network || !nodesDS || !tidyPosRef.current) return;
    watchDetail(network.getScale());
    const detail = detailRef.current;
    // Status dots when far out; a highlight colours the nodes itself.
    const dots = detail.far && !detail.dimmed;
    if (!dots && !detail.info) return;
    const tc = themeRef.current ?? getTopoThemeColors();
    const positions = network.getPositions();
    ctx.save();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    ctx.font = '10.5px Inter, sans-serif';
    for (const { raw } of nodeMetaRef.current.values()) {
      const at = positions[raw.id as never];
      if (!at) continue;
      if (dots) {
        // What an overlay has marked keeps the overlay's colour.
        if (overlayMarked(raw)) continue;
        ctx.fillStyle = statusColor(raw.status);
        ctx.beginPath();
        ctx.arc(at.x, at.y, FAR_DOT_SIZE, 0, Math.PI * 2);
        ctx.fill();
        continue;
      }
      const text = [raw.model, raw.ip].filter(Boolean).join(' · ');
      if (!text) continue;
      const item = nodesDS.get(raw.id as never) as unknown as { opacity?: number } | null;
      // As wide as the slot the layout gave the node's name.
      const room = Math.max(18, Math.min(30, raw.label.length));
      ctx.globalAlpha = item?.opacity ?? 1;
      ctx.fillStyle = tc.edgeFont;
      ctx.fillText(text.length > room ? `${text.slice(0, room - 1)}…` : text, at.x, at.y + nodeSize(raw) + 22);
    }
    ctx.restore();
  }

  function drawMonitoringMarks(ctx: CanvasRenderingContext2D) {
    const network = networkRef.current;
    markHitsRef.current = [];
    if (!network || !statusOverlay || (!statusByHostRef.current.size && !entityStatusRef.current.size)) return;
    const tc = themeRef.current ?? getTopoThemeColors();
    if (markInkRef.current.theme !== tc) markInkRef.current = { theme: tc, ink: themeColor('--bg', '#101010') };
    const marked: [TopologyNode, NonNullable<ReturnType<typeof monitoringMark>>][] = [];
    for (const meta of nodeMetaRef.current.values()) {
      const mark = monitoringMark(meta.raw);
      if (mark) marked.push([meta.raw, mark]);
    }
    if (!marked.length) return;
    const positions = network.getPositions(marked.map(([n]) => n.id as never));
    const hits: MarkHit[] = [];
    for (const [n, mark] of marked) {
      const at = positions[n.id as never];
      if (at) hits.push(...drawNodeMarks(ctx, at, nodeSize(n), mark, tc.status, markInkRef.current.ink));
    }
    markHitsRef.current = hits;
  }

  function handleMapClick(params: MapPointerParams) {
    if (failModeRef.current) {
      // A click picks the device or the link under it to fail, or takes it out again.
      if (params.nodes.length > 0) {
        toggleFailPick({ kind: 'device', id: String(nodeMetaRef.current.get(params.nodes[0])?.raw.id ?? params.nodes[0]) });
        return;
      }
      const edge = params.edges.length > 0 ? params.edges[0] : routeAt(params.pointer.canvas);
      if (edge != null) toggleFailPick({ kind: 'link', id: String(edgeMetaRef.current.get(edge)?.raw.id ?? edge) });
      return;
    }
    if (pathModeRef.current) {
      if (params.nodes.length > 0) togglePathPick(nodePick(params.nodes[0]));
      return;
    }
    // An alert badge (or a down / unreachable mark) opens that device's alerts.
    const hit = hitMark(markHitsRef.current, params.pointer.canvas);
    if (hit) {
      void navigate(hit.href);
      return;
    }
    if (params.nodes.length > 0) {
      const meta = nodeMetaRef.current.get(params.nodes[0]);
      if (meta) setDetailsNode(meta.raw);
      setDetailsEdge(null);
    } else if (params.edges.length > 0) {
      // Edge-only click: open the edge details panel.
      const meta = edgeMetaRef.current.get(params.edges[0]);
      if (meta) setDetailsEdge(meta.raw);
      setDetailsNode(null);
    } else {
      // vis does not know the routed links (between sources, on a comb).
      const routed = routeAt(params.pointer.canvas);
      const meta = routed != null ? edgeMetaRef.current.get(routed) : undefined;
      setDetailsNode(null);
      setDetailsEdge(meta ? meta.raw : null);
    }
  }

  function handleMapDragEnd(params: MapPointerParams) {
    const network = networkRef.current;
    const nodesDS = nodesDSRef.current;
    if (!params.nodes.length || !network || !nodesDS) return;
    const positionsAfter = network.getPositions(params.nodes);
    const updates: Record<string, { x: number; y: number }> = {};
    for (const nid of params.nodes) {
      const pos = positionsAfter[nid];
      if (!pos) continue;
      const key = String(nid);
      updates[key] = { x: Math.round(pos.x), y: Math.round(pos.y) };
      savedPositionsRef.current[key] = updates[key];
      nodesDS.update({ id: nid, fixed: { x: true, y: true }, physics: false } as never);
    }
    schedulePositionSave(updates);
    refreshCrowdedSites();
  }

  function handleMapContext(params: MapPointerParams) {
    params.event.preventDefault();
    const nodesDS = nodesDSRef.current;
    if (!params.nodes || !params.nodes.length || !nodesDS) return;
    const nid = params.nodes[0];
    const key = String(nid);
    if (!savedPositionsRef.current[key]) return;
    // With the ids the node had before it was a host, or the position
    // pinned under one of them would be carried over again.
    const raw = nodeMetaRef.current.get(nid)?.raw;
    const cleared = [key, ...(raw ? formerNodeIds(raw) : []).filter((id) => savedPositionsRef.current[id])];
    for (const id of cleared) delete savedPositionsRef.current[id];
    const home = tidyPosRef.current?.get(nid);
    if (home) {
      // Tidy layout: an unpinned node goes back to its place in the tree.
      nodesDS.update({ id: nid, x: home.x, y: home.y, fixed: false, physics: false } as never);
      refreshCrowdedSites();
    } else {
      nodesDS.update({ id: nid, fixed: false, physics: true } as never);
    }
    savePositions.mutate(Object.fromEntries(cleared.map((id) => [id, null])));
    flash('Node unpinned');
  }

  const mapHandlers: MapHandlers = {
    click: handleMapClick,
    // A node is being moved: its site frame has to follow.
    dragging: (params) => {
      if (params.nodes.length) siteBoxesRef.current = null;
    },
    dragEnd: handleMapDragEnd,
    context: handleMapContext,
    draw: drawMerakiSites,
    drawOver: (ctx) => {
      drawTidyDetail(ctx);
      drawMonitoringMarks(ctx);
    },
  };
  const mapHandlersRef = useRef(mapHandlers);
  mapHandlersRef.current = mapHandlers;

  // Fit shortly after a draw, once vis has laid the nodes out. A newer request
  // replaces a pending one, so quick changes do not stack fits.
  function scheduleFit(duration = 300) {
    cancelFit();
    fitTimerRef.current = setTimeout(() => {
      fitTimerRef.current = null;
      fitView(duration);
    }, 50);
  }

  // Move the view to the devices of a linked trace or run, once per set of
  // devices: a refresh that draws the same path leaves the view alone.
  const fittedNodesRef = useRef('');
  function fitNodes(ids: Set<number | string>, step = '') {
    const key = [...ids, step].join('|');
    if (!ids.size || key === fittedNodesRef.current) return;
    fittedNodesRef.current = key;
    cancelFit();
    // After the panel above the map has grown and the map box has its height.
    fitTimerRef.current = setTimeout(() => {
      fitTimerRef.current = null;
      networkRef.current?.fit({ nodes: [...ids] as never[], animation: { duration: 500, easingFunction: 'easeInOutQuad' } });
    }, 250);
  }

  useEffect(() => () => {
    if (detailTimerRef.current) clearTimeout(detailTimerRef.current);
  }, []);

  function cancelFit() {
    if (fitTimerRef.current) clearTimeout(fitTimerRef.current);
    fitTimerRef.current = null;
  }

  // Fit the drawn map to the view, or zoom in on the device a `?host=` link
  // asked for (once; a device the filters leave off the map is reported).
  function fitView(duration: number) {
    const network = networkRef.current;
    if (!network) return;
    const target = pendingFocusRef.current;
    if (target != null) {
      pendingFocusRef.current = null;
      const withNeighbors = pendingNeighborsRef.current;
      pendingNeighborsRef.current = false;
      const plan = focusPlan(
        data?.edges ?? [],
        (id) => !!nodesDSRef.current?.get(id as never),
        target,
        nodeMetaRef.current.get(target)?.raw.label ?? 'That device',
        withNeighbors,
      );
      if (plan.kind === 'focus') {
        focusNode(target);
        if (plan.banner) {
          setHighlightCount(plan.lit.length);
          setHighlightNote(plan.banner);
          applySearchHighlight({ nodeIds: plan.lit, ports: [] });
        }
        if (plan.notice) flash(plan.notice);
        return;
      }
      flash(plan.notice);
      setMapParams({ [HOST_PARAM]: null, [NEIGHBORS_PARAM]: null });
    }
    network.fit({ animation: duration ? { duration, easingFunction: 'easeInOutQuad' } : false });
  }

  // Frame each Meraki site (network) with a labelled box behind its devices.
  // Boxes are derived from live node positions, so they follow drags.
  function drawMerakiSites(ctx: CanvasRenderingContext2D) {
    const network = networkRef.current;
    if (!network) return;
    const tc = themeRef.current ?? getTopoThemeColors();
    // This runs on every frame. In the tidy layout nodes only move when
    // dragged, so the boxes are worked out once and reused.
    let boxes = tidyPosRef.current ? siteBoxesRef.current : null;
    if (!boxes) {
      boxes = new Map();
      const members = new Map<string, (number | string)[]>();
      const sources: SiteBoxes = new Map();
      const positions = network.getPositions();
      for (const meta of nodeMetaRef.current.values()) {
        const ref = meta.raw.meraki;
        const pos = positions[meta.raw.id as never];
        // A source's frame is where the layout put its nodes: one dragged
        // (and pinned) elsewhere, maybe under an earlier layout, neither
        // stretches it over other sources nor, when it is the last node of
        // a small source, empties it (which would lose the routed links).
        const laid = tidyPosRef.current?.get(meta.raw.id);
        if (laid) {
          const key = tidySourcesRef.current.get(meta.raw.id) ?? nodeProvider(meta.raw);
          const region = sources.get(key);
          if (!region) {
            const name = key ? providerLabel(key) : 'Inventory';
            sources.set(key, { name, x0: laid.x, y0: laid.y, x1: laid.x, y1: laid.y });
          } else {
            region.x0 = Math.min(region.x0, laid.x);
            region.y0 = Math.min(region.y0, laid.y);
            region.x1 = Math.max(region.x1, laid.x);
            region.y1 = Math.max(region.y1, laid.y);
          }
        }
        if (!pos) continue;
        const key = nodeFrameKey(meta.raw);
        if (!key || crowdedSitesRef.current.has(key)) continue;
        const box = boxes.get(key);
        if (!box) {
          boxes.set(key, { name: siteBoxName(ref), x0: pos.x, y0: pos.y, x1: pos.x, y1: pos.y });
          members.set(key, [meta.raw.id]);
        } else {
          // The name comes from the site's own devices, not one drawn in it.
          if (!box.name && siteBoxName(ref)) box.name = siteBoxName(ref);
          members.get(key)!.push(meta.raw.id);
          box.x0 = Math.min(box.x0, pos.x);
          box.y0 = Math.min(box.y0, pos.y);
          box.x1 = Math.max(box.x1, pos.x);
          box.y1 = Math.max(box.y1, pos.y);
        }
      }
      // The dot by a box's title, as the export's: its worst device, uplinks
      // and unmanaged neighbours aside.
      for (const [key, box] of boxes) {
        box.status = worstStatus(members.get(key)!.flatMap((id) => {
          const raw = nodeMetaRef.current.get(id)?.raw;
          return raw && !['wan', 'external'].includes(raw.meraki?.kind ?? '') && (raw.meraki || raw.in_inventory) ? [raw.status] : [];
        }));
      }
      siteBoxesRef.current = boxes;
      sourceBoxesRef.current = sources.size > 1 ? sources : new Map();
      const site = siteFrame();
      if (tidyPosRef.current) {
        // A long name over a narrow box (a VPC of one node) would be
        // written over the titles of the boxes beside it: it is shortened
        // where it would reach the next box. The tooltip and panel keep it whole.
        const list = [...boxes.values()];
        const titles = fitTitles(
          list.map((b) => ({
            x0: b.x0 - site.padX,
            y0: b.y0 - site.padY,
            x1: b.x1 + site.padX,
            y1: b.y1 + site.padBottom,
            name: b.name,
          })),
          site.font,
          4,
        );
        list.forEach((b, idx) => {
          b.title = titles[idx];
        });
      }
      // The combs, from where their ends are now: a dragged node keeps its
      // link, joined by a straight stretch to wherever it was dropped.
      const routes = new Map<number | string, XY[]>();
      for (const [id, points] of tidyRoutesRef.current) {
        const raw = edgeMetaRef.current.get(id)?.raw;
        const from = raw ? positions[raw.from as never] : undefined;
        const to = raw ? positions[raw.to as never] : undefined;
        if (!raw || !from || !to) continue;
        // A comb runs down from the hub, which may be either end of the link.
        const laid = tidyPosRef.current?.get(raw.from);
        const fromFirst = !!laid && laid.x === points[0].x && laid.y === points[0].y;
        const [head, tail] = fromFirst ? [from, to] : [to, from];
        routes.set(id, straighten([{ x: head.x, y: head.y }, ...points.slice(1, -1), { x: tail.x, y: tail.y }]));
      }
      if (sources.size > 1 && sourceLinksRef.current.size) {
        const at = new Map<number | string, XY>();
        const labels = new Map<number | string, number>();
        for (const [id, meta] of nodeMetaRef.current) {
          const pos = positions[id as never];
          if (pos) at.set(id, pos);
          labels.set(id, labelWidth(meta.raw.label));
        }
        const links = [...sourceLinksRef.current].flatMap((id) => {
          const raw = edgeMetaRef.current.get(id)?.raw;
          return raw ? [{ id, from: raw.from, to: raw.to }] : [];
        });
        const top = Math.min(...[...sources.values()].map((r) => r.y0)) - SOURCE_FRAME.padY;
        // The site boxes as drawn, titles included, for the routes to keep out of.
        const title = site.font + (site.font > 20 ? 8 : 4);
        const siteRects = [...boxes].map(([key, b]) => {
          const x0 = b.x0 - site.padX;
          const y0 = b.y0 - site.padY;
          return {
            x0,
            x1: b.x1 + site.padX,
            y0: y0 - title,
            y1: b.y1 + site.padBottom,
            ids: members.get(key) ?? [],
            // About 0.6 em a character, from where the title is written.
            title: { x0, y0: y0 - title, x1: x0 + 16 + (b.title ?? b.name).length * site.font * 0.6, y1: y0 },
          };
        });
        for (const [id, points] of routeSourceLinks(links, at, top, siteRects, labels)) routes.set(id, points);
      }
      routesRef.current = routes;
    }
    const scale = network.getScale();
    ctx.save();
    // Source regions, behind the sites; lines keep their width zoomed out.
    const unit = 1 / Math.min(scale, 1);
    ctx.lineWidth = 3 * unit;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'bottom';
    ctx.font = `700 ${SOURCE_FRAME.font}px Inter, sans-serif`;
    for (const region of sourceBoxesRef.current.values()) {
      const x = region.x0 - SOURCE_FRAME.padX;
      const y = region.y0 - SOURCE_FRAME.padY;
      const w = region.x1 - region.x0 + SOURCE_FRAME.padX * 2;
      const h = region.y1 - region.y0 + SOURCE_FRAME.padY * 2;
      ctx.fillStyle = withAlpha(tc.status.info, 0.04);
      ctx.strokeStyle = withAlpha(tc.status.info, 0.4);
      ctx.setLineDash([14 * unit, 10 * unit]);
      ctx.beginPath();
      ctx.rect(x, y, w, h);
      ctx.fill();
      ctx.stroke();
      ctx.setLineDash([]);
      if (SOURCE_FRAME.font * scale < 5) continue;
      ctx.fillStyle = tc.nodeFont;
      ctx.globalAlpha = 0.85;
      ctx.fillText(region.name, x + 6, y - 10);
      ctx.globalAlpha = 1;
    }
    ctx.restore();
    const frame = siteFrame();
    // Zoomed far out the titles are a few unreadable pixels each; skip them.
    const titles = frame.font * scale >= 5;
    const tidy = !!tidyPosRef.current;
    const surface = tidy ? themeColor('--card-bg', '#171e2e') : '';
    const border = tidy ? themeColor('--border', '#2c3754') : '';
    ctx.save();
    ctx.lineWidth = tidy ? 1.5 * unit : 2;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'bottom';
    ctx.font = `600 ${frame.font}px Inter, sans-serif`;
    for (const box of boxes.values()) {
      const x = box.x0 - frame.padX;
      const y = box.y0 - frame.padY;
      const w = box.x1 - box.x0 + frame.padX * 2;
      const h = box.y1 - box.y0 + frame.padY + frame.padBottom;
      ctx.fillStyle = tidy ? surface : withAlpha(tc.status.success, 0.05);
      ctx.strokeStyle = tidy ? border : withAlpha(tc.status.success, 0.45);
      ctx.beginPath();
      if (tidy) ctx.roundRect(x, y, w, h, 10);
      else ctx.rect(x, y, w, h);
      ctx.fill();
      ctx.stroke();
      if (!titles) continue;
      if (tidy) {
        ctx.fillStyle = statusColor(box.status);
        ctx.beginPath();
        ctx.arc(x + 6, y - 4 - frame.font / 2, 5, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.fillStyle = tc.nodeFont;
      ctx.globalAlpha = tidy ? 1 : 0.75;
      ctx.fillText(box.title ?? box.name, x + (tidy ? 16 : 4), y - (frame.font > 20 ? 8 : 4));
      ctx.globalAlpha = 1;
    }
    ctx.restore();
    drawRoutedLinks(ctx);
  }

  // A routed link is drawn when vis would draw it: not a hidden tunnel,
  // unless a highlighted path runs over it.
  function routeShown(id: number | string): boolean {
    const raw = edgeMetaRef.current.get(id)?.raw;
    return !!raw && ((!tunnelHidden(raw) && !farHidden(raw)) || pathRoutesRef.current.has(id));
  }

  // The routed links (between sources, and on a comb), styled like vis
  // styles the link (overlays, dimming and highlighting included), under the nodes.
  function drawRoutedLinks(ctx: CanvasRenderingContext2D) {
    const network = networkRef.current;
    const edgesDS = edgesDSRef.current;
    if (!network || !edgesDS || !routesRef.current.size) return;
    const selectedNodes = new Set(network.getSelectedNodes());
    const scale = network.getScale();
    const tc = themeRef.current ?? getTopoThemeColors();
    ctx.save();
    ctx.lineCap = 'round';
    for (const [id, points] of routesRef.current) {
      if (!routeShown(id)) continue;
      const raw = edgeMetaRef.current.get(id)!.raw;
      const item = edgesDS.get(id as never) as unknown as {
        color?: string | Partial<EdgeColor>;
        width?: number;
        dashes?: boolean | number[];
        opacity?: number;
        label?: string;
      } | null;
      if (!item) continue;
      const selected = selectedRouteRef.current === id || selectedNodes.has(raw.from) || selectedNodes.has(raw.to);
      const color = item.color;
      ctx.strokeStyle =
        typeof color === 'string' ? color : (selected ? color?.highlight : undefined) ?? color?.color ?? tc.status.muted;
      ctx.globalAlpha = item.opacity ?? (typeof color === 'object' ? color.opacity : undefined) ?? 1;
      ctx.lineWidth = Math.max((item.width ?? 1) + (selected ? 1 : 0), 0.3 / scale);
      ctx.setLineDash(Array.isArray(item.dashes) ? item.dashes : item.dashes ? [5, 5] : []);
      ctx.beginPath();
      traceRoute(ctx, points, 24);
      ctx.stroke();
      if (item.label && 9 * scale >= 5) {
        // On the stretch across, the longest part of the route.
        const [a, b] = [points[Math.floor((points.length - 1) / 2)], points[Math.floor((points.length - 1) / 2) + 1]];
        ctx.setLineDash([]);
        ctx.globalAlpha = 1;
        ctx.font = '9px Inter, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'bottom';
        ctx.lineWidth = 2;
        ctx.strokeStyle = tc.edgeFontStroke;
        ctx.strokeText(item.label, (a.x + b.x) / 2, a.y - 3);
        ctx.fillStyle = tc.edgeFont;
        ctx.fillText(item.label, (a.x + b.x) / 2, a.y - 3);
      }
    }
    ctx.restore();
  }

  // The routed link drawn at a point of the canvas, if any.
  function routeAt(p: XY): number | string | null {
    const network = networkRef.current;
    if (!network) return null;
    const reach = 8 / network.getScale();
    let best: number | string | null = null;
    let bestDistance = reach;
    for (const [id, points] of routesRef.current) {
      if (!routeShown(id)) continue;
      const distance = distanceToRoute(points, p);
      if (distance <= bestDistance) {
        best = id;
        bestDistance = distance;
      }
    }
    return best;
  }

  // Keep pathMode/picks in refs so the click handler always sees the latest.
  const pathModeRef = useRef(pathMode);
  const pathPicksRef = useRef(pathPicks);
  useEffect(() => { pathModeRef.current = pathMode; }, [pathMode]);
  const failModeRef = useRef(failMode);
  const failPicksRef = useRef(failPicks);
  useEffect(() => {
    failModeRef.current = failMode;
    failPicksRef.current = failPicks;
  }, [failMode, failPicks]);
  useEffect(() => { pathPicksRef.current = pathPicks; }, [pathPicks]);

  const pathSiteList = useMemo(() => pathSites(data?.nodes ?? []), [data]);
  // Inventory hosts have subnets too (SVIs, routed ports), so the index is
  // read even when the map has no integration sites.
  const subnetsQuery = useMerakiSubnets(pathMode || pendingTrace !== null);
  // The "is at" entries, and the rows below the box that read alike, name the source of each subnet.
  const pathSourcesQuery = useTopologySources(pathMode || pendingTrace !== null);
  const pathSourceNames = useMemo(() => sourceNames(pathSourcesQuery.data?.sources ?? []), [pathSourcesQuery.data]);
  // Map node of every snapshot reference and inventory host (a Meraki device
  // that is also an inventory host resolves to the host's node).
  const merakiNodes = useMemo(() => merakiNodeIndex(data?.nodes ?? []), [data]);
  const resolveMerakiNode = useCallback(
    (orgRef: number, nodeId: string) => merakiNodes.get(merakiNodeKey(orgRef, nodeId))?.id,
    [merakiNodes],
  );
  // Subnets whose owning device is on the map, with that device's node id.
  const pathSubnets = useMemo(() => {
    const owners = new Map<string, number | string>();
    const list = (subnetsQuery.data?.subnets ?? []).filter((s) => {
      const node = merakiNodes.get(merakiNodeKey(s.org_ref, s.node_id));
      if (node === undefined) return false;
      owners.set(subnetKey(s), node.id);
      return true;
    });
    return { list, owners };
  }, [subnetsQuery.data, merakiNodes]);
  const showPathSubnets = pathSubnets.list.length > 0 || subnetsQuery.isPending;
  // Read by the map's click handler, which is bound once per network build.
  const pathSubnetsRef = useRef(pathSubnets);
  pathSubnetsRef.current = pathSubnets;
  if (pendingTrace && data?.nodes.length && !subnetsQuery.isPending) {
    const opened = openTrace(pendingTrace, { subnets: pathSubnets.list, owners: pathSubnets.owners, nodes: data.nodes });
    setPendingTrace(null);
    setPathMode(true);
    setFailMode(false);
    setPathPicks(opened.picks);
    setLinkedPicks(opened.picks);
    setPathLastKey(opened.lastKey);
    setPathNextEnd(opened.next);
    setPathTraffic(pendingTrace.traffic);
    setPathUser(pendingTrace.user);
    setOpenedUser(pendingTrace.user);
    setPathSiteInput('');
    setPathSubnetInput(opened.input);
    setPathSubnetChoices(opened.choices);
    setPathNote(opened.note);
    setPathAsOf('');
    setDetailsNode(null);
    setDetailsEdge(null);
    setSearchPanelOpen(false);
  }
  const pathResult = useMemo(() => connectPicks(pathPicks, data?.edges ?? []), [pathPicks, data]);
  const trafficFilter = useMemo(() => parseTraffic(pathTraffic), [pathTraffic]);
  const pathUserError = sourceUserError(pathUser);
  // The user the legs are traced for, once typing stops: every trace walks
  // the whole map. A trace that was opened as a user has nothing to wait for.
  const typedUser = useDebouncedValue(pathUser.trim(), 500);
  const tracedUser = pathUser === openedUser ? pathUser.trim() : typedUser;
  const tracedUserOk = sourceUserError(tracedUser) === null;
  const tracedAsOf = useDebouncedValue(localInputToIso(pathAsOf), 500);
  // Legs between two subnets or addresses, which the server traces hop by hop.
  const pathHasTraceLeg = pathResult.legs.some((leg) => pathTraceQuery(leg.from, leg.to, { protocol: '' }) !== null);
  // The HTML export carries the open path and the traces Plexus runs for it
  // (not an internet application, which is not on the map).
  const exportPath = useMemo<TopologyExportPath | null>(
    () =>
      pathMode && pickNodes(pathPicks).length > 0
        ? { picks: pathPicks, traffic: trafficFilter ?? { protocol: '' }, sourceUser: tracedUserOk ? tracedUser : '' }
        : null,
    [pathMode, pathPicks, trafficFilter, tracedUser, tracedUserOk],
  );
  // The user's last traces (kept by the server), recorded once the picks,
  // the traffic and the user have stayed put for a moment so each step of
  // building a trace is not kept on its own.
  const { mutate: recordPathHistory } = useRecordToolHistory<PathHistoryData>('path');
  const historyTraffic = pathHasTraceLeg ? pathTraffic.trim() : '';
  const historyUser = pathHasTraceLeg && tracedUserOk ? tracedUser : '';
  useEffect(() => {
    if (!pathMode || !historyWorthy(pathPicks) || trafficFilter === null || !tracedUserOk) return;
    const data: PathHistoryData = { picks: pathPicks, traffic: historyTraffic, ...(historyUser ? { user: historyUser } : {}) };
    const timer = setTimeout(() => recordPathHistory({ data, key: pathHistoryKey(data) }), HISTORY_SETTLE_MS);
    return () => clearTimeout(timer);
  }, [pathMode, pathPicks, historyTraffic, historyUser, trafficFilter, tracedUserOk, recordPathHistory]);
  // The URL follows the trace that is open, so it can be reloaded, sent or
  // linked; not while a linked trace still waits for the map or for a choice.
  const openTraceUrl = useMemo(
    () => (pathMode ? traceUrlOf(pathPicks, trafficFilter, pathLastKey) : null),
    [pathMode, pathPicks, trafficFilter, pathLastKey],
  );
  const traceUrlHeld = pendingTrace !== null || pathSubnetChoices.length > 0;
  useEffect(() => {
    if (traceUrlHeld) return;
    const params = new URLSearchParams(location.search);
    writeTraceUrl(params, openTraceUrl);
    if (pathMode) {
      params.delete(PATH_TEST_PARAM);
      params.delete(PATH_RUN_PARAM);
    }
    const query = params.toString();
    if (query === new URLSearchParams(location.search).toString()) return;
    const timer = setTimeout(() => {
      void navigate({ pathname: location.pathname, search: query ? `?${query}` : '' }, { replace: true, state: OWN_TRACE_STATE });
    }, TRACE_URL_SETTLE_MS);
    return () => clearTimeout(timer);
  }, [traceUrlHeld, openTraceUrl, pathMode, location.pathname, location.search, navigate]);
  const setLegHighlight = useCallback((key: string, highlight: TraceHighlight | null) => {
    setTraceHighlights((prev) => ((prev[key] ?? null) === highlight ? prev : { ...prev, [key]: highlight }));
  }, []);
  // A traced leg is drawn over the hops of its trace, the others over the links.
  const pathHighlight = useMemo(
    () => mergeHighlights(pathPicks, pathResult.legs, traceHighlights),
    [pathPicks, pathResult, traceHighlights],
  );
  // Redraw the path whenever the picks or traces change or the map is rebuilt.
  useEffect(() => {
    if (!pathMode) return;
    restoreOriginalColors();
    if (pathPicks.length) highlightPath(pathHighlight.nodeIds, pathHighlight.edgeIds);
    // Again once the trace is in: its hops make the panel higher and the map lower.
    if (pathPicks === linkedPicks) fitNodes(pathHighlight.nodeIds, Object.values(traceHighlights).some(Boolean) ? 'traced' : '');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pathMode, pathHighlight, positions, layout]);
  // The hops of a path test run, drawn while Path Mode is off. A search may
  // have taken the map over by the time the run is closed: its colours stay.
  const runDrawnRef = useRef(false);
  useEffect(() => {
    if (pathMode || failMode || !runHighlight) return;
    restoreOriginalColors();
    highlightPath(runHighlight.nodeIds, runHighlight.edgeIds);
    fitNodes(runHighlight.nodeIds);
    runDrawnRef.current = true;
    return () => {
      if (runDrawnRef.current) restoreOriginalColors();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pathMode, failMode, runHighlight, positions, layout]);
  // The failure simulation on the map: what is picked to fail and, once it
  // has run, the paths of its result. Redrawn when the map is rebuilt.
  useEffect(() => {
    if (!failMode) return;
    restoreOriginalColors();
    if (hasMarks(failMarks)) highlightFailure(failMarks);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [failMode, failMarks, positions, layout]);

  // The search panel keeps `onHighlight` in a useEffect dep array, so the
  // callback identity must be stable across parent re-renders. Stash the
  // latest impl in a ref and expose a thin caller with a frozen identity.
  const applySearchHighlightRef = useRef<(t: HighlightTarget | null) => void>(
    () => {},
  );
  applySearchHighlightRef.current = applySearchHighlight;
  const stableApplySearchHighlight = useCallback(
    (t: HighlightTarget | null) => applySearchHighlightRef.current(t),
    [],
  );

  function schedulePositionSave(updates: Record<string, { x: number; y: number } | null>) {
    if (savePosTimerRef.current) clearTimeout(savePosTimerRef.current);
    savePosTimerRef.current = setTimeout(() => {
      savePositions.mutate(updates);
    }, 500);
  }

  function refreshEdgeStyles() {
    const network = networkRef.current;
    const edgesDS = edgesDSRef.current;
    if (!network || !edgesDS || !data) return;
    const tc = themeRef.current ?? getTopoThemeColors();
    const updates = data.edges.map((e) => {
      const overlay = edgeOverlayProps(e);
      return {
        id: e.id,
        ...edgeDetail(overlay),
        title: overlay.title || undefined,
        color: overlay.color,
        shadow: glow(overlay.shadowColor, overlay.glow),
        font: {
          size: labelsVisible ? 9 : 0,
          color: tc.edgeFont,
          strokeWidth: 2,
          strokeColor: tc.edgeFontStroke,
          align: 'middle',
        },
      } as VisEdge;
    });
    edgesDS.update(updates);
    network.redraw();
  }

  function refreshNodeStyles() {
    const network = networkRef.current;
    const nodesDS = nodesDSRef.current;
    if (!network || !nodesDS || !data) return;
    const tc = themeRef.current ?? getTopoThemeColors();
    const updates = data.nodes.map((n) => {
      const overlay = nodeOverlayProps(n, tc);
      return {
        id: n.id,
        color: overlay.color,
        opacity: overlay.opacity ?? 1,
        borderWidth: overlay.borderWidth,
        shadow: glow(overlay.shadowColor, overlay.shadowSize),
        title: nodeTooltip(n),
      } as VisNode;
    });
    nodesDS.update(updates);
    network.redraw();
  }

  // A node's tooltip, with its findings while the status overlay is on.
  function nodeTooltip(n: TopologyNode): string {
    const baseTitle = nodeTitle(n);
    const statusTitle = [
      ...(monitoringMark(n)?.lines ?? []),
      statusOverlay && typeof n.id === 'number' ? formatStatusTooltip(statusByHostRef.current.get(n.id)) : '',
    ]
      .filter(Boolean)
      .join('\n');
    return statusTitle ? `${baseTitle}\n\n${statusTitle}` : baseTitle;
  }

  function formatStatusTooltip(s: TopologyHostStatus | undefined): string {
    if (!s) return '';
    const parts: string[] = [];
    if (s.audit_worst) {
      const counts = Object.entries(s.audit_counts)
        .map(([sev, n]) => `${sev}:${n}`)
        .join(' ');
      parts.push(`Audit: ${s.audit_worst.toUpperCase()} (${counts})`);
    }
    if (s.errors_open > 0) {
      parts.push(`Errors: ${s.errors_open} open${s.errors_worst ? ` (worst: ${s.errors_worst})` : ''}`);
    }
    if (s.drift_open > 0) {
      parts.push(`Drift: ${s.drift_open} open`);
    }
    return parts.join('\n');
  }

  function applyUtilizationUpdate(streamEdges: UtilizationStreamEdge[]) {
    if (!data) return;
    const utilMap: Record<string, UtilizationStreamEdge['utilization']> = {};
    for (const e of streamEdges) {
      const key = `${e.source_host_id}-${e.target_host_id}-${e.source_interface}`;
      utilMap[key] = e.utilization;
    }
    for (const edge of data.edges) {
      const key = `${edge.from_host_id ?? edge.from}-${edge.to_host_id ?? edge.to}-${edge.source_interface ?? ''}`;
      const incoming = utilMap[key];
      if (incoming) utilByEdgeRef.current.set(edge.id, incoming);
    }
    refreshEdgeStyles();
  }

  // ── Toolbar handlers ───────────────────────────────────────────────────

  async function handleRefresh() {
    // The map shown (other cached maps refetch when opened, once stale).
    qc.invalidateQueries({ queryKey: topologyMapKey(groupId), exact: true });
    qc.invalidateQueries({ queryKey: topologyOverlayStatusKey, exact: true });
    qc.invalidateQueries({ queryKey: ['topology-positions'] });
    flash('Topology refreshed');
  }

  function handleFit() {
    networkRef.current?.fit({ animation: { duration: 500, easingFunction: 'easeInOutQuad' } });
  }

  function handleZoom(factor: number) {
    const network = networkRef.current;
    if (!network) return;
    network.moveTo({ scale: network.getScale() * factor, animation: { duration: 200, easingFunction: 'easeInOutQuad' } });
  }

  async function handleResetPositions() {
    const saved = Object.keys(savedPositionsRef.current).length;
    const ok = await confirm({
      title: 'Reset node positions',
      message: `Clear ${saved} saved node position${saved === 1 ? '' : 's'} and lay the map out again? Positions you dragged by hand are lost.`,
      confirmLabel: 'Reset positions',
    });
    if (!ok) return;
    try {
      await deletePositions.mutateAsync();
      savedPositionsRef.current = {};
      const tidy = tidyPosRef.current;
      if (layout === 'tidy') {
        // Every node back to its place in the tree, in the instance drawn.
        const nodesDS = nodesDSRef.current;
        if (tidy && nodesDS) {
          nodesDS.update([...tidy].map(([id, at]) => ({ id, x: at.x, y: at.y, fixed: false, physics: false }) as never));
          refreshCrowdedSites();
          fitView(300);
        }
        flash('Node positions reset');
        return;
      }
      flash('Node positions reset - physics re-enabled');
      const network = networkRef.current;
      const nodesDS = nodesDSRef.current;
      if (network && nodesDS) {
        const ids = nodesDS.getIds();
        const updates = ids.map((id) => ({ id, fixed: false, physics: true } as never));
        nodesDS.update(updates as never);
        network.setOptions({ physics: { enabled: true } });
        network.once('stabilizationIterationsDone', () => {
          network.fit({ animation: { duration: 500, easingFunction: 'easeInOutQuad' } });
        });
        network.stabilize(250);
      }
    } catch (e) {
      flash(`Failed to reset positions: ${(e as Error).message}`);
    }
  }

  function togglePathMode() {
    if (pathMode) {
      clearPathMode();
      return;
    }
    if (!networkRef.current || !data?.nodes.length) return;
    if (failMode) closeFailMode();
    setPathMode(true);
    clearPathPicks();
    setPathSiteInput('');
    setPathSubnetInput('');
    setDetailsNode(null);
    setDetailsEdge(null);
    // Search-highlight and path-mode share originalColorsRef; close the
    // search panel so we don't try to restore stale colors twice.
    if (searchPanelOpen) setSearchPanelOpen(false);
    restoreOriginalColors();
  }

  function toggleSearchPanel() {
    if (searchPanelOpen) {
      setSearchPanelOpen(false);
      return;
    }
    if (pathMode) clearPathMode();
    if (failMode) closeFailMode();
    closeRun();
    setSearchPanelOpen(true);
  }

  function clearPathMode() {
    setPathMode(false);
    clearPathPicks();
    setPathAsOf('');
    setPathSiteInput('');
    setPathSubnetInput('');
    restoreOriginalColors();
  }

  function toggleFailMode() {
    if (failMode) {
      closeFailMode();
      return;
    }
    if (!networkRef.current || !data?.nodes.length) return;
    if (pathMode) clearPathMode();
    closeRun();
    // The search highlight and the simulation share originalColorsRef, as Path Mode does.
    if (searchPanelOpen) setSearchPanelOpen(false);
    setDetailsNode(null);
    setDetailsEdge(null);
    restoreOriginalColors();
    setFailMode(true);
  }

  function closeFailMode() {
    setFailMode(false);
    failPicksRef.current = [];
    setFailPicks([]);
    setFailNote('');
    setFailSelected(null);
    if (appliedFail.length) setUrlParams({ [FAIL_PARAM]: null });
    restoreOriginalColors();
  }

  function toggleFailPick(pick: FailurePick) {
    const next = togglePick(failPicksRef.current, pick);
    failPicksRef.current = next.picks;
    setFailPicks(next.picks);
    setFailNote(next.note);
  }

  // Run the picks: the address takes them, and the result of that address is what is shown.
  function simulateFailure() {
    if (!failPicks.length) return;
    setFailSelected(null);
    if (samePicks(failPicks, appliedFail)) void failQuery.refetch();
    else setUrlParams({ [FAIL_PARAM]: failureParam(failPicks) });
  }

  function downloadFailure() {
    if (!failData) return;
    const now = Date.now();
    downloadText(impactFileName(now), impactCsv(failData, shareLink(window.location.href, appliedFail), now));
    flash('Simulation result downloaded');
  }

  function clearPathPicks() {
    pathEntryRef.current += 1;
    setPathPicks([]);
    setPathLastKey('');
    setPathNextEnd('');
    setPathSubnetChoices([]);
    setPathNote('');
  }

  // Add the pick to the path, or take it off when it is already on it.
  function togglePathPick(pick: PathPick) {
    const current = pathPicksRef.current;
    let next: PathPick[];
    if (current.some((p) => p.key === pick.key)) {
      next = current.filter((p) => p.key !== pick.key);
    } else if (current.length >= MAX_PATH_ENDPOINTS) {
      setPathNote(`A path connects up to ${MAX_PATH_ENDPOINTS} devices, sites or subnets. Remove one first.`);
      return;
    } else {
      next = current.length === 1 && current[0].key === pathLastKey ? [pick, ...current] : [...current, pick];
    }
    pathPicksRef.current = next;
    setPathPicks(next);
    setPathNote('');
  }

  // Open a trace from the history as it was picked, without the devices
  // that have left the map since.
  function openHistoryTrace(entry: PathHistoryData) {
    const nodes = new Set<number | string>((data?.nodes ?? []).map((n) => n.id));
    const restored = restorePicks(entry.picks ?? [], (node) => nodes.has(node));
    const picks = currentPicks(restored.picks, pathSubnets.list);
    const { dropped } = restored;
    pathPicksRef.current = picks;
    clearPathPicks();
    setPathPicks(picks);
    setPathTraffic(entry.traffic ?? '');
    setPathUser(entry.user ?? '');
    setOpenedUser(entry.user ?? '');
    setPathAsOf('');
    setPathSiteInput('');
    setPathSubnetInput('');
    setPathNote(droppedNote(dropped));
  }

  function addPathPick(pick: PathPick) {
    if (!pathPicksRef.current.some((p) => p.key === pick.key)) togglePathPick(pick);
  }

  // A remote user is picked with its address, so its legs are traced hop by
  // hop (the user has one address); any other node is picked as a device.
  function nodePick(nodeId: number | string): PathPick {
    const raw = nodeMetaRef.current.get(nodeId)?.raw;
    const user = raw ? userPick(raw, pathSubnetsRef.current.list) : null;
    if (user) return user;
    const site = raw?.meraki?.site_name;
    const label = raw?.label ?? String(nodeId);
    return { key: `n:${nodeId}`, node: nodeId, label: site && !label.includes(site) ? `${label} · ${site}` : label };
  }

  // `typed` is a finished entry (Enter) rather than a keystroke: then part of
  // a site name is enough, and an address typed here goes to the subnets.
  function handlePathSiteInput(value: string, typed = false) {
    const wanted = value.trim().toLowerCase();
    let site = wanted ? pathSiteList.find((s) => s.name.toLowerCase() === wanted) : undefined;
    if (!site && typed && wanted) {
      if (isAddressText(wanted)) {
        if (handlePathSubnetInput(value, true)) setPathSiteInput('');
        return;
      }
      const matches = pathSiteList.filter((s) => s.name.toLowerCase().includes(wanted));
      if (matches.length === 1) site = matches[0];
      else setPathNote(matches.length ? `${matches.length} sites match "${value.trim()}" - pick one from the list.` : `No site matches "${value.trim()}".`);
    }
    if (!site) {
      setPathSiteInput(value);
      return;
    }
    setPathSiteInput('');
    addPathPick(nodePick(site.gateway));
  }

  // `typed` is a finished entry (Enter) rather than a keystroke: then an
  // address or network is resolved to the subnet that contains it. An entry
  // of the list is finished as it stands; one that several subnets spell out
  // alike is chosen among in "is at". Returns whether a subnet was added.
  function handlePathSubnetInput(typedValue: string, entered = false): boolean {
    pathEntryRef.current += 1;
    setPathNextEnd('');
    // The name of a virtual machine stands for the address its guest reports.
    const machineAddress = entered ? virtualMachineAddress(typedValue, [...nodeMetaRef.current.values()].map(({ raw }) => raw)) : null;
    const value = machineAddress ?? typedValue;
    const listed = subnetsLabelled(value, pathSubnets.list);
    const typed = entered || listed.length > 1;
    const inSubnets = entered ? findSubnets(value, pathSubnets.list) : listed;
    // A DNS name or URL stands for the addresses of the host that answers to it,
    // a user's name, email or device for the address of the connected user.
    const named = typed && !inSubnets.length ? findNamedHosts(value, pathSubnets.list) : [];
    const users = typed && !inSubnets.length && !named.length ? findUsers(value, pathSubnets.list) : [];
    const found = named.length ? named : users.length ? users : inSubnets;
    if (typed && !found.length && value.trim() && !subnetsQuery.isPending) {
      finishUnplacedEntry(value);
      return false;
    }
    if (found.length !== 1) {
      setPathSubnetInput(value);
      // The choices stand until the text changes or one is picked.
      setPathSubnetChoices(typed && found.length > 1 ? found : []);
      if (typed && value.trim()) {
        const addresses = found.map(hostAddress);
        setPathNote(
          named.length
            ? `${named[0].name} has ${named.length} addresses (${addresses.slice(0, 4).join(', ')}${addresses.length > 4 ? ', ...' : ''}) - pick the one to trace in "is at".`
            : users.length
              ? severalUsersNote(value, users)
              : found.length
                ? severalPlacesNote(value, found)
                : 'Subnets are still loading - try again in a moment.',
        );
      }
      return false;
    }
    return addPathSubnet(found[0], value);
  }

  // An entry nothing on the map holds: it may name a user who is not
  // connected, which the lookup says. A name is not taken as an application
  // before the lookup for exactly that text has answered.
  function finishUnplacedEntry(value: string) {
    const text = value.trim();
    setPathSubnetInput(value);
    setPathSubnetChoices([]);
    const lookup = pathUserSuggestionsQuery(text, USER_LOOKUP_LIMIT);
    const answered = qc.getQueryData(lookup.queryKey);
    if (answered || !lookup.enabled || isAddressBeingTyped(text) || text.length > MAX_APP_LENGTH) {
      placeUnknownEntry(value, answered?.items ?? []);
      return;
    }
    const entry = pathEntryRef.current;
    // The box's own lookup is this same query, and leaving the box cancels it:
    // that says nothing about the name, so it is asked again.
    const ask = (): Promise<PathUserSuggestion[]> =>
      qc.fetchQuery(lookup).then(
        (answer) => answer.items ?? [],
        // Without an answer the text is taken as it would be with no user of that name.
        (error: unknown) => (isCancelledError(error) && pathEntryRef.current === entry ? ask() : []),
      );
    void ask().then((items) => {
      if (pathEntryRef.current === entry) placeUnknownEntry(value, items);
    });
  }

  function placeUnknownEntry(value: string, items: PathUserSuggestion[]) {
    const text = value.trim();
    const user = knownUser(text, items);
    if (user) {
      setPathNote(userNotOnMapNote(user));
      return;
    }
    // An application or domain is traced to the internet, unless hosts or
    // users whose names hold the text are listed first.
    const app = appCandidate(value, pathSubnets.list);
    if (suggestHosts(value, pathSubnets.list).rows.some(({ host }) => host.kind === 'host' || host.kind === 'user')) {
      setPathNote(`Users or hosts on the map have names holding "${text}" - pick one below${app ? ', or the name as typed at the end of the list' : ''}.`);
    } else if (offlineUsers(items, pathSubnets.list).length) {
      setPathNote(offlineUsersNote(text, app !== null));
    } else if (app) {
      addPathApp(app);
    } else {
      setPathNote(`No collected subnet contains ${text}, and no collected host has that DNS name.`);
    }
  }

  // Add `subnet`, found for the typed `value`, at its owner on the map.
  function addPathSubnet(subnet: MerakiSubnet, value: string): boolean {
    // A typed address inside the subnet is kept: the trace matches rules against
    // it, and the security groups of the instance that has it.
    const pick = ownedSubnetPick(subnet, pathSubnets.owners, value);
    if (!pick) return false;
    pathEntryRef.current += 1;
    setPathSubnetInput('');
    setPathSubnetChoices([]);
    addPathPick(pick);
    return true;
  }

  // An internet application or domain, typed or picked under the subnet box.
  function addPathApp(name: string) {
    pathEntryRef.current += 1;
    setPathSubnetInput('');
    setPathSubnetChoices([]);
    addPathPick(appPick(name));
  }

  // One of the "is at" choices picked for the typed address.
  function pickPathSubnetChoice(key: string) {
    const subnet = pathSubnetChoices.find((s) => subnetKey(s) === key);
    // A linked trace whose two ends are both at several places: now the other one.
    if (subnet && addPathSubnet(subnet, pathSubnetInput) && pathNextEnd) handlePathSubnetInput(pathNextEnd, true);
  }

  function pathLabel(nodeId: number | string | undefined): string {
    if (nodeId === undefined) return '';
    return nodeMetaRef.current.get(nodeId)?.raw.label ?? String(nodeId);
  }

  function applySearchHighlight(target: HighlightTarget | null) {
    const nodesDS = nodesDSRef.current;
    const edgesDS = edgesDSRef.current;
    if (!nodesDS || !edgesDS || !data) return;

    // Always reset to baseline first so successive searches don't accumulate
    // dimming, and entering search mode also clears any path-mode overlay.
    restoreOriginalColors();
    runDrawnRef.current = false;

    if (!target || target.nodeIds.length === 0) return;

    const hostSet = new Set<number | string>(target.nodeIds);
    // Build the (host,port) match set so we can light up the specific edge
    // the MAC/ARP entry was learned on -- not just the device.
    const portSet = new Set<string>();
    for (const p of target.ports) portSet.add(`${p.hostId}|${p.portName.toLowerCase()}`);

    const matchedEdges = new Set<number | string>();
    for (const e of data.edges) {
      // Edge counts as matched if either endpoint+port pair was in the
      // search hit set; falls back to either endpoint host being matched
      // (so VLAN highlights show all inter-device links between members).
      const fromHit = e.from_host_id != null && e.source_interface
        ? portSet.has(`${e.from_host_id}|${e.source_interface.toLowerCase()}`)
        : false;
      const toHit = e.to_host_id != null && e.target_interface
        ? portSet.has(`${e.to_host_id}|${e.target_interface.toLowerCase()}`)
        : false;
      const endpointHit =
        hostSet.has(e.from) && hostSet.has(e.to);
      if (fromHit || toHit || endpointHit) matchedEdges.add(e.id);
    }

    const tc = themeRef.current ?? getTopoThemeColors();
    originalColorsRef.current = { nodes: [], edges: [] };
    // One update per data set: thousands of single-item updates each make
    // vis-network rework the item and queue a redraw.
    const nodeUpdates: unknown[] = [];
    for (const node of nodesDS.get()) {
      const nid = node.id as number | string;
      originalColorsRef.current.nodes.push([nid, (node as never as { color: unknown }).color]);
      if (!hostSet.has(nid)) {
        nodeUpdates.push({ id: nid, color: tc.dimColor, opacity: 0.25 });
      } else {
        nodeUpdates.push({
          id: nid,
          borderWidth: 4,
          shadow: { enabled: true, color: tc.pathGlow, size: 20, x: 0, y: 0 },
        });
      }
    }
    nodesDS.update(nodeUpdates as never);
    const edgeUpdates: unknown[] = [];
    for (const edge of edgesDS.get()) {
      const eid = edge.id as number | string;
      originalColorsRef.current.edges.push([eid, (edge as never as { color: unknown }).color]);
      if (!matchedEdges.has(eid)) {
        edgeUpdates.push({ id: eid, color: tc.dimEdge, opacity: 0.15 });
      } else {
        edgeUpdates.push({
          id: eid,
          width: 4,
          shadow: { enabled: true, color: tc.pathGlow, size: 12, x: 0, y: 0 },
        });
      }
    }
    edgesDS.update(edgeUpdates as never);

    // Fit viewport to matching nodes so the operator's eye lands on them.
    const network = networkRef.current;
    if (network) {
      network.fit({
        nodes: target.nodeIds as never[],
        animation: { duration: 500, easingFunction: 'easeInOutQuad' },
      });
    }
  }

  function restoreOriginalColors() {
    const nodesDS = nodesDSRef.current;
    const edgesDS = edgesDSRef.current;
    const orig = originalColorsRef.current;
    if (!orig || !nodesDS || !edgesDS) return;
    // Only items still drawn: a refresh may have removed some since, and an
    // update of an id the DataSet does not hold would add it back.
    const nodeIds = new Set(nodesDS.getIds());
    const edgeIds = new Set(edgesDS.getIds());
    nodesDS.update(
      orig.nodes.filter(([id]) => nodeIds.has(id)).map(([id, color]) => ({ id, color, opacity: 1, borderWidth: 2.5 })) as never,
    );
    edgesDS.update(orig.edges.filter(([id]) => edgeIds.has(id)).map(([id, color]) => ({ id, color, opacity: 1 })) as never);
    originalColorsRef.current = null;
    pathRoutesRef.current.clear();
    syncTunnelVisibility();
    // Re-apply styled overlays (util / STP) so refresh restores any overlay
    // state that the dim pass blew away.
    refreshEdgeStyles();
    refreshNodeStyles();
  }

  function highlightPath(pathSet: Set<number | string>, pathEdgeIds: Set<number | string>) {
    const nodesDS = nodesDSRef.current;
    const edgesDS = edgesDSRef.current;
    if (!nodesDS || !edgesDS || !data) return;
    const tc = themeRef.current ?? getTopoThemeColors();
    originalColorsRef.current = { nodes: [], edges: [] };
    const nodeUpdates: unknown[] = [];
    for (const node of nodesDS.get()) {
      originalColorsRef.current.nodes.push([node.id as number | string, (node as never as { color: unknown }).color]);
      if (!pathSet.has(node.id as number | string)) {
        nodeUpdates.push({ id: node.id, color: tc.dimColor, opacity: 0.3 });
      } else {
        nodeUpdates.push({
          id: node.id,
          borderWidth: 4,
          shadow: { enabled: true, color: tc.pathGlow, size: 20, x: 0, y: 0 },
        });
      }
    }
    nodesDS.update(nodeUpdates as never);
    const edgeUpdates: unknown[] = [];
    for (const edge of edgesDS.get()) {
      originalColorsRef.current.edges.push([edge.id as number | string, (edge as never as { color: unknown }).color]);
      if (!pathEdgeIds.has(edge.id as number | string)) {
        edgeUpdates.push({ id: edge.id, color: tc.dimEdge, opacity: 0.15 });
      } else {
        // A path may run over a VPN tunnel that is not being drawn.
        const routed = routedEdgesRef.current.has(edge.id as number | string);
        if (routed) pathRoutesRef.current.add(edge.id as number | string);
        edgeUpdates.push({
          id: edge.id,
          width: 4,
          hidden: routed,
          shadow: { enabled: true, color: tc.pathGlow, size: 12, x: 0, y: 0 },
        });
      }
    }
    edgesDS.update(edgeUpdates as never);
  }

  // Draw a failure simulation: what is failed in the danger colour, each
  // affected path in the colour of its result. The rest of the map is dimmed
  // only once a result is drawn, so every device stays easy to pick before.
  function highlightFailure(marks: FailureMarks) {
    const nodesDS = nodesDSRef.current;
    const edgesDS = edgesDSRef.current;
    if (!nodesDS || !edgesDS || !data) return;
    const tc = themeRef.current ?? getTopoThemeColors();
    const tone = { lost: tc.status.danger, undecided: tc.status.warning, changed: tc.status.info, was: tc.status.muted };
    const glowOf = (color: string, size: number) => ({ enabled: true, color, size, x: 0, y: 0 });
    const dim = marks.nodes.size + marks.edges.size + marks.cutOff.size > 0;
    originalColorsRef.current = { nodes: [], edges: [] };
    const nodeUpdates: unknown[] = [];
    for (const node of nodesDS.get()) {
      const key = String(node.id);
      const as = marks.nodes.get(key);
      originalColorsRef.current.nodes.push([node.id as number | string, (node as never as { color: unknown }).color]);
      if (marks.failedNodes.has(key)) {
        const danger = tc.status.danger;
        nodeUpdates.push({ id: node.id, color: { background: danger, border: danger }, borderWidth: 6, shadow: glowOf(danger, 24) });
      } else if (marks.cutOff.has(key)) {
        nodeUpdates.push({ id: node.id, color: { background: tc.dimColor.background, border: tc.status.danger }, borderWidth: 5 });
      } else if (as) {
        nodeUpdates.push({ id: node.id, borderWidth: 4, shadow: glowOf(tone[as], 20) });
      } else if (dim) {
        nodeUpdates.push({ id: node.id, color: tc.dimColor, opacity: 0.3 });
      }
    }
    nodesDS.update(nodeUpdates as never);
    const edgeUpdates: unknown[] = [];
    for (const edge of edgesDS.get()) {
      const key = String(edge.id);
      const failed = marks.failedEdges.has(key);
      const as = marks.edges.get(key);
      originalColorsRef.current.edges.push([edge.id as number | string, (edge as never as { color: unknown }).color]);
      if (failed || as) {
        const color = failed ? tc.status.danger : tone[as ?? 'was'];
        // A path may run over a VPN tunnel that is not being drawn.
        const routed = routedEdgesRef.current.has(edge.id as number | string);
        if (routed) pathRoutesRef.current.add(edge.id as number | string);
        edgeUpdates.push({ id: edge.id, color: { color, highlight: color, hover: color, opacity: 1 }, width: failed ? 6 : 4, hidden: routed });
      } else if (dim) {
        edgeUpdates.push({ id: edge.id, color: tc.dimEdge, opacity: 0.15 });
      }
    }
    edgesDS.update(edgeUpdates as never);
  }

  async function handleScanStp() {
    try {
      const r = await stpScan.mutateAsync({
        groupId: groupFilter || null,
        vlanId: stpVlan,
        allVlans: stpAllVlans,
        maxVlans: 128,
      });
      const vlanScope = r.all_vlans
        ? `${r.vlans_scanned?.length ?? 0} VLANs`
        : `VLAN ${stpVlan}`;
      flash(`STP scan complete (${vlanScope}): ${r.ports_collected} ports from ${r.hosts_updated}/${r.hosts_scanned} hosts${r.errors ? ` (${r.errors} errors)` : ''}`);
      setStpBadge(r.unacknowledged_events ?? 0);
      if (stpOverlay) {
        const resp = await fetchTopologyStpState(groupFilter || null, null, stpAllVlans ? 1 : stpVlan, 20000);
        const map = new Map<string, StpState>();
        for (const row of resp.states ?? []) {
          map.set(stpPortKey(row.host_id, row.interface_name ?? ''), row);
        }
        stpStateRef.current = map;
        refreshEdgeStyles();
      }
    } catch (e) {
      flash(`STP scan failed: ${(e as Error).message}`);
    }
  }

  function handleExportPNG() {
    if (!networkRef.current) return flash('No topology to export');
    try {
      const groupName = groupsQuery.data?.find((g) => String(g.id) === groupFilter)?.name ?? 'All Groups';
      exportPNG(networkRef.current, groupName);
      flash('PNG exported');
    } catch (e) {
      flash(`Export failed: ${(e as Error).message}`);
    }
  }

  function handleExportJSON() {
    if (!data) return flash('No topology to export');
    try {
      exportJSON(data);
      flash('JSON exported');
    } catch (e) {
      flash(`Export failed: ${(e as Error).message}`);
    }
  }

  function handleExportSVG() {
    if (!networkRef.current || !data) return flash('No topology to export');
    try {
      const tc = themeRef.current ?? getTopoThemeColors();
      const groupName = groupsQuery.data?.find((g) => String(g.id) === groupFilter)?.name ?? 'All Groups';
      exportSVG(networkRef.current, data, groupName, tc);
      flash('SVG exported');
    } catch (e) {
      flash(`Export failed: ${(e as Error).message}`);
    }
  }

  function focusNode(nodeId: number | string) {
    const network = networkRef.current;
    if (!network) return;
    network.focus(nodeId as never, {
      scale: 1.5,
      animation: { duration: 600, easingFunction: 'easeInOutQuad' },
    });
    network.selectNodes([nodeId as never]);
    const meta = nodeMetaRef.current.get(nodeId);
    if (meta) setDetailsNode(meta.raw);
  }

  // Search results: instant local matches on identity fields, followed by
  // server-side deep matches inside Meraki details (VLANs, subnets, routes,
  // VPN peers, firewall rules, ports...) and the networks of inventory hosts,
  // resolved back to nodes on the map.
  const searchResults = useMemo<SearchResult[]>(() => {
    const terms = searchTerms(search);
    if (!terms.length || !data?.nodes.length) return [];
    const results: SearchResult[] = [];
    const seen = new Set<number | string>();
    for (const n of data.nodes) {
      const text = nodeSearchText(n);
      if (terms.every((t) => text.includes(t))) {
        results.push({ node: n });
        seen.add(n.id);
      }
    }
    // Deep hits belong to the debounced query; ignore them while it lags.
    if (deepSearch.data && debouncedSearch === search) {
      for (const hit of deepSearch.data.results) {
        const node = merakiNodes.get(merakiNodeKey(hit.org_ref, hit.node_id));
        if (node && !seen.has(node.id)) {
          results.push({ node, snippet: hit.snippet });
          seen.add(node.id);
        }
      }
    }
    return results;
  }, [search, debouncedSearch, data, deepSearch.data, merakiNodes]);

  function selectSearchResult(result: SearchResult) {
    setAppliedSearch(search);
    focusNode(result.node.id);
    setSearch('');
    setSearchResultsVisible(false);
  }

  // Light up every match at once (and dim the rest), like the MAC/IP/VLAN finder.
  function highlightAllSearchResults() {
    if (pathMode) clearPathMode();
    if (failMode) closeFailMode();
    if (searchPanelOpen) setSearchPanelOpen(false);
    setAppliedSearch(search);
    setHighlightCount(searchResults.length);
    setHighlightNote('');
    applySearchHighlight({ nodeIds: searchResults.map((r) => r.node.id), ports: [] });
    setSearchResultsVisible(false);
  }

  function clearSearchHighlight() {
    setHighlightCount(0);
    setHighlightNote('');
    setAppliedSearch('');
    setSearch('');
    applySearchHighlight(null);
    // A neighbors link's highlight is in the address too; a reload must not light it again.
    if (searchParams.has(NEIGHBORS_PARAM)) setMapParams({ [NEIGHBORS_PARAM]: null });
  }

  function handleSearchKey(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setSearchHighlightIdx((i) => Math.min(i + 1, searchResults.length - 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setSearchHighlightIdx((i) => Math.max(i - 1, 0));
    } else if (e.key === 'Enter') {
      e.preventDefault();
      // Enter on a picked row (or a lone match) jumps to it; Enter on the
      // bare query highlights every match on the map.
      if (searchHighlightIdx >= 0 && searchResults[searchHighlightIdx]) {
        selectSearchResult(searchResults[searchHighlightIdx]);
      } else if (searchResults.length === 1) {
        selectSearchResult(searchResults[0]);
      } else if (searchResults.length > 1) {
        highlightAllSearchResults();
      }
    } else if (e.key === 'Escape') {
      setSearchResultsVisible(false);
    }
  }

  const hasMap = !!data && data.nodes.length > 0;
  const showIntegrationLegend = hasMeraki && activeFilter !== 'inventory';
  // Kinds drawn with an icon of their own get a legend entry while one is on the map.
  const vpnServerIcon = nodeKindIconUrl('vpn_server');
  const showVpnServerLegend = showIntegrationLegend && !!data?.nodes.some((n) => n.source === 'meraki' && n.meraki?.kind === 'vpn_server');

  // The map ends at the bottom of the window whatever is above it (a wrapped
  // toolbar, the path card, the STP bar), so it is measured rather than given
  // a fixed offset. Its width decides whether two panels fit side by side.
  const mapBoxRef = useRef<HTMLDivElement | null>(null);
  const legendRef = useRef<HTMLDivElement | null>(null);
  const [mapHeight, setMapHeight] = useState<number | null>(null);
  const [mapWidth, setMapWidth] = useState(0);
  useEffect(() => {
    const box = mapBoxRef.current;
    if (!box || !hasMap) return;
    const measure = () => {
      // Top edge in the page, not in the viewport: scrolling must not resize the map.
      const top = box.getBoundingClientRect().top + window.scrollY;
      const legend = legendRef.current;
      // The legend with its margin, and the page's bottom padding.
      const below = (legend ? legend.offsetHeight + 12 : 0) + 24;
      setMapHeight(mapFillHeight(window.innerHeight, top, below));
      setMapWidth(box.clientWidth);
    };
    const frame = requestAnimationFrame(measure);
    window.addEventListener('resize', measure);
    // The cards above the map and the legend change height as they wrap, open and close.
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    if (box.parentElement) observer?.observe(box.parentElement);
    if (legendRef.current) observer?.observe(legendRef.current);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener('resize', measure);
      observer?.disconnect();
    };
  }, [hasMap]);
  const panelsCollide = mapPanelsCollide(mapWidth);

  return (
    <div style={{ position: 'relative' }}>
      <PageHelp
        pageKey="topology"
        title="Interactive Network Map"
        text="Visualize your network as an interactive graph. Drag nodes to rearrange, zoom in/out, and click devices to view details. Connections are discovered from device data (CDP/LLDP/OSPF/BGP) and, for Meraki organizations, Cato accounts, Cisco FMCs, Palo Alto Panoramas, Appgate SDP collectives, OPNsense firewalls, AWS accounts, Azure subscriptions and GCP projects, from their APIs. Search finds devices by name or address and Meraki devices by anything collected for them - VLANs, subnets, routes, VPN peers, firewall rules. Sources lists everything that feeds the map and collects it again. Simulate failure shows which saved paths, services and devices the loss of devices, links, a site or a circuit would affect, from collected data and without changing anything. Export HTML saves the whole map as one shareable interactive file."
      />

      <div className="stack stack-sm">
        {/* The toolbar sits above the cards and the map below it, so its search
            results are not painted under them (each blurred card is its own
            stacking context). */}
        <div className="card card-sm toolbar topology-toolbar">
          <select aria-label="Filter by inventory group" className="form-select form-select-sm" style={{ minWidth: 160 }} value={groupFilter} onChange={(e) => setGroupFilter(e.target.value)}>
            <option value="">All Groups</option>
            {groupsQuery.data?.map((g) => (
              <option key={g.id} value={g.id}>{groupLabel(g)}</option>
            ))}
          </select>
          {hasMeraki && (
            <select
              aria-label="Filter by source"
              className="form-select form-select-sm"
              style={{ minWidth: 150 }}
              value={activeFilter}
              title="Which devices to show"
              onChange={(e) => setSourceFilter(e.target.value as SourceFilter)}
            >
              <option value="all">All sources</option>
              <option value="inventory">Inventory only</option>
              <option value="meraki">All integrations</option>
              {providersOnMap.map((p) => (
                <option key={p} value={`provider:${p}`}>{providerLabel(p)} only</option>
              ))}
            </select>
          )}

          <div style={{ position: 'relative' }} className="topology-search-wrap">
            <input
              aria-label="Search topology"
              type="text"
              className="form-input form-input-sm"
              placeholder={hasMeraki ? 'Search devices, IPs, VLANs, subnets, routes…' : 'Search nodes...'}
              style={{ minWidth: hasMeraki ? 300 : 200 }}
              value={search}
              onChange={(e) => { setSearch(e.target.value); setSearchResultsVisible(true); setSearchHighlightIdx(-1); }}
              onFocus={() => {
                if (searchBlurTimerRef.current) {
                  clearTimeout(searchBlurTimerRef.current);
                  searchBlurTimerRef.current = null;
                }
                setSearchResultsVisible(true);
              }}
              onBlur={() => {
                if (searchBlurTimerRef.current) clearTimeout(searchBlurTimerRef.current);
                searchBlurTimerRef.current = setTimeout(() => {
                  searchBlurTimerRef.current = null;
                  setSearchResultsVisible(false);
                }, 200);
              }}
              onKeyDown={handleSearchKey}
            />
            {searchResultsVisible && search && (
              <div style={{ position: 'absolute', top: '100%', left: 0, right: 0, zIndex: 10, background: 'var(--card-bg)', border: '1px solid var(--border)', borderRadius: '0.3rem', maxHeight: 340, overflowY: 'auto', marginTop: '0.2rem' }}>
                {searchResults.length > 1 && (
                  <div
                    onMouseDown={(e) => { e.preventDefault(); highlightAllSearchResults(); }}
                    style={{ padding: '0.4rem 0.65rem', cursor: 'pointer', fontSize: '0.8rem', borderBottom: '1px solid var(--border)', color: 'var(--primary)' }}
                  >
                    Highlight all {searchResults.length} matches on the map (Enter)
                  </div>
                )}
                {searchResults.length === 0 ? (
                  <div className="text-muted" style={{ padding: '0.5rem 0.75rem' }}>
                    {deepSearch.isFetching || debouncedSearch !== search ? 'Searching…' : 'No matches'}
                  </div>
                ) : searchResults.slice(0, MAX_SEARCH_RESULTS).map((r, i) => (
                  <div
                    key={String(r.node.id)}
                    onMouseDown={(e) => { e.preventDefault(); selectSearchResult(r); }}
                    style={{
                      padding: '0.4rem 0.65rem',
                      cursor: 'pointer',
                      background: i === searchHighlightIdx ? 'var(--bg-secondary)' : 'transparent',
                      fontSize: '0.85rem',
                    }}
                  >
                    <div>{r.node.label}</div>
                    <div className="text-muted" style={{ fontSize: '0.75rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {r.snippet || [r.node.ip, r.node.meraki?.site_name || r.node.group_name].filter(Boolean).join(' · ')}
                    </div>
                  </div>
                ))}
                {searchResults.length > MAX_SEARCH_RESULTS && (
                  <div className="text-muted" style={{ padding: '0.4rem 0.65rem', fontSize: '0.75rem' }}>
                    {searchResults.length - MAX_SEARCH_RESULTS} more - refine the search or highlight all.
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Next to the search box: the box searches what is on the map, this
              looks an address up in the collected MAC / ARP tables. The labels
              of both toggles stay the same, the pressed state shows which is on. */}
          <button
            type="button"
            className={`btn btn-sm ${searchPanelOpen ? 'btn-primary' : 'btn-secondary'}`}
            aria-pressed={searchPanelOpen}
            onClick={toggleSearchPanel}
            title="Look a MAC address, IP address or VLAN up in the collected MAC / ARP tables and highlight the devices and ports it is seen on"
          >
            MAC / ARP lookup
          </button>
          <button
            type="button"
            className={`btn btn-sm ${pathMode ? 'btn-primary' : 'btn-secondary'}`}
            aria-pressed={pathMode}
            onClick={togglePathMode}
            title="Pick devices or sites and see how they reach one another"
          >
            Path Mode
          </button>
          <button
            type="button"
            className={`btn btn-sm ${failMode ? 'btn-primary' : 'btn-secondary'}`}
            aria-pressed={failMode}
            onClick={toggleFailMode}
            title="Pick devices, links, a site or a circuit and see which saved paths, services and devices their failure would affect. A simulation: nothing is changed on the network"
          >
            Simulate failure
          </button>
          <button
            type="button"
            className="btn btn-sm btn-secondary"
            onClick={() => setBulkAddOpen(true)}
            disabled={addableCount === 0}
            title="Add devices on the map that are not inventory hosts (CDP/LLDP neighbors, cloud instances) to an inventory group"
          >
            Add to inventory…{addableBadge && <span className="badge badge-info topo-toolbar-badge">{addableBadge}</span>}
          </button>
          <Menu
            label="View"
            align="start"
            width={240}
            trigger={(isOpen) => (
              <button type="button" className={`btn btn-sm ${isOpen ? 'btn-primary' : 'btn-secondary'}`} title="Labels and map overlays">
                View{overlayCount > 0 && <span className="badge badge-info topo-toolbar-badge">{overlayCount}</span>} ▾
              </button>
            )}
          >
            <MenuCheckboxItem checked={labelsVisible} onChange={setLabelsVisible}>Labels</MenuCheckboxItem>
            {tunnelCount > 0 && (
              <MenuCheckboxItem
                checked={showAllTunnels}
                onChange={setTunnelPref}
                title={
                  showAllTunnels
                    ? `Showing all ${tunnelCount} VPN tunnels. Click to show only the tunnels of the selected device.`
                    : `Showing only the VPN tunnels of the selected device. Click to draw all ${tunnelCount}.`
                }
              >
                VPN Tunnels
              </MenuCheckboxItem>
            )}
            {endDeviceCount > 0 && (
              <MenuCheckboxItem
                checked={showEndDevices}
                onChange={setShowEndDevices}
                title={
                  showEndDevices
                    ? `Showing the ${endDeviceCount} phones, servers and cameras CDP / LLDP found on access ports. Click to leave them off the map.`
                    : `${endDeviceCount} phones, servers and cameras CDP / LLDP found on access ports are left off the map. Click to draw them.`
                }
              >
                End Devices
              </MenuCheckboxItem>
            )}
            <MenuSeparator />
            <MenuCheckboxItem checked={utilOverlay} onChange={setUtilOverlay}>Util Overlay</MenuCheckboxItem>
            <MenuCheckboxItem checked={stpOverlay} onChange={setStpOverlay}>STP Overlay</MenuCheckboxItem>
            <MenuCheckboxItem checked={statusOverlay} onChange={setStatusOverlay}>Status Overlay</MenuCheckboxItem>
          </Menu>
          <Menu
            label="Layout"
            align="start"
            width={240}
            trigger={(isOpen) => (
              <button type="button" className={`btn btn-sm ${isOpen ? 'btn-primary' : 'btn-secondary'}`} title={`Layout: ${layoutLabel(layout)}`}>
                Layout ▾
              </button>
            )}
          >
            {LAYOUT_OPTIONS.map((o) => (
              <MenuCheckboxItem key={o.value} checked={layout === o.value} onChange={() => setLayout(o.value)}>
                {o.label}
              </MenuCheckboxItem>
            ))}
            <MenuSeparator />
            <MenuItem onSelect={handleFit}>Fit to screen</MenuItem>
            <MenuItem onSelect={() => void handleResetPositions()}>Reset Positions</MenuItem>
            <MenuCheckboxItem checked={settingsOpen} onChange={setSettingsOpen}>Layout settings</MenuCheckboxItem>
          </Menu>
          <Menu
            label="Events"
            align="start"
            width={220}
            trigger={(isOpen) => (
              <button
                type="button"
                className={`btn btn-sm ${isOpen ? 'btn-primary' : 'btn-secondary'}`}
                title="Unacknowledged STP events and topology changes"
              >
                Events
                {eventsBadge && (
                  <span className={`badge ${stpBadge > 0 ? 'badge-danger' : 'badge-warning'} topo-toolbar-badge`}>{eventsBadge}</span>
                )}{' '}
                ▾
              </button>
            )}
          >
            <MenuItem onSelect={() => setStpEventsOpen(true)}>
              <span className="topo-menu-row">
                STP Events…
                {badgeText(stpBadge) && <span className="badge badge-danger">{badgeText(stpBadge)}</span>}
              </span>
            </MenuItem>
            <MenuItem onSelect={() => setChangesOpen(true)}>
              <span className="topo-menu-row">
                Changes…
                {badgeText(changeBadge) && <span className="badge badge-warning">{badgeText(changeBadge)}</span>}
              </span>
            </MenuItem>
          </Menu>
          <SavedViews selected={currentView} state={viewState(groupFilter, layout, overlaysNow)} onApply={applySavedView} />
          <ExportMenu
            onPNG={handleExportPNG}
            onSVG={handleExportSVG}
            onJSON={handleExportJSON}
            htmlDownloadUrl={topologyExportUrl(groupId, true, exportPath)}
            htmlOpenUrl={topologyExportUrl(groupId, false, exportPath)}
            withPath={exportPath !== null}
          />
          <span className="toolbar-spacer" />
          <button type="button" className="btn btn-secondary btn-sm" onClick={handleRefresh}>Refresh</button>
          <button type="button" className="btn btn-primary btn-sm" onClick={() => setSourcesOpen(true)} title="Everything that feeds the map - neighbor discovery, Meraki, Cato, Cisco FMC, Palo Alto Panorama, Appgate SDP, OPNsense, AWS, Azure, GCP: add, collect, history">Sources</button>
        </div>

        {highlightCount > 0 && (
          <div className="card card-sm" style={{ borderLeft: '3px solid var(--primary)' }}>
            {highlightNote || `${highlightCount} device${highlightCount === 1 ? '' : 's'} matching “${appliedSearch}” highlighted. Click one to see the matching details.`}
            <button type="button" className="btn btn-sm btn-secondary" onClick={clearSearchHighlight} style={{ marginLeft: '0.6rem' }}>Clear</button>
          </div>
        )}

        {(stpOverlay || stpScan.isPending) && (
          <div className="card card-sm toolbar">
            <button className="btn btn-secondary btn-sm" onClick={handleScanStp} disabled={stpScan.isPending}>{stpScan.isPending ? 'Scanning…' : 'Scan STP'}</button>
            <label style={{ display: 'flex', gap: '0.4rem', alignItems: 'center', fontSize: '0.85rem' }}>
              <input type="checkbox" checked={stpAllVlans} onChange={(e) => setStpAllVlans(e.target.checked)} />
              All VLANs
            </label>
            <label style={{ display: 'flex', gap: '0.4rem', alignItems: 'center', fontSize: '0.85rem' }}>
              VLAN
              <input
                type="number"
                className="form-input form-input-sm"
                style={{ width: 80 }}
                min={1}
                max={4094}
                value={stpVlanText}
                disabled={stpAllVlans}
                onChange={(e) => setStpVlanText(e.target.value)}
              />
            </label>
          </div>
        )}

        {settingsOpen && (
          <div className="card card-sm" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '0.75rem' }}>
            <label style={{ fontSize: '0.85rem' }}>
              Node Spacing: {spacing}
              <input type="range" min={120} max={400} value={spacing} onChange={(e) => setSpacing(parseInt(e.target.value, 10))} style={{ width: '100%' }} />
            </label>
            <label style={{ fontSize: '0.85rem' }}>
              Repulsion: {repulsion}
              <input type="range" min={2000} max={20000} step={500} value={repulsion} onChange={(e) => setRepulsion(parseInt(e.target.value, 10))} style={{ width: '100%' }} />
            </label>
            <label style={{ fontSize: '0.85rem' }}>
              Edge Length: {edgeLen}
              <input type="range" min={120} max={500} value={edgeLen} onChange={(e) => setEdgeLen(parseInt(e.target.value, 10))} style={{ width: '100%' }} />
            </label>
          </div>
        )}

        {failMode && data && (
          <FailureCard
            nodes={data.nodes}
            edges={data.edges}
            picks={failPicks}
            applied={appliedFail}
            note={failNote}
            result={{
              data: failData,
              error: failQuery.error,
              isError: failQuery.isError,
              isFetching: failQuery.isFetching,
              dataUpdatedAt: failQuery.dataUpdatedAt,
              refetch: failQuery.refetch,
            }}
            narrow={narrowScreen}
            shareUrl={shareLink(window.location.href, appliedFail)}
            selected={failSelected}
            onToggle={toggleFailPick}
            onSimulate={simulateFailure}
            onSelect={setFailSelected}
            onDownload={downloadFailure}
            onClose={closeFailMode}
          />
        )}

        {pathMode && (
          <div className="card card-sm topology-path-card" style={{ borderLeft: '3px solid var(--primary)', fontSize: '0.85rem' }}>
            <div className="toolbar" style={{ marginBottom: 0 }}>
              <strong>Path</strong>
              {!pathSiteInput && !pathSubnetInput && (
                <span className="text-muted">
                  {pathModeHint(pathSiteList.length > 0, showPathSubnets)}
                </span>
              )}
              {/* The placeholders are dropped once there is text: inside this
                  blurred card Chromium can leave a placeholder painted under the
                  typed value, so the attribute goes rather than relying on the
                  browser to hide it. */}
              {pathSiteList.length > 0 && (
                <>
                  <input
                    className="form-input form-input-sm"
                    list="topology-path-sites"
                    placeholder={pathSiteInput ? undefined : 'Add a site…'}
                    aria-label="Add a site to the path"
                    title="Pick a site from the list, or type part of its name and press Enter"
                    value={pathSiteInput}
                    onChange={(e) => handlePathSiteInput(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') handlePathSiteInput(e.currentTarget.value, true); }}
                    style={{ minWidth: 200 }}
                  />
                  <datalist id="topology-path-sites">
                    {pathSiteList.map((s) => <option key={s.key} value={s.name} />)}
                  </datalist>
                </>
              )}
              {showPathSubnets && (
                <>
                  <HostInput
                    label="Add a subnet, address, remote user or internet application to the path"
                    placeholder={pathSubnetInput ? undefined : subnetsQuery.isPending ? 'Loading subnets…' : 'Add a subnet, IP address, DNS name, remote user or internet application…'}
                    title="Pick a subnet from the list, type an IP address or network and press Enter, type part of the DNS name or URL of a cloud resource and pick it below, type a remote user's name, email or device, or type an internet application or domain (YouTube, youtube.com) to trace to it as the destination"
                    value={pathSubnetInput}
                    onChange={(text) => handlePathSubnetInput(text)}
                    onEnter={(text) => handlePathSubnetInput(text, true)}
                    subnets={pathSubnets.list}
                    sourceNames={pathSourceNames}
                    datalistId="topology-path-subnets"
                    onPick={(host) => addPathSubnet(host, '')}
                    onPickApp={subnetsQuery.isPending ? undefined : addPathApp}
                    style={{ minWidth: 260 }}
                  />
                  <datalist id="topology-path-subnets">
                    {pathSubnets.list.map((s) => {
                      const text = subnetOptionLabel(s);
                      return <option key={subnetKey(s)} value={text} />;
                    })}
                  </datalist>
                  {pathSubnetChoices.length > 1 && (
                    <select
                      className="form-select form-select-sm"
                      aria-label={`${pathSubnetInput.trim()} is at`}
                      title="The typed address is in a subnet that several sites have, or the typed name has several addresses: pick the one you mean"
                      value=""
                      onChange={(e) => pickPathSubnetChoice(e.target.value)}
                      style={{ minWidth: 260 }}
                    >
                      <option value="">{pathSubnetInput.trim()} is at…</option>
                      {pathSubnetChoices.map((s) => (
                        <option key={subnetKey(s)} value={subnetKey(s)}>{subnetChoiceLabel(s, pathSourceNames)}</option>
                      ))}
                    </select>
                  )}
                </>
              )}
              {pathHasTraceLeg && (
                <input
                  className="form-input form-input-sm"
                  placeholder={pathTraffic ? undefined : 'Traffic: any, or tcp/443'}
                  aria-label="Traffic traced through the routes, policies and NAT on the path"
                  title="Traffic the trace is asked about, from the first of two picks to the second: tcp/443, udp/53, icmp, or empty for any traffic"
                  value={pathTraffic}
                  onChange={(e) => setPathTraffic(e.target.value)}
                  aria-invalid={trafficFilter === null}
                  style={{ width: 190, borderColor: trafficFilter === null ? 'var(--danger)' : undefined }}
                />
              )}
              {pathHasTraceLeg && (
                <input
                  className="form-input form-input-sm"
                  placeholder={pathUser ? undefined : 'User name (optional)'}
                  aria-label="User name (optional): the user the traced flow is from"
                  title="The user the flow is from, a name or an email (a Cato user, or a Panorama User-ID name such as example\alice): rules that name users or user groups are decided for that user. It applies from the first of two picks to the second; Reverse is traced without it. Left empty, a Cato user picked as the source is already traced as that user; a name typed here replaces it."
                  list="topology-path-users"
                  value={pathUser}
                  onChange={(e) => setPathUser(e.target.value)}
                  autoComplete="off"
                  spellCheck={false}
                  aria-invalid={pathUserError !== null}
                  aria-describedby={pathUserError ? 'topology-path-user-error' : undefined}
                  style={{ width: 210 }}
                />
              )}
              {pathHasTraceLeg && <UserNameOptions id="topology-path-users" text={pathUser} />}
              {pathHasTraceLeg && (
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
                  As of
                  <input
                    type="datetime-local"
                    className="form-input form-input-sm"
                    title="Trace with the route tables, configuration backups and collections Plexus kept from a past date; empty traces today's data"
                    max={toLocalInputValue(new Date())}
                    value={pathAsOf}
                    onChange={(e) => setPathAsOf(e.target.value)}
                    style={{ width: 'auto' }}
                  />
                </label>
              )}
              <button type="button" className="btn btn-sm btn-secondary" onClick={() => setSavedPathsOpen(true)}>Saved paths</button>
              <HistoryMenu<PathHistoryData>
                kind="path"
                noun={{ one: 'trace', many: 'traces' }}
                label={pathHistoryLabel}
                onOpen={openHistoryTrace}
                enabled={pathMode}
              />
              <button type="button" className="btn btn-sm btn-secondary" onClick={clearPathPicks} disabled={!pathPicks.length}>Clear</button>
            </div>
            <FieldError id="topology-path-user-error">
              {pathHasTraceLeg && pathUserError ? `User name: ${pathUserError} The legs are traced again once it is fixed.` : null}
            </FieldError>
            {pathNote && (
              <div role="status" style={{ marginTop: '0.45rem', color: 'var(--warning)' }}>{pathNote}</div>
            )}
            {pathPicks.length === 1 && (
              <div className="text-muted" style={{ marginTop: '0.45rem' }}>Add one more to see the path.</div>
            )}
            {pathPicks.length > 0 && (
              <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', marginTop: '0.45rem' }}>
                {pathPicks.map((pick) => (
                  <button key={pick.key} type="button" className="btn btn-sm btn-secondary" onClick={() => togglePathPick(pick)} title="Remove from the path" aria-label={`Remove ${pick.label} from the path`}>
                    {pick.label} ×
                  </button>
                ))}
              </div>
            )}
            {pathResult.legs.map((leg) => {
              const today = trafficFilter && tracedUserOk ? pathTraceQuery(leg.from, leg.to, trafficFilter, tracedUser) : null;
              const query = today && tracedAsOf ? { ...today, as_of: tracedAsOf } : today;
              return (
              <div key={legKey(leg)} style={{ marginTop: '0.35rem' }}>
                {(leg.from.subnet || leg.to.subnet || leg.internet) && (
                  <strong>{pickEnd(leg.from)} ↔ {pickEnd(leg.to)}: </strong>
                )}
                {/* A traced leg lists the hops of its trace (PathTrace below) instead of the drawn path. */}
                {leg.internet ? (
                  traceHighlights[legKey(leg)]?.nodeIds.size ? null : (
                    <OffMapLegNote app={Boolean(leg.from.app || leg.to.app)} query={query} />
                  )
                ) : leg.sameDevice ? (
                  <>Same device - routed locally by {pathLabel(leg.from.node)}.</>
                ) : leg.path && traceHighlights[legKey(leg)]?.nodeIds.size ? null : leg.path ? (
                  <>
                    {leg.path.map((id) => pathLabel(id)).join(' → ')}{' '}
                    <span className="text-muted">({leg.path.length - 1} hop{leg.path.length - 1 !== 1 ? 's' : ''})</span>
                  </>
                ) : (
                  <span style={{ color: 'var(--danger)' }}>
                    {pathLabel(leg.from.node)} and {pathLabel(leg.to.node)}: no path over links that are up.
                  </span>
                )}
                {leg.notes.map((note) => (
                  <div key={note} style={{ color: 'var(--warning)' }}>⚠ {note}</div>
                ))}
                {(() => {
                  const key = legKey(leg);
                  if (today && query) {
                    return (
                      <>
                        <PathTrace
                          forward={query}
                          backward={reverseTraceQuery(query)}
                          onHighlight={(highlight) => setLegHighlight(key, highlight)}
                          onTraffic={pathTraffic.trim() ? undefined : setPathTraffic}
                        />
                        {canSavePaths && (
                          <button type="button" className="btn btn-sm btn-secondary" title="Keep this trace under a name, run it on a schedule and alert when it changes" onClick={() => setSavingPath(today)}>
                            Save path
                          </button>
                        )}
                      </>
                    );
                  }
                  const note = leg.sameDevice ? null : uncheckedTraceNote(leg.from, leg.to);
                  return note && <div className="text-muted">ⓘ {note}</div>;
                })()}
              </div>
              );
            })}
            {pathResult.legs.length > 0 && (
              <div className="text-muted" style={{ marginTop: '0.35rem', fontSize: '0.78rem' }}>
                The path drawn is the shortest way over the cables, uplinks and VPN tunnels on the map that are up: it shows how
                the ends are joined, not the route each device picks.
                {pathHasTraceLeg && ' A traced leg lists the hops of its trace instead.'} A subnet is placed on the device that
                owns it (appliance, L3 switch, VPC or VPN peer).
                {pathHasTraceLeg &&
                  ' Between two subnets or addresses the server traces the flow hop by hop and lists, at every device, the policies, ACLs, security groups, NAT rules and routes it hits, for the request and for the replies, and says whether routing is asymmetric. Reverse swaps the ends. An internet application or domain is traced as the destination from a subnet or address, out to the internet, so application, category and domain rules on the way are checked; it has no Reverse. A user name traces the request as that user, so rules that name users or user groups are decided for it; Reverse is traced without it. A Cato user picked as the source is already traced as that user when the box is empty, and a name typed there replaces it. Anything a source does not collect is reported as unknown, never as allowed.'}
              </div>
            )}
          </div>
        )}

        {(savedPathsOpen || savedPathDetail.value !== null) && (
          <SavedPathsModal
            selectedId={savedPathDetail.value}
            onSelect={(id) => {
              setSavedPathsOpen(true);
              if (id === null) savedPathDetail.close();
              else savedPathDetail.open(id);
            }}
            onOpenMap={() => setSavedPathsOpen(false)}
            onClose={() => {
              setSavedPathsOpen(false);
              savedPathDetail.close();
            }}
          />
        )}
        {savingPath && (
          <SavedPathFormModal query={savingPath} onClose={() => setSavingPath(null)} onSaved={(saved) => savedPathDetail.open(saved.id)} />
        )}

        {urlRun && !pathMode && !failMode && data && data.nodes.length > 0 && (
          <RunOnMapCard
            key={`${urlRun.testId}|${urlRun.runId ?? ''}`}
            testId={urlRun.testId}
            runId={urlRun.runId}
            nodes={data.nodes}
            edges={data.edges}
            onHighlight={setRunHighlight}
            onClose={closeRun}
          />
        )}

        {/* With a map the message floats over it; without one there is nothing to float over. */}
        {actionMsg && !hasMap && (
          <div className="card card-sm" role="status" style={{ borderLeft: '3px solid var(--success)' }}>
            {actionMsg}
          </div>
        )}

        {topologyQuery.error && !rawData ? (
          <QueryError what="topology" query={topologyQuery} />
        ) : positionsQuery.error && !positions ? (
          <QueryError what="saved node positions" query={positionsQuery} />
        ) : (
          (topologyQuery.isPending || positionsQuery.isPending) && <LoadingState text="Loading topology…" />
        )}

        {data && !data.nodes.length && (
          <div className="card" style={{ padding: '1.5rem', textAlign: 'center' }}>
            <p className="text-muted" style={{ marginTop: 0 }}>No topology data. Open Sources to discover the neighbors of your inventory devices, or to add a Meraki organization, a Cato account, a Cisco FMC, a Palo Alto Panorama, an Appgate SDP collective, an OPNsense firewall, an AWS account, an Azure subscription or a GCP project.</p>
            <button className="btn btn-primary btn-sm" onClick={() => setSourcesOpen(true)}>Sources</button>
          </div>
        )}

        <div
          ref={mapBoxRef}
          className="topology-map-box"
          // Solid behind the tidy tree, so a theme's picture does not show through.
          data-tidy={layout === 'tidy' || undefined}
          style={{ height: mapHeight ?? 'calc(100vh - 280px)', minHeight: MAP_MIN_HEIGHT, display: hasMap ? 'block' : 'none' }}
        >
          <div ref={containerRef} id="topology-canvas" style={{ width: '100%', height: '100%' }} />
          {actionMsg && (
            <div className="topology-flash" role="status">{actionMsg}</div>
          )}
          <div className="topology-zoom" role="group" aria-label="Map zoom">
            <button type="button" className="btn btn-secondary btn-sm" aria-label="Zoom in" title="Zoom in" onClick={() => handleZoom(1.3)}>+</button>
            <button type="button" className="btn btn-secondary btn-sm" aria-label="Zoom out" title="Zoom out" onClick={() => handleZoom(1 / 1.3)}>−</button>
            <button type="button" className="btn btn-secondary btn-sm" title="Fit the whole map in view" onClick={handleFit}>Fit</button>
          </div>
          {searchPanelOpen && (
            <TopologySearchPanel
              onHighlight={stableApplySearchHighlight}
              resolveMeraki={resolveMerakiNode}
              onClose={() => setSearchPanelOpen(false)}
              // On a narrow map the lookup steps aside for the details panel
              // (it stays mounted, so its results and highlight are kept).
              hidden={panelsCollide && (detailsNode != null || detailsEdge != null)}
            />
          )}
          {detailsEdge && data && !detailsNode && (
            <EdgeDetails
              edge={detailsEdge}
              fromNode={data.nodes.find((n) => n.id === detailsEdge.from)}
              toNode={data.nodes.find((n) => n.id === detailsEdge.to)}
              onClose={() => setDetailsEdge(null)}
            />
          )}
          {detailsNode && data && (
            <NodeDetails
              node={detailsNode}
              edges={data.edges}
              allNodes={data.nodes}
              stpStateByPort={stpStateRef.current}
              onClose={() => setDetailsNode(null)}
              searchText={appliedSearch}
              monitoring={statusOverlay ? nodeMarkFromStatus(detailsNode, overlayStatusQuery.data) : null}
              onAddToInventory={(n) => setAddInvTarget(n)}
              onCategoryUpdated={(hostId, newCategory) => {
                // Write to the unfiltered graph: `data` may be a source-filtered view.
                if (!rawData) return;
                const target = rawData.nodes.find((n) => n.id === hostId);
                if (!target) return;
                const updatedNode = { ...target, device_category: newCategory };
                // The map diffs the new data: only this node's icon is redrawn.
                qc.setQueryData(topologyMapKey(groupId), {
                  ...rawData,
                  nodes: rawData.nodes.map((n) => (n.id === hostId ? updatedNode : n)),
                });
                flash(`Role updated to ${newCategory || '(auto)'}`);
              }}
            />
          )}
        </div>
      </div>

      {data && data.nodes.length > 0 && (
        <div className="topology-legend" ref={legendRef}>
          {/* One group per meaning: a colour is used once inside a group, and
              the group name says what it stands for there. Devices are dots,
              links are lines. */}
          <span className="topology-legend-group">
            <span className="topology-legend-title">Devices</span>
            <span className="topology-legend-item"><span className="topology-legend-dot topology-legend-dot-inventory" /> Inventory</span>
            <span className="topology-legend-item"><span className="topology-legend-dot topology-legend-dot-dashed" /> External neighbor</span>
            {showIntegrationLegend && (
              <>
                <span className="topology-legend-item" title="Meraki, Cato, Cisco FMC, Panorama, Appgate, OPNsense, AWS, Azure and GCP devices"><span className="topology-legend-dot" style={{ background: 'var(--success)' }} /> Integration</span>
                <span className="topology-legend-item"><span className="topology-legend-dot" style={{ background: 'var(--text-muted)' }} /> Managed by FMC / Panorama</span>
                <span className="topology-legend-item"><span className="topology-legend-dot" style={{ background: 'var(--danger)' }} /> Offline / unreachable</span>
              </>
            )}
            {showVpnServerLegend && vpnServerIcon && (
              <span className="topology-legend-item" title="An OpenVPN server instance on an OPNsense firewall">
                <img src={vpnServerIcon} alt="" width={12} height={12} /> {nodeKindLabel('vpn_server')}
              </span>
            )}
          </span>
          <span className="topology-legend-group">
            <span className="topology-legend-title">Links</span>
            {layout === 'tidy' ? (
              <span className="topology-legend-item"><span className="topology-legend-line" style={tidySwatch('lan')} /> LAN (CDP / LLDP)</span>
            ) : (
              <>
                <span className="topology-legend-item"><span className="topology-legend-line topology-legend-line-cdp" /> CDP</span>
                <span className="topology-legend-item"><span className="topology-legend-line topology-legend-line-lldp" /> LLDP</span>
              </>
            )}
            <span className="topology-legend-item"><span className="topology-legend-line topology-legend-line-ospf" /> OSPF</span>
            <span className="topology-legend-item"><span className="topology-legend-line topology-legend-line-bgp" /> BGP</span>
            {showIntegrationLegend && (
              <>
                <span className="topology-legend-item"><span className="topology-legend-line" style={layout === 'tidy' ? tidySwatch('vpn') : { background: 'var(--violet)', color: 'var(--violet)' }} /> VPN tunnel</span>
                <span className="topology-legend-item"><span className="topology-legend-line" style={layout === 'tidy' ? tidySwatch('cloud') : { background: 'var(--warning)', color: 'var(--warning)' }} /> Cloud attachment</span>
                <span className="topology-legend-item"><span className="topology-legend-line" style={layout === 'tidy' ? tidySwatch('wan') : { background: 'var(--info)', color: 'var(--info)' }} /> WAN uplink</span>
              </>
            )}
          </span>
          {showIntegrationLegend && (
            // Tunnels and uplinks an integration reports a status for; a
            // healthy one keeps its link colour above.
            <span className="topology-legend-group">
              <span className="topology-legend-title">Link status</span>
              <span className="topology-legend-item"><span className="topology-legend-line" style={{ background: 'var(--warning)', color: 'var(--warning)' }} /> Degraded</span>
              <span className="topology-legend-item"><span className="topology-legend-line" style={{ background: 'var(--danger)', color: 'var(--danger)' }} /> Down</span>
            </span>
          )}
          {utilOverlay && (
            <span className="topology-legend-group">
              <span className="topology-legend-title">Utilization</span>
              <span className="topology-legend-item">
                <span className="topology-legend-gradient" /> Links and IPAM nodes, 0–100%
              </span>
            </span>
          )}
          {stpOverlay && (
            <span className="topology-legend-group">
              <span className="topology-legend-title">STP port state</span>
              <span className="topology-legend-item"><span className="topology-legend-line topology-legend-line-stp-fwd" /> Forwarding</span>
              <span className="topology-legend-item"><span className="topology-legend-line topology-legend-line-stp-learn" /> Learning</span>
              <span className="topology-legend-item"><span className="topology-legend-line topology-legend-line-stp-block" /> Blocked</span>
            </span>
          )}
          {statusOverlay && (
            <>
              <span className="topology-legend-group">
                <span className="topology-legend-title">Status ring</span>
                <span className="topology-legend-item"><span className="topology-legend-ring" style={{ borderColor: 'var(--danger)' }} /> Critical</span>
                <span className="topology-legend-item"><span className="topology-legend-ring" style={{ borderColor: 'color-mix(in srgb, var(--danger), var(--warning))' }} /> High</span>
                <span className="topology-legend-item"><span className="topology-legend-ring" style={{ borderColor: 'var(--warning)' }} /> Medium / drift</span>
                <span className="topology-legend-item"><span className="topology-legend-ring" style={{ borderColor: 'var(--info)' }} /> Low / info</span>
              </span>
              <MonitoringLegend />
              {overlayStatusQuery.isPending && (
                <span className="text-muted" style={{ marginLeft: 'auto', fontSize: '0.8rem' }}>
                  Loading status…
                </span>
              )}
              {overlayStatusQuery.data &&
                overlayStatusQuery.data.hosts.length === 0 &&
                !overlayStatusQuery.data.links?.length &&
                !overlayStatusQuery.data.entities?.length && (
                  <span className="text-muted" style={{ marginLeft: 'auto', fontSize: '0.8rem' }}>
                    All devices clean - no open findings, drift, errors, alerts or devices down.
                  </span>
                )}
            </>
          )}
          {utilOverlay && data.edges.length > 0 && data.edges.every((e) => e.utilization == null) && (
            <span className="text-muted" style={{ marginLeft: 'auto', fontSize: '0.8rem' }}>
              No utilization data - needs SNMP interface polling with two counter samples and if_speed_mbps set.
            </span>
          )}
        </div>
      )}

      {addInvTarget && (
        <AddToInventoryModal
          isOpen={!!addInvTarget}
          hostname={addInvTarget.label}
          ip={addInvTarget.ip ?? ''}
          extNodeId={addInvTarget.id}
          onClose={() => setAddInvTarget(null)}
          onAdded={({ groupId: _g, groupName, newHostId, extNodeId }) => {
            const network = networkRef.current;
            if (network && extNodeId != null) {
              try {
                const positionsAfter = network.getPositions([extNodeId as never]);
                const pos = positionsAfter[extNodeId as never];
                if (pos) {
                  const newKey = String(newHostId);
                  savedPositionsRef.current[newKey] = { x: pos.x, y: pos.y };
                  delete savedPositionsRef.current[String(extNodeId)];
                  savePositions.mutate({
                    [newKey]: { x: pos.x, y: pos.y },
                    [String(extNodeId)]: null,
                  });
                }
              } catch {
                /* ignore */
              }
            }
            // useAddHost has refetched the maps.
            qc.invalidateQueries({ queryKey: ['inventory-groups'] });
            setDetailsNode(null);
            flash(`Added ${addInvTarget.label} (${addInvTarget.ip}) to ${groupName}`);
          }}
        />
      )}

      {bulkAddOpen && (
        <BulkAddToInventoryModal
          isOpen={bulkAddOpen}
          nodes={data?.nodes ?? []}
          edges={data?.edges ?? []}
          onClose={() => setBulkAddOpen(false)}
          onAdded={(result) => {
            // useBulkAddHosts refreshes the topology query; the added nodes
            // come back as inventory hosts.
            const groupCount = new Set(result.added.map((h) => h.group_id)).size;
            const where = groupCount === 1 ? result.added[0].group_name : `${groupCount} groups`;
            flash(`Added ${result.added.length} device${result.added.length === 1 ? '' : 's'} to ${where}`);
          }}
        />
      )}

      <DiscoveryProgressModal
        isOpen={discoveryOpen}
        groupId={groupId}
        onClose={() => setDiscoveryOpen(false)}
        onComplete={() => {
          // Links sourced from this group's hosts: its map and the all-groups map.
          invalidateTopologyGroupMaps(qc, groupId);
          qc.invalidateQueries({ queryKey: ['meraki', 'sources'] });
        }}
      />
      <SourcesModal
        isOpen={sourcesOpen}
        onClose={closeSources}
        onDiscoverNeighbors={() => setDiscoveryOpen(true)}
        groupId={groupId}
      />
      <ChangesModal
        isOpen={changesOpen || linkedChange != null}
        linkedId={linkedChange}
        onClose={() => {
          setChangesOpen(false);
          clearLinkedChange();
        }}
        onAcknowledged={() => {
          setChangeBadge(0);
          fetchTopologyChanges(true, 1).catch(() => {});
        }}
      />
      <StpEventsModal
        isOpen={stpEventsOpen}
        onClose={() => setStpEventsOpen(false)}
        onAcknowledged={() => setStpBadge(0)}
      />
    </div>
  );
}
