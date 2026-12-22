// Helpers of Settings > Notifications, Routing rules (NotificationRoutesSection).
import type { NotificationRoute } from '@/api/settings';

/** The alert types (sources) most worth routing by, offered as suggestions. */
export const ROUTE_SOURCE_SUGGESTIONS: string[] = [
  'threshold',
  'status',
  'syslog',
  'trap',
  'sla_breach',
  'baseline_deviation',
  'running_check',
  'anomaly',
  'vendor_alert',
  'topology_availability',
  'synthetic_probe',
  'path_test',
  'saved_path',
  'watched_address',
  'new_address',
  'service_status',
  'certificate',
  'security_event',
];

export const EMPTY_ROUTE: NotificationRoute = {
  id: '',
  name: '',
  enabled: true,
  channel_ids: [],
  group_ids: [],
  site_ids: [],
  severities: [],
  sources: [],
  stop: false,
};

/** Sources typed as text: comma or space separated, lower case, no repeats. */
export function parseSources(text: string): string[] {
  const out: string[] = [];
  for (const part of text.split(/[\s,]+/)) {
    const s = part.trim().toLowerCase();
    if (s && !out.includes(s)) out.push(s);
  }
  return out;
}

/** "Critical, warning · syslog, trap · group Core · site HQ", or "Every alert". */
export function routeConditions(
  route: NotificationRoute,
  groupName: (id: number) => string,
  siteName: (id: number) => string,
): string {
  const parts: string[] = [];
  if (route.severities.length) parts.push(route.severities.join(', '));
  if (route.sources.length) parts.push(route.sources.join(', '));
  if (route.group_ids.length) parts.push(`group ${route.group_ids.map(groupName).join(', ')}`);
  if (route.site_ids.length) parts.push(`site ${route.site_ids.map(siteName).join(', ')}`);
  return parts.length ? parts.join(' · ') : 'Every alert';
}

/** ``routes`` with the one at ``index`` moved by ``step`` (-1 up, 1 down); unchanged at an end. */
export function moveRoute(routes: NotificationRoute[], index: number, step: -1 | 1): NotificationRoute[] {
  const to = index + step;
  if (index < 0 || index >= routes.length || to < 0 || to >= routes.length) return routes;
  const next = [...routes];
  [next[index], next[to]] = [next[to], next[index]];
  return next;
}

/** ``routes`` with ``route`` put in place of the one of its id, or added at the end. */
export function upsertRoute(routes: NotificationRoute[], route: NotificationRoute, index: number | null): NotificationRoute[] {
  if (index == null) return [...routes, route];
  return routes.map((r, i) => (i === index ? route : r));
}
