/**
 * Monitoring state on the topology map (the Status Overlay): what a node and
 * a link show, from GET /api/topology/overlay/status, and how the marks are
 * drawn on the canvas.
 *
 * Every mark has a shape as well as a colour, so it reads without colour:
 * a cross for down, a question mark for unreachable behind a down host, an
 * exclamation mark for degraded, pause bars for suppressed or muted,
 * and a count pill with one, two or no exclamation marks for
 * the open alerts by severity (outlined when every alert is acknowledged).
 */
import type {
  TopologyAlertCounts,
  TopologyEntityMonitoring,
  TopologyHostMonitoring,
  TopologyLinkMonitoring,
  TopologyNode,
  TopologyOverlayStatus,
} from '@/api/topology';
import { devicePath } from '@/lib/devicePath';
import { normalizeSeverity, severityTone, type SeverityLevel, type Tone } from '@/lib/severity';
import { topologyAvailabilityLink } from '@/pages/Dashboard/sourceHealth';
import { hostAlertsLink } from '@/pages/Monitoring/helpers';
import { topologyEntityPath } from '@/pages/Monitoring/topologyEntities';

import type { TopoStatusColors } from './helpers';

/** How a node is reached: `degraded` is an integration device's own state. */
export type NodeReach = 'up' | 'down' | 'unreachable' | 'degraded';

export interface AlertBadge {
  count: number;
  severity: SeverityLevel;
  /** Every alert counted is acknowledged and still active (outlined pill). */
  acknowledged: boolean;
}

export interface NodeMonitoringMark {
  reach: NodeReach;
  badge: AlertBadge | null;
  /** Alerts suppressed for every metric (a host) or muted (an integration device). */
  muted: boolean;
  /** One line per fact, for the tooltip and the details pane. */
  lines: string[];
  /** Where the badge and the details row lead: the host's alerts or the device's availability. */
  alertsHref: string | null;
  /** The text of that link in the details pane. */
  alertsLabel: string;
  /**
   * Where the state mark and the details pane's first link lead: an
   * inventory host's device page (its health header says why), an
   * integration device's entity view on Availability & SLA > Integrations.
   */
  detailHref: string;
  /** The text of that link in the details pane. */
  detailLabel: string;
}

export interface LinkMonitoringMark {
  down: boolean;
  critical: boolean;
  badge: AlertBadge | null;
  lines: string[];
}

export function entityKey(provider: string | undefined, orgRef: number, entityId: string): string {
  return `${provider || 'meraki'}|${orgRef}|${entityId}`;
}

export function indexEntities(entities: TopologyEntityMonitoring[] | undefined): Map<string, TopologyEntityMonitoring> {
  return new Map((entities ?? []).map((e) => [entityKey(e.provider, e.org_ref, e.entity_id), e]));
}

/** The API-collected device of a node: its own snapshot reference, or one collapsed into it. */
export function nodeEntity(
  node: TopologyNode,
  index: Map<string, TopologyEntityMonitoring>,
): TopologyEntityMonitoring | undefined {
  const refs = [
    ...(node.meraki ? [{ provider: node.meraki.provider, org_ref: node.meraki.org_ref, node_id: node.meraki.node_id }] : []),
    ...(node.also_refs ?? []),
  ];
  for (const ref of refs) {
    const hit = index.get(entityKey(ref.provider, ref.org_ref, ref.node_id));
    if (hit) return hit;
  }
  return undefined;
}

/** The badge of open alerts: the unacknowledged ones, else the acknowledged ones still active. */
export function alertBadge(counts: TopologyAlertCounts | undefined): AlertBadge | null {
  if (!counts) return null;
  if (counts.alerts_open > 0) {
    return { count: counts.alerts_open, severity: normalizeSeverity(counts.alerts_open_worst) ?? 'info', acknowledged: false };
  }
  if (counts.alerts_acked > 0) {
    return { count: counts.alerts_acked, severity: normalizeSeverity(counts.alerts_acked_worst) ?? 'info', acknowledged: true };
  }
  return null;
}

/** Severity glyph on the badge, so the level reads without its colour. */
export function severityGlyph(severity: SeverityLevel): string {
  if (severity === 'critical' || severity === 'high') return '!!';
  if (severity === 'medium') return '!';
  return '';
}

/** Text of the alert badge: the count (99+ past 99) and the severity glyph. */
export function alertBadgeLabel(badge: AlertBadge): string {
  return `${badge.count > 99 ? '99+' : badge.count}${severityGlyph(badge.severity)}`;
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

function alertLines(counts: TopologyAlertCounts): string[] {
  const lines: string[] = [];
  if (counts.alerts_open > 0) {
    lines.push(`${plural(counts.alerts_open, 'open alert')} (worst: ${counts.alerts_open_worst ?? 'unknown'})`);
  }
  if (counts.alerts_acked > 0) {
    lines.push(`${plural(counts.alerts_acked, 'acknowledged alert')} still active (worst: ${counts.alerts_acked_worst ?? 'unknown'})`);
  }
  return lines;
}

/** What a host node shows; null when there is nothing. */
export function hostMark(hostId: number, m: TopologyHostMonitoring | undefined): NodeMonitoringMark | null {
  if (!m) return null;
  const lines: string[] = [];
  if (m.reachability === 'down') {
    lines.push(m.down_since ? `Down since ${m.down_since} (root cause)` : 'Down (root cause)');
  } else if (m.reachability === 'unreachable') {
    lines.push(
      m.unreachable_behind.length
        ? `Unreachable behind ${m.unreachable_behind.join(', ')} (down)`
        : 'Unreachable behind a down host',
    );
  }
  lines.push(...alertLines(m));
  if (m.suppressed) lines.push('Alerts suppressed (all metrics)');
  else if (m.suppressed_metrics.length) lines.push(`Alerts suppressed: ${m.suppressed_metrics.join(', ')}`);
  // A maintenance window gates changes; it does not mute alerts, so it is a line, not a mark.
  if (m.maintenance.length) lines.push(`Change window open: ${m.maintenance.join(', ')}`);
  const badge = alertBadge(m);
  const muted = m.suppressed;
  if (m.reachability === 'up' && !badge && !muted && !lines.length) return null;
  return {
    reach: m.reachability,
    badge,
    muted,
    lines,
    alertsHref: badge || m.reachability !== 'up' ? hostAlertsLink(hostId) : null,
    alertsLabel: 'Open the alerts of this device',
    detailHref: devicePath(hostId),
    detailLabel: 'Open the device page: why it is flagged',
  };
}

/** What an API-collected device shows: its state, its open state alert, a mute. */
export function entityMark(e: TopologyEntityMonitoring | undefined): NodeMonitoringMark | null {
  if (!e) return null;
  const reach: NodeReach = e.state === 'down' ? 'down' : e.state === 'degraded' ? 'degraded' : 'up';
  const lines = [reach === 'down' ? 'Down (reported by the integration)' : `${e.state[0]?.toUpperCase() ?? ''}${e.state.slice(1)} (reported by the integration)`];
  if (e.alerts_open > 0) lines.push(plural(e.alerts_open, 'open alert'));
  if (e.muted) lines.push('Muted');
  return {
    reach,
    badge: e.alerts_open > 0 ? { count: e.alerts_open, severity: reach === 'down' ? 'critical' : 'medium', acknowledged: false } : null,
    muted: e.muted,
    lines,
    alertsHref: topologyAvailabilityLink({ provider: e.provider, orgRef: e.org_ref }, { entityType: 'device', state: 'problem' }),
    alertsLabel: 'Open the availability of this source',
    detailHref: topologyEntityPath({
      provider: e.provider || 'meraki',
      org_ref: e.org_ref,
      entity_type: 'device',
      entity_id: e.entity_id,
    }),
    detailLabel: `Open ${e.name || 'this device'}: state, why and history`,
  };
}

/** A node's mark: an inventory host's own monitoring, else its integration device's. */
export function nodeMonitoringMark(
  node: TopologyNode,
  hostMonitoring: TopologyHostMonitoring | undefined,
  entities: Map<string, TopologyEntityMonitoring>,
): NodeMonitoringMark | null {
  const own = typeof node.id === 'number' ? hostMark(node.id, hostMonitoring) : null;
  return own ?? entityMark(nodeEntity(node, entities));
}

/** A node's mark straight from the overlay response (one node: the details pane). */
export function nodeMarkFromStatus(node: TopologyNode, status: TopologyOverlayStatus | undefined): NodeMonitoringMark | null {
  if (!status) return null;
  const host = typeof node.id === 'number' ? status.hosts.find((h) => h.host_id === node.id)?.monitoring : undefined;
  return nodeMonitoringMark(node, host, indexEntities(status.entities));
}

/** What a discovered link shows; null when there is nothing. */
export function linkMark(link: TopologyLinkMonitoring | undefined): LinkMonitoringMark | null {
  if (!link) return null;
  const lines: string[] = [];
  if (link.down) lines.push(`Link down: ${link.down_interfaces.join(', ')} reads down`);
  if (link.critical) lines.push(`Critical interface: ${link.critical_interfaces.join(', ')}`);
  lines.push(...alertLines(link));
  return { down: link.down, critical: link.critical, badge: alertBadge(link), lines };
}

export function indexLinks(status: TopologyOverlayStatus | undefined): Map<number | string, TopologyLinkMonitoring> {
  return new Map((status?.links ?? []).map((l) => [l.link_id, l]));
}

/** A tone's colour on the canvas, which cannot read `var()`. */
export function toneCanvasColor(tone: Tone, colors: TopoStatusColors): string {
  if (tone === 'danger') return colors.danger;
  if (tone === 'warning') return colors.warning;
  if (tone === 'success') return colors.success;
  if (tone === 'neutral') return colors.muted;
  return colors.info;
}

export function badgeColor(badge: AlertBadge, colors: TopoStatusColors): string {
  return toneCanvasColor(severityTone(badge.severity), colors);
}

// ── Canvas marks ───────────────────────────────────────────────────────────

/** A clickable spot on the canvas, in canvas coordinates. */
export interface MarkHit {
  x: number;
  y: number;
  r: number;
  href: string;
}

const MARK_RADIUS = 7;
const BADGE_HEIGHT = 16;

/** Where the marks of a node of radius `size` at `at` go: badge top right, state bottom right, mute bottom left. */
export function markPlaces(at: { x: number; y: number }, size: number) {
  const d = size * 0.75;
  return {
    badge: { x: at.x + d, y: at.y - d },
    state: { x: at.x + d, y: at.y + d },
    muted: { x: at.x - d, y: at.y + d },
  };
}

export function hitMark(hits: MarkHit[], point: { x: number; y: number }): MarkHit | null {
  for (let i = hits.length - 1; i >= 0; i -= 1) {
    const h = hits[i];
    if ((point.x - h.x) ** 2 + (point.y - h.y) ** 2 <= h.r ** 2) return h;
  }
  return null;
}

function disc(ctx: CanvasRenderingContext2D, x: number, y: number, r: number, fill: string, stroke: string) {
  ctx.beginPath();
  ctx.arc(x, y, r, 0, Math.PI * 2);
  ctx.fillStyle = fill;
  ctx.fill();
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = stroke;
  ctx.stroke();
}

function drawStateMark(ctx: CanvasRenderingContext2D, x: number, y: number, reach: NodeReach, colors: TopoStatusColors, outline: string) {
  if (reach === 'down') {
    disc(ctx, x, y, MARK_RADIUS, colors.danger, outline);
    const k = MARK_RADIUS * 0.45;
    ctx.beginPath();
    ctx.moveTo(x - k, y - k);
    ctx.lineTo(x + k, y + k);
    ctx.moveTo(x + k, y - k);
    ctx.lineTo(x - k, y + k);
    ctx.lineWidth = 2;
    ctx.strokeStyle = outline;
    ctx.stroke();
    return;
  }
  const fill = reach === 'degraded' ? colors.warning : colors.muted;
  disc(ctx, x, y, MARK_RADIUS, fill, outline);
  ctx.fillStyle = outline;
  ctx.font = `bold ${MARK_RADIUS * 1.5}px Inter, sans-serif`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(reach === 'degraded' ? '!' : '?', x, y + 0.5);
}

function drawMutedMark(ctx: CanvasRenderingContext2D, x: number, y: number, colors: TopoStatusColors, outline: string) {
  disc(ctx, x, y, MARK_RADIUS, colors.muted, outline);
  ctx.fillStyle = outline;
  const w = MARK_RADIUS * 0.28;
  const h = MARK_RADIUS * 0.9;
  ctx.fillRect(x - w * 1.6, y - h / 2, w, h);
  ctx.fillRect(x + w * 0.6, y - h / 2, w, h);
}

function drawBadge(ctx: CanvasRenderingContext2D, x: number, y: number, badge: AlertBadge, colors: TopoStatusColors, outline: string): number {
  const label = alertBadgeLabel(badge);
  ctx.font = `bold 10px Inter, sans-serif`;
  const width = Math.max(BADGE_HEIGHT, ctx.measureText(label).width + 8);
  const color = badgeColor(badge, colors);
  const r = BADGE_HEIGHT / 2;
  ctx.beginPath();
  ctx.roundRect(x - width / 2, y - r, width, BADGE_HEIGHT, r);
  ctx.fillStyle = badge.acknowledged ? outline : color;
  ctx.fill();
  ctx.lineWidth = badge.acknowledged ? 2 : 1.5;
  ctx.strokeStyle = badge.acknowledged ? color : outline;
  ctx.stroke();
  ctx.fillStyle = badge.acknowledged ? color : outline;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(label, x, y + 0.5);
  return width / 2;
}

/**
 * Draw a node's marks; returns the clickable spots: the state mark opens
 * the device page or entity view (why it is flagged), the badge its alerts. `outline` is the map background: it
 * rings each mark, so it stays apart from the node under it, and it is the
 * glyph colour on a filled mark, which reads on the status colours in every
 * theme (dark glyphs on dark themes' bright fills, light ones on light themes').
 */
export function drawNodeMarks(
  ctx: CanvasRenderingContext2D,
  at: { x: number; y: number },
  size: number,
  mark: NodeMonitoringMark,
  colors: TopoStatusColors,
  outline: string,
): MarkHit[] {
  const places = markPlaces(at, size);
  const hits: MarkHit[] = [];
  ctx.save();
  if (mark.reach !== 'up') {
    drawStateMark(ctx, places.state.x, places.state.y, mark.reach, colors, outline);
    hits.push({ ...places.state, r: MARK_RADIUS + 2, href: mark.detailHref });
  }
  if (mark.muted) drawMutedMark(ctx, places.muted.x, places.muted.y, colors, outline);
  if (mark.badge) {
    const half = drawBadge(ctx, places.badge.x, places.badge.y, mark.badge, colors, outline);
    if (mark.alertsHref) hits.push({ ...places.badge, r: Math.max(half, BADGE_HEIGHT / 2) + 2, href: mark.alertsHref });
  }
  ctx.restore();
  return hits;
}
